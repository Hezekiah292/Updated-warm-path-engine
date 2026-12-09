"""One command runs steps 1-11:
python -m wpe3 run --investors FILE --budget N --bell ISO --out DIR --calls DIR
--calls is the one folder of saved replies, the same for every run, so a saved reply is
reused free and never sent twice whatever --out is."""
import argparse
import hashlib
import json
import os
import sys
import threading
import time
from datetime import datetime

from . import names, output
from .engine import Engine
from .agents import AgentTasks
from .links import LinkIndex
from .monid import Budget, Client, Monid, OldCalls, Stops, Store

ASK_LOCK = threading.Lock()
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


def run(investors_file, budget, bell, out, calls, ask=ask_on_terminal, monid=None, now=time.time,
        say=print, sleep=time.sleep, old_calls=OLD_CALLS, agents_hook=None,
        fingerprint=code_fingerprint, restart=restart):
    """Steps 1-11. Returns the path of the final file, or None when the run stopped."""
    os.makedirs(out, exist_ok=True)
    terminal = threading.RLock()                 # one question with its answer at a time
    ask = one_at_a_time(ask, terminal)
    say = one_at_a_time(say, threading.Lock())   # whole lines, and never waiting for an answer
    investors, refused = load_investors(investors_file)                       # step 1
    for r in refused:
        say("Refused: %s (%s)" % (r["row"].get("name") or "no name", r["refused"]))
    if not investors:
        say("No clean investor rows: nothing to run.")
        return None
    store = Store(calls, OldCalls(old_calls))
    signed = ask("%d investors, %d refused. Saved replies: %d in %s, and %d from the 8 Dec runs in "
                 "%s. Budget $%.2f is the cap for this run (going over by $5 or less is fine). "
                 "Bell: %s. Sign? (yes/no)"
                 % (len(investors), len(refused), store.count(), store.folder,
                    len(store.old.reply_file), old_calls, budget,
                    datetime.fromtimestamp(bell).astimezone()))
    if signed.strip().lower() != "yes":
        say("Not signed: nothing was called.")
        return None

    log_lock = threading.Lock()

    def log(event, **facts):
        with log_lock, open(os.path.join(out, "log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(facts, event=event), ensure_ascii=False) + "\n")

    spend = Budget(budget)
    client = Client(store, spend, Stops(ask), bell, monid or Monid(), now, log, sleep)
    tasks = AgentTasks(out, say, sleep, agents_hook)
    code = {"at start": fingerprint(), "asked about": None}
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
                "spent), the name approvals and wealth and fame exclusions "
                "given so far (%d names approved, asked again), and the call-type stop counts. Not "
                "lost: %s, and every saved reply and agent verdict file is kept "
                "and reused. Type Approve to apply it now; anything else applies it next run."
                % (spent, engine.approved, "the %d calls in flight (after the restart Monid is "
                   "asked for each one's reply by its run id; one with no run id yet asks you for "
                   "Resend)" % calls_out if calls_out else "no call is in flight"))
            if answer.strip() != "Approve":
                return

    engine = Engine(client, store, LinkIndex(), tasks, ask, log, sleep, between_steps, terminal, say)
    people = engine.run(investors)                                            # steps 2-8
    between_steps()
    kept, removed = output.final_check(people, tasks, store)                  # step 9
    dropped = engine.dropped + [
        {"investor": p["investor"], "name": p["name"],
         "reason": p["removed"] + ("; " + p["link_note"] if p.get("link_note") else "")}
        for p in removed]
    for p in [p for p in kept if output.missing_part(p)]:                     # step 10
        kept.remove(p)
        dropped.append({"investor": p["investor"], "name": p["name"],
                        "reason": "the outreach template cannot be filled: " + output.missing_part(p)})
    over = spend.spent - spend.cap
    final = ask("%d warm paths for %d investors; %d rows dropped (listed in the Dropped sheet); "
                "%d links removed by the deep check; %d investors with no profile; %d calls sent "
                "again on your Resend. Spent $%.2f of $%.2f (overspend of $5 or less: %s). "
                "Write the final file? (yes/no)"
                % (len(kept), len({p["investor"] for p in kept}), len(dropped),
                   sum(1 for p in kept if p.get("link_removed")), len(engine.no_profile), client.resent, spend.spent, spend.cap, "TRUE" if over <= 5 else "FALSE"))
    if final.strip().lower() != "yes":
        say("Final gate not passed: no file written.")
        return None
    path = os.path.join(out, "warm_paths.xlsx")
    output.write_sheet(path, kept, dropped)                                    # steps 10, 11
    say("Final file: " + path)
    return path


def bell_time(text):
    """The bell as given, in ISO form with its time zone."""
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        raise argparse.ArgumentTypeError("give the bell with its time zone, e.g. 2026-12-08T16:00:00+00:00")
    return when.timestamp()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m wpe3")
    command = parser.add_subparsers(dest="command", required=True).add_parser("run")
    command.add_argument("--investors", required=True)
    command.add_argument("--budget", required=True, type=float)
    command.add_argument("--bell", required=True, type=bell_time)
    command.add_argument("--out", required=True)
    command.add_argument("--calls", required=True)
    args = parser.parse_args(argv)
    if not os.environ.get("MONID_API_KEY"):
        sys.exit("MONID_API_KEY is not set.")
    run(args.investors, args.budget, args.bell, args.out, args.calls)


if __name__ == "__main__":
    main()
