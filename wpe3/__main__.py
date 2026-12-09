"""One command runs steps 1-11:
python -m wpe3 run --investors FILE --budget N --bell ISO --batch-minutes N --out DIR --calls DIR
--calls is the one folder of saved replies, the same for every run, so a saved reply is
reused free and never sent twice whatever --out is. --batch-minutes is the time one batch of
agent work may take; no wait for agents goes on after the bell.
python -m wpe3 supervise <the same arguments> starts that run and, when its process dies
without finishing, starts it again with the same arguments, also after the bell (the engine
makes no call after the bell, so the run can still finish its file). It stops after 3 deaths
in a row with no new saved reply in between. A run started again carries on: its budget
signature (<out>/signed.json), the answers already given (<out>/answers.jsonl), its spend
(<out>/spent.jsonl), the saved replies and the agent verdicts (<out>/agent_verdicts/) are
reused.

To start the supervisor again by itself when the machine or the session starts, the one line
START_LINE below (also printed by "python -m wpe3 supervise --help") goes where start-up
commands go: a crontab "@reboot" line, or the session's start command. This code installs
nothing. Started this way nobody can answer a question: a run that was signed before carries
on up to the final gate and stops there with no file; the same command typed on a terminal
then asks only the final gate and writes the file."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

from . import names, output
from .engine import CONTINUE_BY_DEFAULT, Engine
from .agents import AgentTasks
from .links import LinkIndex
from .monid import Budget, Client, Monid, OldCalls, Stops, Store

ASK_LOCK = threading.Lock()
START_LINE = ("cd /home/user/wpe3 && MONID_API_KEY=<key> nohup python -m wpe3 supervise --investors FILE "
              "--budget N --bell ISO --batch-minutes N --out DIR --calls DIR "
              ">> DIR/supervise.log 2>&1 < /dev/null &")
OLD_CALLS = "/home/user/wpe2-runs/root/clients/meridius/calls"     # the 8 Dec runs, read only


def ask_on_terminal(question):
    """One question at a time; no answer (input closed) is an empty answer."""
    with ASK_LOCK:
        print("\n" + question, flush=True)
        try:
            return input("> ")
        except EOFError:
            return ""


def one_at_a_time(speak, lock):
    def locked(text):
        with lock:
            return speak(text)
    return locked


def load_investors(path):
    """Step 1: refuse names with titles, extra links or empty fields."""
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    clean, refused = [], []
    for row in rows:
        problem = names.input_problem(row)
        if problem:
            refused.append({"row": row, "refused": problem})
        else:
            clean.append({k: str(row[k]).strip() for k in ("name", "firm", "linkedin")})
    return clean, refused


def code_fingerprint():
    """A fingerprint of the engine's code on disk."""
    folder = os.path.dirname(os.path.abspath(__file__))
    digest = hashlib.sha256()
    for name in sorted(n for n in os.listdir(folder) if n.endswith(".py")):
        with open(os.path.join(folder, name), "rb") as f:
            digest.update(name.encode() + b"\0" + f.read())
    return digest.hexdigest()


def restart():
    os.execv(sys.executable, [sys.executable, "-m", "wpe3"] + sys.argv[1:])


def signed_before(out, signature):
    """Is this run's budget signature already in <out>/signed.json: the same budget, bell and
    code?"""
    try:
        with open(os.path.join(out, "signed.json"), encoding="utf-8") as f:
            return json.load(f) == signature
    except (OSError, ValueError):
        return False


def sign(out, signature):
    """Save the signature of a newly signed run; its answers and its spend start empty."""
    for name in ("answers.jsonl", "spent.jsonl"):
        if os.path.exists(os.path.join(out, name)):
            os.remove(os.path.join(out, name))
    with open(os.path.join(out, "signed.tmp"), "w", encoding="utf-8") as f:
        json.dump(signature, f)
    os.replace(os.path.join(out, "signed.tmp"), os.path.join(out, "signed.json"))


def lines_of(path):
    """The whole JSON lines of a file; a half-written last line is left out."""
    found = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    found.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return found


def remembered(ask, path, say):
    """An ask() that keeps every answer the user gave in <out>/answers.jsonl, and after a
    restart gives the same answer to the same question without asking again, and says so.
    No answer (the terminal is closed) is not kept."""
    known = {line["question"]: line["answer"] for line in lines_of(path)
             if isinstance(line, dict) and "question" in line and "answer" in line}

    def asking(question):
        if question in known:
            say('Answered before ("%s", kept in %s), not asked again: %s' % (known[question], path, question))
            return known[question]
        answer = ask(question)
        if answer.strip():
            known[question] = answer
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"question": question, "answer": answer}, ensure_ascii=False) + "\n")
        return answer
    return asking


