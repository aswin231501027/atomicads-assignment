from pathlib import Path
import tempfile
import unittest

from src.crawler import (
    HttpResponse,
    PoliteCrawler,
    assess_crawl_eligibility,
    build_crawl_diagnostic_row,
    clear_robots_redirect_cache,
    extract_readable_content,
    select_crawl_batch,
)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _make_html(title: str, body: str, desc: str = "", extra_head: str = "") -> str:
    return (
        f"<!doctype html><html><head><title>{title}</title>"
        f'<meta name="description" content="{desc}">{extra_head}'
        f"<style>.x{{color:red}}</style></head>"
        f"<body><nav>Menu links here</nav>"
        f"<main><h1>{title}</h1><p>{body}</p></main>"
        f"<script>console.log('ignored script text')</script>"
        f"<footer>Copyright footer</footer></body></html>"
    )


class EligibilityAndBudgetTests(unittest.TestCase):
    def test_eligibility_rules(self):
        # Insufficient evidence -> eligible (tier 3)
        en_as = assess_crawl_eligibility("en.as.com")
        self.assertTrue(en_as["eligible"])
        self.assertIn("insufficient_url_evidence", en_as["reasons"])
        self.assertEqual(en_as["priority_tier"], 3)

        # Conflicting news /real-estate/ section -> eligible (tier 3) even though URL score is relevant
        nypost = assess_crawl_eligibility(
            "nypost.com/2026/11/09/real-estate/inside-jensen-huangs-38m-san-francisco-mansion"
        )
        self.assertTrue(nypost["eligible"])
        self.assertIn("conflicting_news_real_estate_section", nypost["reasons"])

        # Mixed signals -> eligible (tier 3)
        holiday = assess_crawl_eligibility(
            "countryliving.com/home-design/decorating-ideas/g316/decorate-mini-christmas-trees"
        )
        self.assertTrue(holiday["eligible"])
        self.assertIn("mixed_url_signals", holiday["reasons"])

        # Opaque URL -> eligible (tier 2)
        taboola = assess_crawl_eligibility("atlas.taboolanews.com/video-page/2220350646723528326")
        self.assertTrue(taboola["eligible"])
        self.assertIn("uncertain_url_score", taboola["reasons"])

        # Clear US Realtor listing and clear exclusions -> NOT eligible
        realtor = assess_crawl_eligibility("realtor.com/realestateandhomes-search/austin_tx")
        self.assertFalse(realtor["eligible"])

        recipe = assess_crawl_eligibility("countryliving.com/food-drinks/g987/vegetarian-soup-recipes")
        self.assertFalse(recipe["eligible"])

    def test_high_sampled_count_does_not_override_eligibility_and_budgets_work(self):
        records = [
            # Huge traffic, but clearly eligible=False -> must NOT be selected!
            {"source_log": "match_log", "url": "realtor.com/realestateandhomes-search/austin_tx", "sampled_count": 99999},
            # Same base domain across subdomains shares per-domain budget.
            {"source_log": "miss_log", "url": "atlas.taboolanews.com/video-page/111111", "sampled_count": 50},
            {"source_log": "miss_log", "url": "news.taboolanews.com/video-page/222222", "sampled_count": 40},
            {"source_log": "miss_log", "url": "other.example.com/opaque/333333", "sampled_count": 30},
            {"source_log": "miss_log", "url": "third.example.org/opaque/444444", "sampled_count": 10},
        ]
        selected, deferred, ineligible = select_crawl_batch(records, max_total=2, max_per_domain=1)

        self.assertEqual([r["url"] for r in ineligible], ["realtor.com/realestateandhomes-search/austin_tx"])
        self.assertEqual(
            [r["url"] for r in selected],
            ["atlas.taboolanews.com/video-page/111111", "other.example.com/opaque/333333"],
        )
        defer_map = {r["url"]: r["defer_reason"] for r in deferred}
        self.assertEqual(defer_map["news.taboolanews.com/video-page/222222"], "domain_budget_exhausted")
        self.assertEqual(defer_map["third.example.org/opaque/444444"], "total_budget_exhausted")


