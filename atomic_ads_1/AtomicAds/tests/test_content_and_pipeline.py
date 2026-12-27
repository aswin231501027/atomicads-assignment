import unittest

from src.content_scorer import score_page_content, score_url_with_optional_crawl
from src.pipeline import build_recommendations, find_all_matching_targets, simulate_target_changes, target_level


class ContentScorerTests(unittest.TestCase):
    def test_scored_from_url_when_not_crawled(self):
        res = score_url_with_optional_crawl("realtor.com/realestateandhomes-search/austin_tx", crawl_result=None)
        self.assertEqual(res["scored_from"], "url")
        self.assertEqual(res["band"], "relevant")

    def test_scored_from_crawl_failed_retains_url_score(self):
        res = score_url_with_optional_crawl(
            "en.as.com",
            crawl_result={"status": "timeout", "title": "", "meta_description": "", "headings": [], "text_excerpt": ""},
        )
        self.assertEqual(res["scored_from"], "crawl_failed")
        self.assertEqual(res["score"], res["url_score"])
        self.assertEqual(res["band"], "uncertain")

    def test_scored_from_crawl_resolves_opaque_sports_and_home_design(self):
        sports = score_url_with_optional_crawl(
            "en.as.com",
            crawl_result={
                "status": "ok",
                "title": "AS USA | Soccer, NFL, NBA, MLB, golf, latest news and more",
                "meta_description": "Sports coverage, live events, scoreboards and complete sport information.",
                "headings": [],
                "text_excerpt": "Latest soccer and NFL scores.",
            },
        )
        self.assertEqual(sports["scored_from"], "crawl")
        self.assertEqual(sports["band"], "irrelevant")
        self.assertLess(sports["score"], sports["url_score"])

        paint = score_url_with_optional_crawl(
            "thepioneerwoman.com/home-lifestyle/crafts-diy/g65581058/bathroom-paint-colors",
            crawl_result={
                "status": "ok",
                "title": "25 Best Bathroom Paint Colors to Inspire Your Next Home Makeover",
                "meta_description": "Expert-approved bathroom paint colors for your home.",
                "headings": [],
                "text_excerpt": "Choose soft greens and warm neutrals for a bathroom remodel.",
            },
        )
        self.assertEqual(paint["scored_from"], "crawl")
        self.assertEqual(paint["band"], "relevant")
        self.assertGreater(paint["score"], paint["url_score"])

    def test_content_exclusions_commercial_and_non_us(self):
        comm = score_page_content(
            "Third & Urban Sells Sandy Springs Industrial Campus",
            "Sold to BKM Capital Partners.",
            [],
            "Industrial campus occupancy reached 90%.",
        )
        self.assertEqual(comm["band"], "irrelevant")

        london = score_page_content(
            "A London Home With Interiors by Jamie Drake Lists for $110 Million",
            "An apartment at London's 1 Mayfair.",
            [],
            "Luxury apartment in London.",
        )
        self.assertEqual(london["band"], "irrelevant")

    def test_mold_article_passing_body_mention_does_not_score_relevant(self):
        res = score_url_with_optional_crawl(
            "housebeautiful.com/home-remodeling/a65430263/how-to-test-for-mold-in-home",
            crawl_result={
                "status": "ok",
                "title": "How to Test for Mold in Your House in 2025",
                "meta_description": "We asked a restoration expert for his professional tips on how to test for mold in the house.",
                "headings": ["What Is Mold?", "How to Test for Mold in the House"],
                "text_excerpt": (
                    "We don't mean that the decor is outdated or your bedroom paint color isn't flattering—"
                    "whether you're on the verge of a gut renovation or noticing mold."
                ),
            },
        )
        self.assertEqual(res["scored_from"], "crawl")
        self.assertNotEqual(res["band"], "relevant")
        self.assertEqual(res["band"], "uncertain")
        self.assertIn("body-only", res["reason"].lower())

    def test_highest_weight_reason_wins_over_body_mention(self):
        res = score_page_content(
            "2026 New Construction Townhomes Guide",
            "Explore single-family home and townhome options.",
            [],
            "Also see our bedroom paint ideas and renovation notes.",
        )
        self.assertEqual(res["band"], "relevant")
        self.assertIn("title/heading", res["reason"])


class PipelineAndSimulationTests(unittest.TestCase):
    def test_find_all_matching_targets_and_overlap_warning(self):
        targets = {"realtor.com", "realtor.com/rentals"}
        self.assertEqual(
            find_all_matching_targets("realtor.com/rentals/details/abc", targets),
            ["realtor.com/rentals", "realtor.com"],
        )
        self.assertEqual(target_level("realtor.com"), "site")
        self.assertEqual(target_level("realtor.com/rentals"), "section")
        self.assertEqual(target_level("example.com/2026/11/09/story"), "page")

        matches = [
            {"url": "realtor.com/realestateandhomes-search/austin_tx", "sampled_count": 100, "score": 90, "band": "relevant", "reason": "ok"},
            {"url": "realtor.com/rentals", "sampled_count": 40, "score": 8, "band": "irrelevant", "reason": "rental"},
        ]
        recs = build_recommendations(["realtor.com", "realtor.com/rentals"], matches, [])
        rent_rec = next(r for r in recs if r["target"] == "realtor.com/rentals")
        self.assertEqual(rent_rec["action"], "remove")
        self.assertIn("realtor.com", rent_rec["reason"])
        self.assertIn("will NOT stop traffic", rent_rec["reason"])

        sim = simulate_target_changes(["realtor.com", "realtor.com/rentals"], recs, matches)
        # Because realtor.com remains active, removing realtor.com/rentals still matches all 140 reqs!
        self.assertEqual(sim["after"]["matched_reqs"], 140)
        self.assertEqual(len(sim["removed_with_surviving_ancestor"]), 1)

    def test_add_recommendations_require_evidence_and_avoid_double_counting(self):
        misses = [
            {"url": "goodbuild.com/homes-for-sale/a", "sampled_count": 10, "score": 84, "band": "relevant", "reason": "homes"},
            {"url": "goodbuild.com/homes-for-sale/b", "sampled_count": 12, "score": 84, "band": "relevant", "reason": "homes"},
            {"url": "goodbuild.com/homes-for-sale/c", "sampled_count": 8, "score": 84, "band": "relevant", "reason": "homes"},
            {"url": "opaque.example.com/123", "sampled_count": 20, "score": 50, "band": "uncertain", "reason": "opaque"},
        ]
        recs = build_recommendations([], [], misses)
        adds = [r for r in recs if r["action"] == "add"]
        self.assertEqual(len(adds), 1)
        self.assertEqual(adds[0]["target"], "goodbuild.com")
        self.assertEqual(adds[0]["level"], "site")
        # Simulation counts 30 reqs (10+12+8), not double-counted, and skips uncertain URL.
        sim = simulate_target_changes([], recs, misses)
        self.assertEqual(sim["after"]["matched_reqs"], 30)


if __name__ == "__main__":
    unittest.main()
