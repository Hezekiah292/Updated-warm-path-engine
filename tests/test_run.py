"""Steps 1-11 end to end through the one command's run(), with a fake Monid."""
import json
import os
import tempfile
import unittest

from openpyxl import load_workbook

from tests.fake import FakeMonid, answers
from wpe3 import __main__ as cli

PAUL = {"name": "Paul Kudlow", "firm": "TrendMD", "linkedin": "https://www.linkedin.com/in/paulkudlow"}
PROFILE, HARVEST = "/linkedin.profile", "/harvestapi/linkedin-profile-search-by-name"
GOOGLE, OVERVIEW, AI_MODE, DDG = "/serp/google", "/google.ai_overview_preview", "/google/ai-mode", "/duckduckgo/search"
APOLLO, SALES_NAV = "/people/match", "/linkedin.search_leads"


STEP_7 = "{name} {firm}; {name} co-founded"
YES = {"Step 7": STEP_7, "Sign?": "yes", "Names for": "approve", "stopped": "Approve", "final file": "yes"}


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
        (SALES_NAV, "Roger S. McIntyre", [{"firstName": "Roger S.", "lastName": "McIntyre",
                                           "url": "https://www.linkedin.com/in/ACwAAB",
                                           "currentPositions": [{"companyName": "Nowhere Bio"}]}]),
        (DDG, "Paul Kudlow co-founded", {"organic_results": [{
            "snippet": "Paul Kudlow co-founded TrendMD with Alan Turing in 2014.",
            "link": "https://www.linkedin.com/in/alan-turing-99"}]}),
    ]


