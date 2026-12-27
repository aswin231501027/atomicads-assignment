import unittest

from src.url_parser import parse_url, split_host


class HostSplittingTests(unittest.TestCase):
    def test_standard_com_domain(self):
        self.assertEqual(split_host("news.example.com"), ("news", "example.com", "example", "com"))

    def test_multipart_public_suffix_co_uk(self):
        self.assertEqual(split_host("example.co.uk"), ("", "example.co.uk", "example", "co.uk"))
        self.assertEqual(split_host("games.dailymail.co.uk"), ("games", "dailymail.co.uk", "dailymail", "co.uk"))

    def test_other_dataset_multipart_suffixes(self):
        self.assertEqual(split_host("houzz.com.au"), ("", "houzz.com.au", "houzz", "com.au"))
        self.assertEqual(split_host("yourhomeandgarden.co.nz"), ("", "yourhomeandgarden.co.nz", "yourhomeandgarden", "co.nz"))
        self.assertEqual(split_host("letras.mus.br"), ("", "letras.mus.br", "letras", "mus.br"))
        self.assertEqual(split_host("recettes.qc.ca"), ("", "recettes.qc.ca", "recettes", "qc.ca"))

    def test_multi_level_subdomain(self):
        self.assertEqual(split_host("ar.mail.yahoo.com"), ("ar.mail", "yahoo.com", "yahoo", "com"))

    def test_custom_public_suffix_extension(self):
        self.assertEqual(
            split_host("blog.example.org.example", public_suffixes={"org.example"}),
            ("blog", "example.org.example", "example", "org.example"),
        )

    def test_ip_address(self):
        self.assertEqual(split_host("127.0.0.1"), ("", "127.0.0.1", "127.0.0.1", ""))


