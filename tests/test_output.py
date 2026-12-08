import os
import tempfile
import unittest

from openpyxl import load_workbook

from wpe3 import output


def person(name="Jane Doe", link="https://www.linkedin.com/in/jane-doe-1", link_from="step 6", **more):
    base = {"investor": "Paul Kudlow", "investor_linkedin": "https://www.linkedin.com/in/paulkudlow",
            "investor_known_as": ["Paul Kudlow"], "name": name, "found_as": name, "link": link,
            "link_from": link_from, "type": "paper", "title": "Paper X",
            "journal": "Journal Y", "year": "2019", "number": "", "authors": 3}
    return dict(base, **more)


REPLIES = [("k1", {"authors": ["Paul Kudlow", "Jane Doe", "John Roe"]}),
           ("profile", {"firstName": "Paul", "lastName": "Kudlow", "givenBy": "Marc Chodorow"}),
           ("k3", "Ann Lee wrote alone"),
           ("k4", {"search_parameters": {"q": "Paper X Paul Kudlow"}, "organic_results": [{"snippet": "by Cy Young"}]}),
           ("k5", {"text": "Paul Doe and Jane Kudlow"})]


class Step9FinalCheck(unittest.TestCase):
    def reasons(self, people):
        kept, dropped = output.final_check(people, REPLIES)
        return [p["name"] for p in kept], [p["dropped"] for p in dropped]

    def test_a_good_row_is_kept(self):
        self.assertEqual(self.reasons([person()]), (["Jane Doe"], []))

    def test_a_recommendation_is_proven_by_the_investors_own_profile_reply(self):
        rec = person("Marc Chodorow", link_from="recommendation", type="recommendation", quote="Great.", profile="profile")
        self.assertEqual(self.reasons([rec])[0], ["Marc Chodorow"])
        self.assertEqual(self.reasons([dict(rec, profile="other")])[1],
                         ["no saved reply contains both the person's and the investor's names"])

    def test_names_count_as_phrases_not_as_loose_words(self):
        loose = person("Jane Kudlow")                    # k5 has the words, never the two names
        self.assertEqual(self.reasons([loose])[1],
                         ["no saved reply contains both the person's and the investor's names"])

    def test_our_own_search_echoed_in_the_reply_does_not_name_the_investor(self):
        self.assertEqual(self.reasons([person("Cy Young")])[1],
                         ["no saved reply contains both the person's and the investor's names"])

    def test_the_investor_counts_under_the_name_on_the_profile_too(self):
        p = person(investor="R. Paul Kudlow", investor_known_as=["R. Paul Kudlow", "Paul Kudlow"])
        self.assertEqual(self.reasons([p])[0], ["Jane Doe"])
        self.assertEqual(self.reasons([dict(p, investor_known_as=["R. Paul Kudlow"])])[0], [])

    def test_dropped_when_the_template_cannot_be_filled(self):
        rec = person("Marc Chodorow", type="recommendation", quote=" ", profile="profile")
        self.assertEqual(self.reasons([rec])[1], ["the outreach template cannot be filled: no quote"])
        self.assertEqual(self.reasons([person(title="")])[1], ["the outreach template cannot be filled: no title"])
        self.assertEqual(self.reasons([person(type="company", role="Co-founder", company="")])[1],
                         ["the outreach template cannot be filled: no role or company"])

    def test_dropped_when_the_name_fails_the_step_4_rules(self):
        self.assertEqual(self.reasons([person("Omega Funds")])[1], ["the name fails the step 4 rules"])

    def test_dropped_when_it_is_the_investor(self):
        self.assertEqual(self.reasons([person("Paul Kudlow")])[1], ["it is the investor"])

    def test_dropped_when_no_saved_reply_contains_both_names(self):
        self.assertEqual(self.reasons([person("Ann Lee")])[1],
                         ["no saved reply contains both the person's and the investor's names"])

    def test_dropped_when_the_link_did_not_pass_step_5_or_6(self):
        why = ["no link passed step 5 or step 6"]
        self.assertEqual(self.reasons([person(link="", link_from="")])[1], why)
        self.assertEqual(self.reasons([person(link_from="guess")])[1], why)

    def test_duplicates_are_dropped(self):
        same_name = person(link="https://www.linkedin.com/in/jane-doe-2")
        same_link = person("John Roe")
        kept, why = self.reasons([person(), same_name, same_link])
        self.assertEqual((kept, why), (["Jane Doe"], ["duplicate", "duplicate"]))

    def test_the_same_person_under_two_investors_is_not_a_duplicate(self):
        replies = REPLIES + [("k9", "Ada Byron with Jane Doe")]
        other = person(investor="Ada Byron", investor_known_as=["Ada Byron"])
        kept, _ = output.final_check([person(), other], replies)
        self.assertEqual(len(kept), 2)


