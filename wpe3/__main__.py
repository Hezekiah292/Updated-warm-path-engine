"""One command runs steps 1-11:
python -m wpe3 run --investors FILE --budget N --bell ISO --out DIR
The saved replies are kept in DIR/calls; --calls names another folder, so that runs with
different --out folders reuse the same saved replies."""
import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime

from . import names, output
from .engine import Engine
from .links import LinkIndex
from .monid import Budget, Client, Stops, Store, https_transport

ASK_LOCK = threading.Lock()


def ask_on_terminal(question):
    """One question at a time; no answer (input closed) is an empty answer."""
    with ASK_LOCK:
        print("\n" + question, flush=True)
        try:
            return input("> ")
        except EOFError:
            return ""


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


def step_7_queries(ask, say):
    """Intake: the spec names the step 7 tools but not what to search, so the user says."""
    answer = ask("Step 7 (investors with 9 or fewer warm paths): what should the four search tools "
                 "search for? Give the searches separated by ';', with {name} and {firm}.")
    queries = [q.strip() for q in answer.split(";") if q.strip()]
    try:
        for q in queries:
            q.format(name="", firm="")
    except (KeyError, IndexError, ValueError):
        queries = []
    if not queries:
        say("No step 7 searches given: nothing was called.")
    return queries


def run(investors_file, budget, bell, out, ask=ask_on_terminal, transport=https_transport,
        now=time.time, say=print, sleep=time.sleep, calls=None):
    """Steps 1-11. Returns the path of the final file, or None when the run stopped."""
    os.makedirs(out, exist_ok=True)
    investors, refused = load_investors(investors_file)                       # step 1
    for r in refused:
        say("Refused: %s (%s)" % (r["row"].get("name") or "no name", r["refused"]))
    if not investors:
        say("No clean investor rows: nothing to run.")
        return None
    queries = step_7_queries(ask, say)
    if not queries:
        return None
    store = Store(calls or os.path.join(out, "calls"))
    signed = ask("%d investors, %d refused. %d saved replies found in %s. Budget $%.2f is the cap "
                 "for this run (going over by $5 or less is fine). Bell: %s. Sign? (yes/no)"
                 % (len(investors), len(refused), len(store.keys()), store.folder, budget,
                    datetime.fromtimestamp(bell).astimezone()))
    if signed.strip().lower() != "yes":
        say("Not signed: nothing was called.")
        return None

    log_lock = threading.Lock()

    def log(event, **facts):
        with log_lock, open(os.path.join(out, "log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(facts, event=event), ensure_ascii=False) + "\n")

    index = LinkIndex()                   # step 5 reads source replies only, never step 6 replies
    for key in store.keys():
        if store.kind(key) == "source":
            index.add(store.text(key))

    def saved(key, kind):
        if kind == "source":
            index.add(store.text(key))

    spend = Budget(budget)
    client = Client(store, spend, Stops(ask), bell, transport, now, on_save=saved, log=log)
    engine = Engine(client, store, index, ask, log, queries, sleep)
    people = engine.run(investors)                                            # steps 2-8

    replies = ((key, store.get(key).get("output")) for key in store.keys())
    kept, dropped = output.final_check(people, replies)                       # step 9
    for p in dropped:
        log("row dropped", investor=p["investor"], name=p["name"], why=p["dropped"])
    over = spend.spent - spend.cap
    final = ask("%d warm paths for %d investors; %d rows dropped (reasons in log.jsonl); %d investors "
                "with no profile. Spent $%.2f of $%.2f (overspend of $5 or less: %s). "
                "Write the final file? (yes/no)"
                % (len(kept), len({p["investor"] for p in kept}), len(dropped), len(engine.no_profile),
                   spend.spent, spend.cap, "TRUE" if over <= 5 else "FALSE"))
    if final.strip().lower() != "yes":
        say("Final gate not passed: no file written.")
        return None
    path = os.path.join(out, "warm_paths.xlsx")
    output.write_sheet(path, kept)                                             # steps 10, 11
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
    command.add_argument("--calls")
    args = parser.parse_args(argv)
    if not os.environ.get("MONID_API_KEY"):
        sys.exit("MONID_API_KEY is not set.")
    run(args.investors, args.budget, args.bell, args.out, calls=args.calls)


if __name__ == "__main__":
    main()
