"""The only code that calls Monid (https://api.monid.ai), with the run rules around every call:
saved replies, budget, bell and the call-type stop."""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import namedtuple

from .people import dicts_in

API = "https://api.monid.ai"
# Monid's run list, for a call that went out and got no run id. Its path is in none of the
# project's saved hints, and it is not guessed (rule 2): None until the user gives it. While
# it is None the lookup fails, so such a call is not sent again (logged).
RUN_LIST_PATH = None
OVERSPEND_OK = 5.0       # going over the budget is fine if the overspend is $5 or less
STOP_AFTER = 20          # a call type is checked for its stop only after 20 calls
REPEATS_OVER = 0.20      # more than 20% repeats stops the call type
FINAL = {"COMPLETED", "FAILED", "ERROR", "CANCELLED", "TIMED_OUT", "BLOCKED", "REFUSED"}
POLL_SECONDS = 2
POLL_TIMES = 300         # then the client says so and goes on asking Monid: never sent twice

Tool = namedtuple("Tool", "provider endpoint price")
Reply = namedtuple("Reply", "key output sent")     # sent: this run sent the call to Monid


class NoCall(Exception):
    """The call was not made, or gave no reply; the message says why."""


class RateLimited(NoCall):
    """Monid refused the call for a rate limit; `wait` is the seconds Monid names, if any."""

    def __init__(self, message, wait=None):
        super().__init__(message)
        self.wait = wait


def tool_id(tool):
    return tool.provider + ":" + tool.endpoint


# ---- the real transport ------------------------------------------------------------------

class Unanswered(OSError):
    """The request went out and no answer of Monid's own came back (a 502 or 504 of the
    gateway, a 5xx with no Monid error code): the call may have been accepted. It is treated
    as sent with no run id, never as not run."""


class Monid:
    """Monid over HTTPS. The key comes from MONID_API_KEY and is never printed."""

    def __init__(self, request=None, sleep=time.sleep):
        self.request, self.sleep = request or _request, sleep
        self.past_bell = lambda: False        # the client sets it: polling stops at the bell

    def send(self, provider, endpoint, tool_input, on_run=lambda run_id: None):
        """Send one call and return its final reply. `on_run` gets the run's id as soon as
        Monid accepts the call. Only a refusal of this first request means it did not run."""
        reply = self.request("POST", "/v1/run",
                             {"provider": provider, "endpoint": endpoint, "input": tool_input})
        if reply.get("runId"):
            on_run(reply["runId"])
        return self._final(reply)

    def record(self, run_id):
        """Ask Monid for a run's record (its final reply, with what it charged)."""
        return self._final({"runId": run_id})

    def find_run(self, provider, endpoint, tool_input):
        """Look a call up in Monid's run list: the id of a run with the same provider,
        endpoint and exact input (a COMPLETED one first), or None when the list has none.
        Raises when the list cannot be asked."""
        if RUN_LIST_PATH is None:
            raise LookupError("the path of Monid's run list is not known")
        same = [run for run in dicts_in(self.request("GET", RUN_LIST_PATH))
                if run.get("runId") and run.get("provider") == provider and run.get("endpoint") == endpoint
                and isinstance(run.get("input"), dict) and given(run["input"]) == given(tool_input)]
        same.sort(key=lambda run: run.get("status") != "COMPLETED")
        return same[0]["runId"] if same else None

    def _final(self, reply):
        """Poll until the run is final. Monid is asked at least once; after that the polling
        stops at the bell, and after POLL_TIMES polls."""
        polls = 0
        while reply.get("runId") and reply.get("status") not in FINAL:
            if polls == POLL_TIMES:
                raise TimeoutError("the run did not finish")
            if polls:
                if self.past_bell():
                    raise TimeoutError("the run did not finish before the bell")
                self.sleep(POLL_SECONDS)
            polls += 1
            try:
                reply = dict(self.request("GET", "/v1/runs/" + reply["runId"]), runId=reply["runId"])
            except (NoCall, OSError):
                pass                          # the run is accepted: keep asking for its reply
        return reply


