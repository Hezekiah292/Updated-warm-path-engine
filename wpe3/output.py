"""Step 9 (two agent checks), step 10 (outreach columns from templates), step 11 (final file)."""
import re

from openpyxl import Workbook

from . import agents

COLUMNS = ["Investor", "Investor LinkedIn", "Warm path", "Warm path LinkedIn", "Source type",
           "Hook", "Opener", "Strength"]
DROPPED_COLUMNS = ["Investor", "Name", "Reason"]


# ---- step 9 ------------------------------------------------------------------------------

def final_check(people, tasks, store):
    """Two separate agent checks over all rows. A row is removed only per their verdicts.
    Returns (kept, removed); each removed row has its reason in "removed"."""
    items = [{"id": "r%d" % i, "investor": p["investor"], "investor_linkedin": p["investor_linkedin"],
              "name": p["name"], "name_as_found": p["found_as"], "link": p["link"],
              "link_from": p["link_from"], "link_note": p.get("link_note", ""), "source_type": p["type"],
              "tie_quote": p.get("tie_quote") or p.get("quote") or "",
              "reply_files": [store.path(key) for key in p["sources"]]}
             for i, p in enumerate(people, 1)]
    waiting = [tasks.write("step9_check%d" % n, agents.FINAL_CHECK % n, items) for n in (1, 2)]
    checks = [tasks.verdicts(w, agents.check_verdict) for w in waiting]
    kept, removed = [], []
    for item, p in zip(items, people):
        why = ["check %d: %s" % (n, check[item["id"]]["reason"]) for n, check in enumerate(checks, 1)
               if check[item["id"]]["verdict"] == "remove"]
        if why:
            removed.append(dict(p, removed="final check (agents), " + "; ".join(why)))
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
    return None if p.get("role") and p.get("company") else "no role or company"


def first_sentence(quote):
    m = re.match(r"\s*(.+?[.!?])(\s|$)", quote, re.S)
    return (m.group(1) if m else quote).strip()


def _brackets(*parts):
    """" (<journal>, <year>)" from the parts the reply gave; a missing part is left out."""
    known = [part for part in parts if part]
    return " (%s)" % ", ".join(known) if known else ""


def hook(p):
    if p["type"] == "recommendation":
        return first_sentence(p["quote"])
    if p["type"] == "paper":
        return "Co-authored '%s'%s" % (p["title"], _brackets(p["journal"], p["year"]))
    if p["type"] == "patent":
        return "Co-inventor on '%s'%s" % (p["title"], _brackets(p["number"]))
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
    if p["role"] == "Co-founder":
        return "I saw you co-founded %s with %s" % (p["company"], investor)
    return "I saw you were on the team at %s with %s" % (p["company"], investor)


def strength(p):
    if p["type"] == "recommendation" or p.get("role") == "Co-founder":
        return "strong"
    if p["type"] in ("paper", "patent") and 0 < p.get("authors", 0) <= 6:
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
