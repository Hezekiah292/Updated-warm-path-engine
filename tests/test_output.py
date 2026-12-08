import os
import tempfile
import unittest

from openpyxl import load_workbook

from tests.fake import FakeAgents
from wpe3 import output
from wpe3.agents import AgentTasks
from wpe3.monid import Store


def person(name="Jane Doe", link="https://www.linkedin.com/in/jane-doe-1", link_from="step 6", **more):
    base = {"investor": "Paul Kudlow", "investor_linkedin": "https://www.linkedin.com/in/paulkudlow",
            "name": name, "found_as": name, "sources": ["k1"], "link": link, "link_from": link_from,
            "type": "paper", "title": "Paper X", "journal": "Journal Y", "year": "2019", "number": "", "authors": 3}
    return dict(base, **more)


class Step9TwoAgentChecks(unittest.TestCase):
    def check(self, people, **removes):
        self.out = tempfile.mkdtemp()
        self.agent = FakeAgents(**removes)
        tasks = AgentTasks(self.out, lambda line: None, lambda s: None, self.agent)
        store = Store(tempfile.mkdtemp())
        store.save("k1", None, None, {"output": {"snippet": "Paul Kudlow and Jane Doe wrote Paper X"}})
        self.kept, removed = output.final_check(people, tasks, store)
        return [p["name"] for p in self.kept], {p["name"]: p["removed"] for p in removed}

    def test_both_checks_see_every_row_with_its_link_and_reply_files(self):
        self.check([person(), person("John Roe", link="", link_from="")])
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "agent_tasks"))), ["step9_check1", "step9_check2"])
        for step in ("step9_check1", "step9_check2"):
            self.assertEqual([i["name"] for i in sorted(self.agent.items[step], key=lambda i: i["id"])], ["Jane Doe", "John Roe"])
        item = next(i for i in self.agent.items["step9_check1"] if i["name"] == "Jane Doe")
        self.assertEqual((item["link"], item["link_from"]), ("https://www.linkedin.com/in/jane-doe-1", "step 6"))
        self.assertTrue(item["reply_files"][0].endswith("k1.json"))

    def test_a_row_both_checks_keep_is_kept(self):
        self.assertEqual(self.check([person()]), (["Jane Doe"], {}))

    def test_a_row_both_checks_fail_is_dropped_with_no_deep_check(self):
        kept, removed = self.check([person(), person("John Roe")],
                                   check1={"John Roe": "a namesake's link"}, check2={"John Roe": "no tie"})
        self.assertEqual(kept, ["Jane Doe"])
        self.assertEqual(removed, {"John Roe": "final check (agents), check 1: a namesake's link; check 2: no tie"})
        self.assertNotIn("step9_deep_check", self.agent.items)

    def test_a_row_only_one_check_fails_goes_to_the_deep_check_in_one_batch(self):
        people = [person()] + [person("Person %s" % c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
        fails = {p["name"]: "unsure" for p in people[1:]}
        self.check(people, check2=fails, deep={name: ("KEEP", "Paul Kudlow and Jane Doe") for name in fails})
        folder = os.path.join(self.out, "agent_tasks", "step9_deep_check")
        self.assertEqual(len(os.listdir(folder)), 2)                 # one batch and its verdict file
        items = self.agent.items["step9_deep_check"]
        self.assertEqual(len(items), 26)
        self.assertEqual((items[0]["failed_check"], items[0]["reply_files"][0][-7:]), ("check 2: unsure", "k1.json"))

    def test_the_deep_check_decides_drop_row_remove_link_or_keep(self):
        quote = "Paul Kudlow and Jane Doe wrote Paper X"
        kept, removed = self.check(
            [person(), person("John Roe"), person("Ann Lee"), person("Bob Poe")],
            check1={"John Roe": "no tie", "Ann Lee": "wrong link"}, check2={"Bob Poe": "duplicate"},
            deep={"John Roe": ("DROP_ROW", quote), "Ann Lee": ("REMOVE_LINK", quote), "Bob Poe": ("KEEP", quote)})
        self.assertEqual(kept, ["Jane Doe", "Ann Lee", "Bob Poe"])
        self.assertEqual(removed, {"John Roe": "final check (agents), check 1: no tie; deep check DROP_ROW: " + quote})
        links = {p["name"]: (p["link"], p["link_from"]) for p in self.kept}
        self.assertEqual(links["Ann Lee"], ("", ""))                 # the row stays, without its link
        self.assertEqual(links["Bob Poe"], ("https://www.linkedin.com/in/jane-doe-1", "step 6"))

    def test_a_deep_check_verdict_needs_a_quote_that_is_in_the_raw_files(self):
        from wpe3.agents import deep_verdict
        self.check([person()])
        item = self.agent.items["step9_check1"][0]
        self.assertTrue(deep_verdict({"verdict": "KEEP", "quote": "paul kudlow and  Jane Doe"}, item))
        self.assertFalse(deep_verdict({"verdict": "KEEP", "quote": "worked closely together"}, item))
        self.assertFalse(deep_verdict({"verdict": "KEEP"}, item))
        self.assertFalse(deep_verdict({"verdict": "remove", "quote": "Paul Kudlow"}, item))

    def test_code_removes_no_row_by_itself(self):
        odd = [person("Omega Funds"), person("Paul Kudlow"), person(link="", link_from=""), person()]
        self.assertEqual(len(self.check(odd)[0]), 4)


class Step10Templates(unittest.TestCase):
    def test_recommendation_hook_is_the_first_sentence_of_the_quote(self):
        p = person(type="recommendation", quote="Paul is a great builder. He ships fast.")
        self.assertEqual(output.hook(p), "Paul is a great builder.")
        self.assertEqual(output.first_sentence("no full stop"), "no full stop")

    def test_paper_patent_and_company_hooks(self):
        self.assertEqual(output.hook(person()), "Co-authored 'Paper X' (Journal Y, 2019)")
        self.assertEqual(output.hook(person(type="patent", title="Method Z", number="US 8600826")),
                         "Co-inventor on 'Method Z' (US 8600826)")
        self.assertEqual(output.hook(person(type="company", role="Co-founder", company="TrendMD")),
                         "Co-founder at TrendMD with Paul Kudlow")

    def test_a_part_the_reply_did_not_give_is_left_out_not_made_up(self):
        self.assertEqual(output.hook(person(journal="")), "Co-authored 'Paper X' (2019)")
        self.assertEqual(output.hook(person(journal="", year="")), "Co-authored 'Paper X'")

    def test_openers_read_naturally(self):
        rec = person(type="recommendation", quote="Paul is a great builder. He ships.", wrote="person")
        self.assertEqual(output.opener(rec), "I saw you wrote on Paul Kudlow's LinkedIn that Paul is a great builder.")
        self.assertEqual(output.opener(dict(rec, wrote="investor", quote="Hing leads well.")),
                         "I saw Paul Kudlow wrote on your LinkedIn that Hing leads well.")
        self.assertEqual(output.opener(person()), "I saw you co-authored 'Paper X' (Journal Y, 2019) with Paul Kudlow")
        self.assertEqual(output.opener(person(type="patent", title="Method Z", number="US 8600826")),
                         "I saw you are a co-inventor on 'Method Z' (US 8600826) with Paul Kudlow")
        self.assertEqual(output.opener(person(type="company", role="Co-founder", company="TrendMD")),
                         "I saw you co-founded TrendMD with Paul Kudlow")
        self.assertEqual(output.opener(person(type="company", role="Team member", company="TrendMD")),
                         "I saw you were on the team at TrendMD with Paul Kudlow")
        for p in (rec, person()):
            self.assertNotIn("I saw that you", output.opener(p))

    def test_the_persons_part_is_in_the_hook_only_when_the_reply_gave_one(self):
        self.assertEqual(output.hook(person(part="co-first author")), "Co-authored 'Paper X' (Journal Y, 2019), co-first author")
        self.assertEqual(output.hook(person()), "Co-authored 'Paper X' (Journal Y, 2019)")
        self.assertEqual(output.hook(person(part="")), "Co-authored 'Paper X' (Journal Y, 2019)")
        self.assertEqual(output.hook(person(type="patent", number="US1", part="lead inventor")),
                         "Co-inventor on 'Paper X' (US1), lead inventor")
        self.assertEqual(output.opener(person(part="co-first author")),
                         "I saw you co-authored 'Paper X' (Journal Y, 2019) with Paul Kudlow")

    def test_strength(self):
        self.assertEqual(output.strength(person(type="recommendation", quote="x")), "strong")
        self.assertEqual(output.strength(person(type="company", role="Co-founder", company="X")), "strong")
        for authors in (0, 6, 7, 300):                                        # co-authors are always strong
            self.assertEqual(output.strength(person(authors=authors)), "strong")
        self.assertEqual(output.strength(person(type="patent", authors=6)), "medium")
        self.assertEqual(output.strength(person(type="patent", authors=7)), "weak")
        self.assertEqual(output.strength(person(type="patent", authors=0)), "weak")   # list size unknown
        self.assertEqual(output.strength(person(type="company", role="Team member", company="X")), "weak")

    def test_a_template_with_a_missing_part(self):
        self.assertEqual(output.missing_part(person(type="recommendation", quote=" ")), "no quote")
        self.assertEqual(output.missing_part(person(title="")), "no title")
        self.assertEqual(output.missing_part(person(type="company", role="Co-founder", company="")), "no role or company")
        self.assertIsNone(output.missing_part(person()))


class Step11FinalFile(unittest.TestCase):
    def test_warm_paths_sheet_and_a_dropped_sheet_with_every_removed_row_and_reason(self):
        path = os.path.join(tempfile.mkdtemp(), "warm_paths.xlsx")
        output.write_sheet(path, [person()], [{"investor": "Paul Kudlow", "name": "Omega Funds", "reason": "a firm"}])
        book = load_workbook(path)
        self.assertEqual(book.sheetnames, ["Warm paths", "Dropped"])
        rows = list(book["Warm paths"].iter_rows(values_only=True))
        self.assertEqual(list(rows[0]), output.COLUMNS)
        self.assertEqual(list(rows[1]), ["Paul Kudlow", "https://www.linkedin.com/in/paulkudlow", "Jane Doe",
                                         "https://www.linkedin.com/in/jane-doe-1", "paper",
                                         "Co-authored 'Paper X' (Journal Y, 2019)",
                                         "I saw you co-authored 'Paper X' (Journal Y, 2019) with Paul Kudlow", "strong"])
        self.assertEqual([list(r) for r in book["Dropped"].iter_rows(values_only=True)],
                         [["Investor", "Name", "Reason"], ["Paul Kudlow", "Omega Funds", "a firm"]])


if __name__ == "__main__":
    unittest.main()