def run(investors_file, budget, bell, out, calls, ask=ask_on_terminal, monid=None, now=time.time,
        say=print, sleep=time.sleep, old_calls=OLD_CALLS, agents_hook=None,
        fingerprint=code_fingerprint, restart=restart, batch_minutes=None):
    """Steps 1-11. Returns the path of the final file, or None when the run stopped.
    `batch_minutes` is the time one batch of agent work may take (None: only the bell ends a
    wait for agents)."""
    os.makedirs(out, exist_ok=True)
    ask = one_at_a_time(ask, threading.RLock())  # one question with its answer at a time
    say = one_at_a_time(say, threading.Lock())   # whole lines, and never waiting for an answer
    investors, refused = load_investors(investors_file)                       # step 1
    for r in refused:
        say("Refused: %s (%s)" % (r["row"].get("name") or "no name", r["refused"]))
    if not investors:
        say("No clean investor rows: nothing to run.")
        return None
    store = Store(calls, OldCalls(old_calls))
    signature = {"budget": float(budget), "bell": float(bell), "code": fingerprint()}
    if signed_before(out, signature):            # the run was started again: it carries on
        say("Signed before (%s): budget $%.2f, the same bell and code. The run carries on."
            % (os.path.join(out, "signed.json"), budget))
    else:
        signed = ask("%d investors, %d refused. Saved replies: %d in %s, and %d from the 8 Dec runs in "
                     "%s. Budget $%.2f is the cap for this run (going over by $5 or less is fine). "
                     "Bell: %s. Sign? (yes/no)"
                     % (len(investors), len(refused), store.count(), store.folder,
                        len(store.old.reply_file), old_calls, budget,
                        datetime.fromtimestamp(bell).astimezone()))
        if signed.strip().lower() != "yes":
            say("Not signed: nothing was called.")
            return None
        sign(out, signature)
    ask = remembered(ask, os.path.join(out, "answers.jsonl"), say)

    log_lock = threading.Lock()

    def log(event, **facts):
        with log_lock, open(os.path.join(out, "log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(facts, event=event), ensure_ascii=False) + "\n")

    spent_file = os.path.join(out, "spent.jsonl")

    def charged(charge):                         # every real charge, so a restart knows the spend
        with open(spent_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(charge) + "\n")

    spend = Budget(budget, sum(c for c in lines_of(spent_file) if isinstance(c, (int, float))), charged)
    client = Client(store, spend, Stops(log, CONTINUE_BY_DEFAULT), bell, monid or Monid(), now, log, sleep)
    tasks = AgentTasks(out, say, sleep, agents_hook, now, bell,
                       None if batch_minutes is None else batch_minutes * 60, log)
    code = {"at start": signature["code"], "asked about": None}
    code_lock = threading.Lock()                 # every investor looks between its own steps

    def between_steps():
        """The code is frozen during a run. A change is applied only after the user types
        "Approve", once shown exactly which data would be lost; otherwise it applies next run.
        An approved change restarts the whole run: the budget is signed again, the spend
        counts from $0 and the saved replies are reused. When the spend or the calls that are
        out changed while the user answered, the user is shown the new ones and asked again."""
        with code_lock:
            current = fingerprint()
            if current in (code["at start"], code["asked about"]):
                return
            code["asked about"] = current
        shown = None
        while True:
            spent, calls_out = client.at_stake()     # the other investors' calls are out too
            if (spent, calls_out) == shown:          # what the user approved still holds
                return restart()
            shown = spent, calls_out
            answer = ask(
                "The engine code changed during this run. Applying it now restarts the whole run on "
                "the new code: the budget is signed again, the spend counts from $0 and the saved "
                "replies are reused. Lost: the budget signature and this run's spend count ($%.2f "
                "spent), the answers given so far, the %d names approved by default so far "
                "(listed and approved by default again), and the call-type stop counts. Not "
                "lost: %s, and every saved reply and agent verdict file is kept "
                "and reused. Type Approve to apply it now; anything else applies it next run."
                % (spent, engine.approved, "the %d calls in flight (after the restart Monid is "
                   "asked for each one's reply by its run id; one with no run id yet is not sent "
                   "again)" % calls_out if calls_out else "no call is in flight"))
            if answer.strip() != "Approve":
                return

    engine = Engine(client, store, LinkIndex(), tasks, log, sleep, between_steps, say)
    engine.run(investors)                                                     # steps 2-8
    between_steps()
    people = engine.deep_search()                                             # step 8b
    between_steps()
    kept, removed = output.final_check(people, tasks, store)                  # step 9
    dropped = engine.dropped + [
        output.dropped_row(p, p["removed"] + ("; " + p["link_note"] if p.get("link_note") else ""))
        for p in removed]
    passed, failed = output.az_check(kept, tasks, store)                      # the final A-Z check
    warm, extras, duplicates = output.route(passed)
    dropped += [output.dropped_row(p, p["removed"]) for p in failed + duplicates]
    stopped = engine.errors()
    for s in stopped:
        say("investor %s stopped by an error: %s" % (s["investor"], s["error"]))
    dropped += [output.error_row(s) for s in stopped]
    over = spend.spent - spend.cap
    final = ask("%d warm paths and %d extras (no link) for %d investors; %d rows dropped (listed in "
                "the Dropped sheet); %d links removed by the deep check; %d investors with no "
                "profile; %d investors stopped by an error (listed in the Dropped sheet); %d calls "
                "sent again (Monid's record showed no charge, or its run list had no such run). "
                "Spent $%.2f of $%.2f (overspend of $5 or less: %s). Write the final file? (yes/no)"
                % (len(warm), len(extras), len({p["investor"] for p in warm + extras}), len(dropped),
                   sum(1 for p in warm + extras if p.get("link_removed")), len(engine.no_profile),
                   len(stopped), client.resent, spend.spent, spend.cap, "TRUE" if over <= 5 else "FALSE"))
    if final.strip().lower() != "yes":
        say("Final gate not passed: no file written.")
        return None
    path = os.path.join(out, "warm_paths.xlsx")
    output.write_sheet(path, warm, extras, dropped)                            # step 11
    say("Final file: " + path)
    return path


RESTART_PAUSE = 5        # seconds between the death of the run's process and its restart


def start_run(arguments):
    """Start the run as its own process and wait for it; its exit code (0: it finished)."""
    return subprocess.call([sys.executable, "-m", "wpe3", "run"] + list(arguments))


DEATHS = 3               # deaths in a row with no new saved reply in between end the supervisor


def saved_replies(calls):
    """How many replies are saved in the --calls folder."""
    try:
        return sum(1 for name in os.listdir(calls) if name.endswith(".json"))
    except OSError:
        return 0


def supervise(arguments, calls, start=start_run, sleep=time.sleep, say=print, saved=saved_replies):
    """Start the run; when its process dies without finishing, start it again with the same
    arguments, after a pause, also after the bell: the engine makes no call after the bell, so
    the run can still finish its file. The bell stays the one given. After 3 deaths in a row
    with no new saved reply in between, it stops. Returns the last exit code."""
    deaths, before = 0, saved(calls)
    while True:
        code = start(arguments)
        if code == 0:
            return 0
        now_saved = saved(calls)
        deaths = 1 if now_saved > before else deaths + 1
        before = now_saved
        if deaths >= DEATHS:
            say("The run's process died %d times in a row (exit code %s) with no new saved reply "
                "in between: not started again." % (deaths, code))
            return code
        say("The run's process died (exit code %s) without finishing: starting it again." % code)
        sleep(RESTART_PAUSE)


def bell_time(text):
    """The bell as given, in ISO form with its time zone."""
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        raise argparse.ArgumentTypeError("give the bell with its time zone, e.g. 2026-12-08T16:00:00+00:00")
    return when.timestamp()


def minutes(text):
    """A time limit in minutes: more than 0."""
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("give a number of minutes above 0")
    return value


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(prog="python -m wpe3")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "supervise"):
        command = commands.add_parser(name, epilog=None if name == "run" else (
            "To start it by itself when the machine or the session starts (a crontab @reboot line, "
            "or the session's start command): " + START_LINE))
        command.add_argument("--investors", required=True)
        command.add_argument("--budget", required=True, type=float)
        command.add_argument("--bell", required=True, type=bell_time)
        command.add_argument("--batch-minutes", required=True, type=minutes,
                             help="the time one batch of agent work may take; no wait goes on after the bell")
        command.add_argument("--out", required=True)
        command.add_argument("--calls", required=True)
    args = parser.parse_args(argv)
    if not os.environ.get("MONID_API_KEY"):
        sys.exit("MONID_API_KEY is not set.")
    if args.command == "supervise":
        sys.exit(supervise(argv[1:], args.calls))
    run(args.investors, args.budget, args.bell, args.out, args.calls, batch_minutes=args.batch_minutes)


if __name__ == "__main__":
    main()
