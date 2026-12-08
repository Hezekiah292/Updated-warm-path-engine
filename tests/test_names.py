import unittest

from wpe3 import names


class Step1CleanInput(unittest.TestCase):
    GOOD = {"name": "Paul Kudlow", "firm": "TrendMD", "linkedin": "https://www.linkedin.com/in/paulkudlow"}

    def test_clean_row_is_accepted(self):
        self.assertIsNone(names.input_problem(self.GOOD))
        self.assertIsNone(names.input_problem(dict(self.GOOD, name="R. Jacob Vogelstein")))

    def test_name_with_a_title_is_refused(self):
        for name in ("Dr. Paul Kudlow", "Galym Imanbayev MD", "Paul Kudlow, PhD", "Prof Paul Kudlow"):
            self.assertIsNotNone(names.input_problem(dict(self.GOOD, name=name)), name)

    def test_extra_links_are_refused(self):
        two = "https://www.linkedin.com/in/a https://www.linkedin.com/in/b"
        self.assertIsNotNone(names.input_problem(dict(self.GOOD, linkedin=two)))
        self.assertIsNotNone(names.input_problem(dict(self.GOOD, linkedin="https://example.com/paul")))
        self.assertIsNotNone(names.input_problem(dict(self.GOOD, firm="TrendMD https://trendmd.com")))

    def test_empty_fields_are_refused(self):
        for field in ("name", "firm", "linkedin"):
            self.assertEqual(names.input_problem(dict(self.GOOD, **{field: " "})), "empty field")
        self.assertEqual(names.input_problem({"name": "Paul Kudlow"}), "empty field")


class Step4NameRules(unittest.TestCase):
    def test_two_to_four_capitalized_words_are_kept(self):
        for name in ("Jane Doe", "Roger S. McIntyre", "Jean-Francois Rivassou", "Ana Maria De Souza"):
            self.assertEqual(names.clean(name, "Paul Kudlow"), name)

    def test_wrong_word_count_is_dropped(self):
        self.assertIsNone(names.clean("Martínez-Balbás", "Paul Kudlow"))
        self.assertIsNone(names.clean("One Two Three Four Five", "Paul Kudlow"))

    def test_a_word_without_a_capital_is_dropped(self):
        self.assertIsNone(names.clean("christian pusateri", "Paul Kudlow"))
        self.assertIsNone(names.clean("Sonali de Rycker", "Paul Kudlow"))
        self.assertIsNone(names.clean("Jane Doe 2nd", "Paul Kudlow"))

    def test_firm_and_label_words_are_dropped(self):
        for name in ("Omega Funds", "Samsara BioCapital", "Acme Inc", "Acme Ltd", "Harvard University",
                     "Science Journal", "Carma Fund", "Wren Capital", "Mission Team", "Key Context",
                     "Chief Business Officer Michael", "Co-Authors Listed"):
            self.assertIsNone(names.clean(name, "Paul Kudlow"), name)

    def test_place_names_are_dropped(self):
        for name in ("New York", "Jane Boston", "San Francisco Bay", "Undercliff Road"):
            self.assertIsNone(names.clean(name, "Paul Kudlow"), name)

    def test_titles_in_a_found_name_are_dropped(self):
        self.assertIsNone(names.clean("Dr. John Smith", "Paul Kudlow"))
        self.assertIsNone(names.clean("John Smith PhD", "Paul Kudlow"))

    def test_the_investors_own_name_is_dropped(self):
        self.assertIsNone(names.clean("Paul Kudlow", "Paul Kudlow"))
        self.assertIsNone(names.clean("Jacob Vogelstein", "R. Jacob Vogelstein"))
        self.assertIsNone(names.clean("Paul A. Kudlow", "Paul Kudlow"))
        self.assertTrue(names.is_investor("Debora Marotti Dumont", "Debora Dumont"))
        self.assertFalse(names.is_investor("Jane Kudlow", "Paul Kudlow"))
        self.assertIsNone(names.clean("Vincent Ossipow Affiliation", "Vincent Ossipow"))

    def test_half_names_are_flagged_not_dropped(self):
        self.assertEqual(names.clean("Hing W.", "Paul Kudlow"), "Hing W.")
        self.assertTrue(names.half_name("Hing W."))
        self.assertFalse(names.half_name("Roger S. McIntyre"))


class Step4Initials(unittest.TestCase):
    def test_expanded_when_exactly_one_full_name_matches(self):
        reply = "Authors: Roger S. McIntyre, Jane Doe"
        self.assertEqual(names.clean("RS McIntyre", "Paul Kudlow", reply), "Roger S. McIntyre")
        self.assertEqual(names.clean("R.S. McIntyre", "Paul Kudlow", reply), "Roger S. McIntyre")
        self.assertEqual(names.clean("JW Steele", "Paul Kudlow", "by John William Steele."),
                         "John William Steele")

    def test_dropped_when_no_full_name_is_in_the_reply(self):
        self.assertIsNone(names.clean("RS McIntyre", "Paul Kudlow", "RS McIntyre and DS Cha"))
        self.assertIsNone(names.clean("JD Vance", "Paul Kudlow", "JD Vance"))

    def test_dropped_when_two_full_names_match(self):
        reply = "Roger S. McIntyre and Robert Sam McIntyre"
        self.assertIsNone(names.clean("RS McIntyre", "Paul Kudlow", reply))

    def test_every_initial_must_match(self):
        self.assertIsNone(names.clean("RS McIntyre", "Paul Kudlow", "Roger McIntyre"))
        self.assertIsNone(names.clean("RS McIntyre", "Paul Kudlow", "Roger T. McIntyre"))
        self.assertIsNone(names.clean("RS McIntyre", "Paul Kudlow", "Recently McIntyre said"))
        both = "Roger S. McIntyre wrote it. Roger McIntyre said so."
        self.assertEqual(names.clean("RS McIntyre", "Paul Kudlow", both), "Roger S. McIntyre")

    def test_one_initial_is_never_guessed(self):
        self.assertIsNone(names.clean("R McIntyre", "Paul Kudlow", "Roger McIntyre"))

    def test_surname_first_initials_are_dropped(self):
        self.assertIsNone(names.clean("McIntyre RS", "Paul Kudlow", "Roger S. McIntyre"))

    def test_surname_then_one_letter_is_flagged_for_the_user_not_expanded(self):
        self.assertEqual(names.clean("Pellissier F", "Paul Kudlow", "François Pellissier"), "Pellissier F")
        self.assertTrue(names.half_name("Pellissier F"))

    def test_initials_that_expand_to_the_investor_are_dropped(self):
        self.assertIsNone(names.clean("PA Kudlow", "Paul Kudlow", "Paul A. Kudlow"))


if __name__ == "__main__":
    unittest.main()
