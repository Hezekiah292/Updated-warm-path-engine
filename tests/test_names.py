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


if __name__ == "__main__":
    unittest.main()
