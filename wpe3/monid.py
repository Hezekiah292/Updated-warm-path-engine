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

API = "https://api.monid.ai"
OVERSPEND_OK = 5.0       # going over the budget is fine if the overspend is $5 or less
STOP_AFTER = 20          # a call type is checked for its stop only after 20 calls
REPEATS_OVER = 0.20      # more than 20% repeats stops the call type
FINAL = {"COMPLETED", "FAILED", "ERROR", "CANCELLED", "TIMED_OUT", "BLOCKED", "REFUSED"}
POLL_SECONDS = 2
POLL_TIMES = 300         # then the run is left as sent with no reply: never sent twice

Tool = namedtuple("Tool", "provider endpoint price")
Reply = namedtuple("Reply", "key output sent")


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

def https_transport(provider, endpoint, tool_input, request=None, sleep=time.sleep):
    """Send one call to Monid over HTTPS and return its final reply. The key is never printed.
    Only a refusal of the first request means Monid did not run the call."""
    request = request or _request
    reply = request("POST", "/v1/run",
                    {"provider": provider, "endpoint": endpoint, "input": tool_input})
    polls = 0
    while reply.get("runId") and reply.get("status") not in FINAL:
        if polls == POLL_TIMES:
            raise TimeoutError("the run did not finish")
        polls += 1
        sleep(POLL_SECONDS)
        try:
            reply = request("GET", "/v1/runs/" + reply["runId"])
        except (NoCall, OSError):
            pass                              # the run is accepted: keep asking for its reply
    return reply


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
        raise Refused("refused: HTTP %s %s" % (error.code, code or "")) from None


def wait_named(body):
    """The seconds Monid names in "Rate limited. Retry after Ns."; None when it names none."""
    named = re.search(r"(?i)retry after (\d+)\s*s", json.dumps(body))
    return int(named.group(1)) if named else None


class Refused(NoCall):
    """Monid answered with an error and did not run the call."""


# ---- saved replies -----------------------------------------------------------------------

class Store:
    """Every call is saved (tool + exact input = key) with its reply, across runs."""

    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)

    @staticmethod
    def key(tool, tool_input):
        exact = tool_id(tool) + "\n" + json.dumps(tool_input, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(exact.encode()).hexdigest()

    def _path(self, key, kind):
        return os.path.join(self.folder, key + "." + kind)

    def get(self, key):
        try:
            with open(self._path(key, "json"), encoding="utf-8") as f:
                return json.load(f)["reply"]
        except FileNotFoundError:
            return None

    def kind(self, key):
        """What the saved call was for: "source" (steps 2, 3, 7) or "link" (step 6)."""
        with open(self._path(key, "json"), encoding="utf-8") as f:
            return json.load(f)["kind"]

    def save(self, key, tool, tool_input, reply, kind):
        saved = {"tool": tool_id(tool), "input": tool_input, "kind": kind, "reply": reply}
        with open(self._path(key, "tmp"), "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False)
        os.replace(self._path(key, "tmp"), self._path(key, "json"))

    def was_sent(self, key):
        return os.path.exists(self._path(key, "sent"))

    def mark_sent(self, key):
        open(self._path(key, "sent"), "w").close()

    def unmark_sent(self, key):
        os.remove(self._path(key, "sent"))

    def keys(self):
        return sorted(n[:-5] for n in os.listdir(self.folder) if n.endswith(".json"))

    def text(self, key):
        """The reply's output as text, as the raw file holds it."""
        reply = self.get(key) or {}
        return json.dumps(reply.get("output"), ensure_ascii=False)


# ---- budget ------------------------------------------------------------------------------

class Budget:
    """One total budget, signed once per run; it is the cap. No other spend stop."""

    def __init__(self, cap):
        self.cap = float(cap)
        self.spent = 0.0             # real charges only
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
    20 calls), or 20 calls with 0 names. "Approve" resets that tool's count to 0."""

    def __init__(self, ask):
        self.ask = ask
        self.counts = {}             # tool -> [calls, names, repeats]
        self.stopped = set()
        self.asking = {}             # tool -> the lock its own calls wait on while it asks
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
        """May this tool be called? A stopped tool asks the user once per stop; only that
        tool's calls wait for the answer, every other tool goes on."""
        name = tool_id(tool)
        with self.lock:
            asking = self.asking.setdefault(name, threading.Lock())
        with asking:
            with self.lock:
                if name in self.stopped:
                    return False
                why = self.reason(tool)
            if why is None:
                return True
            answer = self.ask("%s stopped: %s. Approve to reset its count and continue?"
                              % (name, why))
            with self.lock:
                if answer.strip() == "Approve":
                    self.counts[name] = [0, 0, 0]
                    return True
                self.stopped.add(name)
                return False


# ---- the client --------------------------------------------------------------------------

class Client:
    def __init__(self, store, budget, stops, bell, transport=https_transport, now=time.time,
                 on_save=None, log=None):
        self.store, self.budget, self.stops = store, budget, stops
        self.bell, self.transport, self.now = bell, transport, now
        self.on_save = on_save or (lambda key, kind: None)
        self.log = log or (lambda event, **facts: None)
        self.in_flight = {}          # key -> Event, for a call that is out right now
        self.lock = threading.Lock()

    def call(self, tool, tool_input, kind="source"):
        """Return the reply for this exact call. A saved reply is reused free and never sent
        twice. Raises NoCall when the call is not made. `kind` says what the call is for:
        "source" (steps 2, 3, 7) or "link" (step 6)."""
        key = self.store.key(tool, tool_input)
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
            return self._call(key, tool, tool_input, kind)
        finally:
            with self.lock:
                self.in_flight.pop(key).set()

    def _call(self, key, tool, tool_input, kind):
        saved = self.store.get(key)
        if saved is not None:
            return Reply(key, saved.get("output"), False)
        if self.store.was_sent(key):
            raise NoCall("sent before with no reply saved: never sent twice")
        if self.now() >= self.bell:
            raise NoCall("bell: no new calls")
        if not self.stops.allow(tool):
            raise NoCall("call type stopped")
        held = self.budget.hold(tool)
        if self.now() >= self.bell:               # the bell rang while this call waited
            self.budget.settle(tool, held)
            raise NoCall("bell: no new calls")
        self.store.mark_sent(key)
        try:
            reply = self.transport(tool.provider, tool.endpoint, tool_input)
        except (RateLimited, Refused):
            self.store.unmark_sent(key)       # Monid did not run it
            self.budget.settle(tool, held)
            raise
        except Exception as error:
            self.budget.settle(tool, held)
            raise NoCall("no reply: " + type(error).__name__) from None
        charge = charge_of(reply)
        if charge is None:
            self.log("reply states no charge", tool=tool_id(tool))
        self.budget.settle(tool, held, charge)
        self.store.save(key, tool, tool_input, reply, kind)
        self.on_save(key, kind)
        return Reply(key, reply.get("output"), True)