class Run(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.calls = tempfile.mkdtemp()
        self.investors = os.path.join(self.out, "investors.json")
        self.write([PAUL])
        self.said = []

    def write(self, rows):
        with open(self.investors, "w") as f:
            json.dump(rows, f)

    def run_engine(self, fake, ask=None, budget=10, bell=100, now=lambda: 0):
        self.ask = ask or answers(**YES)
        self.slept = []
        return cli.run(self.investors, budget, bell, self.out, self.calls, ask=self.ask, transport=fake, now=now,
                       say=self.said.append, sleep=self.slept.append)

    def sheet(self, path):
        return [list(r) for r in load_workbook(path).active.iter_rows(values_only=True)][1:]

    def log(self):
        with open(os.path.join(self.out, "log.jsonl")) as f:
            return [json.loads(line) for line in f]

    # ---- the whole run -------------------------------------------------------------------

    def test_steps_1_to_11_end_to_end(self):
        fake = FakeMonid(routes(), rate_limited=[(HARVEST, '"firstName": "Roger"')])
        path = self.run_engine(fake)
        rows = {r[2]: r for r in self.sheet(path)}
        self.assertEqual(set(rows), {"Marc Chodorow", "Jane Doe", "Alan Turing"})
        self.assertEqual(rows["Marc Chodorow"][3:], ["https://www.linkedin.com/in/marc-chodorow-1", "recommendation",
                                                    "Paul is a great builder.", "I saw that you Paul is a great builder.",
                                                    "strong"])
        self.assertEqual(rows["Jane Doe"][3:], ["https://www.linkedin.com/in/jane-doe-7", "paper",
                                               "Co-authored 'Paper X' (Journal Y, 2019)",
                                               "I saw that you Co-authored 'Paper X' (Journal Y, 2019)", "medium"])
        self.assertEqual(rows["Alan Turing"][3:], ["https://www.linkedin.com/in/alan-turing-99", "company",
                                                  "Co-founder at TrendMD with Paul Kudlow",
                                                  "I saw that you Co-founder at TrendMD with Paul Kudlow", "strong"])
        dropped = {e["name"]: e["why"] for e in self.log() if e["event"] == "row dropped"}
        self.assertEqual(dropped, {"Roger S. McIntyre": "no link passed step 5 or step 6"})

    def test_the_user_is_asked_only_at_intake_for_spend_for_names_and_at_the_final_gate(self):
        self.run_engine(FakeMonid(routes()))
        kinds = [next(k for k in ("Step 7", "Sign?", "Names for", "final file") if k in q) for q in self.ask.asked]
        self.assertEqual(kinds, ["Step 7", "Sign?", "Names for", "Names for", "final file"])
        self.assertIn("Budget $10.00 is the cap", self.ask.asked[1])
        self.assertIn("0 saved replies found", self.ask.asked[1])

    def test_intake_no_step_7_searches_given_means_nothing_is_called(self):
        for answer in ("", "{name} {company}"):
            fake = FakeMonid(routes())
            self.assertIsNone(self.run_engine(fake, ask=answers(**dict(YES, **{"Step 7": answer}))))
            self.assertEqual(fake.sent, [])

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
        self.assertTrue(any(e == AI_MODE and 'publication "Paper X" with Paul Kudlow' in i["queryParams"]["q"]
                            for e, i in fake.sent))

    def test_another_persons_profile_is_not_read(self):
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                          (HARVEST, '"firstName": "Paul"', full_profile(slug="paul-kudlow-999"))])
        self.assertEqual(self.sheet(self.run_engine(fake)), [])

    # ---- step 1 --------------------------------------------------------------------------

    def test_step_1_bad_rows_are_refused_and_never_called(self):
        self.write([PAUL, dict(PAUL, name="Dr. Bad Row", linkedin="https://www.linkedin.com/in/badrow")])
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertIn("Refused: Dr. Bad Row (name has a title or extra characters)", self.said)
        self.assertFalse(any("badrow" in json.dumps(i) for _, i in fake.sent))
        self.assertIn("1 investors, 1 refused", self.ask.asked[1])

    # ---- spend and the gates -------------------------------------------------------------

    def test_nothing_is_called_until_the_budget_is_signed(self):
        fake = FakeMonid(routes())
        self.assertIsNone(self.run_engine(fake, ask=answers(**dict(YES, **{"Sign?": "no"}))))
        self.assertEqual(fake.sent, [])

    def test_step_4_gate_deleted_names_do_not_go_on(self):
        def ask(question):
            if "Names for" in question and "Jane Doe" in question:
                number = next(line.split(".")[0].strip() for line in question.splitlines() if "Jane Doe" in line)
                return "delete " + number
            return "approve" if "Names for" in question else STEP_7 if "Step 7" in question else "yes"
        fake = FakeMonid(routes())
        names = {r[2] for r in self.sheet(self.run_engine(fake, ask=ask))}
        self.assertEqual(names, {"Marc Chodorow", "Alan Turing"})
        self.assertFalse(any(e == HARVEST and i["body"]["firstName"] == "Jane" for e, i in fake.sent))

    def test_step_4_gate_lists_only_names_that_passed_the_rules(self):
        self.run_engine(FakeMonid(routes()))
        first_gate = next(q for q in self.ask.asked if "Names for" in q)
        self.assertIn("Roger S. McIntyre (paper)", first_gate)
        self.assertIn("Marc Chodorow (recommendation)", first_gate)
        for junk in ("Omega Funds", "RS McIntyre", ". Paul Kudlow"):
            self.assertNotIn(junk, first_gate)
        self.assertEqual(first_gate.count("Roger S. McIntyre"), 1)

    def test_step_4_gate_no_answer_means_nothing_is_approved(self):
        fake = FakeMonid(routes())
        path = self.run_engine(fake, ask=answers(**dict(YES, **{"Names for": ""})))
        self.assertEqual(self.sheet(path), [])
        self.assertEqual(fake.count(SALES_NAV), 0)

    def test_step_4_gate_flags_half_names(self):
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                          (HARVEST, '"firstName": "Paul"', full_profile(recommenders=("Hing W.",), papers=()))])
        self.run_engine(fake)
        self.assertIn("Hing W. (recommendation) FLAGGED: half a name", self.ask.asked[2])

    def test_final_gate_no_means_no_file(self):
        ask = answers(**dict(YES, **{"final file": "no"}))
        self.assertIsNone(self.run_engine(FakeMonid(routes()), ask=ask))
        self.assertFalse(os.path.exists(os.path.join(self.out, "warm_paths.xlsx")))

    # ---- steps 5 and 6 -------------------------------------------------------------------

    def test_step_5_a_link_from_the_raw_files_is_free(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertFalse(any(e == HARVEST and i["body"]["firstName"] in ("Marc", "Alan") for e, i in fake.sent))

    def test_step_6_order_is_harvestapi_then_sales_navigator_and_apollo_only_with_a_domain(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        order = [e for e, i in fake.sent if "Roger" in json.dumps(i)]
        self.assertEqual(order, [HARVEST, SALES_NAV])
        self.assertIn((HARVEST, {"body": {"profileScraperMode": "Full", "firstName": "Roger", "lastName": "McIntyre",
                                          "strictSearch": True, "maxItems": 5}}), fake.sent)
        self.assertIn((SALES_NAV, {"body": {"query": "Roger S. McIntyre"}}), fake.sent)
        self.assertEqual(fake.count(APOLLO), 0)

    def test_step_6_apollo_is_called_when_the_domain_is_known(self):
        with_domain = routes()
        with_domain[2] = (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "authors": [{"name": "Ann Lee", "domain": "lee.bio"}]})
        fake = FakeMonid(with_domain)
        self.run_engine(fake)
        order = [e for e, i in fake.sent if "Ann" in json.dumps(i)]
        self.assertEqual(order, [HARVEST, APOLLO, SALES_NAV])
        self.assertIn((APOLLO, {"queryParams": {"name": "Ann Lee", "domain": "lee.bio"}}), fake.sent)

    def test_step_6_a_found_link_stops_before_the_later_tools(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertEqual([e for e, i in fake.sent if "Jane" in json.dumps(i)], [HARVEST])

    def test_step_6_on_a_rate_limit_the_person_moves_on_to_the_next_tool(self):
        on_next_tool = routes() + [(SALES_NAV, "Jane Doe", found_profile("Jane", "Doe", "University of Toronto", "jane-doe-7"))]
        fake = FakeMonid(on_next_tool, rate_limited=[(HARVEST, '"firstName": "Jane"')])
        rows = {r[2]: r[3] for r in self.sheet(self.run_engine(fake))}
        self.assertEqual(rows["Jane Doe"], "https://www.linkedin.com/in/jane-doe-7")
        self.assertEqual([e for e, i in fake.sent if "Jane" in json.dumps(i)], [HARVEST, SALES_NAV])

    def test_step_6_stops_at_30_linked(self):
        recommenders = ["%s%sla %s%srton" % (a, b, a, b) for a in "BDFGHK" for b in "aeiou"]    # 30, linked in step 5
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                          (HARVEST, '"firstName": "Paul"', full_profile(recommenders)),
                          (GOOGLE, "Paper X Paul Kudlow", {"title": "Paper X", "authors": ["Jane Doe", "John Roe"]})])
        path = self.run_engine(fake)
        self.assertEqual(len(self.sheet(path)), 30)
        self.assertFalse(any(e in (HARVEST, SALES_NAV) and "Jane" in json.dumps(i) for e, i in fake.sent))
        self.assertTrue(any(e["event"] == "link-finding stopped at 30 linked" for e in self.log()))

    def test_step_3_a_recommendations_own_link_is_kept_and_never_paid_for(self):
        profile = full_profile(papers=())
        profile[0]["receivedRecommendations"][0]["givenByLink"] = "https://www.linkedin.com/in/wardmediadesign"
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()), (HARVEST, '"firstName": "Paul"', profile)])
        rows = self.sheet(self.run_engine(fake))
        self.assertEqual([(r[2], r[3]) for r in rows], [("Marc Chodorow", "https://www.linkedin.com/in/wardmediadesign")])
        self.assertFalse(any("Marc" in json.dumps(i) for _, i in fake.sent))

    def test_step_3_a_list_is_kept_only_for_its_own_kind_of_entry_and_with_its_title(self):
        other_paper = routes()
        other_paper[2] = (GOOGLE, "Paper X Paul Kudlow", {"results": [
            {"title": "Another Paper", "authors": ["Ann Lee"]},
            {"title": "Paper X", "inventors": ["Bo Chen"], "team": ["Cy Young"]}]})
        self.run_engine(FakeMonid(other_paper))
        why = {e["found_as"]: e["why"] for e in self.log() if e["event"] == "name dropped"}
        self.assertEqual(why["Ann Lee"], "the list is not with the entry's title")
        self.assertEqual(why["Bo Chen"], "a inventor list that is not for a patent entry")
        self.assertEqual(why["Cy Young"], "the reply gives no company")
        self.assertFalse(any(name in q for q in self.ask.asked for name in ("Ann Lee", "Bo Chen", "Cy Young")))

    def test_step_3_the_ai_answer_to_the_entrys_question_needs_no_title(self):
        ai = routes() + [(AI_MODE, 'publication \\"Paper X\\"', {"text_blocks": [{"snippet": "Co-authors: Ann Lee, Bo Chen"}]})]
        self.run_engine(FakeMonid(ai))
        self.assertIn("Ann Lee (paper)", self.ask.asked[2])

    def test_step_5_never_reads_links_from_step_6_replies(self):
        namesake = routes()
        namesake[3] = (HARVEST, '"firstName": "Jane"', found_profile("Jane", "Doe", "Nowhere Bio", "jane-doe-7"))
        self.run_engine(FakeMonid(namesake))                 # step 6 refuses the namesake
        path = self.run_engine(FakeMonid(namesake))          # next run: its saved reply is no step 5 link
        self.assertNotIn("Jane Doe", {r[2] for r in self.sheet(path)})

    def test_no_profile_is_logged_and_said_at_the_final_gate(self):
        fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                          (HARVEST, '"firstName": "Paul"', full_profile(slug="paul-kudlow-999"))])
        self.run_engine(fake)
        self.assertIn({"event": "no profile", "investor": "Paul Kudlow"}, self.log())
        self.assertIn("1 investors with no profile", self.ask.asked[-1])

    def test_a_rate_limited_source_call_waits_what_monid_names_and_is_sent_again(self):
        fake = FakeMonid(routes(), limited_once=[(PROFILE, "paulkudlow", 5), (PROFILE, "paulkudlow", 7)])
        path = self.run_engine(fake)
        self.assertEqual((fake.count(PROFILE), self.slept), (3, [5, 7]))
        self.assertEqual(len(self.sheet(path)), 3)

    def test_a_rate_limit_wait_past_the_bell_is_not_waited(self):
        fake = FakeMonid(routes(), limited_once=[(PROFILE, "paulkudlow", 39166)])
        self.run_engine(fake, bell=100)
        self.assertEqual((fake.count(PROFILE), self.slept), (1, []))

    # ---- step 7 --------------------------------------------------------------------------

    def other_source_calls(self, fake):
        return [(e, i) for e, i in fake.sent if "Paul Kudlow TrendMD" in json.dumps(i)
                or "Paul Kudlow co-founded" in json.dumps(i)]

    def test_step_7_runs_for_9_or_fewer_warm_paths_with_the_same_four_tools(self):
        fake = FakeMonid(routes())
        self.run_engine(fake)
        self.assertEqual(sorted({e for e, _ in self.other_source_calls(fake)}), sorted([GOOGLE, OVERVIEW, AI_MODE, DDG]))
        self.assertEqual(len(self.other_source_calls(fake)), 8)

    def test_step_7_runs_at_exactly_9_and_is_skipped_at_10(self):
        for count, expected in ((9, 8), (10, 0)):
            self.calls = tempfile.mkdtemp()
            recommenders = ["%sala %sarton" % (c, c) for c in "BDFGHKLMNP"[:count]]
            fake = FakeMonid([(PROFILE, "paulkudlow", anyapi_profile()),
                              (HARVEST, '"firstName": "Paul"', full_profile(recommenders, papers=()))])
            self.run_engine(fake)
            self.assertEqual(len(self.other_source_calls(fake)), expected, count)

    # ---- the run rules -------------------------------------------------------------------

    def test_saved_replies_are_reused_in_the_next_run_and_nothing_is_sent_twice(self):
        first = FakeMonid(routes(), charges={HARVEST: 0.04})
        self.run_engine(first)
        second = FakeMonid(routes(), charges={HARVEST: 0.04})
        path = self.run_engine(second)
        self.assertEqual(second.sent, [])
        self.assertEqual({r[2] for r in self.sheet(path)}, {"Marc Chodorow", "Jane Doe", "Alan Turing"})
        self.assertIn("Spent $0.00 of $10.00", self.ask.asked[-1])

    def test_saved_replies_in_their_own_folder_are_reused_under_a_new_out_folder(self):
        self.run_engine(FakeMonid(routes()))
        self.out = tempfile.mkdtemp()                    # a new --out, the same --calls
        second = FakeMonid(routes())
        self.assertEqual(len(self.sheet(self.run_engine(second))), 3)
        self.assertEqual(second.sent, [])
        self.assertIn("saved replies found in " + self.calls, self.ask.asked[1])
        self.assertNotIn(" 0 saved replies", self.ask.asked[1])

    def test_the_command_line(self):
        with self.assertRaises(SystemExit):
            cli.main(["run", "--investors", self.investors, "--budget", "5", "--bell", "2026-12-08T16:00:00",
                      "--out", self.out, "--calls", self.calls])          # a bell with no time zone
        with self.assertRaises(SystemExit):
            cli.main(["run", "--investors", self.investors, "--budget", "5", "--bell", "2026-12-08T16:00:00+00:00",
                      "--out", self.out])                                 # no folder of saved replies
        self.assertEqual(cli.bell_time("2026-12-08T16:00:00+00:00"), cli.bell_time("2026-12-08T17:00:00+01:00"))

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
        stop_questions = [q for q in self.ask.asked if "stopped" in q]
        self.assertEqual(len(stop_questions), 4)                                  # each search tool, once
        self.assertTrue(all("calls with 0 names" in q for q in stop_questions))
        self.assertEqual(approved.count(GOOGLE), 25 + 2)                          # count reset: every call goes out

        self.calls = tempfile.mkdtemp()
        refuse = answers(**dict(YES, stopped="no"))
        fake = make()
        self.run_engine(fake, ask=refuse)
        self.assertEqual(len([q for q in refuse.asked if "stopped" in q]), 4)
        self.assertLess(fake.count(GOOGLE), 25 + 2)                               # stays stopped: step 7 not sent


if __name__ == "__main__":
    unittest.main()
