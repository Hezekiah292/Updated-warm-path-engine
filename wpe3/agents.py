"""Agent tasks: the engine writes batch files under <out>/agent_tasks/<step>/, pauses, and
continues when every batch has its verdict file. The agents are started outside the engine."""
import hashlib
import json
import os
import time

from .people import strings_in

AGENTS = 20              # a step's items are split over up to 20 agents, one batch each
LOOK_EVERY = 5           # seconds between looks for the verdict files

NAME_REVIEW = (
    "Name review. For each item, read its reply text (the full reply is in reply_file). Delete "
    "junk: anything that is not one real person tied to the investor, and the investor's own "
    "name. Expand initials to the full name only from the reply text; never guess. Confirm the "
    "tie to the investor with an exact quote copied from one field of the reply. Verdict per item: "
    '{"id", "verdict": "keep" or "delete", "name": the full name (keep), "quote": the exact '
    'quote (keep), "reason": why (delete)}.')
SEARCHES = (
    "For each investor, write what to search to find people tied to them (co-founders, team, "
    "co-authors, co-inventors). The engine runs each search on Google, AI Overview, AI Mode and "
    'DuckDuckGo. Never put a search in quotes. Verdict per item: {"id", "searches": [text, ...]}.')
FINAL_CHECK = (
    "Final check %d of 2, by an agent that did not do the other check. Check every row against "
    "its saved replies (reply_files): the name is one real person's full name; it is not the "
    "investor; one saved reply contains both the person's and the investor's names; the link is "
    "this person's and came from the reply, step 5 or step 6 (link_from); it is not a duplicate "
    'of another row of the same investor. Verdict per item: {"id", "verdict": "keep" or '
    '"remove", "reason": why (remove)}.')


def name_verdict(v, item):
    """Complete when a delete has its reason, and a keep has a name and a quote that are really
    in the item's reply: the quote as written, and a changed name (expanded initials) too."""
    if v.get("verdict") == "delete":
        return isinstance(v.get("reason"), str)
    if v.get("verdict") != "keep" or not all(
            isinstance(v.get(k), str) and v[k].strip() for k in ("name", "quote")):
        return False
    reply = reply_words(item)
    changed = flat(v["name"]) != flat(item["name_as_found"])
    return flat(v["quote"]) in reply and (not changed or flat(v["name"]) in reply)


def flat(text):
    """Whitespace and case aside."""
    return " ".join(text.lower().split())


def reply_words(item):
    """The words of the item's reply: its reply text and every string of its reply file."""
    texts = [item.get("reply_text") or ""]
    try:
        with open(item["reply_file"], encoding="utf-8") as f:
            texts += strings_in(json.load(f).get("reply"))
    except (KeyError, OSError, ValueError):
        pass
    texts += [t for text in list(texts) if text[:1] in "{[" for t in decoded(text)]
    return flat(" ".join(texts))


def decoded(text):
    try:
        return list(strings_in(json.loads(text)))
    except ValueError:
        return []


def searches_verdict(v, item):
    return isinstance(v.get("searches"), list) and all(isinstance(q, str) for q in v["searches"])


def check_verdict(v, item):
    return v.get("verdict") == "keep" or (v.get("verdict") == "remove" and isinstance(v.get("reason"), str))


class AgentTasks:
    def __init__(self, out, say, sleep=time.sleep, on_written=None):
        self.folder = os.path.join(out, "agent_tasks")
        self.say, self.sleep = say, sleep
        self.on_written = on_written or (lambda step, folder: None)

    def write(self, step, instructions, items):
        """Write the step's batch files; return the paths of the verdict files to wait for."""
        folder = os.path.join(self.folder, step)
        os.makedirs(folder, exist_ok=True)
        count = min(AGENTS, len(items))
        waiting = []
        for n in range(count):
            batch = {"step": step, "instructions": instructions, "items": items[n::count]}
            text = json.dumps(batch, ensure_ascii=False, indent=1, sort_keys=True)
            name = "batch_%02d_%s" % (n + 1, hashlib.sha256(text.encode()).hexdigest()[:8])
            with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as f:
                f.write(text)
            waiting.append((os.path.join(folder, name + ".verdict.json"), batch["items"]))
        if waiting:
            self.say("Agent task %s: %d batch files in %s. For each batch_NN_X.json write "
                     "batch_NN_X.verdict.json: {\"verdicts\": [...]}." % (step, count, folder))
            self.on_written(step, folder)
        return waiting

    def verdicts(self, waiting, valid):
        """Pause until every batch has a verdict file with a valid verdict for each of its
        items; return the verdicts by item id."""
        by_id, told = {}, set()
        while waiting:
            path, items = waiting[0]
            found = read_verdicts(path, items, valid)
            if isinstance(found, dict):
                by_id.update(found)
                waiting = waiting[1:]
            else:
                if found and (path, found) not in told:
                    told.add((path, found))
                    self.say("%s: %s. Waiting for it to be corrected." % (path, found))
                self.sleep(LOOK_EVERY)
        return by_id

    def ask(self, step, instructions, items, valid):
        return self.verdicts(self.write(step, instructions, items), valid)


def read_verdicts(path, items, valid):
    """The verdicts by id; None while the file is not there; a text saying what is wrong."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError:
        return "not valid JSON"
    listed = data.get("verdicts") if isinstance(data, dict) else None
    if not isinstance(listed, list) or not all(isinstance(v, dict) for v in listed):
        return 'no "verdicts" list'
    by_id = {v.get("id"): v for v in listed}
    for item in items:
        if item["id"] not in by_id:
            return "no verdict for item %s" % item["id"]
        if not valid(by_id[item["id"]], item):
            return "the verdict for item %s is not complete" % item["id"]
    return {item["id"]: by_id[item["id"]] for item in items}
