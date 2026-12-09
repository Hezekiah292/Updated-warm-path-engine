"""Steps 1-11 end to end through the one command's run(), with a fake Monid and fake agents."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from openpyxl import load_workbook

from tests.fake import FakeAgents, FakeMonid, answers
from wpe3 import __main__ as cli
from wpe3 import engine as engine_module
from wpe3.monid import Tool, call_key

PAUL = {"name": "Paul Kudlow", "firm": "TrendMD", "linkedin": "https://www.linkedin.com/in/paulkudlow"}
BOB = {"name": "Bob Stone", "firm": "Stone Bio", "linkedin": "https://www.linkedin.com/in/bobstone"}
PROFILE, HARVEST = "/linkedin.profile", "/harvestapi/linkedin-profile-search-by-name"
GOOGLE, OVERVIEW, AI_MODE, DDG = "/serp/google", "/google.ai_overview_preview", "/google/ai-mode", "/duckduckgo/search"
APOLLO, SALES_NAV, PERSON = "/people/match", "/linkedin.search_leads", "/linkedin/person_profile"
YOUTUBE, PAGE = "/youtube/search", "/web/fetch"
YES = {"Wealth and fame": "none", "Sign?": "yes", "Names to approve": "approve", "stopped": "Approve",
       "final file": "yes"}
REVIEW = {"Paul Kudlow": ("delete", "the investor"), "Omega Funds": ("delete", "a firm, not a person"),
          "RS McIntyre": "Roger S. McIntyre"}
SEARCHES = {"Paul Kudlow": ["Paul Kudlow TrendMD", '"Paul Kudlow" co-founded']}
TORONTO = {"experience": [{"companyName": "University of Toronto"}]}


def anyapi_profile(first="Paul", last="Kudlow"):
    return {"data": {"firstName": first, "lastName": last, "currentPosition": [
        {"companyName": "TrendMD", "companyUrl": "https://www.linkedin.com/company/trendmd"}]}}


def full_profile(recommenders=("Marc Chodorow",), papers=("Paper X",), slug="paulkudlow"):
    return [{"linkedinUrl": "https://www.linkedin.com/in/" + slug, "firstName": "Paul", "lastName": "Kudlow",
             "receivedRecommendations": [
                 {"givenBy": name, "givenByLink": "https://www.linkedin.com/in/%s-1" % name.lower().replace(" ", "-"),
                  "description": "Paul is a great builder. He ships."} for name in recommenders],
             "publications": [{"title": t, "publishedAt": "Journal Y · Nov 7, 2019", "publishedDate": {"year": 2019}}
                              for t in papers]}]


def found_profile(first, last, company, slug):
    return [{"firstName": first, "lastName": last, "linkedinUrl": "https://www.linkedin.com/in/" + slug,
             "experience": [{"companyName": company}]}]


def routes():
    return [
        (PROFILE, "paulkudlow", anyapi_profile()),
        (HARVEST, '"firstName": "Paul"', full_profile()),
        (GOOGLE, "Paper X Paul Kudlow", {"results": [{
            "title": "Paper X", "authors": ["Paul Kudlow", "RS McIntyre", "Roger S. McIntyre", "Jane Doe", "Omega Funds"],
            "snippet": "Jane Doe, University of Toronto; Roger S. McIntyre, UHN"}]}),
        (HARVEST, '"firstName": "Jane"', found_profile("Jane", "Doe", "University of Toronto", "jane-doe-7")),
        (PERSON, "jane-doe-7", TORONTO),
        (SALES_NAV, "Roger S. McIntyre", [{"firstName": "Roger S.", "lastName": "McIntyre",
                                           "url": "https://www.linkedin.com/in/ACwAAB",
                                           "currentPositions": [{"companyName": "Nowhere Bio"}]}]),
        (DDG, "Paul Kudlow co-founded", {"organic_results": [{
            "snippet": "Paul Kudlow co-founded TrendMD with Alan Turing in 2014.",
            "link": "https://www.linkedin.com/in/alan-turing-99"}]}),
    ]


class SlowPaul(FakeMonid):
    """Paul's own profile call does not return until it is released (or 5 seconds pass)."""

    def __init__(self, routes, **more):
        super().__init__(routes, **more)
        self.release, self.returned = threading.Event(), []

    def send(self, provider, endpoint, tool_input, on_run=lambda run_id: None):
        reply = super().send(provider, endpoint, tool_input, on_run)
        if endpoint == PROFILE and "paulkudlow" in json.dumps(tool_input):
            self.release.wait(5)
            self.returned.append(1)
        return reply


def two_investors():
    return routes() + [(PROFILE, "bobstone", anyapi_profile("Bob", "Stone")),
                       (HARVEST, '"firstName": "Bob"', full_profile(("Ann Lee",), (), "bobstone"))]