class UrlParserTests(unittest.TestCase):
    def test_dated_article_url(self):
        parsed = parse_url("nypost.com/2026/11/09/real-estate/inside-jensen-huangs-38m-san-francisco-mansion")
        self.assertEqual(parsed.base_domain, "nypost.com")
        self.assertEqual(parsed.date_hint, "2026-11-09")
        self.assertEqual(parsed.page_type_hint, "article_like")
        self.assertEqual(parsed.path_tokens, ("real", "estate"))
        self.assertIn("mansion", parsed.slug_tokens)
        self.assertIn("san", parsed.slug_tokens)
        self.assertIn("francisco", parsed.slug_tokens)
        self.assertNotIn("2026", parsed.tokens)
        self.assertNotIn("11", parsed.tokens)
        self.assertNotIn("09", parsed.tokens)

    def test_hearst_style_id_and_section(self):
        parsed = parse_url("goodhousekeeping.com/home/craft-ideas/a74471010/napkin-folding-ideas")
        self.assertTrue(parsed.has_id_pattern)
        self.assertEqual(parsed.page_type_hint, "article_like")
        self.assertEqual(parsed.path_tokens, ("home", "craft", "ideas"))
        self.assertEqual(parsed.slug_tokens, ("napkin", "folding", "ideas"))
        self.assertNotIn("a74471010", parsed.tokens)
        self.assertIn("a74471010", parsed.dropped_tokens)

    def test_realtor_detail_and_search_urls(self):
        detail = parse_url(
            "realtor.com/realestateandhomes-detail/12420-fox-lair-dr_collierville_tn_38017_m86741-24506"
        )
        self.assertEqual(detail.page_type_hint, "detail_like")
        self.assertTrue(detail.has_id_pattern)
        self.assertIn("collierville", detail.slug_tokens)
        self.assertNotIn("38017", detail.slug_tokens)
        self.assertNotIn("m86741", detail.slug_tokens)
        self.assertNotIn("24506", detail.slug_tokens)

        search = parse_url("realtor.com/realestateandhomes-search/st.-louis_mo/pg-2")
        self.assertEqual(search.page_type_hint, "search_like")
        self.assertEqual(search.extension, "")
        self.assertNotIn("pg-2", search.tokens)
        self.assertIn("louis", search.path_tokens)

    def test_extension_stripping_and_trailing_numeric_id(self):
        parsed = parse_url(
            "nhregister.com/realestate/article/the-old-farmer-s-almanac-predicts-an-unusual-20802005.php"
        )
        self.assertEqual(parsed.extension, "php")
        self.assertTrue(parsed.has_id_pattern)
        self.assertEqual(parsed.page_type_hint, "article_like")
        self.assertNotIn("php", parsed.tokens)
        self.assertNotIn("20802005", parsed.tokens)
        self.assertNotIn("s", parsed.slug_tokens)
        self.assertIn("almanac", parsed.slug_tokens)

    def test_root_and_section_hints(self):
        root = parse_url("livability.com")
        self.assertEqual(root.depth, 0)
        self.assertEqual(root.page_type_hint, "root")
        self.assertEqual(root.tokens, ("livability",))

        section = parse_url("jsonline.com/sports")
        self.assertEqual(section.depth, 1)
        self.assertEqual(section.page_type_hint, "section_like")
        self.assertEqual(section.path_tokens, ())
        self.assertEqual(section.slug_tokens, ("sports",))

    def test_percent_encoding_uuid_and_unicode(self):
        encoded = parse_url("faceit.com/en/matchmaking/3aced33b-f21c-450c-91d5-10535164e0ab/north%20america%205v5%20queue")
        self.assertTrue(encoded.has_id_pattern)
        self.assertNotIn("en", encoded.tokens)
        self.assertNotIn("3aced33b", encoded.tokens)
        self.assertIn("north", encoded.slug_tokens)
        self.assertIn("america", encoded.slug_tokens)
        self.assertIn("5v5", encoded.slug_tokens)

        unicode_url = parse_url("lotr.fandom.com/wiki/ar-pharazôn")
        self.assertIn("non_ascii", unicode_url.warnings)
        self.assertEqual(unicode_url.subdomain, "lotr")
        self.assertEqual(unicode_url.base_domain, "fandom.com")
        self.assertIn("pharazôn", unicode_url.slug_tokens)

    def test_scheme_query_fragment_and_www(self):
        parsed = parse_url("https://WWW.Example.co.uk/home-design/living-room/?utm_source=test#top")
        self.assertEqual(parsed.host, "www.example.co.uk")
        self.assertEqual(parsed.base_domain, "example.co.uk")
        self.assertEqual(parsed.public_suffix, "co.uk")
        self.assertEqual(parsed.normalized_url, "www.example.co.uk/home-design/living-room")
        self.assertNotIn("www", parsed.domain_tokens)
        self.assertEqual(parsed.domain_tokens, ("example",))
        self.assertIn("has_scheme", parsed.warnings)
        self.assertIn("has_query", parsed.warnings)
        self.assertIn("has_fragment", parsed.warnings)

    def test_inline_iso_date(self):
        parsed = parse_url("example.com/news/housing-starts-2026-11-15-report")
        self.assertEqual(parsed.date_hint, "2026-11-15")
        self.assertEqual(parsed.page_type_hint, "article_like")
        self.assertIn("housing", parsed.slug_tokens)
        self.assertIn("report", parsed.slug_tokens)
        self.assertNotIn("2026", parsed.slug_tokens)
        self.assertNotIn("15", parsed.slug_tokens)

    def test_empty_url(self):
        parsed = parse_url("   ")
        self.assertEqual(parsed.warnings, ("empty_url",))
        self.assertEqual(parsed.tokens, ())
        self.assertTrue(parsed.insufficient_url_evidence)

    def test_insufficient_url_evidence_keeps_host_and_domain_label(self):
        parsed = parse_url("en.as.com")
        self.assertEqual(parsed.host, "en.as.com")
        self.assertEqual(parsed.base_domain, "as.com")
        self.assertEqual(parsed.domain_label, "as")
        self.assertEqual(parsed.tokens, ())
        self.assertTrue(parsed.insufficient_url_evidence)

        clear = parse_url("realtor.com/realestateandhomes-search/austin_tx")
        self.assertFalse(clear.insufficient_url_evidence)

    def test_alphanumeric_domain_and_country_token_preserved(self):
        dom = parse_url("13newsnow.com")
        self.assertEqual(dom.domain_tokens, ("13newsnow",))
        self.assertEqual(dom.tokens, ("13newsnow",))

        country = parse_url("example.com/us/housing-market")
        self.assertIn("us", country.path_tokens)


if __name__ == "__main__":
    unittest.main()
