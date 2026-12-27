"""Parse URLs into structured parts and keyword clues without scoring relevance.

This module uses only the Python standard library. It extracts:
- host, subdomain, base domain, domain label, and public suffix (best-effort
  using a curated multi-part public suffix set; this list can miss valid public
  suffixes and does not replace the full Public Suffix List)
- normalized path, segments, depth, known web extension, and slug
- heuristic clues such as date hints, ID patterns, ``insufficient_url_evidence``,
  and ``page_type_hint`` (clearly marked as ``*_like`` heuristics because a URL
  alone cannot prove the true page type)
- cleaned tokens split across domain, path, and slug, plus dropped noise tokens

No campaign-specific include/exclude rules live here; relevance scoring belongs
in a later stage.
"""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import re
from typing import Iterable, Optional, Tuple
from urllib.parse import unquote, urlsplit

# Curated common multi-part public suffixes (including all suffixes seen in the
# assignment datasets). Extend via the `public_suffixes` argument if needed.
MULTI_PART_PUBLIC_SUFFIXES: frozenset[str] = frozenset(
    {
        # United Kingdom
        "ac.uk", "co.uk", "gov.uk", "ltd.uk", "me.uk", "net.uk", "org.uk", "plc.uk", "sch.uk",
        # Australia & New Zealand
        "com.au", "edu.au", "gov.au", "id.au", "net.au", "org.au",
        "co.nz", "net.nz", "org.nz", "govt.nz",
        # Americas
        "com.ar", "net.ar", "org.ar", "gob.ar",
        "com.br", "mus.br", "net.br", "org.br", "gov.br",
        "qc.ca", "on.ca", "bc.ca", "ab.ca", "gc.ca",
        "com.co", "com.cl", "com.do", "com.ec", "com.gt", "com.mx", "com.pe", "com.pr", "com.uy", "com.ve",
        "co.tt", "com.jm",
        # Europe, Middle East & Africa
        "co.il", "org.il", "ac.il", "gov.il",
        "com.tr", "org.tr", "net.tr", "gov.tr",
        "co.za", "org.za", "net.za", "gov.za",
        "com.eg", "com.ng", "co.ke", "com.sa", "com.ae",
        "com.pl", "com.ua", "com.pt", "com.es", "co.at",
        # Asia
        "co.in", "net.in", "org.in", "gov.in", "ac.in",
        "co.jp", "ne.jp", "or.jp", "go.jp", "ac.jp",
        "co.kr", "or.kr", "go.kr", "ne.kr",
        "com.cn", "net.cn", "org.cn", "gov.cn",
        "com.hk", "org.hk", "edu.hk", "gov.hk",
        "com.tw", "org.tw", "net.tw", "gov.tw",
        "com.sg", "org.sg", "net.sg", "gov.sg",
        "com.my", "com.ph", "co.id", "co.th", "com.vn", "com.pk", "com.bd",
    }
)

# Only strip well-known web/document extensions from the final path segment so
# abbreviations such as "st.-louis_mo" or versions such as "8.30.1" stay intact.
KNOWN_EXTENSIONS: frozenset[str] = frozenset(
    {
        "amp", "asp", "aspx", "cfm", "cgi", "cms", "fcgi",
        "htm", "html", "json", "jsp", "php", "pl", "pvt", "shtml", "xml",
    }
)

# Generic URL boilerplate and English stop words (domain-agnostic).
STOP_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
        "has", "have", "in", "into", "is", "it", "its", "of", "on", "or",
        "that", "the", "this", "to", "was", "were", "will", "with", "your",
        "you", "our", "we", "they", "their", "my", "me", "he", "she",
        "his", "her", "who", "what", "when", "where", "why", "how",
        "www", "m", "amp", "index", "default", "page", "pages", "utm",
    }
)

