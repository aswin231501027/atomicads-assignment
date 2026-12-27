import unittest

from src.matcher import find_matched_target


class MatcherTests(unittest.TestCase):
    def setUp(self):
        self.targets = {"example.com", "example.com/real-estate", "example.com/real-estate/homes"}

    def test_longest_match(self):
        self.assertEqual(find_matched_target("example.com/real-estate/homes/new", self.targets), "example.com/real-estate/homes")

    def test_exact_match(self):
        self.assertEqual(find_matched_target("example.com/real-estate", self.targets), "example.com/real-estate")

    def test_slash_boundary(self):
        self.assertIsNone(find_matched_target("example.com/real-estate-agents", {"example.com/real-estate"}))

    def test_subdomain_is_separate(self):
        self.assertIsNone(find_matched_target("news.example.com/real-estate", self.targets))

    def test_site_matches_page(self):
        self.assertEqual(find_matched_target("example.com/sports", self.targets), "example.com")

    def test_no_match(self):
        self.assertIsNone(find_matched_target("another.com/page", self.targets))


if __name__ == "__main__":
    unittest.main()
