"""Stage 3: deterministic crawl eligibility, polite fetching, and local caching.

Uses only the Python standard library. Key design rules:
- High `sampled_count` NEVER overrides URL-first eligibility; it only prioritizes
  among URLs that qualify for crawling.
- Every URL is checked against `robots.txt` using a descriptive user agent,
  enforces >= 1.0s between requests to the same base domain, and caches both
  successes and failures locally under `cache/`.
- Redirects, timeouts, inaccessible robots files, bot/CAPTCHA/paywall gates,
  and empty extractions are handled conservatively — never bypassed.
- Failed or insufficient fetches retain the exact URL-only score and report
  `scored_from="crawl_failed"`; no URL is silently omitted.
- Diagnostic outputs stay separate from the assignment's exact output schemas.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from typing import Callable, Iterable, Optional, Tuple
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from src.url_parser import ParsedURL, parse_url
from src.url_scorer import score_url

USER_AGENT = "ContextIQ-AssignmentBot/0.1 (educational contextual targeting study; respects robots.txt)"
MIN_DOMAIN_DELAY_SECONDS = 1.0
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_REDIRECTS = 5
MAX_TEXT_EXCERPT_CHARS = 2000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB cap per page
MIN_READABLE_CHARS = 40

# Publishers whose `/real-estate/` sections frequently mix homebuying with
# celebrity, labor, dating, REIT, humor, or human-interest stories.
CONFLICTING_REAL_ESTATE_PUBLISHERS: frozenset[str] = frozenset(
    {
        "nypost.com",
        "dailymail.com",
        "thestreet.com",
        "boredpanda.com",
        "yahoo.com",
        "inquirer.com",
        "chicagotribune.com",
        "pagesix.com",
        "people.com",
        "usatoday.com",
        "cnbc.com",
        "forbes.com",
        "businessinsider.com",
        "cnn.com",
        "foxnews.com",
    }
)

# Conservative gate/paywall indicators in URL or response body/title.
_AUTH_REDIRECT_PATH_RE = re.compile(r"(?:^|/)(?:login|signin|sign-in|subscribe|subscription|paywall|register|account)(?:/|$|\?)", re.I)
_GATE_TEXT_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("cf-chl-", "cloudflare_challenge"),
    ("cf_chl_", "cloudflare_challenge"),
    ("attention required! | cloudflare", "cloudflare_challenge"),
    ("verify you are human", "bot_challenge"),
    ("are you a robot", "bot_challenge"),
    ("client challenge", "captcha_challenge"),
    ("recaptcha", "captcha_challenge"),
    ("hcaptcha", "captcha_challenge"),
    ("captcha", "captcha_challenge"),
    ("access denied", "access_denied"),
    ("enable javascript and cookies to continue", "js_cookie_gate"),
    ("subscribe to continue reading", "paywall_detected"),
    ("already a subscriber? log in", "paywall_detected"),
    ("this content is for subscribers", "paywall_detected"),
    ("sign in to read", "paywall_detected"),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _ensure_https_url(raw_url: str) -> str:
    text = raw_url.strip()
    if re.match(r"^https?://", text, re.I):
        return text
    return f"https://{text}"


def _url_cache_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def _host_cache_key(origin: str) -> str:
    return hashlib.sha256(origin.encode("utf-8")).hexdigest()[:24]


# ---------------------------------------------------------------------------
# 1. Deterministic crawl eligibility & prioritization
# ---------------------------------------------------------------------------


def assess_crawl_eligibility(
    raw_url: str,
    parsed: Optional[ParsedURL] = None,
    score_result: Optional[dict] = None,
) -> dict:
    """Decide deterministically whether a URL qualifies for selective crawling.

    Note: `sampled_count` is deliberately NOT an input here so high traffic
    alone can never override the URL-first crawl rule.
    """
    p = parsed if parsed is not None else parse_url(raw_url)
    s = score_result if score_result is not None else score_url(p)
    reasons: list[str] = []
    priority_tier = 0

    if p.insufficient_url_evidence:
        reasons.append("insufficient_url_evidence")
        priority_tier = max(priority_tier, 3)

    if s["reason"].startswith("Mixed signals:"):
        reasons.append("mixed_url_signals")
        priority_tier = max(priority_tier, 3)

    # Generic news/tabloid/finance `/real-estate/` pages often score relevant
    # from the section name alone even when the slug is celebrity, humor, or
    # human-interest. Flag them as conflicting clues for selective crawling.
    path_lower = p.path.lower()
    if p.base_domain in CONFLICTING_REAL_ESTATE_PUBLISHERS and (
        "real-estate" in path_lower or "realestate" in path_lower
    ):
        reasons.append("conflicting_news_real_estate_section")
        priority_tier = max(priority_tier, 3)

    if s["band"] == "uncertain":
        reasons.append("uncertain_url_score")
        priority_tier = max(priority_tier, 2)
    elif s.get("needs_review"):
        reasons.append("flagged_needs_review")
        priority_tier = max(priority_tier, 2)

    return {
        "eligible": len(reasons) > 0,
        "reasons": reasons,
        "priority_tier": priority_tier,
        "url_score": s["score"],
        "url_band": s["band"],
        "url_reason": s["reason"],
    }


def select_crawl_batch(
    records: Iterable[dict],
    max_total: int = 50,
    max_per_domain: int = 5,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Prioritize eligible URLs under total and per-domain budgets.

    Each input record should contain `url`, `sampled_count`, and optionally
    `source_log`. Returns `(selected, budget_deferred, ineligible)`.
    """
    eligible: list[dict] = []
    ineligible: list[dict] = []

    for rec in records:
        url = rec["url"].strip()
        parsed = rec.get("parsed") or parse_url(url)
        scored = rec.get("score_result") or score_url(parsed)
        elig = assess_crawl_eligibility(url, parsed=parsed, score_result=scored)
        item = {
            "source_log": rec.get("source_log", ""),
            "url": url,
            "base_domain": parsed.base_domain or parsed.host,
            "sampled_count": int(rec.get("sampled_count", 0)),
            "url_score": scored["score"],
            "url_band": scored["band"],
            "url_reason": scored["reason"],
            "needs_review": scored["needs_review"],
            "eligible": elig["eligible"],
            "eligibility_reasons": elig["reasons"],
            "priority_tier": elig["priority_tier"],
            "selected": False,
            "defer_reason": "",
        }
        if elig["eligible"]:
            eligible.append(item)
        else:
            ineligible.append(item)

    # Sort ONLY eligible URLs:
    # 1. Higher eligibility tier (insufficient / conflicting / mixed before generic uncertain)
    # 2. Closer to uncertainty midpoint 50
    # 3. Higher sampled_count (impact weighting)
    # 4. Deterministic URL tie-breaker
    eligible.sort(
        key=lambda r: (
            -r["priority_tier"],
            abs(r["url_score"] - 50),
            -r["sampled_count"],
            r["url"],
        )
    )

    selected: list[dict] = []
    deferred: list[dict] = []
    domain_counts: Counter[str] = Counter()

    for item in eligible:
        dom = item["base_domain"]
        if len(selected) >= max_total:
            item["defer_reason"] = "total_budget_exhausted"
            deferred.append(item)
        elif max_per_domain > 0 and domain_counts[dom] >= max_per_domain:
            item["defer_reason"] = "domain_budget_exhausted"
            deferred.append(item)
        else:
            item["selected"] = True
            domain_counts[dom] += 1
            selected.append(item)

    return selected, deferred, ineligible


