"""Agent tasks: the engine writes batch files under <out>/agent_tasks/<step>/, pauses, and
continues when every batch has its verdict file. The agents are started outside the engine."""
import hashlib
import json
import os
import time

from .links import LINK, canonical_of, links_in
from .names import norm
from .people import slug_of, strings_in

AGENTS = 20              # a step's items are split over up to 20 agents, one batch each
LOOK_EVERY = 5           # seconds between looks for the verdict files

NAME_REVIEW = (
    'Name review. There are two kinds of item. An item of kind "name" is a name code read from '
    "a structured list: read its reply text (the full reply is in reply_file). Delete junk: "
    "anything that is not one real person tied to the investor, and the investor's own name. "
    "Expand initials to the full name only from the reply text; never guess. Confirm the tie to "
    "the investor with an exact quote copied from one field of the reply. Verdict: "
    '{"id", "verdict": "keep" or "delete", "name": the full name (keep), "quote": the exact '
    'quote (keep), "reason": why (delete)}. An item of kind "reply" is the full text of one '
    "reply: pull from it the names of the real people tied to the investor yourself, each as it "
    "is written in the reply and each with an exact quote copied from one field of the reply. "
    "Also pull, for a reply about one of the investor's profile entries (entry), the people "
    'the entry is about, dedicated to or published by (tie "subject"), and who gave, judged or '
    'funded the award or fellowship (tie "award"). '
    'Never the investor, never a guess. Verdict: {"id", "names": [{"name", "quote", "tie": '
    '"author", "inventor", "cofounder", "team", "subject" or "award", "company": the company as the reply writes '
    "it (cofounder or team)}]}; an empty list when the reply names nobody. For a co-author or "
    "co-inventor, in both kinds of item, go deep on the actual authoring and add to the verdict, "
    'each copied from the reply text: "title" (the paper or patent title), "journal" and "year" '
    '(paper) or "number" (patent), and "part" (the person\'s part in it, e.g. co-first author, '
    "corresponding author). Leave out what the reply does not say; never guess. A co-author or "
    "co-inventor from a reply with no entry needs the title, or the row is dropped.")
AUTHORING = ("title", "journal", "year", "number", "part")
SEARCHES = (
    "For each investor, write what to search to find people tied to them (co-founders, team, "
    "co-authors, co-inventors). The engine runs each search on Google, AI Overview, AI Mode and "
    "DuckDuckGo, and adds YouTube search, industry site searches and page reads itself. "
    'Never put a search in quotes. Verdict per item: {"id", "searches": [text, ...]}.')
FINAL_CHECK = (
    "Final check %d of 2, by an agent that did not do the other check. Check every row against "
    "its saved replies (reply_files): the name is one real person's full name; it is not the "
    "investor; one saved reply contains both the person's and the investor's names; the link is "
    "this person's and came from the reply, step 5 or step 6 (link_from); it is not a duplicate "
    'of another row of the same investor. An entry-type row (tie "subject" or "award") passes the '
    "both-names-in-one-reply rule when the reply is about that entry: the entry title "
    '(entry_title) is in it. Verdict per item: {"id", "verdict": "keep" or '
    '"remove", "reason": why (remove)}.')
DEEP_CHECK = (
    "Deep check, by a Fable agent. Each row failed one of the two final checks (failed_check). "
    "From the raw files (reply_files), decide DROP_ROW (no real tie to the investor), "
    "REMOVE_LINK (the tie is real but the link is wrong or unproven) or KEEP, with a quote "
    'copied from the raw files. Verdict per item: {"id", "verdict": "DROP_ROW", "REMOVE_LINK" '
    'or "KEEP", "quote"}.')
