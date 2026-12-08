"""Steps 2-8 for each investor. All calls go out at once and nothing waits: each investor,
entry and person moves to its next step as soon as its own input is ready."""
import threading
import time

from . import links, names, people
from .monid import NoCall, RateLimited, Tool

PROFILE = Tool("anyapi", "/linkedin.profile", 0.0013)
HARVEST = Tool("apify", "/harvestapi/linkedin-profile-search-by-name", 0.008)
GOOGLE = Tool("mrscraper", "/serp/google", 0.001)
AI_OVERVIEW = Tool("anyapi", "/google.ai_overview_preview", 0.0007)
AI_MODE = Tool("litescrape", "/google/ai-mode", 0.00015)
DUCKDUCKGO = Tool("litescrape", "/duckduckgo/search", 0.00015)
APOLLO = Tool("apollo", "/people/match", 0.026)
SALES_NAVIGATOR = Tool("anyapi", "/linkedin.search_leads", 0.06)

LINKED_STOP = 30         # 30 linked per investor stops link-finding for that investor
FEW_WARM_PATHS = 9       # investors with 9 or fewer warm paths get the other sources
ENTRY_WORD = {"paper": "publication", "patent": "patent", "project": "project", "award": "award"}
AI_MODE_QUESTION = ('Who are the people involved in the {kind} "{title}" with {name}? List '
                    "co-authors, co-inventors, collaborators, or who gave the award, with full names.")
SOURCE_TYPE = {"author": "paper", "inventor": "patent", "cofounder": "company", "team": "company"}
ROLE = {"cofounder": "Co-founder", "team": "Team member"}