# ---------------------------------------------------------------------------
# 2. Readable HTML content extraction (stdlib HTMLParser)
# ---------------------------------------------------------------------------


class _ReadableHTMLParser(HTMLParser):
    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "iframe"})
    _HEADING_TAGS = frozenset({"h1", "h2", "h3"})
    _BOILERPLATE_ATTR_RE = re.compile(
        r"(?:^|[\s_-])(?:related|recirc|recommended|more-stories|read-more|readers-also|also-read|"
        r"newsletter|promo|sidebar|taboola|outbrain|ad-slot|advertisement|social-share|skip-to|breadcrumb)(?:$|[\s_-])",
        re.I,
    )
    _STOP_SECTION_HEADINGS = frozenset(
        {
            "readers also read",
            "related stories",
            "related articles",
            "more like this",
            "you may also like",
            "recommended for you",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # Track tag -> whether it started a skipped container so mismatched tags stay safe.
        self._skip_stack: list[tuple[str, bool]] = []
        self._skip_depth = 0
        self._stopped_at_related = False
        self._in_title = False
        self._in_heading: Optional[str] = None
        self.title_parts: list[str] = []
        self.meta_description = ""
        self.og_title = ""
        self.og_description = ""
        self.headings: list[str] = []
        self._current_heading: list[str] = []
        self.text_parts: list[str] = []

    def _is_boilerplate_container(self, attrs: list[tuple[str, Optional[str]]]) -> bool:
        for key, val in attrs:
            if key.lower() in {"class", "id", "aria-label", "data-testid"} and val:
                if self._BOILERPLATE_ATTR_RE.search(val):
                    return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        is_skip = t in self._SKIP_TAGS or (
            t in {"div", "section", "ul", "ol"} and self._is_boilerplate_container(attrs)
        )
        if t not in {"meta", "link", "br", "hr", "img", "input", "source", "area", "base", "col", "embed", "param", "track", "wbr"}:
            self._skip_stack.append((t, is_skip))
            if is_skip:
                self._skip_depth += 1
                return
        if self._skip_depth > 0 or self._stopped_at_related:
            if t == "meta":
                self._capture_meta(attrs)
            return
        if t == "title":
            self._in_title = True
        elif t in self._HEADING_TAGS:
            self._in_heading = t
            self._current_heading = []
        elif t == "meta":
            self._capture_meta(attrs)

    def _capture_meta(self, attrs: list[tuple[str, Optional[str]]]) -> None:
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        name = attr_map.get("name", "").lower()
        prop = attr_map.get("property", "").lower()
        content = attr_map.get("content", "").strip()
        if not content:
            return
        if name == "description" and not self.meta_description:
            self.meta_description = content
        elif prop == "og:title" and not self.og_title:
            self.og_title = content
        elif prop == "og:description" and not self.og_description:
            self.og_description = content

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        # Pop matching tag if present so stray closing tags don't break skip depth.
        for idx in range(len(self._skip_stack) - 1, -1, -1):
            if self._skip_stack[idx][0] == t:
                popped = self._skip_stack[idx:]
                del self._skip_stack[idx:]
                for _, was_skip in popped:
                    if was_skip and self._skip_depth > 0:
                        self._skip_depth -= 1
                break
        if t == "title":
            self._in_title = False
        elif t in self._HEADING_TAGS and self._in_heading == t:
            heading = _collapse_ws("".join(self._current_heading))
            if heading.lower() in self._STOP_SECTION_HEADINGS:
                self._stopped_at_related = True
            elif heading and not self._stopped_at_related:
                self.headings.append(heading)
            self._in_heading = None
            self._current_heading = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or self._stopped_at_related:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._in_heading is not None:
            self._current_heading.append(data)
        self.text_parts.append(data)


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(text)).strip()


def extract_readable_content(html: str) -> dict:
    """Extract title, meta description, h1/h2 headings, and visible body excerpt."""
    parser = _ReadableHTMLParser()
    parser.feed(html)
    parser.close()

    title = _collapse_ws("".join(parser.title_parts)) or _collapse_ws(parser.og_title)
    meta_desc = _collapse_ws(parser.meta_description) or _collapse_ws(parser.og_description)
    body = _collapse_ws(" ".join(parser.text_parts))
    combined = " ".join(part for part in (title, meta_desc, body) if part)
    return {
        "title": title[:300],
        "meta_description": meta_desc[:500],
        "headings": parser.headings[:8],
        "text_excerpt": body[:MAX_TEXT_EXCERPT_CHARS],
        "word_count": len(body.split()) if body else 0,
        "readable_length": len(combined),
    }


def detect_access_gate(title: str, html: str, final_url: str) -> Optional[str]:
    """Detect paywalls, CAPTCHAs, login redirects, or bot challenges conservatively."""
    path_and_query = urlsplit(final_url).path + ("?" + urlsplit(final_url).query if urlsplit(final_url).query else "")
    if _AUTH_REDIRECT_PATH_RE.search(path_and_query):
        return "login_or_paywall_redirect"
    sample = f"{title}\n{html[:20000]}".lower()
    for needle, code in _GATE_TEXT_PATTERNS:
        if needle in sample:
            return code
    return None


# ---------------------------------------------------------------------------
# 3. Polite HTTP crawler with robots.txt, rate limit, redirects & disk cache
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HttpResponse:
    status: int
    final_url: str
    content_type: str
    body: str


class _NoAutoRedirectHandler(urllib_request.HTTPRedirectHandler):
    """Disable urllib auto-redirects so we can enforce max hops and gate checks."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def default_http_get(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS, user_agent: str = USER_AGENT) -> HttpResponse:
    """Perform a single GET request without automatically following redirects."""
    opener = urllib_request.build_opener(_NoAutoRedirectHandler())
    req = urllib_request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
            "Accept-Language": "en-US,en;q=0.8",
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES)
            ctype = resp.headers.get("Content-Type", "")
            charset = resp.headers.get_content_charset() or "utf-8"
            body = raw.decode(charset, errors="replace")
            return HttpResponse(status=int(resp.status), final_url=resp.geturl(), content_type=ctype, body=body)
    except urllib_error.HTTPError as exc:
        if exc.code in {301, 302, 303, 307, 308}:
            location = exc.headers.get("Location", "")
            target = urljoin(url, location) if location else url
            return HttpResponse(status=int(exc.code), final_url=target, content_type=exc.headers.get("Content-Type", ""), body="")
        raw = b""
        try:
            raw = exc.read(4096)
        except Exception:
            pass
        return HttpResponse(
            status=int(exc.code),
            final_url=url,
            content_type=exc.headers.get("Content-Type", "") if exc.headers else "",
            body=raw.decode("utf-8", errors="replace"),
        )


def _read_json(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


class PoliteCrawler:
    """Polite, rate-limited, robots-aware, disk-cached crawler."""

    def __init__(
        self,
        cache_dir: Path = Path("cache"),
        min_delay_seconds: float = MIN_DOMAIN_DELAY_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        user_agent: str = USER_AGENT,
        http_get: Optional[Callable[[str, float, str], HttpResponse]] = None,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if min_delay_seconds < 1.0:
            raise ValueError("min_delay_seconds must be >= 1.0 for polite crawling")
        self.cache_dir = Path(cache_dir)
        self.pages_dir = self.cache_dir / "pages"
        self.robots_dir = self.cache_dir / "robots"
        self.min_delay_seconds = float(min_delay_seconds)
        self.timeout_seconds = float(timeout_seconds)
        self.max_redirects = int(max_redirects)
        self.user_agent = user_agent
        self.http_get = http_get or default_http_get
        self.time_fn = time_fn
        self.sleep_fn = sleep_fn
        self._last_request_by_domain: dict[str, float] = {}
        self._robots_mem_cache: dict[str, tuple[str, Optional[RobotFileParser]]] = {}

    def _respect_rate_limit(self, base_domain: str) -> None:
        last = self._last_request_by_domain.get(base_domain)
        now = self.time_fn()
        if last is not None:
            elapsed = now - last
            wait = self.min_delay_seconds - elapsed
            if wait > 0:
                self.sleep_fn(wait)
                now = self.time_fn()
        self._last_request_by_domain[base_domain] = now

    def _check_robots(self, url: str, base_domain: str) -> tuple[bool, str]:
        """Return `(allowed, robots_status)`.

        Supports bounded same-site redirects (including apex <-> www), enforces
        per-domain rate limits on every hop, prevents loops, and fails closed
        if robots rules cannot be retrieved reliably.
        """
        split = urlsplit(url)
        origin = f"{split.scheme}://{split.netloc}"

        if origin in self._robots_mem_cache:
            status, rp = self._robots_mem_cache[origin]
            if status == "not_found_allowed":
                return True, status
            if rp is not None:
                allowed = rp.can_fetch(self.user_agent, url)
                return allowed, "allowed" if allowed else "disallowed"
            return False, status

        robots_path = self.robots_dir / f"{_host_cache_key(origin)}.json"
        cached = _read_json(robots_path)
        if cached is not None:
            status = cached.get("status", "unavailable")
            body = cached.get("body", "")
            if status == "not_found_allowed":
                self._robots_mem_cache[origin] = (status, None)
                return True, status
            if status == "fetched":
                rp = RobotFileParser()
                rp.parse(body.splitlines())
                self._robots_mem_cache[origin] = (status, rp)
                allowed = rp.can_fetch(self.user_agent, url)
                return allowed, "allowed" if allowed else "disallowed"
            self._robots_mem_cache[origin] = (status, None)
            return False, status

        robots_url = f"{origin}/robots.txt"
        visited: set[str] = set()
        redirects_used = 0
        current_robots_url = robots_url

        while True:
            if current_robots_url in visited:
                status = "unavailable_redirect_loop"
                _write_json(
                    robots_path,
                    {"origin": origin, "final_url": current_robots_url, "status": status, "redirects": redirects_used, "body": "", "fetched_at": _utc_now_iso()},
                )
                self._robots_mem_cache[origin] = (status, None)
                return False, status
            visited.add(current_robots_url)

            hop_parsed = parse_url(current_robots_url)
            hop_domain = hop_parsed.base_domain or hop_parsed.host or base_domain
            self._respect_rate_limit(hop_domain)
            try:
                resp = self.http_get(current_robots_url, self.timeout_seconds, self.user_agent)
            except Exception as exc:
                status = f"unavailable_error:{type(exc).__name__}"
                _write_json(
                    robots_path,
                    {"origin": origin, "final_url": current_robots_url, "status": status, "redirects": redirects_used, "body": "", "fetched_at": _utc_now_iso()},
                )
                self._robots_mem_cache[origin] = (status, None)
                return False, status

            if resp.status in {301, 302, 303, 307, 308}:
                if redirects_used >= self.max_redirects:
                    status = "unavailable_too_many_redirects"
                    _write_json(
                        robots_path,
                        {"origin": origin, "final_url": resp.final_url, "status": status, "http_status": resp.status, "redirects": redirects_used, "body": "", "fetched_at": _utc_now_iso()},
                    )
                    self._robots_mem_cache[origin] = (status, None)
                    return False, status
                target_url = resp.final_url
                target_parsed = parse_url(target_url)
                target_domain = target_parsed.base_domain or target_parsed.host
                # Only follow same-base-domain redirects (e.g. apex <-> www).
                if not target_domain or target_domain != base_domain:
                    status = "unavailable_cross_domain_redirect"
                    _write_json(
                        robots_path,
                        {"origin": origin, "final_url": target_url, "status": status, "http_status": resp.status, "redirects": redirects_used, "body": "", "fetched_at": _utc_now_iso()},
                    )
                    self._robots_mem_cache[origin] = (status, None)
                    return False, status
                redirects_used += 1
                current_robots_url = target_url
                continue

            if resp.status == 404:
                status = "not_found_allowed"
                _write_json(
                    robots_path,
                    {"origin": origin, "final_url": resp.final_url, "status": status, "http_status": 404, "redirects": redirects_used, "body": "", "fetched_at": _utc_now_iso()},
                )
                self._robots_mem_cache[origin] = (status, None)
                return True, status

            if 200 <= resp.status < 300:
                status = "fetched"
                _write_json(
                    robots_path,
                    {"origin": origin, "final_url": resp.final_url, "status": status, "http_status": resp.status, "redirects": redirects_used, "body": resp.body[:200000], "fetched_at": _utc_now_iso()},
                )
                rp = RobotFileParser()
                rp.parse(resp.body.splitlines())
                self._robots_mem_cache[origin] = (status, rp)
                allowed = rp.can_fetch(self.user_agent, url)
                return allowed, "allowed" if allowed else "disallowed"

            status = f"unavailable_http_{resp.status}"
            _write_json(
                robots_path,
                {"origin": origin, "final_url": resp.final_url, "status": status, "http_status": resp.status, "redirects": redirects_used, "body": "", "fetched_at": _utc_now_iso()},
            )
            self._robots_mem_cache[origin] = (status, None)
            return False, status

    def _base_record(self, raw_url: str, final_url: str = "") -> dict:
        return {
            "url": raw_url,
            "final_url": final_url,
            "status": "",
            "failure_reason": "",
            "cache_status": "miss_fetched",
            "robots_status": "",
            "http_status": None,
            "content_type": "",
            "title": "",
            "meta_description": "",
            "headings": [],
            "text_excerpt": "",
            "word_count": 0,
            "fetched_at": _utc_now_iso(),
        }

    def fetch(self, raw_url: str) -> dict:
        """Fetch (or load from cache) a single URL politely."""
        url_key = _url_cache_key(raw_url.strip())
        cache_path = self.pages_dir / f"{url_key}.json"
        cached = _read_json(cache_path)
        if cached is not None:
            result = dict(cached)
            result["cache_status"] = "hit"
            return result

        current_url = _ensure_https_url(raw_url)
        visited: set[str] = set()
        redirects_used = 0
        robots_status = ""

        while True:
            if current_url in visited:
                rec = self._base_record(raw_url, final_url=current_url)
                rec.update(status="redirect_loop", failure_reason="Redirect loop detected", robots_status=robots_status)
                _write_json(cache_path, rec)
                return rec
            visited.add(current_url)

            parsed = parse_url(current_url)
            base_domain = parsed.base_domain or parsed.host
            if not base_domain:
                rec = self._base_record(raw_url, final_url=current_url)
                rec.update(status="invalid_url", failure_reason="Empty or invalid host")
                _write_json(cache_path, rec)
                return rec

            allowed, robots_status = self._check_robots(current_url, base_domain)
            if not allowed:
                rec = self._base_record(raw_url, final_url=current_url)
                if robots_status == "disallowed":
                    rec.update(status="blocked_robots_disallow", failure_reason="Disallowed by robots.txt", robots_status=robots_status)
                else:
                    rec.update(
                        status="blocked_robots_unavailable",
                        failure_reason=f"robots.txt inaccessible ({robots_status}); skipped conservatively",
                        robots_status=robots_status,
                    )
                _write_json(cache_path, rec)
                return rec

            self._respect_rate_limit(base_domain)
            try:
                resp = self.http_get(current_url, self.timeout_seconds, self.user_agent)
            except TimeoutError:
                rec = self._base_record(raw_url, final_url=current_url)
                rec.update(status="timeout", failure_reason="Request timed out", robots_status=robots_status)
                _write_json(cache_path, rec)
                return rec
            except Exception as exc:
                name = type(exc).__name__
                status = "timeout" if "timeout" in name.lower() or "timeout" in str(exc).lower() else "network_error"
                rec = self._base_record(raw_url, final_url=current_url)
                rec.update(status=status, failure_reason=f"{name}: {exc}", robots_status=robots_status)
                _write_json(cache_path, rec)
                return rec

            if resp.status in {301, 302, 303, 307, 308}:
                if redirects_used >= self.max_redirects:
                    rec = self._base_record(raw_url, final_url=resp.final_url)
                    rec.update(status="too_many_redirects", failure_reason=f"Exceeded {self.max_redirects} redirects", robots_status=robots_status, http_status=resp.status)
                    _write_json(cache_path, rec)
                    return rec
                if _AUTH_REDIRECT_PATH_RE.search(resp.final_url):
                    rec = self._base_record(raw_url, final_url=resp.final_url)
                    rec.update(status="blocked_paywall_or_login", failure_reason="Redirected to login/subscribe/paywall URL", robots_status=robots_status, http_status=resp.status)
                    _write_json(cache_path, rec)
                    return rec
                redirects_used += 1
                current_url = resp.final_url
                continue

            if resp.status in {401, 403, 451}:
                rec = self._base_record(raw_url, final_url=resp.final_url)
                rec.update(status="blocked_http", failure_reason=f"HTTP {resp.status} access restriction", robots_status=robots_status, http_status=resp.status)
                _write_json(cache_path, rec)
                return rec

            if resp.status == 429:
                rec = self._base_record(raw_url, final_url=resp.final_url)
                rec.update(status="rate_limited", failure_reason="HTTP 429 rate limited", robots_status=robots_status, http_status=resp.status)
                _write_json(cache_path, rec)
                return rec

            if not (200 <= resp.status < 300):
                rec = self._base_record(raw_url, final_url=resp.final_url)
                rec.update(status="http_error", failure_reason=f"HTTP {resp.status}", robots_status=robots_status, http_status=resp.status)
                _write_json(cache_path, rec)
                return rec

            ctype = (resp.content_type or "").lower()
            if ctype and "html" not in ctype and "text/plain" not in ctype:
                rec = self._base_record(raw_url, final_url=resp.final_url)
                rec.update(
                    status="non_html",
                    failure_reason=f"Unsupported content type: {ctype.split(';', 1)[0]}",
                    robots_status=robots_status,
                    http_status=resp.status,
                    content_type=ctype,
                )
                _write_json(cache_path, rec)
                return rec

            extracted = extract_readable_content(resp.body)
            gate = detect_access_gate(extracted["title"], resp.body, resp.final_url)
            if gate is not None:
                rec = self._base_record(raw_url, final_url=resp.final_url)
                rec.update(
                    status="blocked_paywall_or_challenge",
                    failure_reason=f"Detected {gate}; skipped without bypassing",
                    robots_status=robots_status,
                    http_status=resp.status,
                    content_type=ctype,
                    title=extracted["title"],
                )
                _write_json(cache_path, rec)
                return rec

            if extracted["readable_length"] < MIN_READABLE_CHARS:
                rec = self._base_record(raw_url, final_url=resp.final_url)
                rec.update(
                    status="empty_extraction",
                    failure_reason=f"Extracted only {extracted['readable_length']} readable characters",
                    robots_status=robots_status,
                    http_status=resp.status,
                    content_type=ctype,
                    title=extracted["title"],
                    meta_description=extracted["meta_description"],
                    headings=extracted["headings"],
                    text_excerpt=extracted["text_excerpt"],
                    word_count=extracted["word_count"],
                )
                _write_json(cache_path, rec)
                return rec

            rec = self._base_record(raw_url, final_url=resp.final_url)
            rec.update(
                status="ok",
                failure_reason="",
                robots_status=robots_status,
                http_status=resp.status,
                content_type=ctype,
                title=extracted["title"],
                meta_description=extracted["meta_description"],
                headings=extracted["headings"],
                text_excerpt=extracted["text_excerpt"],
                word_count=extracted["word_count"],
            )
            _write_json(cache_path, rec)
            return rec


_ROBOTS_REDIRECT_STATUS_RE = re.compile(r"^unavailable_http_30[12378]$")


def is_robots_redirect_failure(record: dict) -> bool:
    """Return True if a cached page failure was caused solely by a robots redirect."""
    return record.get("status") == "blocked_robots_unavailable" and bool(
        _ROBOTS_REDIRECT_STATUS_RE.match(record.get("robots_status", ""))
    )


def clear_robots_redirect_cache(cache_dir: Path) -> tuple[int, list[str]]:
    """Evict cached robots redirects and return `(robots_cleared, affected_page_urls)`.

    Never deletes or alters successful (`ok`) or non-redirect page cache files.
    """
    robots_dir = Path(cache_dir) / "robots"
    pages_dir = Path(cache_dir) / "pages"
    robots_cleared = 0
    if robots_dir.is_dir():
        for path in robots_dir.glob("*.json"):
            data = _read_json(path)
            if data and _ROBOTS_REDIRECT_STATUS_RE.match(data.get("status", "")):
                path.unlink()
                robots_cleared += 1

    affected_urls: list[str] = []
    if pages_dir.is_dir():
        for path in pages_dir.glob("*.json"):
            data = _read_json(path)
            if data and is_robots_redirect_failure(data):
                affected_urls.append(data["url"])
                path.unlink()
    return robots_cleared, sorted(set(affected_urls))


def load_cached_pages(cache_dir: Path) -> dict[str, dict]:
    """Load all cached page fetch records keyed by normalized raw URL."""
    pages_dir = Path(cache_dir) / "pages"
    records: dict[str, dict] = {}
    if not pages_dir.is_dir():
        return records
    for path in pages_dir.glob("*.json"):
        data = _read_json(path)
        if data and data.get("url"):
            records[data["url"]] = data
    return records


def build_crawl_diagnostic_row(plan_item: dict, crawl_result: dict) -> dict:
    """Combine URL-only baseline with crawl result without omitting failures.

    Failed or insufficient fetches retain the exact URL-only score/band/reason
    and record `scored_from="crawl_failed"`. Successful fetches mark
    `scored_from="page_content_ready"` until Stage 4 rescoring is implemented.
    """
    success = crawl_result["status"] == "ok"
    return {
        "source_log": plan_item["source_log"],
        "url": plan_item["url"],
        "sampled_count": plan_item["sampled_count"],
        "url_score": plan_item["url_score"],
        "url_band": plan_item["url_band"],
        "url_reason": plan_item["url_reason"],
        "scored_from": "page_content_ready" if success else "crawl_failed",
        "eligibility_reasons": ";".join(plan_item["eligibility_reasons"]),
        "priority_tier": plan_item["priority_tier"],
        "crawl_status": crawl_result["status"],
        "failure_reason": crawl_result["failure_reason"],
        "cache_status": crawl_result["cache_status"],
        "robots_status": crawl_result["robots_status"],
        "http_status": "" if crawl_result["http_status"] is None else crawl_result["http_status"],
        "final_url": crawl_result["final_url"],
        "title": crawl_result["title"],
        "meta_description": crawl_result["meta_description"],
        "word_count": crawl_result["word_count"],
        "text_excerpt": crawl_result["text_excerpt"],
    }


def _load_log_records(data_dir: Path) -> list[dict]:
    records = []
    for filename, source_log in (("match_log.csv", "match_log"), ("miss_log.csv", "miss_log")):
        path = data_dir / filename
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                records.append(
                    {
                        "source_log": source_log,
                        "url": row["url"].strip(),
                        "sampled_count": int(row["sampled_count"]),
                    }
                )
    return records


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run selective, polite, cached crawling on eligible URLs.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--cache-dir", type=Path, default=Path("cache"))
    parser.add_argument("--out-dir", type=Path, default=Path("outputs/diagnostics"))
    parser.add_argument("--max-total", type=int, default=50)
    parser.add_argument("--max-per-domain", type=int, default=5)
    parser.add_argument("--min-delay", type=float, default=MIN_DOMAIN_DELAY_SECONDS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--plan-only", action="store_true", help="Write crawl plan without fetching any URLs.")
    parser.add_argument(
        "--retry-robots-redirects",
        action="store_true",
        help="Evict only cached robots.txt 301/302/303/307/308 failures and retry eligible affected URLs.",
    )
    parser.add_argument("--results-name", default="crawl_results.csv", help="Filename under --out-dir for diagnostic results.")
    args = parser.parse_args()

    records = _load_log_records(args.data_dir)
    if args.retry_robots_redirects:
        robots_cleared, affected_urls = clear_robots_redirect_cache(args.cache_dir)
        rec_map = {r["url"]: r for r in records}
        affected_records = [rec_map[u] for u in affected_urls if u in rec_map]
        selected, deferred, ineligible = select_crawl_batch(
            affected_records,
            max_total=args.max_total,
            max_per_domain=args.max_per_domain,
        )
        print(f"Robots cache cleared (3xx only): {robots_cleared:,}")
        print(f"Affected cached URLs           : {len(affected_urls):,}")
        print(f"Now ineligible (skipped)       : {len(ineligible):,}")
        print(f"Retrying (budget)              : {len(selected):,} (max_total={args.max_total}, max_per_domain={args.max_per_domain})")
        print(f"Budget-deferred                : {len(deferred):,}")
        if args.results_name == "crawl_results.csv":
            args.results_name = "crawl_followup_results.csv"
    else:
        selected, deferred, ineligible = select_crawl_batch(
            records,
            max_total=args.max_total,
            max_per_domain=args.max_per_domain,
        )
        plan_rows = []
        for item in selected + deferred:
            plan_rows.append(
                {
                    "source_log": item["source_log"],
                    "url": item["url"],
                    "base_domain": item["base_domain"],
                    "sampled_count": item["sampled_count"],
                    "priority_tier": item["priority_tier"],
                    "url_score": item["url_score"],
                    "url_band": item["url_band"],
                    "eligibility_reasons": ";".join(item["eligibility_reasons"]),
                    "selected": item["selected"],
                    "defer_reason": item["defer_reason"],
                }
            )
        _write_csv(
            args.out_dir / "crawl_plan.csv",
            [
                "source_log", "url", "base_domain", "sampled_count", "priority_tier",
                "url_score", "url_band", "eligibility_reasons", "selected", "defer_reason",
            ],
            plan_rows,
        )
        print(f"Total URLs scanned : {len(records):,}")
        print(f"Eligible           : {len(selected) + len(deferred):,}")
        print(f"Ineligible (skipped): {len(ineligible):,}")
        print(f"Selected (budget)  : {len(selected):,} (max_total={args.max_total}, max_per_domain={args.max_per_domain})")
        print(f"Budget-deferred    : {len(deferred):,}")

    if args.plan_only:
        print(f"Plan-only mode: wrote {args.out_dir / 'crawl_plan.csv'}")
        return 0

    crawler = PoliteCrawler(
        cache_dir=args.cache_dir,
        min_delay_seconds=args.min_delay,
        timeout_seconds=args.timeout,
    )
    diagnostic_rows = []
    status_counts: Counter[str] = Counter()
    cache_counts: Counter[str] = Counter()
    for item in selected:
        result = crawler.fetch(item["url"])
        status_counts[result["status"]] += 1
        cache_counts[result["cache_status"]] += 1
        diagnostic_rows.append(build_crawl_diagnostic_row(item, result))

    out_path = args.out_dir / args.results_name
    _write_csv(
        out_path,
        [
            "source_log", "url", "sampled_count", "url_score", "url_band", "url_reason",
            "scored_from", "eligibility_reasons", "priority_tier", "crawl_status",
            "failure_reason", "cache_status", "robots_status", "http_status",
            "final_url", "title", "meta_description", "word_count", "text_excerpt",
        ],
        diagnostic_rows,
    )

    succeeded = status_counts.get("ok", 0)
    failed = len(diagnostic_rows) - succeeded
    cached = cache_counts.get("hit", 0)
    print(f"Attempted          : {len(diagnostic_rows):,}")
    print(f"Successful         : {succeeded:,}")
    print(f"Failed/blocked     : {failed:,}")
    print(f"Served from cache  : {cached:,}")
    print("Status breakdown   :", dict(status_counts.most_common()))
    print(f"Wrote diagnostics  : {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
