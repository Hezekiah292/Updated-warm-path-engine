"""Steps 2-8. Every investor goes through the steps on its own, all investors at once, and all
its calls go out at once: nothing waits for another investor but step 5, which reads every
investor's replies and so waits for them. An investor pauses only where the spec says: for the
agents' name review and searches, and for the user's approval."""
import threading
import time

from . import agents, links, names, people
from .monid import NoCall, RateLimited, Refused, Tool

PROFILE = Tool("anyapi", "/linkedin.profile", 0.0013)
HARVEST = Tool("apify", "/harvestapi/linkedin-profile-search-by-name", 0.008)
GOOGLE = Tool("mrscraper", "/serp/google", 0.001)
AI_OVERVIEW = Tool("anyapi", "/google.ai_overview_preview", 0.0007)
AI_MODE = Tool("litescrape", "/google/ai-mode", 0.00015)
DUCKDUCKGO = Tool("litescrape", "/duckduckgo/search", 0.00015)
APOLLO = Tool("apollo", "/people/match", 0.026)
SALES_NAVIGATOR = Tool("anyapi", "/linkedin.search_leads", 0.06)
PERSON_PROFILE = Tool("everyinfra", "/linkedin/person_profile", 0.000778)
YOUTUBE = Tool("litescrape", "/youtube/search", 0.00015)
PAGE = Tool("litescrape", "/web/fetch", 0.00015)
PAGE_2 = Tool("dataforseo", "/onpage/content-parsing", 0.00015)   # page reads when PAGE is refused
INDUSTRY_SITES = ["pubmed.ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov", "patents.google.com",
                  "clinicaltrials.gov", "biospace.com", "fiercebiotech.com", "endpoints.news",
                  "statnews.com", "podcasts.apple.com", "open.spotify.com", "excedr.com",
                  "fortune.com", "geekwire.com", "techcrunch.com", "thenextweb.com"]

LINKED_STOP = 30         # 30 linked per investor stops link-finding for that investor
FEW_WARM_PATHS = 9       # investors with 9 or fewer warm paths get the other sources
ENTRY_WORD = {"paper": "publication", "patent": "patent", "project": "project", "award": "award"}
AI_MODE_QUESTION = ('Who are the people involved in the {kind} {title} with {name}? List '
                    "co-authors, co-inventors, collaborators, the people it is about or dedicated to, who "
                    "published it, who gave, judged or funded the award, with full names.{about}")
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


def together(finds):
    """Several finds as one: their people, their replies and their pages to read."""
    return {part: [x for f in finds for x in f[part]] for part in ("people", "replies", "pages")}