class Step10Templates(unittest.TestCase):
    def test_recommendation_is_the_first_sentence_of_the_quote(self):
        p = person(type="recommendation", quote="Paul is a great builder. He ships fast.")
        self.assertEqual(output.hook(p), "Paul is a great builder.")
        self.assertEqual(output.first_sentence("Dr. No? Yes."), "Dr.")
        self.assertEqual(output.first_sentence("no full stop"), "no full stop")

    def test_paper(self):
        self.assertEqual(output.hook(person()), "Co-authored 'Paper X' (Journal Y, 2019)")

    def test_patent(self):
        p = person(type="patent", title="Method Z", number="US 8600826")
        self.assertEqual(output.hook(p), "Co-inventor on 'Method Z' (US 8600826)")

    def test_company(self):
        p = person(type="company", role="Co-founder", company="TrendMD")
        self.assertEqual(output.hook(p), "Co-founder at TrendMD with Paul Kudlow")

    def test_a_part_the_reply_did_not_give_is_left_out_not_made_up(self):
        self.assertEqual(output.hook(person(journal="")), "Co-authored 'Paper X' (2019)")
        self.assertEqual(output.hook(person(journal="", year="")), "Co-authored 'Paper X'")

    def test_opener_is_i_saw_that_you_plus_the_hook(self):
        self.assertEqual(output.opener(person()), "I saw that you Co-authored 'Paper X' (Journal Y, 2019)")

    def test_strength(self):
        self.assertEqual(output.strength(person(type="recommendation", quote="x")), "strong")
        self.assertEqual(output.strength(person(type="company", role="Co-founder", company="X")), "strong")
        self.assertEqual(output.strength(person(authors=6)), "medium")
        self.assertEqual(output.strength(person(type="patent", authors=2)), "medium")
        self.assertEqual(output.strength(person(authors=7)), "weak")
        self.assertEqual(output.strength(person(authors=0)), "weak")          # list size unknown
        self.assertEqual(output.strength(person(type="company", role="Team member", company="X")), "weak")


class Step11FinalFile(unittest.TestCase):
    def test_one_spreadsheet_with_the_warm_paths_and_their_columns(self):
        path = os.path.join(tempfile.mkdtemp(), "warm_paths.xlsx")
        output.write_sheet(path, [person()])
        book = load_workbook(path)
        self.assertEqual(len(book.sheetnames), 1)
        rows = list(book.active.iter_rows(values_only=True))
        self.assertEqual(list(rows[0]), output.COLUMNS)
        self.assertEqual(list(rows[1]), ["Paul Kudlow", "https://www.linkedin.com/in/paulkudlow", "Jane Doe",
                                         "https://www.linkedin.com/in/jane-doe-1", "paper",
                                         "Co-authored 'Paper X' (Journal Y, 2019)",
                                         "I saw that you Co-authored 'Paper X' (Journal Y, 2019)", "medium"])


if __name__ == "__main__":
    unittest.main()