def given(tool_input):
    """A call's input without its empty parts, as Monid may list it with them filled in."""
    return {k: v for k, v in tool_input.items() if v not in ({}, None)}


def _request(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": "Bearer " + os.environ["MONID_API_KEY"],
        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            body = json.load(error)
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        code = body.get("errorCode")
        if error.code == 429 or code == "RATE_LIMITED":
            raise RateLimited("rate limited", wait_named(body)) from None
        if error.code == 503 or code or 400 <= error.code < 500:
            raise Refused("refused: HTTP %s %s" % (error.code, code or ""), error.code, code) from None
        raise Unanswered("HTTP %s with no Monid error code" % error.code) from None


def wait_named(body):
    """The seconds Monid names in "Rate limited. Retry after Ns."; None when it names none."""
    named = re.search(r"(?i)retry after (\d+)\s*s", json.dumps(body))
    return int(named.group(1)) if named else None


class Refused(NoCall):
    """Monid answered with an error and did not run the call; `status` is the HTTP status
    and `code` Monid's own error code, when it gave one."""

    def __init__(self, message, status=0, code=None):
        super().__init__(message)
        self.status, self.code = status, code


def completed(reply):
    """Only a COMPLETED reply is a reply to save and reuse."""
    return isinstance(reply, dict) and reply.get("status") == "COMPLETED"


# ---- saved replies -----------------------------------------------------------------------

def call_key(tool, tool_input):
    """Tool + exact input = key."""
    exact = tool_id(tool) + "\n" + json.dumps(tool_input, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(exact.encode()).hexdigest()


class OldCalls:
    """The saved replies of the 8 Dec runs (ledger.jsonl plus replies/), read only."""

    def __init__(self, folder):
        self.folder = folder
        self.reply_file, self.run_id = {}, {}        # our key -> reply file / last run id
        theirs = {}                                  # their key -> our key
        try:
            ledger = open(os.path.join(folder, "ledger.jsonl"), encoding="utf-8")
        except FileNotFoundError:
            return
        with ledger:
            for line in ledger:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                kind, key = event.get("ev"), event.get("key")
                if kind == "asked" and ":" in str(event.get("tool")) and "input" in event:
                    provider, endpoint = event["tool"].split(":", 1)
                    theirs[key] = call_key(Tool(provider, endpoint, 0), event["input"])
                elif (kind == "answered" and key in theirs and event.get("reply")
                      and event.get("status") == "COMPLETED"):      # others: Monid is asked (E)
                    self.reply_file[theirs[key]] = event["reply"]
                elif kind == "posted" and key in theirs and event.get("run_id"):
                    self.run_id[theirs[key]] = event["run_id"]

    def reply(self, key):
        if key not in self.reply_file:
            return None
        try:
            with open(os.path.join(self.folder, self.reply_file[key]), encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return None


class Store:
    """Every call is saved (tool + exact input = key) with its reply, across runs."""

    def __init__(self, folder, old=None):
        self.folder, self.old = folder, old
        os.makedirs(folder, exist_ok=True)

    def path(self, key, kind="json"):
        return os.path.join(self.folder, key + "." + kind)

    def get(self, key):
        """The saved reply: ours, or the 8 Dec one (then kept with ours too)."""
        try:
            with open(self.path(key), encoding="utf-8") as f:
                return json.load(f)["reply"]
        except FileNotFoundError:
            reply = self.old.reply(key) if self.old else None
            if reply is not None:
                self.save(key, None, None, reply)
            return reply

    def save(self, key, tool, tool_input, reply):
        saved = {"tool": tool_id(tool) if tool else None, "input": tool_input, "reply": reply}
        with open(self.path(key, "tmp"), "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False)
        os.replace(self.path(key, "tmp"), self.path(key))

    def mark_sent(self, key, run_id=None, resent=False):
        """Note that the call went out, its run id once Monid gives one, and whether this is
        the one re-send of a call that had no run id."""
        with open(self.path(key, "sent.tmp"), "w", encoding="utf-8") as f:
            json.dump({"runId": run_id, "resent": resent}, f)
        os.replace(self.path(key, "sent.tmp"), self.path(key, "sent"))   # never a half-written file

    def unmark_sent(self, key):
        os.remove(self.path(key, "sent"))

    def open_run(self, key):
        """The run id of a call that went out and has no saved reply; None when there is none."""
        try:
            with open(self.path(key, "sent"), encoding="utf-8") as f:
                return json.load(f).get("runId")
        except (FileNotFoundError, ValueError):
            return self.old.run_id.get(key) if self.old else None

    def resent_before(self, key):
        """Was this call already sent again once for having no run id?"""
        try:
            with open(self.path(key, "sent"), encoding="utf-8") as f:
                return bool(json.load(f).get("resent"))
        except (FileNotFoundError, ValueError):
            return False

    def sent_before(self, key):
        return os.path.exists(self.path(key, "sent"))

    def count(self):
        return sum(1 for n in os.listdir(self.folder) if n.endswith(".json"))

    def text(self, key):
        """The reply's output as text, as the raw file holds it."""
        reply = self.get(key) or {}
        return json.dumps(reply.get("output"), ensure_ascii=False)


# ---- budget ------------------------------------------------------------------------------

class Budget:
    """One total budget, signed once per run; it is the cap. No other spend stop."""

    def __init__(self, cap, spent=0.0, on_charge=None):
        self.cap = float(cap)
        self.spent = float(spent)    # real charges only; a restarted run carries its spend on
        self.on_charge = on_charge or (lambda charge: None)      # told every real charge
        self.held = 0.0              # reserved for calls that are out
        self.highest = {}            # tool -> its highest real charge so far
        self.changed = threading.Condition()

    def reserve_for(self, tool):
        """A tool whose real charges are $0 reserves $0; before any charge, its listed price."""
        return self.highest.get(tool_id(tool), tool.price)

    def hold(self, tool):
        """Reserve this call's money. Refused only when the real spend has reached the cap, or
        when the call alone would overspend by more than $5. When only money held for calls
        still out is in the way, wait for their replies and check again."""
        with self.changed:
            while True:
                amount = self.reserve_for(tool)
                if amount == 0:
                    return 0.0
                if self.spent >= self.cap or self.spent + amount > self.cap + OVERSPEND_OK:
                    raise NoCall("budget: $%.2f of $%.2f spent" % (self.spent, self.cap))
                used = self.spent + self.held
                if used < self.cap and used + amount <= self.cap + OVERSPEND_OK:
                    self.held += amount
                    return amount
                self.changed.wait()

    def settle(self, tool, held, charge=None):
        """The reply is in: release the held amount and count the real charge. An unknown
        charge (None) is not counted as $0: the tool keeps reserving as before."""
        with self.changed:
            self.held -= held
            if charge is not None:
                self.spent += charge
                if charge:
                    self.on_charge(charge)
                name = tool_id(tool)
                self.highest[name] = max(self.highest.get(name, 0.0), charge)
            self.changed.notify_all()


def charge_of(reply):
    """What Monid really charged for this reply, in dollars; None when the reply does not say."""
    reply = reply or {}
    reported = (reply.get("billing") or {}).get("reportedCost") or {}
    if isinstance(reported.get("value"), (int, float)):
        value = reported["value"]
        return value / 1_000_000 if reported.get("unit") == "MICRO_DOLLAR" else float(value)
    cost = reply.get("cost") or {}
    if isinstance(cost, dict) and isinstance(cost.get("value"), (int, float)):
        return float(cost["value"])
    return None


# ---- call-type stop ----------------------------------------------------------------------

class Stops:
    """A call type stops at whichever comes first: more than 20% repeats (checked only after
    20 calls), or 20 calls with 0 names. Nobody is asked (user, 9 Dec): a tool in `continues`
    is approved by default (its count goes back to 0 and it continues); every other tool
    stays stopped. Both are logged."""

    def __init__(self, log=None, continues=()):
        self.log = log or (lambda event, **facts: None)
        self.continues = set(continues)      # tool ids that continue by default when stopped
        self.counts = {}             # tool -> [calls, names, repeats]
        self.stopped = set()
        self.lock = threading.Lock()

    def count(self, tool, names, repeats=0):
        with self.lock:
            c = self.counts.setdefault(tool_id(tool), [0, 0, 0])
            c[0] += 1
            c[1] += names
            c[2] += repeats

    def reason(self, tool):
        calls, names, repeats = self.counts.get(tool_id(tool), [0, 0, 0])
        if calls < STOP_AFTER:
            return None
        if names == 0:
            return "%d calls with 0 names" % calls
        if repeats > REPEATS_OVER * names:
            return "%d of %d names are repeats after %d calls" % (repeats, names, calls)
        return None

    def allow(self, tool):
        """May this tool be called? Never a question."""
        name = tool_id(tool)
        with self.lock:
            if name in self.stopped:
                return False
            why = self.reason(tool)
            if why is None:
                return True
            go = name in self.continues
            if go:
                self.counts[name] = [0, 0, 0]
            else:
                self.stopped.add(name)
        self.log("call type stop approved by default" if go else "call type stopped",
                 tool=name, why=why)
        return go


# ---- the client --------------------------------------------------------------------------

class Client:
    def __init__(self, store, budget, stops, bell, monid, now=time.time, log=None, sleep=time.sleep):
        self.store, self.budget, self.stops = store, budget, stops
        self.bell, self.monid, self.now, self.sleep = bell, monid, now, sleep
        self.log = log or (lambda event, **facts: None)
        self.resent = 0              # calls sent again: no charge, or not in Monid's run list
        self.again = set()           # keys sent again once after the run list had no such run
        monid.past_bell = lambda: now() >= bell      # polling Monid stops at the bell
        self.in_flight = {}          # key -> Event, for a call that is out right now
        self.lock = threading.Lock()

    def call(self, tool, tool_input):
        """Return the reply for this exact call. A saved reply is reused free; a call with the
        same tool and input is never paid twice. Raises NoCall when the call is not made."""
        key = call_key(tool, tool_input)
        with self.lock:
            other = self.in_flight.get(key)
            if other is None:
                self.in_flight[key] = threading.Event()
        if other is not None:
            other.wait()                      # the same call is already out: use its reply
            saved = self.store.get(key)
            if saved is None:
                raise NoCall("the same call gave no reply")
            return Reply(key, saved.get("output"), False)
        try:
            return self._call(key, tool, tool_input)
        finally:
            with self.lock:
                self.in_flight.pop(key).set()

    def at_stake(self):
        """The real spend, and how many calls are really out: sent, with no saved reply yet.
        A call that reuses a saved reply or still waits to be sent is not out."""
        with self.lock:
            out = sum(1 for key in self.in_flight if self.store.sent_before(key)
                      and not os.path.exists(self.store.path(key)))
            return self.budget.spent, out

    def _call(self, key, tool, tool_input):
        saved = self.store.get(key)
        if saved is None and (self.store.sent_before(key) or self.store.open_run(key)):
            try:
                saved = self.earlier_run(key, tool, tool_input)  # None: sent again, below
            except NoCall as why:                 # a charge Monid's record shows is counted
                self.budget.settle(tool, 0.0, getattr(why, "charge", None))
                raise
            if saved is not None:                 # a recovered record: its charge is counted
                self.budget.settle(tool, 0.0, charge_of(saved))
        if saved is not None:
            return Reply(key, saved.get("output"), False)
        if self.now() >= self.bell:
            raise NoCall("bell: no new calls")
        if not self.stops.allow(tool):
            raise NoCall("call type stopped")
        held, settled = self.budget.hold(tool), False
        try:
            while True:
                if self.now() >= self.bell:       # the bell rang while this call waited
                    raise NoCall("bell: no new calls")
                resent = key in self.again
                self.store.mark_sent(key, resent=resent)
                try:
                    reply = self.monid.send(
                        tool.provider, tool.endpoint, tool_input,
                        on_run=lambda run_id: self.store.mark_sent(key, run_id, resent))
                except (RateLimited, Refused):
                    self.store.unmark_sent(key)   # Monid did not run it
                    raise
                except Exception as error:        # it went out and no reply came back
                    self.log("no reply yet", tool=tool_id(tool), why=type(error).__name__)
                    reply = self.earlier_run(key, tool, tool_input)
                    if reply is None:             # sent again, after a pause
                        self.sleep(POLL_SECONDS)
                        continue
                break
            charge = charge_of(reply)
            if charge is None:
                self.log("reply states no charge", tool=tool_id(tool))
            self.budget.settle(tool, held, charge)
            settled = True
        except NoCall as why:                     # a charge Monid's record shows is counted
            self.budget.settle(tool, held, getattr(why, "charge", None))
            settled = True
            raise
        finally:
            if not settled:                       # any other error: the held money is released
                self.budget.settle(tool, held)
        if not completed(reply):                  # not a reply to reuse: it is not saved
            raise NoCall("Monid's reply says %s: not saved" % reply.get("status"))
        self.store.save(key, tool, tool_input, reply)
        return Reply(key, reply.get("output"), True)

    def earlier_run(self, key, tool, tool_input):
        """A call that went out and has no saved reply. Nobody is asked (user, 9 Dec). With no
        run id the call is looked up in Monid's run list (listed_run). With a run id, Monid is
        asked for the run's record: a COMPLETED record is the reply; a record that is not
        COMPLETED and shows a charge of 0 means the call is sent again (None). With a charge,
        or with no record before the bell, the call is not sent again: NoCall."""
        run_id = self.store.open_run(key) or self.listed_run(key, tool, tool_input)
        if run_id is None:
            return None                           # not in Monid's run list: sent again once
        record = self.record_of(run_id, tool)
        if record is None:
            raise NoCall("Monid gave no record of run %s before the bell: not sent again" % run_id)
        if completed(record):
            self.store.save(key, tool, tool_input, record)
            return record
        if charge_of(record) != 0:                # a charge, or a record that states none
            why = NoCall("Monid's record of run %s says %s and a charge of %s: not sent again"
                         % (run_id, record.get("status"), charge_of(record)))
            why.charge = charge_of(record)
            raise why
        with self.lock:
            self.resent += 1
        self.log("sent again: Monid's record shows no charge", tool=tool_id(tool), run=run_id,
                 status=record.get("status"))
        return None

    def listed_run(self, key, tool, tool_input):
        """A call with a sent marker and no run id is looked up in Monid's run list (user,
        9 Dec). A matching run: its id, kept with the marker. No match: the call is sent again
        once (None), never a second time. The lookup fails: the call is not sent again."""
        try:
            run_id = self.monid.find_run(tool.provider, tool.endpoint, tool_input)
        except Exception as error:
            self.log("run list lookup failed: not sent again", tool=tool_id(tool),
                     why="%s: %s" % (type(error).__name__, error))
            raise NoCall("sent before with no run id, and Monid's run list could not be asked: "
                         "not sent again") from None
        again = key in self.again or self.store.resent_before(key)
        if run_id:
            self.log("run found in Monid's run list", tool=tool_id(tool), run=run_id)
            self.store.mark_sent(key, run_id, again)
            return run_id
        if again:
            raise NoCall("sent again once already, and Monid's run list has no such run: "
                         "not sent again")
        with self.lock:
            self.again.add(key)
            self.resent += 1
        self.log("sent again once: Monid's run list has no such run", tool=tool_id(tool))
        return None

    def record_of(self, run_id, tool):
        """Keep asking Monid for the run's record, with a pause before each new ask, until
        the bell: then None."""
        told = False
        while True:
            try:
                return self.monid.record(run_id)
            except Exception as error:
                if not told:
                    self.log("Monid has not given the final record yet", tool=tool_id(tool),
                             run=run_id, why=type(error).__name__)
                    told = True
                if self.now() >= self.bell:
                    self.log("no record before the bell", tool=tool_id(tool), run=run_id)
                    return None
                self.sleep(POLL_SECONDS)
