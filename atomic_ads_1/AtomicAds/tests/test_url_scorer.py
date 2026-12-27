import unittest

from src.url_parser import parse_url
from src.url_scorer import score_url


class UrlScorerTests(unittest.TestCase):
    def _assert_schema(self, result):
        self.assertEqual(set(result.keys()), {"score", "band", "reason", "evidence", "needs_review"})
        self.assertIsInstance(result["score"], int)
        self.assertGreaterEqual(result["score"], 0)
        self.assertLessEqual(result["score"], 100)
        self.assertIn(result["band"], {"relevant", "uncertain", "irrelevant"})
        self.assertIsInstance(result["reason"], str)
        self.assertIsInstance(result["evidence"], list)
        self.assertIsInstance(result["needs_review"], bool)

    def test_realtor_home_sale_paths_are_relevant_even_when_search_like(self):
        search = score_url("realtor.com/realestateandhomes-search/austin_tx/pg-2")
        self._assert_schema(search)
        self.assertEqual(search["band"], "relevant")
        self.assertIn("realestateandhomes-search", search["evidence"])
        self.assertFalse(search["needs_review"])

        detail = score_url("realtor.com/realestateandhomes-detail/12420-fox-lair-dr_collierville_tn_38017_m86741-24506")
        self.assertEqual(detail["band"], "relevant")

        new_homes = score_url("realtor.com/newhomecommunities")
        self.assertEqual(new_homes["band"], "relevant")

    def test_realtor_rentals_international_and_celebrity_override_domain(self):
        rentals = score_url("realtor.com/rentals")
        self.assertEqual(rentals["band"], "irrelevant")

        apartments = score_url("realtor.com/apartments/near-me/type-apartments")
        self.assertEqual(apartments["band"], "irrelevant")

        intl = score_url("realtor.com/international/cr")
        self.assertEqual(intl["band"], "irrelevant")

        celeb = score_url(
            "realtor.com/news/celebrity-real-estate/chris-pratt-katherine-schwarzenegger-sell-california-mansion-under-asking-price"
        )
        self.assertEqual(celeb["band"], "irrelevant")

    def test_non_us_listing_domain_is_irrelevant_and_non_us_decor_is_uncertain(self):
        rightmove = score_url("rightmove.co.uk/property-to-rent/find.html")
        self.assertEqual(rightmove["band"], "irrelevant")

        remax_ca = score_url("remax.ca/on/toronto-real-estate")
        self.assertEqual(remax_ca["band"], "irrelevant")

        uk_decor = score_url("idealhome.co.uk/living-room/interior-design-ideas")
        self.assertEqual(uk_decor["band"], "uncertain")
        self.assertTrue(uk_decor["needs_review"])

    def test_recipes_and_exclusions_on_home_sites(self):
        recipe = score_url("countryliving.com/food-drinks/g987/vegetarian-soup-recipes")
        self.assertEqual(recipe["band"], "irrelevant")

        gift = score_url("goodhousekeeping.com/holidays/gift-ideas/g12345/best-gifts-for-moms")
        self.assertEqual(gift["band"], "irrelevant")

        sports = score_url("jsonline.com/sports")
        self.assertEqual(sports["band"], "irrelevant")

        gaming = score_url("rockpapershotgun.com/elden-ring-boss-locations")
        self.assertEqual(gaming["band"], "irrelevant")

        weather = score_url("weather.com/weather/today")
        self.assertEqual(weather["band"], "irrelevant")

        commercial = score_url("example.com/commercial-real-estate/office-space-trends")
        self.assertEqual(commercial["band"], "irrelevant")

    def test_adjacent_relevant_topics_from_brief(self):
        backsplash = score_url("housebeautiful.com/room-decorating/kitchens/g70392549/best-kitchen-backsplash-ideas")
        self.assertEqual(backsplash["band"], "relevant")

        paint = score_url("goodhousekeeping.com/home/decorating-ideas/g73533444/bedroom-paint-colors")
        self.assertEqual(paint["band"], "relevant")

        mortgage = score_url("example.com/mortgage-rates-first-time-buyer-guide")
        self.assertEqual(mortgage["band"], "relevant")

        tax = score_url("realtor.com/news/real-estate-news/capital-gains-tax-study-keeps-600k-homes-off-the-market-nar-study-2026")
        self.assertEqual(tax["band"], "relevant")

    def test_opaque_and_insufficient_evidence_urls_stay_uncertain(self):
        en_as = score_url(parse_url("en.as.com"))
        self._assert_schema(en_as)
        self.assertEqual(en_as["band"], "uncertain")
        self.assertTrue(en_as["needs_review"])

        taboola = score_url("atlas.taboolanews.com/video-page/2220350646723528326")
        self.assertEqual(taboola["band"], "uncertain")
        self.assertTrue(taboola["needs_review"])

        generic_news = score_url("monvalleyindependent.com/2026/11/30/john-mcluckie-20261130-0736-520527")
        self.assertEqual(generic_news["band"], "uncertain")
        self.assertTrue(generic_news["needs_review"])

        bare_home_domain = score_url("goodhousekeeping.com")
        self.assertEqual(bare_home_domain["band"], "uncertain")
        self.assertTrue(bare_home_domain["needs_review"])

    def test_mixed_signals_stay_uncertain_for_review(self):
        napkin = score_url("goodhousekeeping.com/home/craft-ideas/a74471010/napkin-folding-ideas")
        self.assertEqual(napkin["band"], "uncertain")
        self.assertTrue(napkin["needs_review"])

        holiday_decor = score_url("countryliving.com/home-design/decorating-ideas/g316/decorate-mini-christmas-trees")
        self.assertEqual(holiday_decor["band"], "uncertain")
        self.assertTrue(holiday_decor["needs_review"])

        # Domain-specific check: realtor.com root is not automatically relevant without path evidence.
        root = score_url("realtor.com")
        self.assertEqual(root["band"], "uncertain")
        self.assertTrue(root["needs_review"])

    def test_celebrity_full_name_phrases_vs_ambiguous_single_names(self):
        # Negative: ambiguous single name "taylor" must not trigger celebrity exclusion.
        lord_taylor = score_url("jerseydigs.com/lord-taylor-site-westfield-sold")
        self.assertNotEqual(lord_taylor["band"], "irrelevant")
        self.assertEqual(lord_taylor["band"], "uncertain")
        self.assertTrue(lord_taylor["needs_review"])

        # Positive exclusion: full celebrity names still trigger exclusion.
        taylor_swift = score_url("example.com/news/taylor-swift-buys-new-tour-bus")
        self.assertEqual(taylor_swift["band"], "irrelevant")

        prince_harry = score_url("people.com/prince-harry-hint-meghan-markle-magic-radio-show-12291738")
        self.assertEqual(prince_harry["band"], "irrelevant")

    def test_for_sale_requires_housing_context(self):
        # Negative: non-housing "for sale" URLs must not score relevant.
        trucks = score_url("commercialtrucktrader.com/trucks-for-sale")
        self.assertNotEqual(trucks["band"], "relevant")

        rvs = score_url("rvtrader.com/class-b/rvs-for-sale")
        self.assertNotEqual(rvs["band"], "relevant")

        # Positive: housing-specific "for sale" phrases score relevant.
        homes = score_url("example.com/homes-for-sale/austin-tx")
        self.assertEqual(homes["band"], "relevant")

        townhomes = score_url("example.com/townhomes-for-sale/charlotte-nc")
        self.assertEqual(townhomes["band"], "relevant")

    def test_ranch_and_backyard_require_housing_context(self):
        # Negative: non-housing uses of "ranch" and "backyard" must not score relevant.
        chex = score_url("thenovicechefblog.com/cheesy-ranch-chex-mix")
        self.assertNotEqual(chex["band"], "relevant")

        cat = score_url(
            "yahoo.com/creators/lifestyle/story/woman-thinks-her-favorite-backyard-cat-is-moving-away-but-his-owner-returns-with-an-unexpected-offer-181309692.html"
        )
        self.assertNotEqual(cat["band"], "relevant")

        # Positive: housing/landscaping phrases score relevant.
        ranch_home = score_url("example.com/design/single-story-ranch-home-floor-plans")
        self.assertEqual(ranch_home["band"], "relevant")

        backyard = score_url("example.com/outdoor/backyard-landscaping-ideas")
        self.assertEqual(backyard["band"], "relevant")

    def test_cctld_without_path_geography_routes_to_review(self):
        uk_generic = score_url("rightmove.co.uk/news/mortgage-rate-update")
        self.assertEqual(uk_generic["band"], "uncertain")
        self.assertTrue(uk_generic["needs_review"])

        uk_listing = score_url("rightmove.co.uk/property-for-sale/find.html")
        self.assertEqual(uk_listing["band"], "irrelevant")

    def test_realtor_zillow_address_place_name_collisions_fixed(self):
        # Positive: weather/sports words inside city or street names must NOT exclude listings.
        hurricane_wv = score_url("realtor.com/realestateandhomes-search/hurricane_wv")
        self.assertEqual(hurricane_wv["band"], "relevant")
        self.assertFalse(hurricane_wv["needs_review"])

        hurricane_ut = score_url("realtor.com/realestateandhomes-search/hurricane_ut")
        self.assertEqual(hurricane_ut["band"], "relevant")

        sport_hill = score_url("realtor.com/realestateandhomes-detail/24-sport-hill-st_branchdale_pa_17923_m36688-27526")
        self.assertEqual(sport_hill["band"], "relevant")
        self.assertFalse(sport_hill["needs_review"])

        # Negative: actual weather/sports/rental paths still stay excluded.
        zillow_rent = score_url("zillow.com/homes/for_rent")
        self.assertEqual(zillow_rent["band"], "irrelevant")

        realtor_news_weather = score_url("realtor.com/news/trends/hurricane-damage-insurance-forecast")
        self.assertNotEqual(realtor_news_weather["band"], "relevant")

        weather_page = score_url("weather.com/weather/today")
        self.assertEqual(weather_page["band"], "irrelevant")

        sports_page = score_url("jsonline.com/sports")
        self.assertEqual(sports_page["band"], "irrelevant")


if __name__ == "__main__":
    unittest.main()