def at_once(jobs):
    """Run every job in its own thread and return their results in order."""
    results, errors = [None] * len(jobs), []

    def work(i, job):
        try:
            results[i] = job()
        except BaseException as error:      # shown again in the caller's thread
            errors.append(error)

    threads = [threading.Thread(target=work, args=(i, job)) for i, job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    return results


class Engine:
    def __init__(self, client, store, index, ask, log, other_queries, sleep=time.sleep):
        self.client, self.store, self.index = client, store, index
        self.ask, self.log, self.sleep = ask, log, sleep
        self.other_queries = other_queries       # the user's step 7 searches
        self.no_profile = []                     # investors whose own profile was not found
        self.lock = threading.Lock()

    def run(self, investors):
        """Steps 2-8 for every investor at once; returns all the people found."""
        found = at_once([lambda inv=inv: self.investor(inv) for inv in investors])
        return [person for group in found for person in group]

    def investor(self, row):
        inv = dict(row, seen=set(), linked=0, known_as=[row["name"]])
        warm = self.approve(inv, self.profile_people(inv))                  # steps 2, 3, 4
        self.find_links(inv, warm)                                         # steps 5, 6
        if len(warm) <= FEW_WARM_PATHS:
            more = self.approve(inv, self.other_sources(inv))              # step 7
            self.find_links(inv, more)                                     # step 8
            warm += more
        return warm

    # ---- calls ---------------------------------------------------------------------------

    def call(self, inv, tool, tool_input, kind="source"):
        """One call; None when it was not made (logged with the reason). A rate-limited source
        call (steps 2, 3, 7) waits the seconds Monid names and is sent again, until the bell.
        A rate-limited link call (step 6) is not: the person goes on to the next tool."""
        while True:
            try:
                return self.client.call(tool, tool_input, kind)
            except RateLimited as limit:
                again = kind == "source" and limit.wait is not None
                if again and self.client.now() + limit.wait < self.client.bell:
                    self.sleep(limit.wait)
                    continue
                self.log("call not made", investor=inv["name"], tool=tool.endpoint, why=str(limit))
                return None
            except NoCall as why:
                self.log("call not made", investor=inv["name"], tool=tool.endpoint, why=str(why))
                return None

    def counted(self, tool, reply, found, repeats=0):
        """Count a sent call for the call-type stop; a reused saved reply is not a call."""
        if reply.sent:
            self.client.stops.count(tool, found, repeats)

    # ---- steps 2 and 3 -------------------------------------------------------------------

    def profile_people(self, inv):
        profile, reply = self.own_profile(inv)
        if not profile:
            self.log("no profile", investor=inv["name"])
            with self.lock:
                self.no_profile.append(inv["name"])
            return []
        text = self.store.text(reply.key)
        found = []
        for rec in people.recommendations(profile):
            p = self.person(inv, rec["name"], text, reply.key)
            if p:
                p.update(type="recommendation", quote=rec["quote"], profile=reply.key)
                if links.LINK.search(rec["link"]):    # the reply's own link, read straight from it
                    p.update(link=rec["link"], link_from="recommendation")
                found.append(p)
        self.counted(HARVEST, reply, 1 + len(found), self.repeats(inv, found))
        entry_people = at_once([lambda e=e: self.entry_people(inv, e)
                                for e in people.entries(profile)])
        return found + [p for group in entry_people for p in group]

    def own_profile(self, inv):
        """Step 2: anyapi /linkedin.profile, then harvestapi by name with company filter."""
        reply = self.call(inv, PROFILE, {"body": {"url": inv["linkedin"]}})
        who = people.first_last_companies(reply.output) if reply else None
        if reply:
            self.counted(PROFILE, reply, 1 if who else 0)
        if not who:
            return None, None
        first, last, companies = who
        inv["known_as"].append(first + " " + last)
        body = {"profileScraperMode": "Full", "firstName": first, "lastName": last,
                "strictSearch": True, "maxItems": 5}
        if companies:
            body["currentCompanies"] = companies
        reply = self.call(inv, HARVEST, {"body": body})
        profile = people.own_profile(reply.output, inv["linkedin"]) if reply else None
        if reply and not profile:
            self.counted(HARVEST, reply, 0)
        return profile, reply

    def entry_people(self, inv, entry):
        """The people behind one paper, patent, project or award: four searches at once."""
        title, name = entry["title"], inv["name"]
        question = AI_MODE_QUESTION.format(kind=ENTRY_WORD[entry["kind"]], title=title, name=name)
        searches = [(GOOGLE, {"body": {"query": title + " " + name}}),
                    (AI_OVERVIEW, {"body": {"prompt": title + " " + name}}),
                    (AI_MODE, {"queryParams": {"q": question}}),
                    (DUCKDUCKGO, {"queryParams": {"q": title, "m": 20}})]
        groups = at_once([lambda s=s: self.listed_people(inv, s[0], s[1], entry) for s in searches])
        return [p for group in groups for p in group]

    def listed_people(self, inv, tool, tool_input, entry=None):
        """One search; the people in its author, inventor and team lists and "co-founded with"."""
        reply = self.call(inv, tool, tool_input)
        if not reply:
            return []
        text = self.store.text(reply.key)
        found = []
        for hit in people.listed_names(reply.output, inv["name"]):
            facts, why_not = self.facts(hit, entry, tool)
            if not facts:
                self.log("name dropped", investor=inv["name"], found_as=hit["found"], why=why_not)
                continue
            p = self.person(inv, hit["found"], text, reply.key)
            if p:
                found.append(dict(p, domain=hit["domain"], **facts))
        self.counted(tool, reply, len(found), self.repeats(inv, found))
        return found

    def facts(self, hit, entry, tool):
        """(what the outreach template for this source type needs, None), or (None, why) when
        the reply does not give it. Nothing is filled in from elsewhere."""
        kind = SOURCE_TYPE[hit["field"]]
        if kind == "company":
            if not hit["company"]:
                return None, "the reply gives no company"
            return {"type": "company", "role": ROLE[hit["field"]], "company": hit["company"]}, None
        if not entry or entry["kind"] != kind:
            return None, "a %s list that is not for a %s entry" % (hit["field"], kind)
        asked_about_it = tool in (AI_OVERVIEW, AI_MODE)       # the AI answer to this entry's question
        if not asked_about_it and names.norm(entry["title"]) not in names.norm(hit["around"]):
            return None, "the list is not with the entry's title"
        return {"type": kind, "title": entry["title"], "authors": hit["size"],
                "journal": entry["journal"], "year": entry["year"], "number": entry["number"]}, None

    def person(self, inv, found_as, reply_text, reply_key):
        """A person as found, or None when the step 4 rules drop the name."""
        name = names.clean(found_as, inv["name"], reply_text)
        if not name:
            self.log("name dropped", investor=inv["name"], found_as=found_as, why="step 4 rules")
            return None
        return {"investor": inv["name"], "investor_linkedin": inv["linkedin"],
                "investor_known_as": inv["known_as"], "name": name, "found_as": found_as,
                "sources": [reply_key], "link": "", "link_from": ""}

    def repeats(self, inv, found):
        """How many of these names were already found for this investor in this run."""
        with self.lock:
            keys = [names.norm(p["name"]) for p in found]
            again = sum(1 for k in keys if k in inv["seen"])
            inv["seen"].update(keys)
        return again

    # ---- step 4: the approval gate -------------------------------------------------------

    def approve(self, inv, found):
        """Code lists the names that passed the rules; the user approves or deletes."""
        listed = merge(found, inv.setdefault("approved", {}))
        if not listed:
            return []
        lines = ["Names for %s:" % inv["name"]]
        lines += ["%3d. %s (%s)%s" % (i, p["name"], p["type"],
                                     " FLAGGED: half a name" if names.half_name(p["name"]) else "")
                  for i, p in enumerate(listed, 1)]
        lines.append('Answer "approve", or "delete" and the numbers to delete (delete 2,5):')
        deleted = None
        while deleted is None:
            answer = self.ask("\n".join(lines))
            if not answer.strip():
                self.log("names not approved: no answer", investor=inv["name"])
                return []                    # only approved names go on
            deleted = deleted_numbers(answer, len(listed))
        kept = [p for i, p in enumerate(listed, 1) if i not in deleted]
        for p in kept:
            inv["approved"][names.norm(p["name"])] = p
        return kept

    # ---- steps 5, 6 and 8: links ---------------------------------------------------------

    def find_links(self, inv, found):
        with self.lock:                                   # links the replies gave themselves
            inv["linked"] += sum(1 for p in found if p["link"])
        for p in found:                                   # step 5: the raw files, free
            if inv["linked"] >= LINKED_STOP:
                break
            link = None if p["link"] else self.index.one_link(p["name"])
            if link:
                self.linked(inv, p, link, "step 5")
        at_once([lambda p=p: self.paid_link(inv, p) for p in found if not p["link"]])

    def paid_link(self, inv, p):
        """Step 6: harvestapi by name -> Apollo (domain known) -> Sales Navigator last."""
        evidence = " ".join(self.store.text(key) for key in p["sources"])
        first, last = p["name"].split()[0], p["name"].split()[-1]
        lookups = [(HARVEST, {"body": {"profileScraperMode": "Full", "firstName": first,
                                       "lastName": last, "strictSearch": True, "maxItems": 5}})]
        if p.get("domain"):
            lookups.append((APOLLO, {"queryParams": {"name": p["name"], "domain": p["domain"]}}))
        lookups.append((SALES_NAVIGATOR, {"body": {"query": p["name"]}}))
        for tool, tool_input in lookups:
            if inv["linked"] >= LINKED_STOP:
                self.log("link-finding stopped at 30 linked", investor=inv["name"], name=p["name"])
                return
            reply = self.call(inv, tool, tool_input, "link")   # rate limit: on to the next tool
            if not reply:
                continue
            link = links.counted_link(p["name"], evidence, reply.output)
            self.counted(tool, reply, 1 if link else 0)
            if link:
                self.linked(inv, p, link, "step 6")
                return

    def linked(self, inv, p, link, step):
        with self.lock:
            p["link"], p["link_from"] = link, step
            inv["linked"] += 1

    # ---- step 7: other sources -----------------------------------------------------------

    def other_sources(self, inv):
        """The same four search tools, with the user's searches, for 9 or fewer warm paths."""
        searches = []
        for query in self.other_queries:
            q = query.format(name=inv["name"], firm=inv["firm"])
            searches += [(GOOGLE, {"body": {"query": q}}), (AI_OVERVIEW, {"body": {"prompt": q}}),
                         (AI_MODE, {"queryParams": {"q": q}}),
                         (DUCKDUCKGO, {"queryParams": {"q": q, "m": 20}})]
        groups = at_once([lambda s=s: self.listed_people(inv, s[0], s[1]) for s in searches])
        return [p for group in groups for p in group]


def merge(found, already):
    """One row per person: the first find wins, later finds add their source replies."""
    by_name = {}
    for p in found:
        key = names.norm(p["name"])
        first = already.get(key) or by_name.get(key)
        if first:
            first["sources"] += [s for s in p["sources"] if s not in first["sources"]]
        else:
            by_name[key] = p
    return list(by_name.values())


def deleted_numbers(answer, count):
    """The numbers the user deletes: an empty set for "approve", None when the answer is unclear."""
    text = answer.strip().lower()
    if text == "approve":
        return set()
    if text.startswith("delete"):
        numbers = text[len("delete"):].replace(",", " ").split()
        if numbers and all(n.isdigit() and 1 <= int(n) <= count for n in numbers):
            return {int(n) for n in numbers}
    return None