class ContentExtractionTests(unittest.TestCase):
    def test_extract_strips_boilerplate_and_keeps_metadata(self):
        html = _make_html(
            "Kitchen Remodel Costs 2026",
            "Detailed breakdown of cabinetry, countertops, and layout planning for homeowners.",
            desc="How to budget for a kitchen renovation.",
        )
        out = extract_readable_content(html)
        self.assertEqual(out["title"], "Kitchen Remodel Costs 2026")
        self.assertEqual(out["meta_description"], "How to budget for a kitchen renovation.")
        self.assertEqual(out["headings"], ["Kitchen Remodel Costs 2026"])
        self.assertIn("cabinetry", out["text_excerpt"])
        self.assertNotIn("ignored script text", out["text_excerpt"])
        self.assertNotIn("Menu links here", out["text_excerpt"])
        self.assertNotIn("Copyright footer", out["text_excerpt"])

    def test_extract_strips_related_links_and_readers_also_read(self):
        html = (
            "<!doctype html><html><head><title>How to Test for Mold in Your House</title></head>"
            "<body><main><h1>How to Test for Mold in Your House</h1>"
            "<p>Check damp bathrooms and basements for mold growth and moisture leaks.</p>"
            '<div class="related-articles"><a href="/paint">Bedroom paint color ideas</a></div>'
            "<h2>Readers Also Read</h2>"
            "<p>Best kitchen remodel backsplash trends and mortgage rates guide.</p>"
            "</main></body></html>"
        )
        out = extract_readable_content(html)
        self.assertIn("moisture leaks", out["text_excerpt"])
        self.assertNotIn("Bedroom paint", out["text_excerpt"])
        self.assertNotIn("Readers Also Read", out["headings"])
        self.assertNotIn("mortgage rates", out["text_excerpt"])


