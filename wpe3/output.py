"""Step 9 (two agent checks), step 10 (outreach columns from templates), step 11 (final file)."""
import re

from openpyxl import Workbook

from . import agents

COLUMNS = ["Investor", "Investor LinkedIn", "Warm path", "Warm path LinkedIn", "Source type",
           "Hook", "Opener", "Strength"]
DROPPED_COLUMNS = ["Investor", "Name", "Reason"]


# ---- step 9 ------------------------------------------------------------------------------

def final_check(people, tasks, store):
    """Two separate agent checks over all rows. A row both checks fail is dropped. A row only
    one check fails goes to the deep check, one more agent batch: DROP_ROW drops the row,
    REMOVE_LINK keeps the row without its link, KEEP keeps it. Code removes nothing by itself.
    Returns (kept, removed); each removed row has its reason in "removed"."""
    items = [{"id": "r%d" % i, "investor": p["investor"], "investor_linkedin": p["investor_linkedin"],
              "name": p["name"], "name_as_found": p["found_as"], "link": p["link"],
              "link_from": p["link_from"], "link_note": p.get("link_note", ""), "source_type": p["type"],
              "tie_quote": p.get("tie_quote") or p.get("quote") or "",
              "reply_files": [store.path(key) for key in p["sources"]]}
             for i, p in enumerate(people, 1)]
    waiting = [tasks.write("step9_check%d" % n, agents.FINAL_CHECK % n, items) for n in (1, 2)]
    checks = [tasks.verdicts(w, agents.check_verdict) for w in waiting]
    failed = {item["id"]: ["check %d: %s" % (n, check[item["id"]]["reason"])
                           for n, check in enumerate(checks, 1)
                           if check[item["id"]]["verdict"] == "remove"] for item in items}
    deep = tasks.ask("step9_deep_check", agents.DEEP_CHECK,
                     [dict(item, failed_check=failed[item["id"]][0]) for item in items
                      if len(failed[item["id"]]) == 1], agents.deep_verdict, agents=1)
    kept, removed = [], []
    for item, p in zip(items, people):
        why, verdict = "; ".join(failed[item["id"]]), deep.get(item["id"])
        if verdict:
            why += "; deep check %s: %s" % (verdict["verdict"], verdict["quote"])
        if len(failed[item["id"]]) == 2 or (verdict and verdict["verdict"] == "DROP_ROW"):
            removed.append(dict(p, removed="final check (agents), " + why))
        elif verdict and verdict["verdict"] == "REMOVE_LINK":
            kept.append(dict(p, link="", link_from="", link_removed=why))
        else:
            kept.append(p)
    return kept, removed


# ---- step 10 -----------------------------------------------------------------------------

def missing_part(p):
    """The part of this row's template that the reply did not give, or None."""
    if p["type"] == "recommendation":
        return None if p.get("quote", "").strip() else "no quote"
    if p["type"] in ("paper", "patent"):
        return None if p.get("title", "").strip() else "no title"
    if p["type"] == "entry":
        return None if p.get("title", "").strip() and p.get("quote", "").strip() else "no title or quote"
    return None if p.get("role") and p.get("company") else "no role or company"


def first_sentence(quote):
    m = re.match(r"\s*(.+?[.!?])(\s|$)", quote, re.S)
    return (m.group(1) if m else quote).strip()


def _brackets(*parts):
    """" (<journal>, <year>)" from the parts the reply gave; a missing part is left out."""
    known = [part for part in parts if part]
    return " (%s)" % ", ".join(known) if known else ""


def _part(p):
    """", <the person's part>" in the reply's own words, when the agents read one there."""
    return ", " + p["part"] if p.get("part") else ""


def hook(p):
    if p["type"] == "recommendation":
        return first_sentence(p["quote"])
    if p["type"] == "paper":
        return "Co-authored '%s'%s%s" % (p["title"], _brackets(p["journal"], p["year"]), _part(p))
    if p["type"] == "patent":
        return "Co-inventor on '%s'%s%s" % (p["title"], _brackets(p["number"]), _part(p))
    if p["type"] == "entry":
        return " ".join(p["quote"].split())
    return "%s at %s with %s" % (p["role"], p["company"], p["investor"])


def opener(p):
    """The first line to the warm path, written so that it reads naturally."""
    investor = p["investor"]
    if p["type"] == "recommendation" and p.get("wrote") == "investor":
        return "I saw %s wrote on your LinkedIn that %s" % (investor, hook(p))
    if p["type"] == "recommendation":
        return "I saw you wrote on %s's LinkedIn that %s" % (investor, hook(p))
    if p["type"] == "paper":
        return "I saw you co-authored '%s'%s with %s" % (
            p["title"], _brackets(p["journal"], p["year"]), investor)
    if p["type"] == "patent":
        return "I saw you are a co-inventor on '%s'%s with %s" % (
            p["title"], _brackets(p["number"]), investor)
    if p["type"] == "entry":
        return "I saw your tie to %s's %s '%s'" % (investor, p["entry_kind"], p["title"])
    if p["role"] == "Co-founder":
        return "I saw you co-founded %s with %s" % (p["company"], investor)
    return "I saw you were on the team at %s with %s" % (p["company"], investor)


def strength(p):
    if p["type"] in ("recommendation", "paper", "entry") or p.get("role") == "Co-founder":
        return "strong"                       # co-authors are always strong
    if p["type"] == "patent" and 0 < p.get("authors", 0) <= 6:
        return "medium"
    return "weak"


# ---- step 11 -----------------------------------------------------------------------------

def rows(kept):
    return [[p["investor"], p["investor_linkedin"], p["name"], p["link"], p["type"],
             hook(p), opener(p), strength(p)] for p in kept]


def write_sheet(path, kept, dropped):
    """One spreadsheet: the warm paths with their columns, and a "Dropped" sheet listing
    every removed row and the reason."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Warm paths"
    sheet.append(COLUMNS)
    for row in rows(kept):
        sheet.append(row)
    gone = book.create_sheet("Dropped")
    gone.append(DROPPED_COLUMNS)
    for d in dropped:
        gone.append([d["investor"], d["name"], d["reason"]])
    book.save(path)