class Engine:
    def __init__(self, client, store, index, tasks, ask, log, sleep=time.sleep,
                 between_steps=lambda: None, terminal=None, say=lambda line: None):
        self.client, self.store, self.index, self.tasks = client, store, index, tasks
        self.ask, self.log, self.sleep = ask, log, sleep
        self.between_steps = between_steps       # where a mid-run code change may be applied
        self.no_profile = []                     # investors whose own profile was not found
        self.dropped = []                        # every removed row, with the reason
        self.approved = 0                        # names the user has approved so far
        self.indexed = set()                     # the replies step 5 has read
        self.lock = threading.Lock()
        self.terminal = terminal or threading.RLock()    # held over one investor's two questions
        self.say = say
        self.agents = agents.AGENTS              # the agents one investor's step is split over

    def run(self, rows):
        """Steps 2-8, every investor at once; returns all the approved people."""
        investors = [dict(row, seen=set(), linked=0, people=[], profiled=threading.Event(),
                          searched=threading.Event()) for row in rows]
        self.investors = investors
        self.agents = max(1, agents.AGENTS // len(investors))    # 20 in all, the investors at once
        at_once([lambda n=n, inv=inv: self.logged_steps(inv, n) for n, inv in enumerate(investors, 1)])
        return [p for inv in investors for p in inv["people"]]

    def logged_steps(self, inv, n):
        """An investor's error is logged and printed at once; the other investors finish, then
        run() raises the first error."""
        try:
            self.steps(inv, n)
        except BaseException as error:
            self.log("investor stopped by an error", investor=inv["name"], error=repr(error))
            self.say("investor %s stopped by an error: %r" % (inv["name"], error))
            raise
        finally:                                  # no more replies from this investor to wait for
            inv["profiled"].set()
            inv["searched"].set()

    def steps(self, inv, n):
        """Steps 2-8 for one investor, the n-th: each step starts as soon as this investor's
        own step before it is done. Its agent tasks have their own folders, named with n."""
        found = self.profile_people(inv)                                          # 2, 3
        inv["profiled"].set()
        self.between_steps()
        self.review(inv, found, "step4_names_%d" % n)                             # 4
        self.between_steps()
        self.find_links(inv, inv["people"], "profiled")                           # 5, 6
        self.between_steps()
        if len(inv["people"]) > FEW_WARM_PATHS:
            return
        found = self.other_sources(inv, self.searches_for(inv, "step7_searches_%d" % n))   # 7
        inv["searched"].set()
        self.between_steps()
        new = self.review(inv, found, "step8_names_%d" % n)                       # 8
        self.between_steps()
        self.find_links(inv, new, "searched")

    # ---- calls ---------------------------------------------------------------------------

    def call(self, inv, tool, tool_input, source=True):
        """One call; None when it was not made (logged with the reason). A rate-limited source
        call (steps 2, 3, 7) waits the seconds Monid names and is sent again, until the bell.
        A rate-limited link call (step 6) is not: the person goes on to the next tool."""
        tries = 0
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
                busy = isinstance(why, Refused) and "HTTP 5" in str(why)
                if busy and tries < REFUSED_TRIES and self.client.now() + 5 * (tries + 1) < self.client.bell:
                    tries += 1                                     # refused while busy: try again
                    self.sleep(5 * tries)
                    continue
                other = isinstance(why, Refused) and switch_to(tool, tool_input)
                if other:                                          # still refused: the other tool
                    self.log("tool switched", investor=inv["name"], tool=tool.endpoint,
                             to=other[0].endpoint, why=str(why))
                    return self.call(inv, other[0], other[1], source)
                self.log("call not made", investor=inv["name"], tool=tool.endpoint, why=str(why))
                return None
            self.raw_file(reply.key)
            return reply

    def raw_file(self, key):
        """Step 5 reads links from all the saved replies of this run, whoever they were asked for."""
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
            return together([])
        found = []
        for rec in people.recommendations(profile):
            p = self.person(inv, rec["name"], reply.key, rec["around"])
            p.update(type="recommendation", quote=rec["quote"], wrote=rec["wrote"])
            if links.LINK.search(rec["link"]):    # the reply's own link, kept as is
                p.update(link=rec["link"], link_from="recommendation")
            found.append(p)
        self.counted(HARVEST, reply, 1 + len(found), self.repeats(inv, found))
        searched = at_once([lambda e=e: self.entry_people(inv, e) for e in people.entries(profile)])
        return together([{"people": found, "replies": [], "pages": []}] + searched)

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
        # The full company filter found no one: try only the investor's own firm, then the name
        # alone; the given link still decides which result is the investor.
        word = (inv.get("firm") or "").split()[0].lower() if (inv.get("firm") or "").split() else ""
        firm_only = [c for c in companies if word and word in c.lower()]
        retries = ([firm_only] if firm_only and firm_only != companies else []) + ([None] if companies else [])
        for only in retries:
            if not reply or profile:
                break
            self.counted(HARVEST, reply, 0)
            body = {k: v for k, v in body.items() if k != "currentCompanies"}
            if only:
                body["currentCompanies"] = only
            reply = self.call(inv, HARVEST, {"body": body})
            profile = people.own_profile(reply.output, inv["linkedin"]) if reply else None
        if reply and not profile:
            self.counted(HARVEST, reply, 0)
        return profile, reply

    def entry_people(self, inv, entry):
        """The people behind one paper, patent, project or award: four searches at once."""
        title, name = no_quotes(entry["title"]), inv["name"]      # searches are never in quotes
        about = no_quotes(entry.get("about", ""))
        about = about if len(about) <= 200 else about[:200].rsplit(" ", 1)[0]
        question = AI_MODE_QUESTION.format(kind=ENTRY_WORD[entry["kind"]], title=title, name=name,
                                           about=" " + about if about else "")
        searches = [(GOOGLE, {"body": {"query": title + " " + name}}),
                    (AI_OVERVIEW, {"body": {"prompt": title + " " + name}}),
                    (AI_MODE, {"queryParams": {"q": question}}),
                    (DUCKDUCKGO, {"queryParams": {"q": title, "m": 20}})]
        finds = at_once([lambda s=s: self.search(inv, s[0], s[1], entry) for s in searches])
        pages = sorted({link for f in finds for link in f["pages"]})
        read = at_once([lambda link=link: self.search(inv, PAGE, {"body": {"url": link}}, entry)
                        for link in pages])
        for f in finds + read:
            f["pages"] = []                      # step 3 pages are read here, once
        return together(finds + read)

    def search(self, inv, tool, tool_input, entry=None):
        """One search or page read. Its find: the people code reads from the reply's author,
        inventor and team lists and "co-founded with"; the reply itself, whose full text goes
        to the name-review agents; and the links of its hits that name the investor."""
        reply = self.call(inv, tool, tool_input)
        if not reply:
            return together([])
        found = []
        for hit in people.listed_names(reply.output, inv["name"]):
            p = self.person(inv, hit["found"], reply.key, hit["around"])
            facts, why_not = self.facts(hit, entry)
            if facts:
                found.append(dict(p, domain=hit["domain"], **facts))
            else:
                self.drop(p, why_not)
        self.counted(tool, reply, len(found), self.repeats(inv, found))
        return {"people": found, "replies": [(reply.key, entry)],
                "pages": people.page_links(reply.output, inv["name"],
                                           entry["title"] if entry and tool != PAGE else "")
                         if tool != PAGE else []}

    def facts(self, hit, entry):
        """(what the outreach template for this source type needs, None), or (None, why) when
        the reply does not give it. Nothing is filled in from elsewhere."""
        if hit["field"] in ("subject", "award"):
            if not entry:
                return None, "a %s tie with no profile entry for the outreach template" % hit["field"]
            return {"type": "entry", "entry_kind": entry["kind"], "title": entry["title"],
                    "tie": hit["field"]}, None
        kind = SOURCE_TYPE[hit["field"]]
        if kind == "company":
            if not hit["company"]:
                return None, "the reply gives no company for the outreach template"
            return {"type": "company", "role": ROLE[hit["field"]], "company": hit["company"]}, None
        if entry and entry["kind"] != kind:
            return None, "a %s list that is not for a %s entry: no title for the template" % (
                hit["field"], kind)
        known = entry or {"title": "", "journal": "", "year": "", "number": ""}   # step 7: the agents give it
        return {"type": kind, "title": known["title"], "authors": hit["size"],
                "journal": known["journal"], "year": known["year"], "number": known["number"]}, None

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

    def review(self, inv, found, step):
        """Agents review the names code read for one investor and pull more names from the
        full replies; the user approves; the approved people join the investor. Returns the
        newly approved people."""
        group = merge(found["people"], inv["people"])
        pulled = self.agent_review(inv, group, found["replies"], step)
        group = merge([p for p in group if not p.get("deleted")] + pulled, inv["people"])
        approved = self.user_approval(inv, group)
        new = [p for p in group if id(p) in approved]
        inv["people"] += new
        with self.lock:
            self.approved += len(new)
        return new

    def agent_review(self, inv, group, replies, step):
        """A recommendation with its own link is kept as is; every other name code read goes
        to the agents, and so does the full text of every reply of steps 3 and 7. Returns the
        people the agents pulled from the replies themselves."""
        to_review = [p for p in group if p["link_from"] != "recommendation"]
        items = [{"id": "n%d" % i, "kind": "name", "investor": p["investor"],
                  "investor_linkedin": p["investor_linkedin"], "name_as_found": p["found_as"],
                  "source_type": p["type"], "title": p.get("title", ""), "reply_text": p["around"],
                  "reply_file": self.store.path(p["sources"][0])} for i, p in enumerate(to_review, 1)]
        texts = list(dict(reversed(replies)).items())
        full = [{"id": "f%d" % i, "kind": "reply", "investor": inv["name"],
                 "investor_linkedin": inv["linkedin"],
                 "entry": entry["title"] if entry else "", "reply_text": self.store.text(key),
                 "reply_file": self.store.path(key)} for i, (key, entry) in enumerate(texts, 1)]
        verdicts = self.tasks.ask(step, agents.NAME_REVIEW, items + full, agents.review_verdict,
                                  self.agents)
        for item, p in zip(items, to_review):
            verdict = verdicts[item["id"]]
            if verdict["verdict"] == "delete":
                p["deleted"] = True
                self.drop(p, "name review (agent): " + verdict["reason"])
            else:
                p.update(name=" ".join(verdict["name"].split()), tie_quote=verdict["quote"])
                if not self.authoring(p, verdict):
                    p["deleted"] = True
        pulled = []
        for item, (key, entry) in zip(full, texts):
            for said in verdicts[item["id"]]["names"]:
                p = self.person(inv, " ".join(said["name"].split()), key, said["quote"])
                hit = {"field": said["tie"], "company": said.get("company", "").strip(), "size": 0}
                facts, why_not = self.facts(hit, entry)
                if not facts:
                    self.drop(p, why_not)
                    continue
                p.update(facts, domain="", tie_quote=said["quote"], quote=said["quote"])
                if self.authoring(p, said):
                    pulled.append(p)
        return pulled

    def authoring(self, p, verdict):
        """A co-author or co-inventor takes the authoring the agent read in the reply: title,
        journal, year or number, and the person's part. With no title at all (step 7, and the
        agent gave none) the row is dropped: False."""
        if p["type"] not in ("paper", "patent"):
            return True
        for fact in agents.AUTHORING:
            if verdict.get(fact, "").strip():
                p[fact] = " ".join(verdict[fact].split())
        if not p["title"]:
            self.drop(p, "a co-%s with no title in the reply for the outreach template"
                      % ("author" if p["type"] == "paper" else "inventor"))
        return bool(p["title"])

    def user_approval(self, inv, listed):
        """The user approves or deletes one investor's names, and names the wealth and fame
        exclusions among them: the terminal is held over the two questions, so nothing else
        is asked between them. Returns the ids of the approved people."""
        if not listed:
            return set()
        lines = ["Names to approve for %s:" % inv["name"]]
        lines += ["%3d. %s, for %s (%s)" % (i, p["name"], p["investor"], p["type"])
                  for i, p in enumerate(listed, 1)]
        with self.terminal:
            deleted = self.numbers("\n".join(
                lines + ['Answer "approve", or "delete" and the numbers to delete (delete 2,5):']),
                "approve", "delete", len(listed))
            excluded = None if deleted is None else self.numbers(
                "Wealth and fame exclusions for %s (e.g. Sergey Brin, Paul Allen): which of these "
                'names do you exclude? Answer "none", or "exclude" and the numbers (exclude 3,8):'
                % inv["name"],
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

    def find_links(self, inv, found, replies_in):
        """Step 5 reads the replies of every investor, so it waits until they are all in: the
        step 2-3 replies ("profiled"), and after step 8 the step 7 replies too ("searched").
        Only step 5 waits, and only when a person has no link yet."""
        if any(not p["link"] for p in found):
            for other in self.investors:
                other[replies_in].wait()
        with self.lock:                                   # links the replies gave themselves
            inv["linked"] += sum(1 for p in found if p["link"])
            read = len(self.indexed)
        self.log("step 5 read saved replies", investor=inv["name"], replies=read)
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

    def searches_for(self, inv, step):
        """An agent writes what to search for the investor. Searches are never in quotes."""
        item = {"id": "i1", "investor": inv["name"], "firm": inv["firm"], "linkedin": inv["linkedin"]}
        verdicts = self.tasks.ask(step, agents.SEARCHES, [item], agents.searches_verdict)
        bare = [no_quotes(q) for q in verdicts["i1"]["searches"]]
        return [q for q in bare if q]

    def other_sources(self, inv, searches):
        """Step 7: the agent's searches on Google, AI Overview, AI Mode and DuckDuckGo, a
        YouTube search, the industry site searches, then a read of every page those web and
        industry hits link to when the hit names the investor."""
        name = no_quotes(inv["name"])
        calls = []
        for q in searches:
            calls += [(GOOGLE, {"body": {"query": q}}), (AI_OVERVIEW, {"body": {"prompt": q}}),
                      (AI_MODE, {"queryParams": {"q": q}}),
                      (DUCKDUCKGO, {"queryParams": {"q": q, "m": 20}})]
        for site in INDUSTRY_SITES:
            q = "site:%s %s" % (site, name)
            calls += [(DUCKDUCKGO, {"queryParams": {"q": q, "m": 20}}),
                      (GOOGLE, {"body": {"query": q}}), (AI_OVERVIEW, {"body": {"prompt": q}})]
        youtube = (YOUTUBE, {"queryParams": {"q": no_quotes(inv["name"] + " " + inv["firm"])}})
        finds = at_once([lambda c=c: self.search(inv, c[0], c[1]) for c in calls + [youtube]])
        pages = sorted({link for find in finds[:-1] for link in find["pages"]})   # not YouTube's
        read = at_once([lambda link=link: self.search(inv, PAGE, {"body": {"url": link}})
                        for link in pages])
        return together(finds + read)


REFUSED_TRIES = 3        # a call refused with HTTP 5xx is sent again up to 3 times


def switch_to(tool, tool_input):
    """The other tool for the same search when Monid keeps refusing one: DuckDuckGo -> Google,
    AI Mode -> AI Overview, a page read -> DataForSEO's page read. None for the rest."""
    if tool == DUCKDUCKGO:
        return GOOGLE, {"body": {"query": tool_input["queryParams"]["q"]}}
    if tool == AI_MODE:
        return AI_OVERVIEW, {"body": {"prompt": tool_input["queryParams"]["q"][:400]}}
    if tool == PAGE:
        return PAGE_2, {"body": {"url": tool_input["body"]["url"], "markdown_view": True}}
    return None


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