# Pure URL-routing tokens that rarely carry topic meaning on their own.
URL_NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "http", "https", "html", "htm", "php", "aspx", "asp", "shtml", "cms",
        "en", "es", "fr", "de", "it", "pt", "ru", "ja", "zh", "ko", "nl",
    }
)

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
_MONTH_RE = re.compile(r"^(?:0[1-9]|1[0-2])$")
_DAY_RE = re.compile(r"^(?:0[1-9]|[12]\d|3[01])$")
_INLINE_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
# Common publisher/listing ID shapes seen in the wild (and in the dataset).
_ID_SEGMENT_RE = re.compile(
    r"^(?:"
    r"[ag]\d{5,}|"              # Hearst-style a74471010 / g13787924
    r"article\d{5,}|"           # article318284581
    r"story\d{5,}|"             # story123456
    r"video\d{5,}|"             # video123456
    r"m\d{4,}(?:-\d{3,})?|"     # Realtor property ID m86741-24506
    r"\d{4,}"                   # numeric ID segments like 2220350646723528326
    r")$",
    re.IGNORECASE,
)
_PAGINATION_SEG_RE = re.compile(r"^(?:pg|page|p|sby)-\d+$", re.IGNORECASE)
_PAGINATION_PAIR_RE = re.compile(r"^(?:pg|sby)\d+$", re.IGNORECASE)
_TOKEN_SPLIT_RE = re.compile(r"[\W_]+", re.UNICODE)
_EXTENSION_RE = re.compile(r"\.([a-z0-9]{1,8})$", re.IGNORECASE)
_HEX_TOKEN_RE = re.compile(r"^[0-9a-f]{8,}$", re.IGNORECASE)
_SINGLE_CHAR_ALPHA_RE = re.compile(r"^[a-z]$", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedURL:
    """Structured URL breakdown and neutral keyword clues."""

    raw_url: str
    normalized_url: str
    host: str
    base_domain: str
    public_suffix: str
    domain_label: str
    subdomain: str
    path: str
    segments: Tuple[str, ...]
    depth: int
    extension: str
    slug: str
    date_hint: str
    has_id_pattern: bool
    page_type_hint: str
    domain_tokens: Tuple[str, ...]
    path_tokens: Tuple[str, ...]
    slug_tokens: Tuple[str, ...]
    tokens: Tuple[str, ...]
    dropped_tokens: Tuple[str, ...]
    warnings: Tuple[str, ...]
    insufficient_url_evidence: bool = False


def _is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def split_host(
    host: str,
    public_suffixes: Iterable[str] = MULTI_PART_PUBLIC_SUFFIXES,
) -> Tuple[str, str, str, str]:
    """Split a lowercase host into ``(subdomain, base_domain, domain_label, public_suffix)``.

    Uses ``public_suffixes`` to recognize multi-part suffixes such as ``co.uk``
    or ``com.au`` instead of assuming the last two dot-separated labels always
    form the base domain. This is best-effort without the full Public Suffix List.
    """
    clean = host.strip().lower().rstrip(".")
    if not clean:
        return "", "", "", ""
    if _is_ip_address(clean) or "." not in clean:
        return "", clean, clean, ""

    labels = clean.split(".")
    suffix_set = public_suffixes if isinstance(public_suffixes, (set, frozenset)) else set(public_suffixes)

    # Prefer the longest matching multi-part public suffix (supports 2- or 3-label suffixes).
    suffix_len = 1
    for candidate_len in (3, 2):
        if len(labels) > candidate_len:
            candidate = ".".join(labels[-candidate_len:])
            if candidate in suffix_set:
                suffix_len = candidate_len
                break

    public_suffix = ".".join(labels[-suffix_len:])
    base_labels = labels[-(suffix_len + 1) :]
    base_domain = ".".join(base_labels)
    domain_label = base_labels[0]
    subdomain = ".".join(labels[: -(suffix_len + 1)])
    return subdomain, base_domain, domain_label, public_suffix


def extract_date_hint(segments: Tuple[str, ...]) -> Tuple[str, frozenset[int]]:
    """Find a ``YYYY-MM-DD`` or ``YYYY-MM`` date hint inside URL path segments.

    Returns ``(date_hint, matched_segment_indices)`` so callers can exclude
    date segments from keyword extraction.
    """
    # Check /YYYY/MM/DD or /YYYY/MM segment sequences first.
    for idx in range(len(segments) - 1):
        year = segments[idx]
        month = segments[idx + 1]
        if _YEAR_RE.match(year) and _MONTH_RE.match(month):
            if idx + 2 < len(segments) and _DAY_RE.match(segments[idx + 2]):
                return f"{year}-{month}-{segments[idx + 2]}", frozenset({idx, idx + 1, idx + 2})
            return f"{year}-{month}", frozenset({idx, idx + 1})

    # Fallback: inline YYYY-MM-DD inside a segment (usually the slug).
    for idx, seg in enumerate(segments):
        match = _INLINE_DATE_RE.search(seg)
        if match:
            return f"{match.group(1)}-{match.group(2)}-{match.group(3)}", frozenset()

    return "", frozenset()


def _strip_extension(segment: str) -> Tuple[str, str]:
    """Return ``(stem, extension)`` if ``segment`` ends with a known web extension."""
    match = _EXTENSION_RE.search(segment)
    if not match:
        return segment, ""
    ext = match.group(1).lower()
    if ext in KNOWN_EXTENSIONS:
        stem = segment[: match.start()]
        return stem, ext
    return segment, ""


def _looks_like_id_token(token: str) -> bool:
    """Return True if a single token looks like an opaque ID, hash, or pagination marker."""
    if _ID_SEGMENT_RE.match(token):
        return True
    if _PAGINATION_PAIR_RE.match(token):
        return True
    if token.isdigit():
        return True
    if _HEX_TOKEN_RE.match(token):
        return True
    # Mixed letters + digits of length >= 6 with at least 2 digits (e.g. a8r10q58xu, 93019158007)
    # catches opaque slugs/hashes while leaving short terms like "3d", "4k", "5v5", "ps2" alone.
    if len(token) >= 6 and any(ch.isalpha() for ch in token) and sum(ch.isdigit() for ch in token) >= 2:
        return True
    return False


def is_noise_token(
    token: str,
    keep_language_tokens: bool = False,
    is_domain_token: bool = False,
) -> bool:
    """Return True if ``token`` is boilerplate, a stop word, a date number, or an ID."""
    if not token:
        return True
    if token in STOP_WORDS:
        return True
    if not keep_language_tokens and token in URL_NOISE_TOKENS:
        return True
    if _SINGLE_CHAR_ALPHA_RE.match(token):
        return True
    if token.isdigit():
        return True
    if is_domain_token:
        # Domain labels like "13newsnow" or "247checkers" are brand names, not opaque IDs.
        return False
    if _YEAR_RE.match(token):
        return True
    if _looks_like_id_token(token):
        return True
    return False


def _segment_has_id(segment: str) -> bool:
    """Detect common ID patterns inside a raw segment (before splitting on ``-`` / ``_``)."""
    stem, _ = _strip_extension(segment)
    if _UUID_RE.match(stem) or _ID_SEGMENT_RE.match(stem):
        return True
    for part in re.split(r"[-_]+", stem):
        if _UUID_RE.match(part) or _ID_SEGMENT_RE.match(part):
            return True
        if part.isdigit() and len(part) >= 5:
            return True
        if len(part) >= 8 and any(ch.isalpha() for ch in part) and sum(ch.isdigit() for ch in part) >= 2:
            return True
    return False


def _tokenize_fragment(text: str) -> list[str]:
    """Split a text fragment into lowercase Unicode alphanumeric tokens."""
    # Remove inline ISO dates before splitting so their components aren't emitted as noise.
    cleaned = _INLINE_DATE_RE.sub(" ", text)
    return [tok for tok in _TOKEN_SPLIT_RE.split(cleaned.lower()) if tok]


def _filter_tokens(
    raw_tokens: Iterable[str],
    is_domain_token: bool = False,
) -> Tuple[list[str], list[str]]:
    kept: list[str] = []
    dropped: list[str] = []
    for tok in raw_tokens:
        if is_noise_token(tok, is_domain_token=is_domain_token):
            dropped.append(tok)
        else:
            kept.append(tok)
    return kept, dropped


def _dedupe_preserve_order(items: Iterable[str]) -> Tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _infer_page_type_hint(
    segments: Tuple[str, ...],
    extension: str,
    date_hint: str,
    has_id_pattern: bool,
    slug: str,
) -> str:
    """Return a heuristic URL-shape hint. A URL alone cannot prove page type."""
    if not segments:
        return "root"

    lowered = [s.lower() for s in segments]
    if any(
        s.endswith("-search") or s == "search" or bool(_PAGINATION_SEG_RE.match(s))
        for s in lowered
    ):
        return "search_like"

    if any(
        s.endswith("-detail")
        or s in {"homedetails", "detail", "details", "listing", "listings", "property", "product", "item", "profile"}
        for s in lowered
    ):
        return "detail_like"

    if date_hint or has_id_pattern:
        return "article_like"

    if extension in KNOWN_EXTENSIONS:
        return "article_like" if len(re.split(r"[-_]+", slug)) >= 3 else "page_like"

    if len(segments) <= 2 and all(len(s) <= 32 for s in segments):
        return "section_like"

    return "page_like"


def _strip_leading_www(subdomain: str) -> str:
    if subdomain == "www":
        return ""
    if subdomain.startswith("www."):
        return subdomain[4:]
    return subdomain


def parse_url(
    raw_url: str,
    public_suffixes: Iterable[str] = MULTI_PART_PUBLIC_SUFFIXES,
) -> ParsedURL:
    """Parse a raw URL (with or without scheme) into structured clues."""
    if raw_url is None:
        raw_url = ""
    text = raw_url.strip()
    warnings: list[str] = []

    if not text:
        return ParsedURL(
            raw_url=raw_url,
            normalized_url="",
            host="",
            base_domain="",
            public_suffix="",
            domain_label="",
            subdomain="",
            path="",
            segments=(),
            depth=0,
            extension="",
            slug="",
            date_hint="",
            has_id_pattern=False,
            page_type_hint="unknown",
            domain_tokens=(),
            path_tokens=(),
            slug_tokens=(),
            tokens=(),
            dropped_tokens=(),
            warnings=("empty_url",),
            insufficient_url_evidence=True,
        )

    has_scheme = bool(_SCHEME_RE.match(text))
    if has_scheme:
        warnings.append("has_scheme")
    parse_target = text if has_scheme else f"http://{text}"

    parts = urlsplit(parse_target)
    if parts.query:
        warnings.append("has_query")
    if parts.fragment:
        warnings.append("has_fragment")

    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        warnings.append("empty_host")

    decoded_path = unquote(parts.path)
    if decoded_path != parts.path:
        # Check for replacement char only if decoding actually happened.
        if "\ufffd" in decoded_path:
            warnings.append("invalid_percent_encoding")

    raw_segments = tuple(seg for seg in decoded_path.split("/") if seg)
    normalized_path = "/".join(raw_segments)
    normalized_url = f"{host}/{normalized_path}" if normalized_path else host

    if any(ord(ch) > 127 for ch in normalized_url):
        warnings.append("non_ascii")

    subdomain, base_domain, domain_label, public_suffix = split_host(host, public_suffixes=public_suffixes)

    extension = ""
    slug = ""
    if raw_segments:
        slug, extension = _strip_extension(raw_segments[-1])

    date_hint, date_indices = extract_date_hint(raw_segments)

    has_id_pattern = any(
        _segment_has_id(seg) for idx, seg in enumerate(raw_segments) if idx not in date_indices
    )

    # Extract domain tokens from subdomain (excluding bare www) and domain_label.
    clean_sub = _strip_leading_www(subdomain)
    dom_raw = _tokenize_fragment(f"{clean_sub} {domain_label}")
    dom_kept, dom_dropped = _filter_tokens(dom_raw, is_domain_token=True)

    # Extract path tokens from non-slug, non-date, non-UUID/pagination segments.
    path_raw: list[str] = []
    path_dropped: list[str] = []
    for idx, seg in enumerate(raw_segments[:-1]):
        if idx in date_indices:
            path_dropped.append(seg)
            continue
        if _UUID_RE.match(seg) or _PAGINATION_SEG_RE.match(seg):
            path_dropped.append(seg)
            continue
        if _ID_SEGMENT_RE.match(seg):
            path_dropped.append(seg)
            continue
        path_raw.extend(_tokenize_fragment(seg))
    path_kept, more_path_dropped = _filter_tokens(path_raw)
    path_dropped.extend(more_path_dropped)

    # Extract slug tokens (from final segment minus known web extension).
    slug_dropped: list[str] = []
    slug_kept: list[str] = []
    if raw_segments:
        last_idx = len(raw_segments) - 1
        if last_idx in date_indices:
            slug_dropped.append(raw_segments[-1])
        elif _UUID_RE.match(slug) or _PAGINATION_SEG_RE.match(slug) or _ID_SEGMENT_RE.match(slug):
            slug_dropped.append(slug)
        else:
            slug_kept, slug_dropped = _filter_tokens(_tokenize_fragment(slug))

    all_tokens = _dedupe_preserve_order((*dom_kept, *path_kept, *slug_kept))
    all_dropped = tuple((*dom_dropped, *path_dropped, *slug_dropped))

    page_type_hint = _infer_page_type_hint(
        segments=raw_segments,
        extension=extension,
        date_hint=date_hint,
        has_id_pattern=has_id_pattern,
        slug=slug,
    )

    insufficient_url_evidence = len(all_tokens) == 0

    return ParsedURL(
        raw_url=raw_url,
        normalized_url=normalized_url,
        host=host,
        base_domain=base_domain,
        public_suffix=public_suffix,
        domain_label=domain_label,
        subdomain=subdomain,
        path=normalized_path,
        segments=raw_segments,
        depth=len(raw_segments),
        extension=extension,
        slug=slug,
        date_hint=date_hint,
        has_id_pattern=has_id_pattern,
        page_type_hint=page_type_hint,
        domain_tokens=_dedupe_preserve_order(dom_kept),
        path_tokens=_dedupe_preserve_order(path_kept),
        slug_tokens=_dedupe_preserve_order(slug_kept),
        tokens=all_tokens,
        dropped_tokens=all_dropped,
        warnings=tuple(warnings),
        insufficient_url_evidence=insufficient_url_evidence,
    )


def _format_summary(parsed: ParsedURL) -> str:
    return (
        f"url={parsed.normalized_url}\n"
        f"  host={parsed.host} | base_domain={parsed.base_domain} | suffix={parsed.public_suffix} | sub={parsed.subdomain!r}\n"
        f"  depth={parsed.depth} | ext={parsed.extension!r} | date_hint={parsed.date_hint!r} | has_id={parsed.has_id_pattern} | hint={parsed.page_type_hint}\n"
        f"  domain_tokens={parsed.domain_tokens}\n"
        f"  path_tokens={parsed.path_tokens}\n"
        f"  slug_tokens={parsed.slug_tokens}\n"
        f"  dropped={parsed.dropped_tokens}\n"
        f"  insufficient_url_evidence={parsed.insufficient_url_evidence} | warnings={parsed.warnings}"
    )


if __name__ == "__main__":
    import sys

    samples = sys.argv[1:] or [
        "nypost.com/2026/11/09/real-estate/inside-jensen-huangs-38m-san-francisco-mansion",
        "games.dailymail.co.uk/crossword/daily-puzzle",
        "realtor.com/realestateandhomes-detail/12420-fox-lair-dr_collierville_tn_38017_m86741-24506",
        "realtor.com/realestateandhomes-search/st.-louis_mo/pg-2",
        "goodhousekeeping.com/home/craft-ideas/a74471010/napkin-folding-ideas",
        "example.com/real-estate",
    ]
    for sample in samples:
        print(_format_summary(parse_url(sample)))