TIES = ("author", "inventor", "cofounder", "team", "subject", "award")
QUOTE_LIMIT = 300        # a quote of the deep search or the A-Z check is at most 300 characters
DEEP_STEP, AZ_STEP = "step8b_deep_search", "step9_az_check"
DEEP_TIES = TIES + ("recommendation",)
DEEP_SEARCH = (
    "Raw-file deep search. Each item is one saved reply of this run (file; its text is in "
    "reply_text) with the investors it was asked for (investors), each with their current warm "
    "paths (warm_paths: name and linkedin). For each saved reply: (a) MISSED warm paths: real "
    "people tied to the investor: co-author, co-inventor, co-founder, team/colleague at the same "
    "firm/company, wrote/received a LinkedIn recommendation, people an investor's profile entry "
    "is about, or who gave the award, not already a warm path for that investor "
    '(case/accent-insensitive, middle initials, "Last, First"). The tie is shown by text '
    "mentioning both the person and the investor (or the investor's own profile/entry). Give an "
    "exact quote (at most 300 characters) and the file. Never the investor, "
    "journalists/interviewers, portfolio founders with no tie, guesses. (b) LINKEDIN LINKS for "
    "warm paths without a link and for missed people: a linkedin.com/in/ URL in the file that "
    "clearly belongs to that person (name fields match, recommendation givenBy/link, or search "
    "result title = name AND right company/context). Quote and file. Never a namesake; skip if "
    'unsure. Verdict per item: {"id", "missed": [{"investor", "name", "tie", "quote", "file", '
    '"link", "link_quote"}], "links": [{"investor", "name", "link", "quote", "file"}]}; "tie" '
    'is one of "author", "inventor", "cofounder", "team", "recommendation", "subject" (the '
    'entry is about the person) or "award" (the person gave the award); "link" and '
    '"link_quote" of a missed person are left out or empty when the file has no link for '
    "them; empty lists when the reply gives nothing. The verdict file is "
    '{"agent_id": your own id, "verdicts": [...]}. The engine checks: quotes and links are '
    "verbatim (whitespace aside) in the cited file; links only for current warm paths without "
    "a link.")
AZ_CHECK = (
    "Final A-Z check, by an agent that did not do the raw-file deep search. For each row check "
    "the raw files (reply_files; every saved reply of the run is in raw_folder): 1. TRUE only "
    "if the person is a real, living, contactable individual (not an organisation, "
    "historical/deceased figure, journalist who merely wrote about the investor, someone merely "
    "tagged/thanked, portfolio founder whose only tie is the investment) AND a raw file shows a "
    "concrete tie (co-founder, colleague at the same firm/company with overlapping time, "
    "co-author/co-inventor on the same work, board colleague, wrote/received a recommendation, "
    "family/close personal relationship stated, gave the investor an award); else FALSE with "
    "reason. 2. evidence_quote (at most 300 characters, verbatim) and evidence_file, required "
    "for TRUE. 3. link: the current link (link) or a candidate link (candidate_links) only if a "
    "raw file clearly ties it to THIS person; output link, link_status (verified, none or "
    "rejected), link_reason, link_quote, link_file. 4. For TRUE: tie, personal_relationship, "
    'project, hook, opener (one sentence starting "I saw " + a specific thing from the raw '
    "files, then why reaching out about an intro to the investor), strength (\"strong\" = "
    "co-founder/co-author/co-inventor/direct colleague/recommendation/family/entry tie; "
    '"medium" = same firm but overlap unclear, board colleague; "weak" = otherwise). Entry '
    'ties (subject/award) are "strong" per the user. An entry-type row (tie "subject" or '
    '"award") passes the both-names-in-one-reply rule when the reply is about that entry: the '
    "entry title (entry_title) is in it. Verdict per item: "
    '{"id", "verdict": "TRUE" or "FALSE", "reason", "evidence_quote", "evidence_file", "link", '
    '"link_status", "link_reason", "link_quote", "link_file", "tie", "personal_relationship", '
    '"project", "hook", "opener", "strength"}. The verdict file is {"agent_id": your own id, '
    '"verdicts": [...]}; an agent_id that is in a deep-search verdict file is refused. The '
    "engine checks: a TRUE evidence_quote is verbatim (whitespace aside) in evidence_file; "
    "link_quote is verbatim in link_file and contains the /in/ slug or the person's name.")
LINK_STATUS = ("verified", "none", "rejected")
STRENGTHS = ("strong", "medium", "weak")


def review_verdict(v, item):
    return pulled_verdict(v, item) if item.get("kind") == "reply" else name_verdict(v, item)


