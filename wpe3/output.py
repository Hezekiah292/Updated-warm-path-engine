"""Step 9 (final check), step 10 (outreach columns from templates), step 11 (final file)."""
import json
import re

from openpyxl import Workbook

from . import names

COLUMNS = ["Investor", "Investor LinkedIn", "Warm path", "Warm path LinkedIn", "Source type",
           "Hook", "Opener", "Strength"]


# ---- step 9 ------------------------------------------------------------------------------

LINK_STEPS = ("recommendation", "step 5", "step 6")
ECHOED = {"search_parameters", "search_metadata", "query", "q", "prompt", "input", "page_title",
          "original_url", "pagination", "navigation"}     # where a reply repeats our own search


def final_check(people, replies):
    """Split the people into (kept, dropped). A row is dropped if any check fails; each dropped
    row gets its reason in "dropped". `replies` are the saved replies as (key, output)."""
    together = named_together(people, replies)
    kept, dropped, seen = [], [], set()
    for i, p in enumerate(people):
        name_key = (p["investor"], names.norm(p["name"]))
        link_key = (p["investor"], p["link"].lower())
        if not names.valid_name(p["name"]):
            why = "the name fails the step 4 rules"
        elif names.is_investor(p["name"], p["investor"]):
            why = "it is the investor"
        elif i not in together:
            why = "no saved reply contains both the person's and the investor's names"
        elif not p["link"] or p["link_from"] not in LINK_STEPS:
            why = "no link passed step 5 or step 6"
        elif name_key in seen or link_key in seen:
            why = "duplicate"
        elif missing_part(p):
            why = "the outreach template cannot be filled: " + missing_part(p)
        else:
            seen.update((name_key, link_key))
            kept.append(p)
            continue
        dropped.append(dict(p, dropped=why))
    return kept, dropped


def named_together(people, replies):
    """The positions of the people for whom one saved reply contains both names, each as a
    phrase. The investor's own profile reply is the investor's by itself."""
    proven = set()
    for key, reply_output in replies:
        text = " ".join(names.norm(json.dumps(without_echo(reply_output), ensure_ascii=False)).split())
        in_reply = set(re.findall(r"[^\W\d_]+", text))
        for i, p in enumerate(people):
            if i in proven or names.words(p["name"])[-1] not in in_reply:
                continue
            if not (has_phrase(text, p["name"]) or has_phrase(text, p["found_as"])):
                continue
            if key == p.get("profile") or any(has_phrase(text, n) for n in p["investor_known_as"]):
                proven.add(i)
    return proven


def without_echo(data):
    """A reply without the fields that only repeat our own search."""
    if isinstance(data, dict):
        return {k: without_echo(v) for k, v in data.items() if k not in ECHOED}
    if isinstance(data, list):
        return [without_echo(v) for v in data]
    return data


def has_phrase(text, name):
    phrase = " ".join(names.norm(name).split())
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text) is not None


def missing_part(p):
    """The part of this row's template that the reply did not give, or None."""
    if p["type"] == "recommendation":
        return None if p.get("quote", "").strip() else "no quote"
    if p["type"] in ("paper", "patent"):
        return None if p.get("title", "").strip() else "no title"
    return None if p.get("role") and p.get("company") else "no role or company"


# ---- step 10 -----------------------------------------------------------------------------

def first_sentence(quote):
    m = re.match(r"\s*(.+?[.!?])(\s|$)", quote, re.S)
    return (m.group(1) if m else quote).strip()


def hook(p):
    if p["type"] == "recommendation":
        return first_sentence(p.get("quote", ""))
    if p["type"] == "paper":
        return "Co-authored '%s'%s" % (p["title"], _brackets(p["journal"], p["year"]))
    if p["type"] == "patent":
        return "Co-inventor on '%s'%s" % (p["title"], _brackets(p["number"]))
    return "%s at %s with %s" % (p["role"], p["company"], p["investor"])


def _brackets(*parts):
    """" (<journal>, <year>)" from the parts the reply gave; a missing part is left out."""
    known = [part for part in parts if part]
    return " (%s)" % ", ".join(known) if known else ""


def opener(p):
    return "I saw that you " + hook(p)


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


def write_sheet(path, kept):
    """One spreadsheet with the warm paths and their columns."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Warm paths"
    sheet.append(COLUMNS)
    for row in rows(kept):
        sheet.append(row)
    book.save(path)
