"""Steps 2-8. Within a step all calls go out at once and nothing waits for another investor.
The run pauses only where the spec says: for the agents' name review and searches, and for
the user's approval."""
import threading
import time

from . import agents, links, names, people
from .monid import NoCall, RateLimited, Tool

PROFILE = Tool("anyapi", "/linkedin.profile", 0.0013)
HARVEST = Tool("apify", "/harvestapi/linkedin-profile-search-by-name", 0.008)
GOOGLE = Tool("mrscraper", "/serp/google", 0.001)
AI_OVERVIEW = Tool("anyapi", "/google.ai_overview_preview", 0.0007)
AI_MODE = Tool("litescrape", "/google/ai-mode", 0.00015)
DUCKDUCKGO = Tool("litescrape", "/duckduckgo/search", 0.00015)
APOLLO = Tool("apollo", "/people/match", 0.026)
SALES_NAVIGATOR = Tool("anyapi", "/linkedin.search_leads", 0.06)
PERSON_PROFILE = Tool("everyinfra", "/linkedin/person_profile", 0.000778)

LINKED_STOP = 30         # 30 linked per investor stops link-finding for that investor
FEW_WARM_PATHS = 9       # investors with 9 or fewer warm paths get the other sources
ENTRY_WORD = {"paper": "publication", "patent": "patent", "project": "project", "award": "award"}
AI_MODE_QUESTION = ('Who are the people involved in the {kind} {title} with {name}? List '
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
    def __init__(self, client, store, index, tasks, ask, log, sleep=time.sleep,
                 between_steps=lambda: None):
        self.client, self.store, self.index, self.tasks = client, store, index, tasks
        self.ask, self.log, self.sleep = ask, log, sleep
        self.between_steps = between_steps       # where a mid-run code change may be applied
        self.no_profile = []                     # investors whose own profile was not found
        self.dropped = []                        # every removed row, with the reason
        self.approved = 0                        # names the user has approved so far
        self.indexed = set()
        self.lock = threading.Lock()

    def run(self, rows):
        """Steps 2-8; returns all the approved people."""
        investors = [dict(row, seen=set(), linked=0, people=[]) for row in rows]
        found = at_once([lambda inv=inv: self.profile_people(inv) for inv in investors])  # 2, 3
        self.between_steps()
        self.review(investors, found, "step4_names")                                      # 4
        self.between_steps()
        at_once([lambda inv=inv: self.find_links(inv, inv["people"]) for inv in investors])   # 5, 6
        self.between_steps()
        few = [inv for inv in investors if len(inv["people"]) <= FEW_WARM_PATHS]
        searches = self.searches_for(few)
        found = at_once([lambda inv=inv: self.other_sources(inv, searches[inv["name"]])
                         for inv in few])                                                 # 7
        self.between_steps()
        new = self.review(few, found, "step8_names")
        self.between_steps()
        at_once([lambda inv=inv, more=more: self.find_links(inv, more)
                 for inv, more in zip(few, new)])                                         # 8
        return [p for inv in investors for p in inv["people"]]

    # ---- calls ---------------------------------------------------------------------------

    def call(self, inv, tool, tool_input, source=True):
        """One call; None when it was not made (logged with the reason). A rate-limited source
        call (steps 2, 3, 7) waits the seconds Monid names and is sent again, until the bell.
        A rate-limited link call (step 6) is not: the person goes on to the next tool."""
        while True:
            try:
                reply = self.client.call(tool, tool_input)
            except RateLimited as limit:
                again = source and limit.wait is not None
                if again and self.client.now() + limit.wait < self.client.bell:
                    self.sleep(limit.wait)
                    continue
                self.log("call not made", investor=inv["name"], tool=tool.endpoint, why=str(limit))
                return None
            except NoCall as why:
                self.log("call not made", investor=inv["name"], tool=tool.endpoint, why=str(why))
                return None
            if source:
                self.raw_file(reply.key)
            return reply

    def raw_file(self, key):
        """Step 5 reads links from the source replies only, never from step 6 replies."""
        with self.lock:
            new = key not in self.indexed
            self.indexed.add(key)
        if new:
            self.index.add(self.store.text(key))

    def counted(self, tool, reply, found, repeats=0):
        """Count a sent call for the call-type stop; a reused saved reply is not a call."""
        if reply.sent:
            self.client.stops.count(tool, found, repeats)

    def drop(self, p, reason):
        with self.lock:
            self.dropped.append({"investor": p["investor"], "name": p["name"], "reason": reason})

    # ---- steps 2 and 3 -------------------------------------------------------------------

    def profile_people(self, inv):
        profile, reply = self.own_profile(inv)
        if not profile:
            self.log("no profile", investor=inv["name"])
            with self.lock:
                self.no_profile.append(inv["name"])
            return []
        found = []
        for rec in people.recommendations(profile):
            p = self.person(inv, rec["name"], reply.key, rec["around"])
            p.update(type="recommendation", quote=rec["quote"], wrote=rec["wrote"])
            if links.LINK.search(rec["link"]):    # the reply's own link, kept as is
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
        title, name = no_quotes(entry["title"]), inv["name"]      # searches are never in quotes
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
        found = []
        for hit in people.listed_names(reply.output, inv["name"]):
            p = self.person(inv, hit["found"], reply.key, hit["around"])
            facts, why_not = self.facts(hit, entry)
            if facts:
                found.append(dict(p, domain=hit["domain"], **facts))
            else:
                self.drop(p, why_not)
        self.counted(tool, reply, len(found), self.repeats(inv, found))
        return found

    def facts(self, hit, entry):
        """(what the outreach template for this source type needs, None), or (None, why) when
        the reply does not give it. Nothing is filled in from elsewhere."""
        kind = SOURCE_TYPE[hit["field"]]
        if kind == "company":
            if not hit["company"]:
                return None, "the reply gives no company for the outreach template"
            return {"type": "company", "role": ROLE[hit["field"]], "company": hit["company"]}, None
        if not entry or entry["kind"] != kind:
            return None, "a %s list that is not for a %s entry: no title for the template" % (
                hit["field"], kind)
        return {"type": kind, "title": entry["title"], "authors": hit["size"],
                "journal": entry["journal"], "year": entry["year"], "number": entry["number"]}, None

    def person(self, inv, found_as, reply_key, around):
        return {"investor": inv["name"], "investor_linkedin": inv["linkedin"], "name": found_as,
                "found_as": found_as, "sources": [reply_key], "around": around,
                "link": "", "link_from": ""}

    def repeats(self, inv, found):
        """How many of these names were already found for this investor in this run."""
        with self.lock:
            keys = [names.norm(p["found_as"]) for p in found]
            again = sum(1 for k in keys if k in inv["seen"])
            inv["seen"].update(keys)
        return again

    # ---- steps 4 and 8: the agents' name review, then the user's approval ----------------

    def review(self, investors, found, step):
        """Agents review the names; the user approves; the approved people join their
        investor. Returns the newly approved people, per investor."""
        groups = [merge(group, inv["people"]) for inv, group in zip(investors, found)]
        self.agent_review([p for group in groups for p in group], step)
        groups = [merge([p for p in group if not p.get("deleted")], inv["people"])
                  for inv, group in zip(investors, groups)]
        approved = self.user_approval([p for group in groups for p in group])
        new = [[p for p in group if id(p) in approved] for group in groups]
        for inv, group in zip(investors, new):
            inv["people"] += group
            self.approved += len(group)
        return new

    def agent_review(self, found, step):
        """A recommendation with its own link is kept as is; every other name goes to agents."""
        to_review = [p for p in found if p["link_from"] != "recommendation"]
        items = [{"id": "n%d" % i, "investor": p["investor"], "investor_linkedin": p["investor_linkedin"],
                  "name_as_found": p["found_as"], "source_type": p["type"], "reply_text": p["around"],
                  "reply_file": self.store.path(p["sources"][0])} for i, p in enumerate(to_review, 1)]
        verdicts = self.tasks.ask(step, agents.NAME_REVIEW, items, agents.name_verdict)
        for item, p in zip(items, to_review):
            verdict = verdicts[item["id"]]
            if verdict["verdict"] == "delete":
                p["deleted"] = True
                self.drop(p, "name review (agent): " + verdict["reason"])
            else:
                p.update(name=" ".join(verdict["name"].split()), tie_quote=verdict["quote"])

    def user_approval(self, listed):
        """The user approves or deletes, and names the wealth and fame exclusions. Returns the
        ids of the approved people."""
        if not listed:
            return set()
        lines = ["Names to approve:"]
        lines += ["%3d. %s, for %s (%s)" % (i, p["name"], p["investor"], p["type"])
                  for i, p in enumerate(listed, 1)]
        deleted = self.numbers("\n".join(
            lines + ['Answer "approve", or "delete" and the numbers to delete (delete 2,5):']),
            "approve", "delete", len(listed))
        excluded = None if deleted is None else self.numbers(
            "Wealth and fame exclusions (e.g. Sergey Brin, Paul Allen): which of these names do "
            'you exclude? Answer "none", or "exclude" and the numbers (exclude 3,8):',
            "none", "exclude", len(listed))
        approved = set()
        for i, p in enumerate(listed, 1):
            if deleted is None or excluded is None:
                self.drop(p, "not approved: no answer from the user")
            elif i in deleted:
                self.drop(p, "deleted by the user at the name approval")
            elif i in excluded:
                self.drop(p, "excluded by the user for wealth or fame")
            else:
                approved.add(id(p))
        return approved

    def numbers(self, question, nothing, word, count):
        """Ask until the answer is clear: a set of numbers, or None when there is no answer."""
        while True:
            answer = self.ask(question).strip().lower()
            if not answer:
                return None
            if answer == nothing:
                return set()
            given = answer[len(word):].replace(",", " ").split() if answer.startswith(word) else []
            if given and all(n.isdigit() and 1 <= int(n) <= count for n in given):
                return {int(n) for n in given}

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
        """Step 6: harvestapi by name -> Apollo (domain known) -> Sales Navigator last.
        This order is fixed; price never decides it."""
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
            reply = self.call(inv, tool, tool_input, source=False)   # rate limit: the next tool
            if not reply:
                continue
            link = links.counted_link(p["name"], evidence, reply.output)
            self.counted(tool, reply, 1 if link else 0)
            same = self.right_person(inv, p, link, evidence) if link else False
            if same is None:                  # not checked: the link does not count
                p["link_note"] = "step 6 found a link but it could not be checked, so it does not count"
                return
            if same:
                self.linked(inv, p, link, "step 6")
                return

    def right_person(self, inv, p, link, evidence):
        """After step 6 finds a link: everyinfra gets the profile, and code compares its
        employer, school and field with the person's source evidence. A mismatch is a
        namesake: the link is removed. None when the profile could not be fetched."""
        reply = self.call(inv, PERSON_PROFILE, {"body": {"username": link}}, source=False)
        if not reply:
            self.log("link not checked", investor=inv["name"], name=p["name"], link=link)
            return None
        same = links.same_person(evidence, reply.output)
        self.counted(PERSON_PROFILE, reply, 1 if same else 0)
        if not same:
            self.log("link removed: a namesake", investor=inv["name"], name=p["name"], link=link)
        return same

    def linked(self, inv, p, link, step):
        with self.lock:
            p["link"], p["link_from"] = link, step
            inv["linked"] += 1

    # ---- step 7: other sources -----------------------------------------------------------

    def searches_for(self, investors):
        """An agent writes what to search for each investor. Searches are never in quotes."""
        items = [{"id": "i%d" % i, "investor": inv["name"], "firm": inv["firm"],
                  "linkedin": inv["linkedin"]} for i, inv in enumerate(investors, 1)]
        verdicts = self.tasks.ask("step7_searches", agents.SEARCHES, items, agents.searches_verdict)
        searches = {}
        for item in items:
            bare = [no_quotes(q) for q in verdicts[item["id"]]["searches"]]
            searches[item["investor"]] = [q for q in bare if q]
        return searches

    def other_sources(self, inv, searches):
        """The agent's searches on the same four search tools."""
        calls = []
        for q in searches:
            calls += [(GOOGLE, {"body": {"query": q}}), (AI_OVERVIEW, {"body": {"prompt": q}}),
                      (AI_MODE, {"queryParams": {"q": q}}),
                      (DUCKDUCKGO, {"queryParams": {"q": q, "m": 20}})]
        groups = at_once([lambda c=c: self.listed_people(inv, c[0], c[1]) for c in calls])
        return [p for group in groups for p in group]


NO_QUOTES = {ord(c): None for c in "\"“”„«»"}


def no_quotes(search):
    return " ".join(search.translate(NO_QUOTES).split())


def merge(found, already=()):
    """One row per person and investor: the first find wins, later finds add their source
    replies. A name the investor already has is not listed again."""
    by_name = {names.norm(p["name"]): p for p in already}
    new = []
    for p in found:
        first = by_name.get(names.norm(p["name"]))
        if first:
            first["sources"] += [s for s in p["sources"] if s not in first["sources"]]
        else:
            by_name[names.norm(p["name"])] = p
            new.append(p)
    return new