def pulled_verdict(v, item):
    """Complete when every name the agent pulled from the reply has its tie, and its name, its
    quote and any company are really in that reply."""
    if not isinstance(v.get("names"), list):
        return False
    reply = reply_words(item)
    for n in v["names"]:
        if not isinstance(n, dict) or n.get("tie") not in TIES or not isinstance(n.get("company", ""), str):
            return False
        if not all(isinstance(n.get(k), str) and n[k].strip() and flat(n[k]) in reply
                   for k in ("name", "quote")):
            return False
        if flat(n.get("company", "")) not in reply or not authoring_in(n, reply):
            return False
    return True


def authoring_in(v, reply):
    """Every authoring fact the agent gives (title, journal, year, number, part) is text that
    is really in the reply."""
    return all(isinstance(v[k], str) and flat(v[k]) in reply for k in AUTHORING if k in v)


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
    return (flat(v["quote"]) in reply and (not changed or flat(v["name"]) in reply)
            and authoring_in(v, reply))


def flat(text):
    """Whitespace and case aside."""
    return " ".join(text.lower().split())


def reply_words(item):
    """The words of the item's replies: its reply text and every string of its reply files."""
    texts = [item.get("reply_text") or ""]
    for path in item.get("reply_files") or [item.get("reply_file")]:
        try:
            with open(path, encoding="utf-8") as f:
                texts += strings_in(json.load(f).get("reply"))
        except (TypeError, OSError, ValueError, AttributeError):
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


def deep_verdict(v, item):
    """One of the three verdicts, with a quote that is really in the row's raw files."""
    quote = v.get("quote")
    return (v.get("verdict") in ("DROP_ROW", "REMOVE_LINK", "KEEP") and isinstance(quote, str)
            and bool(quote.strip()) and flat(quote) in reply_words(item))


def squash(text):
    """Whitespace aside; case and every other character as written."""
    return " ".join(text.split())