class Run(unittest.TestCase):
    def setUp(self):
        self.out, self.calls, self.old = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
        self.investors = os.path.join(self.out, "investors.json")
        self.write([PAUL])
        self.said = []

    def write(self, rows):
        with open(self.investors, "w") as f:
            json.dump(rows, f)

    def run_engine(self, fake, ask=None, budget=10, bell=100, now=lambda: 0, agents=None, **more):
        self.ask = ask or answers(**YES)
        self.agents = agents or FakeAgents(REVIEW, SEARCHES)
        self.slept = []
        more.setdefault("fingerprint", lambda: "same code")
        return cli.run(self.investors, budget, bell, self.out, self.calls, ask=self.ask, monid=fake, now=now,
                       say=self.said.append, sleep=self.slept.append, old_calls=self.old, agents_hook=self.agents,
                       **more)

    def sheet(self, path, name="Warm paths"):
        return [list(r) for r in load_workbook(path)[name].iter_rows(values_only=True)][1:]

    def dropped(self, path):
        return {r[1]: r[2] for r in self.sheet(path, "Dropped")}

    def log(self):
        with open(os.path.join(self.out, "log.jsonl")) as f:
            return [json.loads(line) for line in f]

    def asked(self, word):
        return [q for q in self.ask.asked if word in q]

    # ---- the whole run -------------------------------------------------------------------

    def test_steps_1_to_11_end_to_end(self):
        fake = FakeMonid(routes(), rate_limited=[(HARVEST, '"firstName": "Roger"')])
        path = self.run_engine(fake, agents=FakeAgents(REVIEW, SEARCHES, check1={"Roger S. McIntyre": "no link"},
                                                       deep={"Roger S. McIntyre": ("DROP_ROW", "Roger S. McIntyre, UHN")}))
        rows = {r[2]: r for r in self.sheet(path)}
        self.assertEqual(set(rows), {"Marc Chodorow", "Jane Doe", "Alan Turing"})
        self.assertEqual(rows["Marc Chodorow"][3:], [
            "https://www.linkedin.com/in/marc-chodorow-1", "recommendation", "Paul is a great builder.",
            "I saw you wrote on Paul Kudlow's LinkedIn that Paul is a great builder.", "strong"])
        self.assertEqual(rows["Jane Doe"][3:], [
            "https://www.linkedin.com/in/jane-doe-7", "paper", "Co-authored 'Paper X' (Journal Y, 2019)",
            "I saw you co-authored 'Paper X' (Journal Y, 2019) with Paul Kudlow", "strong"])
        self.assertEqual(rows["Alan Turing"][3:], [
            "https://www.linkedin.com/in/alan-turing-99", "company", "Co-founder at TrendMD with Paul Kudlow",
            "I saw you co-founded TrendMD with Paul Kudlow", "strong"])
        self.assertEqual(self.dropped(path), {
            "Paul Kudlow": "name review (agent): the investor",
            "Omega Funds": "name review (agent): a firm, not a person",
            "Roger S. McIntyre": "final check (agents), check 1: no link; deep check DROP_ROW: Roger S. McIntyre, UHN"})

    def test_a_link_the_deep_check_removes_leaves_the_row_without_its_link(self):
        agents = FakeAgents(REVIEW, SEARCHES, check2={"Jane Doe": "the link is a namesake's"},
                            deep={"Jane Doe": ("REMOVE_LINK", "Jane Doe, University of Toronto")})
        path = self.run_engine(FakeMonid(routes()), agents=agents)
        self.assertEqual({r[2]: r[3] for r in self.sheet(path)}["Jane Doe"], None)
        self.assertNotIn("Jane Doe", self.dropped(path))
        self.assertIn("1 links removed by the deep check", self.asked("final file")[0])
        self.assertIn("0 calls sent again on your Resend", self.asked("final file")[0])

    def test_the_user_is_asked_only_for_spend_at_the_name_approvals_and_at_the_final_gate(self):
        self.run_engine(FakeMonid(routes()))
        kinds = [next(k for k in ("Sign?", "Names to approve", "Wealth and fame", "final file") if k in q)
                 for q in self.ask.asked]
        self.assertEqual(kinds, ["Sign?", "Names to approve", "Wealth and fame", "Names to approve",
                                 "Wealth and fame", "final file"])
        self.assertIn("Budget $10.00 is the cap", self.ask.asked[0])

    def test_step_2_inputs(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertIn((PROFILE, {"body": {"url": PAUL["linkedin"]}}), fake.sent)
        self.assertIn((HARVEST, {"body": {"profileScraperMode": "Full", "firstName": "Paul", "lastName": "Kudlow",
                                          "strictSearch": True, "maxItems": 5,
                                          "currentCompanies": ["https://www.linkedin.com/company/trendmd"]}}), fake.sent)

    def test_step_3_each_entry_goes_to_the_four_search_tools(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertIn((GOOGLE, {"body": {"query": "Paper X Paul Kudlow"}}), fake.sent)
        self.assertIn((OVERVIEW, {"body": {"prompt": "Paper X Paul Kudlow"}}), fake.sent)
        self.assertIn((DDG, {"queryParams": {"q": "Paper X", "m": 20}}), fake.sent)
        self.assertTrue(any(e == AI_MODE and "publication Paper X with Paul Kudlow" in i["queryParams"]["q"]
                            for e, i in fake.sent))

    def test_no_search_is_ever_put_in_quotes(self):
        quoted = [(PROFILE, "paulkudlow", anyapi_profile()),
                  (HARVEST, '"firstName": "Paul"', full_profile(papers=('The "Big" Paper',)))]
        fake = FakeMonid(quoted)
        self.run_engine(fake)
        searches = [json.dumps(i, ensure_ascii=False) for e, i in fake.sent
                    if e in (GOOGLE, OVERVIEW, AI_MODE, DDG, YOUTUBE)]
        self.assertEqual(len(searches), 4 + 8 + 45 + 1)      # the entry, the agent's, industry, YouTube
        for text in searches:
            self.assertNotIn('\\"', text)
        self.assertIn((DDG, {"queryParams": {"q": "The Big Paper", "m": 20}}), fake.sent)
        self.assertIn((GOOGLE, {"body": {"query": "Paul Kudlow co-founded"}}), fake.sent)

    def test_another_persons_profile_is_not_read(self):
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                          (HARVEST, '"firstName": "Paul"', full_profile(slug="paul-kudlow-999"))])
        self.assertEqual(self.sheet(self.run_engine(fake)), [])
        self.assertIn({"event": "no profile", "investor": "Paul Kudlow"}, self.log())
        self.assertIn("1 investors with no profile", self.ask.asked[-1])

    # ---- step 1 and spend ----------------------------------------------------------------

    def test_step_1_bad_rows_are_refused_and_never_called(self):
        self.write([PAUL, dict(PAUL, name="Dr. Bad Row", linkedin="https://www.linkedin.com/in/badrow")])
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertIn("Refused: Dr. Bad Row (name has a title or extra characters)", self.said)
        self.assertFalse(any("badrow" in json.dumps(i) for _, i in fake.sent))
        self.assertIn("1 investors, 1 refused", self.ask.asked[0])

    def test_nothing_is_called_until_the_budget_is_signed(self):
        fake = FakeMonid(routes())
        self.assertIsNone(self.run_engine(fake, ask=answers(**dict(YES, **{"Sign?": "no"}))))
        self.assertEqual(fake.sent, [])

    def test_final_gate_no_means_no_file(self):
        self.assertIsNone(self.run_engine(FakeMonid(routes()), ask=answers(**dict(YES, **{"final file": "no"}))))
        self.assertFalse(os.path.exists(os.path.join(self.out, "warm_paths.xlsx")))

    # ---- every investor on its own -------------------------------------------------------

    def test_a_slow_investor_does_not_hold_another_back(self):
        self.write([PAUL, BOB])
        fake, early = SlowPaul(two_investors()), []

        def ask(question):
            if "Names to approve for Bob Stone" in question:
                early.append(not fake.returned)              # asked while Paul's profile call is still out
                fake.release.set()
            return answers(**YES)(question)
        path = self.run_engine(fake, ask=ask)
        self.assertEqual(early, [True])                      # Bob's step 4, before Paul's step 2 is done
        self.assertEqual({r[2] for r in self.sheet(path) if r[0] == "Bob Stone"}, {"Ann Lee"})
        self.assertEqual(len([r for r in self.sheet(path) if r[0] == "Paul Kudlow"]), 4)

    def test_nothing_lands_between_an_investors_names_and_exclusions_questions(self):
        self.write([PAUL, BOB])
        fake, between, numbers = SlowPaul(two_investors()), [], engine_module.Engine.numbers

        def slow_numbers(engine, question, *rest):
            if "exclusions for Bob Stone" in question:
                time.sleep(0.3)                              # time for Paul to ask, if he could
            return numbers(engine, question, *rest)

        def ask(question):
            if "Names to approve for Bob Stone" in question:
                fake.release.set()                           # Paul goes on to his agent task and questions
            if "Wealth and fame exclusions for Bob Stone" in question:
                between.extend(self.ask_all.asked[2:])
            return self.ask_all(question)
        self.ask_all = answers(**YES)
        with mock.patch.object(engine_module.Engine, "numbers", slow_numbers):
            self.run_engine(fake, ask=ask)
        self.assertEqual(between, [])                        # after "Sign?" and Bob's names: nothing asked
        self.assertTrue(any("Wealth and fame exclusions for Paul Kudlow" in q for q in self.ask_all.asked))

    def test_an_open_question_holds_up_no_other_investors_lines_agents_or_steps(self):
        self.write([PAUL, BOB])
        fake, agents, started, open_question = SlowPaul(two_investors()), FakeAgents(REVIEW, SEARCHES), threading.Event(), []

        def hook(step, folder):
            agents(step, folder)
            if step == "step4_names_1":
                started.set()

        def ask(question):
            if "Names to approve for Bob Stone" in question:     # Bob's question stays open, unanswered,
                fake.release.set()                               # while Paul goes on to his agent task
                open_question.append((started.wait(5), [q for q in self.ask_all.asked if "Paul Kudlow:" in q]))
            return self.ask_all(question)
        self.ask_all = answers(**YES)
        path = self.run_engine(fake, ask=ask, agents=hook)
        self.assertEqual(open_question, [(True, [])])        # Paul's agents were started; his question waits its turn
        self.assertTrue(any("Agent task step4_names_1" in line for line in self.said))
        self.assertEqual(len([q for q in self.ask_all.asked if "Names to approve for Paul Kudlow:" in q]), 2)
        self.assertEqual(len([r for r in self.sheet(path) if r[0] == "Paul Kudlow"]), 4)

    def test_an_investors_error_is_logged_and_the_other_investors_finish(self):
        agents = FakeAgents(REVIEW, SEARCHES)

        def hook(step, folder):
            if step in ("step4_names_1", "step7_searches_2"):
                raise RuntimeError("no agents for " + step)
            agents(step, folder)
        self.write([PAUL, BOB, dict(BOB, name="Cy Young", linkedin="https://www.linkedin.com/in/cyyoung")])
        fake = FakeMonid(two_investors() + [(PROFILE, "cyyoung", anyapi_profile("Cy", "Young")),
                                            (HARVEST, '"firstName": "Cy"', full_profile(("Di Park",), (), "cyyoung"))])
        with self.assertRaises(RuntimeError):
            self.run_engine(fake, agents=hook)
        errors = {e["investor"]: e["error"] for e in self.log() if e["event"] == "investor stopped by an error"}
        self.assertEqual(errors, {"Paul Kudlow": "RuntimeError('no agents for step4_names_1')",
                                  "Bob Stone": "RuntimeError('no agents for step7_searches_2')"})
        self.assertIn("step8_names_3", agents.items)         # the third investor went through all its steps
        for investor, error in errors.items():               # and printed at once
            self.assertIn("investor %s stopped by an error: %s" % (investor, error), self.said)

    def test_the_agents_of_a_step_are_20_in_all_over_the_investors_running_at_once(self):
        many = routes()
        many[2] = (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "authors": ["Ada %d Byron" % n for n in range(30)]})
        batches = lambda: len([n for n in os.listdir(os.path.join(self.out, "agent_tasks", "step4_names_1"))
                               if not n.endswith(".verdict.json")])
        self.run_engine(FakeMonid(many))
        self.assertEqual(batches(), 20)                      # one investor: 20 agents
        self.out, self.calls = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.investors = os.path.join(self.out, "investors.json")
        self.write([PAUL, BOB, dict(BOB, name="Cy Young", linkedin="https://www.linkedin.com/in/cyyoung")])
        self.run_engine(FakeMonid(many))
        self.assertEqual(batches(), 6)                       # three investors: 20 // 3 each

    def test_step_5_waits_for_the_replies_of_every_investor(self):
        self.write([PAUL, BOB])
        with_link = routes()                                 # Ann's link sits in a step 3 reply of Paul's
        with_link[2] = (GOOGLE, "Paper X Paul Kudlow", [{"title": "Paper X", "authors": ["Jane Doe"]},
                                                        {"name": "Ann Lee", "linkedinUrl": "https://www.linkedin.com/in/ann-lee-5"}])
        bob = full_profile(("Ann Lee",), (), "bobstone")
        del bob[0]["receivedRecommendations"][0]["givenByLink"]
        fake = SlowPaul(with_link + [(PROFILE, "bobstone", anyapi_profile("Bob", "Stone")),
                                     (HARVEST, '"firstName": "Bob"', bob)])

        def ask(question):
            if "Names to approve for Bob Stone" in question and not fake.returned:
                threading.Timer(0.3, fake.release.set).start()   # Paul's replies come after Bob's approval
            return self.ask_all(question)
        self.ask_all = answers(**YES)
        path = self.run_engine(fake, ask=ask)
        self.assertEqual({r[2]: r[3] for r in self.sheet(path) if r[0] == "Bob Stone"},
                         {"Ann Lee": "https://www.linkedin.com/in/ann-lee-5"})
        self.assertFalse(any(e in (HARVEST, SALES_NAV, PERSON) and "Ann" in json.dumps(i) for e, i in fake.sent))
        read = next(e for e in self.log() if e["event"] == "step 5 read saved replies" and e["investor"] == "Bob Stone")
        self.assertEqual(read["replies"], 2 + 2 + 4)         # Bob's profile replies, Paul's, and Paul's entry searches

    def test_step_5_logs_how_many_saved_replies_it_read(self):
        self.run_engine(FakeMonid(routes()))
        read = [e for e in self.log() if e["event"] == "step 5 read saved replies"]
        self.assertEqual([e["investor"] for e in read], ["Paul Kudlow"] * 2)      # after step 4, after step 8
        self.assertEqual(read[0]["replies"], 2 + 4)          # the two profile replies and the entry's four searches
        self.assertGreater(read[1]["replies"], read[0]["replies"])

    def test_each_investor_has_its_own_agent_folders_and_its_own_approval_questions(self):
        self.write([PAUL, BOB])
        self.run_engine(FakeMonid(two_investors()))
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "agent_tasks")))[:6], [
            "step4_names_1", "step7_searches_1", "step7_searches_2", "step8_names_1", "step8_names_2", "step9_check1"])
        self.assertEqual({i["investor"] for i in self.agents.items["step4_names_1"] + self.agents.items["step8_names_1"]},
                         {"Paul Kudlow"})
        self.assertEqual({i["investor"] for i in self.agents.items["step8_names_2"]}, {"Bob Stone"})
        self.assertEqual(self.agents.items["step7_searches_2"],
                         [{"id": "i1", "investor": "Bob Stone", "firm": "Stone Bio", "linkedin": BOB["linkedin"]}])
        asked = self.ask.asked
        approvals = [n for n, q in enumerate(asked) if "Names to approve" in q]
        self.assertEqual(len(approvals), 3)                  # Paul's steps 4 and 8, Bob's step 4
        for n in approvals:                                  # one investor's names, then their exclusions
            investor = asked[n].splitlines()[0][len("Names to approve for "):-1]
            self.assertIn(investor, ("Paul Kudlow", "Bob Stone"))
            self.assertTrue(all(", for %s (" % investor in line for line in asked[n].splitlines()[1:-1]))
            self.assertIn("Wealth and fame exclusions for %s " % investor, asked[n + 1])


    def test_a_recommendations_own_link_is_kept_as_is_with_no_review_and_never_paid_for(self):
        profile = full_profile(recommenders=("Marc Chodorow", "Hing W."), papers=())
        profile[0]["receivedRecommendations"][0]["givenByLink"] = "https://www.linkedin.com/in/wardmediadesign"
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()), (HARVEST, '"firstName": "Paul"', profile)])
        rows = {r[2]: r[3] for r in self.sheet(self.run_engine(fake))}
        self.assertEqual(rows, {"Marc Chodorow": "https://www.linkedin.com/in/wardmediadesign",
                                "Hing W.": "https://www.linkedin.com/in/hing-w.-1"})
        self.assertFalse(any(e in (HARVEST, SALES_NAV, PERSON) and ("Marc" in json.dumps(i) or "Hing" in json.dumps(i))
                             for e, i in fake.sent))
        self.assertNotIn("step4_names_1", self.agents.items)               # nothing for the agents to review
        self.assertNotIn("FLAGGED", self.asked("Names to approve")[0])

    def test_a_recommendation_with_no_link_goes_to_the_name_review(self):
        profile = full_profile(papers=())
        del profile[0]["receivedRecommendations"][0]["givenByLink"]
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()), (HARVEST, '"firstName": "Paul"', profile)])
        self.run_engine(fake)
        self.assertEqual([i["name_as_found"] for i in self.agents.items["step4_names_1"]], ["Marc Chodorow"])

    # ---- B: the agents' name review, then the user ---------------------------------------

    def test_names_go_to_the_agents_with_their_reply_text_before_the_user_sees_them(self):
        self.run_engine(FakeMonid(routes()))
        items = {i["name_as_found"]: i for i in self.agents.items["step4_names_1"] if i["kind"] == "name"}
        self.assertEqual(set(items), {"Paul Kudlow", "RS McIntyre", "Roger S. McIntyre", "Jane Doe", "Omega Funds"})
        self.assertIn("University of Toronto", items["Jane Doe"]["reply_text"])
        self.assertTrue(os.path.exists(items["Jane Doe"]["reply_file"]))
        self.assertEqual((items["Jane Doe"]["investor"], items["Jane Doe"]["source_type"]), ("Paul Kudlow", "paper"))
        self.assertTrue(os.path.isdir(os.path.join(self.out, "agent_tasks", "step4_names_1")))
        first = self.asked("Names to approve")[0]
        self.assertTrue(first.startswith("Names to approve for Paul Kudlow:\n"))
        self.assertIn("Roger S. McIntyre, for Paul Kudlow (paper)", first)
        self.assertEqual(first.count("McIntyre"), 1)                     # expanded, and listed once
        for junk in ("Omega Funds", "RS McIntyre", ". Paul Kudlow,"):
            self.assertNotIn(junk, first)

    def test_code_applies_no_name_rules_of_its_own(self):
        odd = routes()
        odd[2] = (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "authors": ["sonali de Rycker", "Jordan Boston"]})
        self.run_engine(FakeMonid(odd), agents=FakeAgents({}, SEARCHES))
        first = self.asked("Names to approve")[0]
        self.assertIn("sonali de Rycker", first)
        self.assertIn("Jordan Boston", first)

    def test_names_the_user_deletes_do_not_go_on(self):
        def ask(question):
            if "Names to approve" in question and "Jane Doe" in question:
                number = next(line.split(".")[0].strip() for line in question.splitlines() if "Jane Doe" in line)
                return "delete " + number
            return next(a for word, a in YES.items() if word in question)
        fake = FakeMonid(routes())
        path = self.run_engine(fake, ask=ask)
        self.assertEqual({r[2] for r in self.sheet(path)}, {"Marc Chodorow", "Alan Turing", "Roger S. McIntyre"})
        self.assertFalse(any(e == HARVEST and i["body"]["firstName"] == "Jane" for e, i in fake.sent))
        self.assertEqual(self.dropped(path)["Jane Doe"], "deleted by the user at the name approval")

    def test_no_answer_at_the_name_approval_means_nothing_is_approved(self):
        fake = FakeMonid(routes())
        path = self.run_engine(fake, ask=answers(**dict(YES, **{"Names to approve": ""})))
        self.assertEqual(self.sheet(path), [])
        self.assertEqual(fake.count(SALES_NAV), 0)
        self.assertEqual(self.dropped(path)["Jane Doe"], "not approved: no answer from the user")

    # ---- G: wealth and fame --------------------------------------------------------------

    def test_the_user_is_asked_for_wealth_and_fame_exclusions_at_the_name_approval(self):
        def ask(question):
            said.append(question)
            if "Wealth and fame" in question:
                return "exclude 1" if len(excluded) == 1 and not asked.append(1) and len(asked) == 1 else "none"
            if "Names to approve" in question and not excluded:
                excluded.append(question.splitlines()[1])
            return next(a for word, a in YES.items() if word in question)
        excluded, asked, said = [], [], []
        fake = FakeMonid(routes())
        path = self.run_engine(fake, ask=ask)
        name = excluded[0].split(". ", 1)[1].split(",")[0]
        self.assertEqual(self.dropped(path)[name], "excluded by the user for wealth or fame")
        self.assertNotIn(name, {r[2] for r in self.sheet(path)})
        self.assertIn("Sergey Brin, Paul Allen", next(q for q in said if "Wealth and fame" in q))

    # ---- steps 5 and 6, H and I ----------------------------------------------------------

    def test_step_5_a_link_from_the_raw_files_is_free(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertFalse(any(e in (HARVEST, PERSON) and "Alan" in json.dumps(i) for e, i in fake.sent))

    def test_step_5_reads_links_from_all_saved_replies_of_this_run_whoever_they_were_asked_for(self):
        other = routes()
        other[3] = (HARVEST, '"firstName": "Jane"', found_profile("Jane", "Doe", "University of Toronto", "jane-doe-7")
                    + [{"name": "Alan Turing", "linkedinUrl": "https://www.linkedin.com/in/alan-turing-99"}])
        other[6] = (DDG, "Paul Kudlow co-founded", {"organic_results": [{
            "snippet": "Paul Kudlow co-founded TrendMD with Alan Turing in 2014."}]})
        fake = FakeMonid(other)
        path = self.run_engine(fake)                         # Alan's link sits in the reply asked for Jane
        self.assertEqual({r[2]: r[3] for r in self.sheet(path)}["Alan Turing"], "https://www.linkedin.com/in/alan-turing-99")
        self.assertFalse(any(e in (HARVEST, SALES_NAV, PERSON) and "Alan" in json.dumps(i) for e, i in fake.sent))

    def test_step_6_order_is_harvestapi_then_sales_navigator_and_apollo_only_with_a_domain(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertEqual([e for e, i in fake.sent if "Roger" in json.dumps(i)], [HARVEST, SALES_NAV])
        self.assertIn((HARVEST, {"body": {"profileScraperMode": "Full", "firstName": "Roger", "lastName": "McIntyre",
                                          "strictSearch": True, "maxItems": 5}}), fake.sent)
        self.assertIn((SALES_NAV, {"body": {"query": "Roger S. McIntyre"}}), fake.sent)
        self.assertEqual(fake.count(APOLLO), 0)

    def with_domain(self):
        changed = routes()
        changed[2] = (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "authors": [{"name": "Ann Lee", "domain": "lee.bio"}]})
        return changed

    def test_step_6_apollo_is_called_when_the_domain_is_known(self):
        fake = FakeMonid(self.with_domain())
        self.run_engine(fake)
        self.assertEqual([e for e, i in fake.sent if "Ann" in json.dumps(i)], [HARVEST, APOLLO, SALES_NAV])
        self.assertIn((APOLLO, {"queryParams": {"name": "Ann Lee", "domain": "lee.bio"}}), fake.sent)

    def test_price_never_decides_the_order_of_calls(self):
        cheap_last = Tool("anyapi", "/linkedin.search_leads", 0.00001)
        dear_first = Tool("apify", "/harvestapi/linkedin-profile-search-by-name", 9.0)
        with mock.patch.object(engine_module, "SALES_NAVIGATOR", cheap_last), \
                mock.patch.object(engine_module, "HARVEST", dear_first):
            fake = FakeMonid(self.with_domain())
            self.run_engine(fake, budget=1000)
        self.assertEqual([e for e, i in fake.sent if "Ann" in json.dumps(i)], [HARVEST, APOLLO, SALES_NAV])

    def test_step_6_a_found_link_stops_before_the_later_tools(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertEqual([e for e, i in fake.sent if "Jane" in json.dumps(i) or "jane" in json.dumps(i)], [HARVEST, PERSON])

    def test_step_6_on_a_rate_limit_the_person_moves_on_to_the_next_tool(self):
        on_next_tool = routes() + [(SALES_NAV, "Jane Doe", found_profile("Jane", "Doe", "University of Toronto", "jane-doe-7"))]
        fake = FakeMonid(on_next_tool, rate_limited=[(HARVEST, '"firstName": "Jane"')])
        rows = {r[2]: r[3] for r in self.sheet(self.run_engine(fake))}
        self.assertEqual(rows["Jane Doe"], "https://www.linkedin.com/in/jane-doe-7")
        self.assertEqual([e for e, i in fake.sent if "Jane" in json.dumps(i)], [HARVEST, SALES_NAV])

    def test_a_step_6_link_is_checked_with_everyinfra_person_profile(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertIn((PERSON, {"body": {"username": "https://www.linkedin.com/in/jane-doe-7"}}), fake.sent)
        self.assertEqual(fake.count(PERSON), 1)              # only step 6 links are checked

    def test_a_namesake_found_by_the_check_loses_the_link(self):
        namesake = [r for r in routes() if r[0] != PERSON] + [
            (PERSON, "jane-doe-7", {"experience": [{"companyName": "Acme Plumbing"}], "industry": "Construction"})]
        fake = FakeMonid(namesake)
        path = self.run_engine(fake)
        self.assertFalse({r[2]: r[3] for r in self.sheet(path)}["Jane Doe"])       # no link any more
        self.assertTrue(any(e["event"] == "link removed: a namesake" for e in self.log()))
        self.assertEqual([e for e, i in fake.sent if "Jane" in json.dumps(i) or "jane" in json.dumps(i)],
                         [HARVEST, PERSON, SALES_NAV])       # on to the next tool

    def test_a_link_that_could_not_be_checked_does_not_count(self):
        fake = FakeMonid(routes(), rate_limited=[(PERSON, "jane-doe-7")])
        path = self.run_engine(fake, agents=FakeAgents(REVIEW, SEARCHES, check2={"Jane Doe": "no link"}))
        self.assertNotIn("Jane Doe", {r[2] for r in self.sheet(path)})
        self.assertEqual(self.dropped(path)["Jane Doe"],
                         "final check (agents), check 2: no link; deep check DROP_ROW: Paul Kudlow; step 6 found a "
                         "link but it could not be checked, so it does not count")

    def test_step_6_stops_at_30_linked(self):
        recommenders = ["%s%sla %s%srton" % (a, b, a, b) for a in "BDFGHK" for b in "aeiou"]    # 30 with their links
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                          (HARVEST, '"firstName": "Paul"', full_profile(recommenders)),
                          (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "authors": ["Jane Doe", "John Roe"]})])
        path = self.run_engine(fake)
        self.assertEqual(len([r for r in self.sheet(path) if r[3]]), 30)
        self.assertFalse(any(e in (HARVEST, SALES_NAV) and "Jane" in json.dumps(i) for e, i in fake.sent))
        self.assertTrue(any(e["event"] == "link-finding stopped at 30 linked" for e in self.log()))

    # ---- C and step 7 --------------------------------------------------------------------

    def other_source_calls(self, fake):
        return [(e, i) for e, i in fake.sent if "Paul Kudlow TrendMD" in json.dumps(i)
                or "Paul Kudlow co-founded" in json.dumps(i)]

    def test_step_7_an_agent_writes_the_searches_and_the_four_tools_run_them(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertEqual(self.agents.items["step7_searches_1"],
                         [{"id": "i1", "investor": "Paul Kudlow", "firm": "TrendMD", "linkedin": PAUL["linkedin"]}])
        self.assertEqual(sorted(e for e, _ in self.other_source_calls(fake)),
                         sorted([GOOGLE, OVERVIEW, AI_MODE, DDG] * 2 + [YOUTUBE]))
        self.assertIn("step8_names_1", self.agents.items)      # their names are reviewed by agents too

    def test_step_7_also_runs_youtube_and_the_industry_site_searches(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertIn((YOUTUBE, {"queryParams": {"q": "Paul Kudlow TrendMD"}}), fake.sent)
        for site in engine_module.INDUSTRY_SITES:
            q = "site:%s Paul Kudlow" % site
            self.assertIn((DDG, {"queryParams": {"q": q, "m": 20}}), fake.sent)
            self.assertIn((GOOGLE, {"body": {"query": q}}), fake.sent)
            self.assertIn((OVERVIEW, {"body": {"prompt": q}}), fake.sent)
        self.assertEqual(len(engine_module.INDUSTRY_SITES), 15)
        self.assertFalse(any(e == AI_MODE and "site:" in json.dumps(i) for e, i in fake.sent))

    def page_routes(self):
        return routes() + [
            (GOOGLE, "site:techcrunch.com Paul Kudlow", {"results": [
                {"title": "Paul Kudlow raises a round", "link": "https://techcrunch.com/kudlow"},
                {"title": "Somebody else raises a round", "link": "https://techcrunch.com/other"}]}),
            (YOUTUBE, "Paul Kudlow", {"videos": [{"title": "Paul Kudlow talks", "url": "https://youtube.com/watch?v=1"}]}),
            (PAGE, "techcrunch.com/kudlow", {"text": "Paul Kudlow co-founded TrendMD with Grace Hopper in 2014."})]

    def test_step_7_reads_the_page_of_every_web_or_industry_hit_that_names_the_investor(self):
        fake = FakeMonid(self.page_routes())
        path = self.run_engine(fake)
        self.assertEqual(sorted(i["body"]["url"] for e, i in fake.sent if e == PAGE),      # not the other hit,
                         ["https://techcrunch.com/kudlow", "https://www.linkedin.com/in/alan-turing-99"])   # not YouTube's
        self.assertIn("Grace Hopper", {r[2] for r in self.sheet(path)})       # a name read from the page

    # ---- R: the agents pull names from the full replies themselves -----------------------

    def test_the_full_text_of_every_step_3_and_step_7_reply_goes_to_the_name_review_agents(self):
        fake = FakeMonid(self.page_routes())
        self.run_engine(fake)
        step4 = [i for i in self.agents.items["step4_names_1"] if i["kind"] == "reply"]
        self.assertEqual(len(step4), 4)                      # the entry's four searches
        google = next(i for i in step4 if "Jane Doe" in i["reply_text"])
        self.assertEqual((google["investor"], google["entry"]), ("Paul Kudlow", "Paper X"))
        with open(google["reply_file"]) as f:
            self.assertEqual(json.loads(google["reply_text"]), json.load(f)["reply"]["output"])
        step8 = [i for i in self.agents.items["step8_names_1"] if i["kind"] == "reply"]
        self.assertEqual(len(step8), 8 + 45 + 1 + 2)         # the agent's, industry, YouTube, the two page reads
        self.assertTrue(any("Grace Hopper" in i["reply_text"] for i in step8))

    def test_a_name_an_agent_pulls_from_a_reply_with_its_quote_goes_to_the_user_and_the_sheet(self):
        pulled = {"University of Toronto": [
                      {"name": "Jane Doe", "quote": "Jane Doe, University of Toronto", "tie": "author"},
                      {"name": "Omega Funds", "quote": "Omega Funds", "tie": "team"}],
                  "in 2014": [{"name": "Alan Turing", "quote": "co-founded TrendMD with Alan Turing", "tie": "cofounder",
                               "company": "TrendMD"}]}
        bare = routes()
        bare[2] = (GOOGLE, "Paper X Paul Kudlow", {"results": [{
            "title": "Paper X", "snippet": "Jane Doe, University of Toronto; Omega Funds"}]})   # no structured list
        path = self.run_engine(FakeMonid(bare), agents=FakeAgents(REVIEW, SEARCHES, pulled=pulled))
        self.assertIn("Jane Doe, for Paul Kudlow (paper)", self.asked("Names to approve")[0])
        rows = {r[2]: r for r in self.sheet(path)}
        self.assertEqual(rows["Jane Doe"][3:], ["https://www.linkedin.com/in/jane-doe-7", "paper",
                                                "Co-authored 'Paper X' (Journal Y, 2019)",
                                                "I saw you co-authored 'Paper X' (Journal Y, 2019) with Paul Kudlow", "strong"])
        self.assertEqual(len([r for r in self.sheet(path) if r[2] == "Alan Turing"]), 1)   # code read him too: one row
        self.assertEqual(self.dropped(path)["Omega Funds"], "the reply gives no company for the outreach template")

    # ---- S and T: the agents go deep on the authoring ------------------------------------

    def test_the_agents_authoring_facts_go_to_the_row_and_a_co_author_is_always_strong(self):
        deep = routes()
        deep[2] = (GOOGLE, "Paper X Paul Kudlow", {"results": [{
            "title": "Paper X: the full title", "authors": ["Paul Kudlow", "Jane Doe"] + ["Author %d" % n for n in range(9)],
            "snippet": "The Lancet, 2020. Jane Doe, University of Toronto, corresponding author"}]})
        facts = {"title": "Paper X: the full title", "journal": "The Lancet", "year": "2020", "part": "corresponding author"}
        self.run_engine(FakeMonid(deep), agents=FakeAgents(REVIEW, SEARCHES, authoring={"Jane Doe": facts}))
        item = next(i for i in self.agents.items["step4_names_1"] if i.get("name_as_found") == "Jane Doe")
        self.assertEqual((item["source_type"], item["title"]), ("paper", "Paper X"))
        path = os.path.join(self.out, "warm_paths.xlsx")
        self.assertEqual({r[2]: r for r in self.sheet(path)}["Jane Doe"][5:], [
            "Co-authored 'Paper X: the full title' (The Lancet, 2020), corresponding author",
            "I saw you co-authored 'Paper X: the full title' (The Lancet, 2020) with Paul Kudlow", "strong"])

    def step_7_lists(self):
        return routes() + [(GOOGLE, "site:pubmed.ncbi.nlm.nih.gov Paul Kudlow", {"results": [{
            "title": "Paper Z", "authors": ["Ada Byron", "Max Born"], "inventors": ["Bo Chen"],
            "snippet": "Paper Z. Nature, 2021. Patent US123 for the method. Lise Meitner was co-first author."}]})]

    def test_step_7_co_authors_and_co_inventors_are_kept_when_the_agents_give_the_title(self):
        authoring = {"Ada Byron": {"title": "Paper Z", "journal": "Nature", "year": "2021"},
                     "Bo Chen": {"title": "the method", "number": "US123"}}
        pulled = {"Lise Meitner": [{"name": "Lise Meitner", "quote": "Lise Meitner was co-first author", "tie": "author",
                                    "title": "Paper Z", "journal": "Nature", "year": "2021", "part": "co-first author"},
                                   {"name": "Patent US", "quote": "Patent US123", "tie": "inventor"}]}
        path = self.run_engine(FakeMonid(self.step_7_lists()),
                               agents=FakeAgents(REVIEW, SEARCHES, authoring=authoring, pulled=pulled))
        rows = {r[2]: r[4:] for r in self.sheet(path)}
        opener = "I saw you co-authored 'Paper Z' (Nature, 2021) with Paul Kudlow"
        self.assertEqual(rows["Ada Byron"], ["paper", "Co-authored 'Paper Z' (Nature, 2021)", opener, "strong"])
        self.assertEqual(rows["Lise Meitner"], ["paper", "Co-authored 'Paper Z' (Nature, 2021), co-first author",
                                                opener, "strong"])       # her part, as the reply says it
        self.assertEqual(rows["Bo Chen"], ["patent", "Co-inventor on 'the method' (US123)",
                                           "I saw you are a co-inventor on 'the method' (US123) with Paul Kudlow", "medium"])
        dropped = self.dropped(path)                         # no title from the agents: dropped, as before
        self.assertEqual(dropped["Max Born"], "a co-author with no title in the reply for the outreach template")
        self.assertEqual(dropped["Patent US"], "a co-inventor with no title in the reply for the outreach template")

    def test_an_authoring_fact_that_is_not_in_the_reply_makes_the_verdict_incomplete(self):
        from wpe3 import agents
        item = {"id": "n1", "kind": "name", "name_as_found": "Jane Doe", "reply_file": "none",
                "reply_text": "Paper Z. Nature, 2021. Jane Doe, corresponding author"}
        keep = {"verdict": "keep", "name": "Jane Doe", "quote": "Jane Doe, corresponding author", "title": "Paper Z",
                "journal": "Nature", "year": "2021", "part": "corresponding author"}
        self.assertTrue(agents.review_verdict(keep, item))
        for fact, guess in (("title", "Paper Q"), ("journal", "Science"), ("year", "2019"), ("part", "co-first author"),
                            ("number", "US9"), ("year", 2021)):
            self.assertFalse(agents.review_verdict(dict(keep, **{fact: guess}), item), fact)
        full = dict(item, kind="reply")
        name = {"name": "Jane Doe", "quote": "Jane Doe, corresponding author", "tie": "author", "title": "Paper Z"}
        self.assertTrue(agents.review_verdict({"names": [name]}, full))
        self.assertFalse(agents.review_verdict({"names": [dict(name, title="Paper Q")]}, full))

    def test_step_7_runs_at_exactly_9_and_is_skipped_at_10(self):
        for count, expected in ((9, 9), (10, 0)):
            self.calls = tempfile.mkdtemp()
            self.out = tempfile.mkdtemp()
            recommenders = ["%sala %sarton" % (c, c) for c in "BDFGHKLMNP"[:count]]
            fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                              (HARVEST, '"firstName": "Paul"', full_profile(recommenders, papers=()))])
            self.run_engine(fake)
            self.assertEqual(len(self.other_source_calls(fake)), expected, count)
            self.assertEqual("step7_searches_1" in self.agents.items, count == 9)

    def test_a_list_the_template_cannot_use_is_on_the_dropped_sheet(self):
        other = routes()
        other[2] = (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "inventors": ["Bo Chen"], "team": ["Cy Young"]})
        dropped = self.dropped(self.run_engine(FakeMonid(other)))
        self.assertEqual(dropped["Bo Chen"], "a inventor list that is not for a patent entry: no title for the template")
        self.assertEqual(dropped["Cy Young"], "the reply gives no company for the outreach template")

    # ---- D, E and the run rules ----------------------------------------------------------

    def test_saved_replies_are_reused_under_a_new_out_folder_and_nothing_is_paid_twice(self):
        self.run_engine(FakeMonid(routes(), charges={HARVEST: 0.04}))
        self.out = tempfile.mkdtemp()                        # a new --out, the same --calls
        second = FakeMonid(routes(), charges={HARVEST: 0.04})
        self.assertEqual(len(self.sheet(self.run_engine(second))), 4)
        self.assertEqual(second.sent, [])
        self.assertIn("Spent $0.00 of $10.00", self.ask.asked[-1])
        self.assertNotIn("Saved replies: 0 in", self.ask.asked[0])

    def test_replies_saved_by_the_8_dec_runs_are_reused(self):
        os.mkdir(os.path.join(self.old, "replies"))
        with open(os.path.join(self.old, "ledger.jsonl"), "w") as f:
            f.write(json.dumps({"ev": "asked", "key": "k1", "tool": "anyapi:/linkedin.profile",
                                "input": {"body": {"url": PAUL["linkedin"]}}}) + "\n")
            f.write(json.dumps({"ev": "answered", "key": "k1", "reply": "replies/k1.r.json", "status": "COMPLETED"}) + "\n")
        with open(os.path.join(self.old, "replies", "k1.r.json"), "w") as f:
            json.dump({"status": "COMPLETED", "output": anyapi_profile()}, f)
        fake = FakeMonid(routes())
        self.assertEqual(len(self.sheet(self.run_engine(fake))), 4)
        self.assertEqual(fake.count(PROFILE), 0)
        self.assertIn("1 from the 8 Dec runs", self.ask.asked[0])

    def test_a_rate_limited_source_call_waits_what_monid_names_and_is_sent_again(self):
        fake = FakeMonid(routes(), limited_once=[(PROFILE, "paulkudlow", 5), (PROFILE, "paulkudlow", 7)])
        path = self.run_engine(fake)
        self.assertEqual((fake.count(PROFILE), self.slept), (3, [5, 7]))
        self.assertEqual(len(self.sheet(path)), 4)

    def test_a_rate_limit_wait_past_the_bell_is_not_waited(self):
        fake = FakeMonid(routes(), limited_once=[(PROFILE, "paulkudlow", 39166)])
        self.run_engine(fake, bell=100)
        self.assertEqual((fake.count(PROFILE), self.slept), (1, []))

    def test_after_the_bell_no_new_calls(self):
        fake = FakeMonid(routes())
        path = self.run_engine(fake, bell=100, now=lambda: 100)
        self.assertEqual((fake.sent, self.sheet(path)), ([], []))

    def test_budget_reached_means_no_more_paid_calls(self):
        fake = FakeMonid(routes(), charges={PROFILE: 1.0})
        self.run_engine(fake, budget=1)
        self.assertEqual([e for e, _ in fake.sent], [PROFILE])
        self.assertIn("Spent $1.00 of $1.00 (overspend of $5 or less: TRUE)", self.ask.asked[-1])

    def test_call_type_stop_asks_and_approve_lets_the_tool_continue(self):
        papers = ["Paper %d" % n for n in range(25)]
        make = lambda: FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                                  (HARVEST, '"firstName": "Paul"', full_profile((), papers))])
        approved = make()
        self.run_engine(approved)
        self.assertEqual(len(self.asked("stopped")), 4)                           # each search tool, once
        self.assertTrue(all("calls with 0 names" in q for q in self.asked("stopped")))
        self.assertEqual(approved.count(GOOGLE), 25 + 2 + 15)                     # count reset: every call goes out

        self.calls, self.out = tempfile.mkdtemp(), tempfile.mkdtemp()
        fake = make()
        self.run_engine(fake, ask=answers(**dict(YES, stopped="no")))
        self.assertEqual(len(self.asked("stopped")), 4)
        self.assertLess(fake.count(GOOGLE), 25 + 2 + 15)                               # stays stopped: step 7 not sent

    # ---- F: a code change during the run -------------------------------------------------

    def changing_code(self):
        looks = []

        def fingerprint():
            looks.append(1)
            return "code at start" if len(looks) < 3 else "changed code"
        return fingerprint

    def test_a_mid_run_code_change_is_applied_only_after_the_user_types_approve(self):
        restarts = []
        ask = answers(**dict({"code changed": "Approve"}, **YES))
        self.run_engine(FakeMonid(routes()), ask=ask, fingerprint=self.changing_code(),
                        restart=lambda: restarts.append(1))
        question = self.asked("code changed")[0]
        self.assertEqual(len(restarts), 1)
        for lost in ("Lost: the budget signature", "spend count ($0.00 spent", "names approved", "call-type stop counts",
                     "no call is in flight", "every saved reply and agent verdict file is kept"):
            self.assertIn(lost, question)

    def test_an_approved_code_change_restarts_the_whole_run(self):
        fake, asks, before = FakeMonid(routes(), charges={GOOGLE: 0.5}), [], []

        def again():
            asks.append(answers(**YES))
            before.append(len(fake.sent))
            raise SystemExit(self.run_engine(fake, ask=asks[-1]))     # as the real restart: the command anew
        first = answers(**dict({"code changed": "Approve"}, **YES))
        with self.assertRaises(SystemExit) as done:
            self.run_engine(fake, ask=first, fingerprint=self.changing_code(), restart=again)
        self.assertIn("restarts the whole run on the new code: the budget is signed again, the spend counts from $0 "
                      "and the saved replies are reused", next(q for q in first.asked if "code changed" in q))
        self.assertEqual(len([q for q in asks[0].asked if "Sign?" in q]), 1)      # the budget is signed again
        sent = [json.dumps(c, sort_keys=True) for c in fake.sent]
        self.assertEqual(len(sent), len(set(sent)))                               # saved replies reused: none paid twice
        self.assertGreater(sum(1 for e, i in fake.sent[:before[0]] if e == GOOGLE), 0)   # spent before the restart
        self.assertIn("Spent $%.2f of" % (sum(1 for e, i in fake.sent[before[0]:] if e == GOOGLE) * 0.5),
                      asks[0].asked[-1])                                           # the spend counts from $0
        self.assertEqual(len(self.sheet(done.exception.code)), 4)

    def test_the_code_change_question_shows_the_other_investors_calls_in_flight(self):
        self.write([PAUL, BOB])
        fake, looks = SlowPaul(two_investors()), []

        def ask(question):
            if "code changed" in question:
                fake.release.set()
            return self.ask_all(question)
        self.ask_all = answers(**dict({"code changed": "later"}, **YES))
        self.run_engine(fake, ask=ask, restart=lambda: self.fail("restarted"),
                        fingerprint=lambda: "changed code" if looks.append(1) or len(looks) > 1 else "code at start")
        asked = [q for q in self.ask_all.asked if "code changed" in q]
        self.assertEqual(len(asked), 1)                      # asked once, whoever looks
        self.assertIn("Not lost: the 1 calls in flight (after the restart Monid is asked for each one's reply by "
                      "its run id", asked[0])                # Paul's profile call, out while Bob is between steps

    def test_what_would_be_lost_is_shown_again_when_it_changed_before_the_restart(self):
        self.write([PAUL, BOB])
        fake, looks, restarts = SlowPaul(two_investors(), charges={PROFILE: 0.5}), [], []

        def ask(question):
            if "code changed" in question and not fake.returned:
                fake.release.set()                           # while the user answers, Paul's call returns
                for _ in range(500):
                    if os.path.exists(pauls_reply):
                        break
                    time.sleep(0.01)
            return self.ask_all(question)
        self.ask_all = answers(**dict({"code changed": "Approve"}, **YES))
        pauls_reply = os.path.join(self.calls, call_key(engine_module.PROFILE, {"body": {"url": PAUL["linkedin"]}}) + ".json")
        self.run_engine(fake, ask=ask, restart=lambda: restarts.append(self.ask_all.asked[-1]),
                        fingerprint=lambda: "changed code" if looks.append(1) or len(looks) > 1 else "code at start")
        asked = [q for q in self.ask_all.asked if "code changed" in q]
        self.assertIn("($0.50 spent)", asked[0])             # Bob's profile call; Paul's is out
        self.assertIn("the 1 calls in flight", asked[0])
        self.assertGreater(len(asked), 1)                    # not restarted on what was shown before
        self.assertIn("($1.00 spent)", asked[1])
        self.assertEqual(len(restarts), 1)
        self.assertEqual(restarts[0], asked[-1])             # restarted on the last thing shown, unchanged

    def test_any_other_answer_keeps_the_code_frozen_and_is_asked_once(self):
        restarts = []
        ask = answers(**dict({"code changed": "approve it later"}, **YES))
        path = self.run_engine(FakeMonid(routes()), ask=ask, fingerprint=self.changing_code(),
                               restart=lambda: restarts.append(1))
        self.assertEqual((restarts, len(self.asked("code changed"))), ([], 1))
        self.assertEqual(len(self.sheet(path)), 4)

    def test_unchanged_code_asks_nothing(self):
        self.run_engine(FakeMonid(routes()))
        self.assertEqual(self.asked("code changed"), [])

    def test_the_code_fingerprint_follows_the_files_on_disk(self):
        self.assertEqual(cli.code_fingerprint(), cli.code_fingerprint())
        self.assertEqual(len(cli.code_fingerprint()), 64)

    # ---- the command line ----------------------------------------------------------------

    def test_the_command_line(self):
        with self.assertRaises(SystemExit):
            cli.main(["run", "--investors", self.investors, "--budget", "5", "--bell", "2026-12-08T16:00:00",
                      "--out", self.out, "--calls", self.calls])          # a bell with no time zone
        with self.assertRaises(SystemExit):
            cli.main(["run", "--investors", self.investors, "--budget", "5", "--bell", "2026-12-08T16:00:00+00:00",
                      "--out", self.out])                                 # no folder of saved replies
        self.assertEqual(cli.bell_time("2026-12-08T16:00:00+00:00"), cli.bell_time("2026-12-08T17:00:00+01:00"))


if __name__ == "__main__":
    unittest.main()