class PoliteCrawlerTests(unittest.TestCase):
    def _crawler(self, tmpdir: str, routes: dict, clock: _FakeClock | None = None):
        calls: list[str] = []

        def fake_get(url: str, timeout: float, ua: str) -> HttpResponse:
            calls.append(url)
            action = routes.get(url)
            if isinstance(action, Exception):
                raise action
            if action is None:
                return HttpResponse(status=404, final_url=url, content_type="text/plain", body="")
            return action

        clk = clock or _FakeClock()
        crawler = PoliteCrawler(
            cache_dir=Path(tmpdir) / "cache",
            min_delay_seconds=1.5,
            http_get=fake_get,
            time_fn=clk.time,
            sleep_fn=clk.sleep,
        )
        return crawler, calls, clk

    def test_success_rate_limit_and_cache_reuse(self):
        routes = {
            "https://example.com/robots.txt": HttpResponse(200, "https://example.com/robots.txt", "text/plain", "User-agent: *\nAllow: /"),
            "https://example.com/page-1": HttpResponse(200, "https://example.com/page-1", "text/html", _make_html("Home Financing Guide", "Compare fixed-rate mortgages and down payment assistance options for first-time buyers.")),
            "https://example.com/page-2": HttpResponse(200, "https://example.com/page-2", "text/html", _make_html("Neighborhood Guide", "Overview of schools, commute times, and parks for relocating families.")),
        }
        with tempfile.TemporaryDirectory() as tmp:
            crawler, calls, clk = self._crawler(tmp, routes)
            r1 = crawler.fetch("example.com/page-1")
            r2 = crawler.fetch("example.com/page-2")
            r1_cached = crawler.fetch("example.com/page-1")

            self.assertEqual(r1["status"], "ok")
            self.assertEqual(r1["cache_status"], "miss_fetched")
            self.assertEqual(r1["robots_status"], "allowed")
            self.assertEqual(r2["status"], "ok")
            self.assertEqual(r1_cached["cache_status"], "hit")
            # Only 3 network calls total: robots.txt, page-1, page-2 (cache hit skips network)
            self.assertEqual(len(calls), 3)
            # Enforced >= 1.5s delay between robots.txt -> page-1 and page-1 -> page-2
            self.assertEqual(len(clk.sleeps), 2)
            self.assertTrue(all(s >= 1.5 for s in clk.sleeps))

    def test_robots_disallow_and_unavailable_fail_conservatively(self):
        routes = {
            "https://blocked.example.com/robots.txt": HttpResponse(200, "https://blocked.example.com/robots.txt", "text/plain", "User-agent: *\nDisallow: /private/"),
            "https://down.example.com/robots.txt": HttpResponse(503, "https://down.example.com/robots.txt", "text/plain", "Unavailable"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            crawler, calls, _ = self._crawler(tmp, routes)
            disallowed = crawler.fetch("blocked.example.com/private/story")
            unavailable = crawler.fetch("down.example.com/story")
            unavailable_cached = crawler.fetch("down.example.com/story")

            self.assertEqual(disallowed["status"], "blocked_robots_disallow")
            self.assertNotIn("https://blocked.example.com/private/story", calls)
            self.assertEqual(unavailable["status"], "blocked_robots_unavailable")
            self.assertNotIn("https://down.example.com/story", calls)
            self.assertEqual(unavailable_cached["cache_status"], "hit")
            self.assertEqual(len(calls), 2)

    def test_robots_404_allows_fetch_conservatively(self):
        routes = {
            "https://norobots.example.com/story": HttpResponse(200, "https://norobots.example.com/story", "text/html", _make_html("New Townhomes", "Explore energy-efficient single-family homes and townhomes built for growing households.")),
        }
        with tempfile.TemporaryDirectory() as tmp:
            crawler, _, _ = self._crawler(tmp, routes)
            res = crawler.fetch("norobots.example.com/story")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["robots_status"], "not_found_allowed")

    def test_failures_gates_redirects_and_fallback_scored_from(self):
        routes = {
            "https://a.example.com/robots.txt": HttpResponse(404, "https://a.example.com/robots.txt", "text/plain", ""),
            "https://a.example.com/timeout": TimeoutError("timed out"),
            "https://a.example.com/forbidden": HttpResponse(403, "https://a.example.com/forbidden", "text/html", "Forbidden"),
            "https://a.example.com/rate": HttpResponse(429, "https://a.example.com/rate", "text/plain", "Too many requests"),
            "https://a.example.com/captcha": HttpResponse(200, "https://a.example.com/captcha", "text/html", "<html><title>Just a moment</title><body>Verify you are human captcha</body></html>"),
            "https://a.example.com/pdf": HttpResponse(200, "https://a.example.com/pdf", "application/pdf", "%PDF-1.4"),
            "https://a.example.com/empty": HttpResponse(200, "https://a.example.com/empty", "text/html", "<html><body><script>var x=1;</script></body></html>"),
            "https://a.example.com/login-redir": HttpResponse(302, "https://a.example.com/login?next=/story", "text/html", ""),
            "https://a.example.com/redir": HttpResponse(301, "https://a.example.com/final", "text/html", ""),
            "https://a.example.com/final": HttpResponse(200, "https://a.example.com/final", "text/html", _make_html("Final Page", "Complete homebuying guide covering inspections, closing costs, and appraisals.")),
        }
        with tempfile.TemporaryDirectory() as tmp:
            crawler, _, _ = self._crawler(tmp, routes)
            self.assertEqual(crawler.fetch("a.example.com/timeout")["status"], "timeout")
            self.assertEqual(crawler.fetch("a.example.com/forbidden")["status"], "blocked_http")
            self.assertEqual(crawler.fetch("a.example.com/rate")["status"], "rate_limited")
            self.assertEqual(crawler.fetch("a.example.com/captcha")["status"], "blocked_paywall_or_challenge")
            self.assertEqual(crawler.fetch("a.example.com/pdf")["status"], "non_html")
            self.assertEqual(crawler.fetch("a.example.com/empty")["status"], "empty_extraction")
            self.assertEqual(crawler.fetch("a.example.com/login-redir")["status"], "blocked_paywall_or_login")
            self.assertEqual(crawler.fetch("a.example.com/redir")["status"], "ok")

            plan_item = {
                "source_log": "miss_log",
                "url": "a.example.com/forbidden",
                "sampled_count": 19,
                "url_score": 50,
                "url_band": "uncertain",
                "url_reason": "No clear relevant or excluded topic clues in URL",
                "eligibility_reasons": ["uncertain_url_score"],
                "priority_tier": 2,
            }
            diag = build_crawl_diagnostic_row(plan_item, crawler.fetch("a.example.com/forbidden"))
            self.assertEqual(diag["scored_from"], "crawl_failed")
            self.assertEqual(diag["url_score"], 50)
            self.assertEqual(diag["cache_status"], "hit")

    def test_robots_same_site_www_redirect_and_rate_limit(self):
        routes = {
            "https://example.com/robots.txt": HttpResponse(301, "https://www.example.com/robots.txt", "text/plain", ""),
            "https://www.example.com/robots.txt": HttpResponse(200, "https://www.example.com/robots.txt", "text/plain", "User-agent: *\nAllow: /"),
            "https://example.com/page": HttpResponse(200, "https://example.com/page", "text/html", _make_html("Home Guide", "Detailed home buying checklist covering financing, inspections, and closing.")),
        }
        with tempfile.TemporaryDirectory() as tmp:
            crawler, calls, clk = self._crawler(tmp, routes)
            res = crawler.fetch("example.com/page")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["robots_status"], "allowed")
            self.assertEqual(calls, ["https://example.com/robots.txt", "https://www.example.com/robots.txt", "https://example.com/page"])
            # Rate limit enforced between robots hop 1 -> hop 2 -> page fetch
            self.assertEqual(len(clk.sleeps), 2)
            self.assertTrue(all(s >= 1.5 for s in clk.sleeps))

    def test_robots_redirect_loop_cross_domain_and_too_many_fail_closed(self):
        routes = {
            "https://loop.example.com/robots.txt": HttpResponse(301, "https://www.loop.example.com/robots.txt", "text/plain", ""),
            "https://www.loop.example.com/robots.txt": HttpResponse(302, "https://loop.example.com/robots.txt", "text/plain", ""),
            "https://ext.example.com/robots.txt": HttpResponse(301, "https://other-domain.net/robots.txt", "text/plain", ""),
            "https://hop0.example.com/robots.txt": HttpResponse(301, "https://hop1.example.com/robots.txt", "text/plain", ""),
            "https://hop1.example.com/robots.txt": HttpResponse(301, "https://hop2.example.com/robots.txt", "text/plain", ""),
            "https://hop2.example.com/robots.txt": HttpResponse(301, "https://hop3.example.com/robots.txt", "text/plain", ""),
        }
        with tempfile.TemporaryDirectory() as tmp:
            clk = _FakeClock()
            calls: list[str] = []
            def fake_get(url, timeout, ua):
                calls.append(url)
                return routes[url]
            crawler = PoliteCrawler(cache_dir=Path(tmp) / "cache", max_redirects=2, http_get=fake_get, time_fn=clk.time, sleep_fn=clk.sleep)

            loop_res = crawler.fetch("loop.example.com/a")
            ext_res = crawler.fetch("ext.example.com/a")
            hop_res = crawler.fetch("hop0.example.com/a")
            self.assertEqual(loop_res["robots_status"], "unavailable_redirect_loop")
            self.assertEqual(ext_res["robots_status"], "unavailable_cross_domain_redirect")
            self.assertEqual(hop_res["robots_status"], "unavailable_too_many_redirects")
            self.assertNotIn("https://other-domain.net/robots.txt", calls)

    def test_clear_robots_redirect_cache_preserves_ok_and_timeout(self):
        routes = {
            "https://redir.example.com/robots.txt": HttpResponse(301, "https://www.redir.example.com/robots.txt", "text/plain", ""),
            "https://www.redir.example.com/robots.txt": HttpResponse(200, "https://www.redir.example.com/robots.txt", "text/plain", "User-agent: *\nAllow: /"),
            "https://redir.example.com/page": HttpResponse(200, "https://redir.example.com/page", "text/html", _make_html("Recovered Page", "This page is fetched cleanly after clearing the old robots redirect failure.")),
            "https://ok.example.com/robots.txt": HttpResponse(404, "https://ok.example.com/robots.txt", "text/plain", ""),
            "https://ok.example.com/page": HttpResponse(200, "https://ok.example.com/page", "text/html", _make_html("Already OK", "Successful page content should remain cached without being refetched.")),
            "https://slow.example.com/robots.txt": HttpResponse(404, "https://slow.example.com/robots.txt", "text/plain", ""),
            "https://slow.example.com/page": TimeoutError("slow"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            crawler, calls, _ = self._crawler(tmp, routes)
            self.assertEqual(crawler.fetch("ok.example.com/page")["status"], "ok")
            self.assertEqual(crawler.fetch("slow.example.com/page")["status"], "timeout")

            # Seed a synthetic old 301 robots failure + page failure
            old_crawler, _, _ = self._crawler(tmp, {"https://redir.example.com/robots.txt": HttpResponse(301, "https://www.redir.example.com/robots.txt", "text/plain", "")})
            # Write old-format cache entries manually
            import json
            (cache_dir / "robots" / "old_redir.json").write_text(
                json.dumps({"origin": "https://redir.example.com", "status": "unavailable_http_301", "body": ""}),
                encoding="utf-8",
            )
            (cache_dir / "pages" / "old_redir_page.json").write_text(
                json.dumps({"url": "redir.example.com/page", "status": "blocked_robots_unavailable", "robots_status": "unavailable_http_301"}),
                encoding="utf-8",
            )

            cleared, affected = clear_robots_redirect_cache(cache_dir)
            self.assertEqual(cleared, 1)
            self.assertEqual(affected, ["redir.example.com/page"])

            # Existing ok page stays cached (no new fetch)
            calls_before = len(calls)
            self.assertEqual(crawler.fetch("ok.example.com/page")["cache_status"], "hit")
            self.assertEqual(crawler.fetch("slow.example.com/page")["cache_status"], "hit")
            self.assertEqual(len(calls), calls_before)
            # Affected page retries cleanly
            self.assertEqual(crawler.fetch("redir.example.com/page")["status"], "ok")


if __name__ == "__main__":
    unittest.main()
