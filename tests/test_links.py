import unittest

from wpe3 import links


def index_of(*replies):
    index = links.LinkIndex()
    for text in replies:
        index.add(text)
    return index


class Step5LinksFromRawFiles(unittest.TestCase):
    def test_accepted_when_slug_has_first_and_last_name_and_name_is_near(self):
        index = index_of('{"givenBy": "Marc Chodorow", "givenByLink": "https://www.linkedin.com/in/marc-chodorow-853393"}')
        self.assertEqual(index.one_link("Marc Chodorow"), "https://www.linkedin.com/in/marc-chodorow-853393")

    def test_slug_must_contain_first_and_last_name(self):
        index = index_of("Marc Chodorow https://www.linkedin.com/in/marc-c-853393",
                         "Marc Chodorow https://www.linkedin.com/in/ACwAABNxnJEB")
        self.assertIsNone(index.one_link("Marc Chodorow"))

    def test_full_name_must_be_within_about_300_characters(self):
        far = "Marc Chodorow" + " x" * 200 + " https://www.linkedin.com/in/marc-chodorow-853393"
        near = "Marc Chodorow" + " x" * 100 + " https://www.linkedin.com/in/marc-chodorow-853393"
        self.assertIsNone(index_of(far).one_link("Marc Chodorow"))
        self.assertIsNotNone(index_of(near).one_link("Marc Chodorow"))

    def test_name_must_be_in_the_same_reply_as_the_link(self):
        index = index_of("Marc Chodorow is a founder.", "See https://www.linkedin.com/in/marc-chodorow-853393")
        self.assertIsNone(index.one_link("Marc Chodorow"))

    def test_two_or_more_links_are_not_accepted(self):
        index = index_of("Marc Chodorow https://www.linkedin.com/in/marc-chodorow-853393",
                         "Marc Chodorow https://www.linkedin.com/in/marc-chodorow-111")
        self.assertEqual(len(index.links_for("Marc Chodorow")), 2)
        self.assertIsNone(index.one_link("Marc Chodorow"))

    def test_the_same_link_seen_twice_is_one_link(self):
        index = index_of("Marc Chodorow https://www.linkedin.com/in/marc-chodorow-853393",
                         "Marc Chodorow https://uk.linkedin.com/in/Marc-Chodorow-853393/")
        self.assertEqual(index.one_link("Marc Chodorow"), "https://www.linkedin.com/in/marc-chodorow-853393")

    def test_a_link_at_the_end_of_a_sentence_is_the_same_link(self):
        index = index_of("Marc Chodorow is at https://www.linkedin.com/in/marc-chodorow-853393.",
                         "Marc Chodorow: https://www.linkedin.com/in/marc-chodorow-853393, founder")
        self.assertEqual(index.one_link("Marc Chodorow"), "https://www.linkedin.com/in/marc-chodorow-853393")

    def test_a_name_with_no_latin_letters_gets_no_link(self):
        index = index_of("李 明 https://www.linkedin.com/in/someone-else-1")
        self.assertEqual(index.links_for("李 明"), [])

    def test_accents_do_not_matter(self):
        index = index_of("François Pellissier https://www.linkedin.com/in/francois-pellissier-1")
        self.assertIsNotNone(index.one_link("François Pellissier"))


class Step6PaidMatchRule(unittest.TestCase):
    EVIDENCE = "Paper X by Jane Doe, University of Toronto, with Paul Kudlow"

    def harvest(self, first="Jane", last="Doe", company="University of Toronto", slug="jane-doe-1"):
        return [{"firstName": first, "lastName": last, "linkedinUrl": "https://www.linkedin.com/in/" + slug,
                 "experience": [{"companyName": company, "companyIndustry": "Paper"}]}]

    def test_counts_with_exact_name_and_employer_in_the_evidence(self):
        self.assertEqual(links.counted_link("Jane Doe", self.EVIDENCE, self.harvest()),
                         "https://www.linkedin.com/in/jane-doe-1")

    def test_school_in_the_evidence_counts_too(self):
        output = [{"firstName": "Jane", "lastName": "Doe", "linkedinUrl": "https://www.linkedin.com/in/jane-doe-1",
                   "education": [{"schoolName": "University of Toronto"}]}]
        self.assertIsNotNone(links.counted_link("Jane Doe", self.EVIDENCE, output))

    def test_name_must_match_exactly(self):
        self.assertIsNone(links.counted_link("Jane Doe", self.EVIDENCE, self.harvest(first="Janet")))
        self.assertIsNone(links.counted_link("Jane Doe", self.EVIDENCE, self.harvest(last="Doe Smith")))

    def test_employer_or_school_must_appear_in_the_evidence(self):
        self.assertIsNone(links.counted_link("Jane Doe", self.EVIDENCE, self.harvest(company="Acme Bio")))
        self.assertIsNone(links.counted_link("Jane Doe", self.EVIDENCE, self.harvest(company="Toront")))

    def test_two_counted_results_are_not_guessed_between(self):
        output = self.harvest() + self.harvest(slug="jane-doe-2")
        self.assertIsNone(links.counted_link("Jane Doe", self.EVIDENCE, output))

    def test_apollo_and_sales_navigator_shapes(self):
        apollo = {"person": {"name": "Jane Doe", "linkedin_url": "http://www.linkedin.com/in/jane-doe-1",
                             "employment_history": [{"organization_name": "University of Toronto"}]}}
        leads = [{"firstName": "Jane", "lastName": "Doe", "url": "https://www.linkedin.com/in/ACwAAB",
                  "currentPositions": [{"companyName": "University of Toronto"}]}]
        self.assertEqual(links.counted_link("Jane Doe", self.EVIDENCE, apollo), "https://www.linkedin.com/in/jane-doe-1")
        self.assertEqual(links.counted_link("Jane Doe", self.EVIDENCE, leads), "https://www.linkedin.com/in/ACwAAB")
        self.assertIsNone(links.counted_link("Jane Doe", self.EVIDENCE, {"person": {"name": "Jane Doe", "linkedin_url": None}}))


class CheckOfAStep6Link(unittest.TestCase):
    EVIDENCE = "Paper X by Jane Doe, University of Toronto, on neuroscience"

    def test_employer_school_or_field_in_the_evidence_is_the_same_person(self):
        self.assertTrue(links.same_person(self.EVIDENCE, {"experience": [{"companyName": "University of Toronto"}]}))
        self.assertTrue(links.same_person(self.EVIDENCE, {"education": [{"schoolName": "University of Toronto"}]}))
        self.assertTrue(links.same_person(self.EVIDENCE, {"industry": "Neuroscience"}))

    def test_none_of_them_in_the_evidence_is_a_namesake(self):
        profile = {"experience": [{"companyName": "Acme Plumbing"}], "industry": "Construction",
                   "education": [{"schoolName": "Ohio State"}]}
        self.assertFalse(links.same_person(self.EVIDENCE, profile))
        self.assertFalse(links.same_person(self.EVIDENCE, None))


if __name__ == "__main__":
    unittest.main()