def file_words(path):
    """A raw file as written and as its decoded strings, whitespace aside; "" when unread."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except (TypeError, OSError, ValueError):
        return ""
    texts = [raw]
    try:
        texts += strings_in(json.loads(raw))
    except ValueError:
        pass
    texts += [t for text in list(texts[1:]) if text[:1] in "{[" for t in decoded(text)]
    return squash(" ".join(texts))


def verbatim(quote, path):
    """A quote of at most 300 characters that is in the file as written, whitespace aside."""
    return (isinstance(quote, str) and bool(quote.strip()) and len(quote) <= QUOTE_LIMIT
            and squash(quote) in file_words(path))


def link_verbatim(link, path):
    """A linkedin.com/in/ link that is in the file as written, and whole: not the start of a
    longer link there."""
    if not isinstance(link, str) or not LINK.search(link):
        return False
    words = file_words(path)
    return squash(link) in words and canonical_of(link).lower() in links_in(words)


def deep_search_verdict(v, item):
    """Complete when every quote and link is verbatim in the item's file, every missed person
    has an investor of the item and a tie, and every link is for a current warm path of that
    investor that has no link."""
    if not all(isinstance(v.get(k), list) and all(isinstance(x, dict) for x in v[k])
               for k in ("missed", "links")):
        return False
    path = item["file"]
    investors = {i["investor"]: i for i in item["investors"]}

    def cited(x):
        return (x.get("investor") in investors and isinstance(x.get("name"), str)
                and bool(x["name"].strip()) and isinstance(x.get("file"), str)
                and os.path.basename(x["file"]) == os.path.basename(path)
                and verbatim(x.get("quote"), path))
    for m in v["missed"]:
        if not cited(m) or m.get("tie") not in DEEP_TIES or flat(norm(m["name"])) == flat(norm(m["investor"])):
            return False
        if m.get("link") and not (link_verbatim(m["link"], path) and verbatim(m.get("link_quote"), path)):
            return False
    for found in v["links"]:
        if not cited(found) or not link_verbatim(found.get("link"), path):
            return False
        open_names = {flat(norm(w["name"])) for w in investors[found["investor"]]["warm_paths"]
                      if not w["linkedin"]}
        if flat(norm(found["name"])) not in open_names:
            return False
    return True


def az_file(path, item):
    """The raw file an A-Z verdict cites: one of the row's files or a saved reply in the raw
    folder, given as a path or as its file name; None when it is neither."""
    if not isinstance(path, str) or not path.strip():
        return None
    name = os.path.basename(path)
    for known in item["reply_files"]:
        if path == known or path == os.path.basename(known):
            return known
    inside = os.path.join(item["raw_folder"], name)
    if path in (name, inside) and name.endswith(".json") and os.path.isfile(inside):
        return inside
    return None


def az_verdict(v, item):
    """FALSE needs its reason. TRUE needs an evidence quote that is verbatim in its evidence
    file, the outreach columns, a strength, and a link status; a verified link needs a quote
    that is verbatim in its link file and holds the link's /in/ slug or the person's name."""
    if v.get("verdict") == "FALSE":
        return isinstance(v.get("reason"), str) and bool(v["reason"].strip())
    if v.get("verdict") != "TRUE" or not isinstance(v.get("reason", ""), str):
        return False
    evidence = az_file(v.get("evidence_file"), item)
    if not evidence or not verbatim(v.get("evidence_quote"), evidence):
        return False
    if not all(isinstance(v.get(k), str) and v[k].strip() for k in ("tie", "hook", "opener", "strength")):
        return False
    if not all(isinstance(v.get(k, ""), str) for k in ("personal_relationship", "project", "link_reason")):
        return False
    if not v["opener"].startswith("I saw ") or v["strength"].strip().lower() not in STRENGTHS:
        return False
    if v.get("link_status") not in LINK_STATUS:
        return False
    if v["link_status"] != "verified":
        return True
    link_file = az_file(v.get("link_file"), item)
    if not link_file or not link_verbatim(v.get("link"), link_file) or not verbatim(v.get("link_quote"), link_file):
        return False
    quote = flat(norm(v["link_quote"]))
    return slug_of(v["link"]) in quote or any(
        flat(norm(item[k])) in quote for k in ("name", "name_as_found") if item.get(k))


class AgentTasks:
    def __init__(self, out, say, sleep=time.sleep, on_written=None):
        self.folder = os.path.join(out, "agent_tasks")
        self.say, self.sleep = say, sleep
        self.on_written = on_written or (lambda step, folder: None)

    def write(self, step, instructions, items, agents=AGENTS):
        """Write the step's batch files; return the paths of the verdict files to wait for."""
        folder = os.path.join(self.folder, step)
        count = min(agents, len(items))
        if count:
            os.makedirs(folder, exist_ok=True)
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

    def verdicts(self, waiting, valid, refused_agents=None):
        """Pause until every batch has a verdict file with a valid verdict for each of its
        items; return the verdicts by item id. With `refused_agents` (a set, maybe empty) every
        verdict file must carry its "agent_id", and one in the set is refused."""
        by_id, told = {}, set()
        while waiting:
            path, items = waiting[0]
            found = read_verdicts(path, items, valid, refused_agents)
            if isinstance(found, dict):
                by_id.update(found)
                waiting = waiting[1:]
            else:
                if found and (path, found) not in told:
                    told.add((path, found))
                    self.say("%s: %s. Waiting for it to be corrected." % (path, found))
                self.sleep(LOOK_EVERY)
        return by_id

    def ask(self, step, instructions, items, valid, agents=AGENTS, refused_agents=None):
        return self.verdicts(self.write(step, instructions, items, agents), valid, refused_agents)

    def agent_ids(self, step):
        """Every agent_id in the step's verdict files."""
        found = set()
        folder = os.path.join(self.folder, step)
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            if not name.endswith(".verdict.json"):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and isinstance(data.get("agent_id"), str):
                found.add(data["agent_id"].strip())
        return found


def read_verdicts(path, items, valid, refused_agents=None):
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
    if refused_agents is not None:
        agent = data.get("agent_id")
        if not isinstance(agent, str) or not agent.strip():
            return 'no "agent_id"'
        if agent.strip() in refused_agents:
            return "agent_id %s did the raw-file deep search: refused" % agent.strip()
    by_id = {v.get("id"): v for v in listed}
    for item in items:
        if item["id"] not in by_id:
            return "no verdict for item %s" % item["id"]
        if not valid(by_id[item["id"]], item):
            return "the verdict for item %s is not complete" % item["id"]
    return {item["id"]: by_id[item["id"]] for item in items}
