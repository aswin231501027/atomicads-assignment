"""Transparent, explainable rule-based URL-only relevance baseline.

Campaign brief (US homebuilder selling newly built single-family homes and
townhomes; audience planning to buy within 6-18 months):
- Relevant: US homes for sale / new construction, mortgages & home financing,
  home design & decor, renovation/remodel, landscaping, relocation, and
  neighborhood guides.
- Excluded: recipes & cooking, gift guides & shopping roundups, celebrity news,
  sports, gaming, politics, crime, weather, commercial real estate, rental-only
  content, and non-US real estate listings.

Design boundaries:
- Unknown is NOT irrelevant: opaque URLs or insufficient evidence score in the
  "uncertain" band (around 50) with needs_review=True.
- A relevant domain does NOT make every page relevant: path/slug exclusions
  override domain defaults (e.g., Realtor rentals, apartments, international,
  celebrity real estate; recipes or crafts on home/lifestyle sites).
- Page-type hints from ``url_parser`` are heuristics only; ``search_like`` is
  never penalized and ``section_like`` is not assumed relevant or irrelevant.
"""

from __future__ import annotations

from collections import Counter
import csv
from pathlib import Path
import re
from typing import Iterable, Tuple, Union

from src.url_parser import ParsedURL, parse_url

# Score thresholds for the three baseline bands.
RELEVANT_THRESHOLD = 70
IRRELEVANT_THRESHOLD = 40
BASE_SCORE = 50

# Non-US country-code suffixes (best-effort; relies on url_parser's curated list).
NON_US_PUBLIC_SUFFIXES: frozenset[str] = frozenset(
    {
        "ac.uk", "co.uk", "gov.uk", "ltd.uk", "me.uk", "net.uk", "org.uk", "plc.uk", "sch.uk",
        "uk", "ca", "qc.ca", "on.ca", "bc.ca", "ab.ca", "gc.ca",
        "au", "com.au", "net.au", "org.au", "edu.au", "gov.au",
        "nz", "co.nz", "net.nz", "org.nz", "govt.nz",
        "ar", "com.ar", "br", "com.br", "mus.br", "mx", "com.mx", "cl", "com.cl",
        "co", "com.co", "pe", "com.pe", "uy", "com.uy", "do", "com.do", "ec", "com.ec",
        "ve", "com.ve", "tt", "co.tt", "jm", "com.jm",
        "fr", "de", "es", "it", "pt", "nl", "pl", "ru", "ua", "tr", "com.tr",
        "il", "co.il", "za", "co.za", "hk", "com.hk", "sg", "com.sg", "jp", "co.jp",
        "in", "co.in", "kr", "co.kr", "cn", "com.cn", "tw", "com.tw", "my", "com.my",
        "ph", "com.ph", "id", "co.id", "th", "co.th", "vn", "com.vn", "pk", "com.pk",
    }
)

# Glued path patterns (kept intact by url_parser) that carry clear intent.
STRONG_POSITIVE_PATH_PATTERNS: Tuple[Tuple[str, str, int], ...] = (
    ("realestateandhomes-search", "Home-sale listing search indicated by URL path", 38),
    ("realestateandhomes-detail", "Home-sale property detail indicated by URL path", 40),
    ("newhomecommunities", "New home communities indicated by URL path", 42),
    ("realestateforsale", "US real estate for sale indicated by URL path", 40),
    ("homedetails", "Home listing detail indicated by URL path", 38),
)

# Path-level exclusions that must override even real-estate or home domains.
STRONG_PATH_EXCLUSIONS: Tuple[Tuple[str, str, str], ...] = (
    (r"(?:^|/)(?:rentals?|apartments?|for[-_ ]rent|property[-_]to[-_]rent|advice/rent)(?:/|$)", "rental_only", "Rental-only content indicated by URL path"),
    (r"(?:^|/)international(?:/|$)", "non_us_listings", "International/non-US listing indicated by URL path"),
    (r"(?:^|/)celebrity[-_]real[-_]estate(?:/|$)", "celebrity", "Celebrity real estate news indicated by URL path"),
    (r"(?:^|/)(?:commercial[-_]real[-_]estate|commercial[-_]property|commercial[-_]listings?|office[-_]space|retail[-_]space)(?:/|$)", "commercial_real_estate", "Commercial real estate indicated by URL path"),
    (r"(?:^|/)(?:recipes?|food[-_]drinks?|cooking|baking|dinner|dessert)(?:/|$)", "recipes_cooking", "Recipe or cooking content indicated by URL path"),
    (r"(?:^|/)(?:gift[-_]guides?|gift[-_]ideas?|gifts?|shopping|deals|black[-_]friday|cyber[-_]monday)(?:/|$)", "gifts_shopping", "Gift guide or shopping roundup indicated by URL path"),
    (r"(?:^|/)(?:sports?|nfl|nba|mlb|nhl|soccer|football|baseball|basketball|tennis|golf|ufc|mma|f1|nascar)(?:/|$)", "sports", "Sports content indicated by URL path"),
    (r"(?:^|/)(?:games?|gaming|video[-_]games?|wiki|crossword|puzzles?|esports|matchmaking)(?:/|$)", "gaming", "Gaming or puzzle content indicated by URL path"),
    (r"(?:^|/)(?:politics?|elections?|congress|senate)(?:/|$)", "politics", "Politics content indicated by URL path"),
    (r"(?:^|/)(?:crime|courts?|police)(?:/|$)", "crime", "Crime content indicated by URL path"),
    (r"(?:^|/)(?:weather|forecast|storms?|hurricanes?)(?:/|$)", "weather", "Weather content indicated by URL path"),
    (r"(?:^|/)(?:celebrity|celebs|entertainment|gossip|royals?)(?:/|$)", "celebrity", "Celebrity or entertainment content indicated by URL path"),
)

# Multi-word phrases checked against normalized path/slug (hyphens/underscores normalized to spaces).
STRONG_POSITIVE_PHRASES: Tuple[Tuple[str, str], ...] = (
    ("new construction", "New construction topic indicated by URL"),
    ("new homes", "New homes topic indicated by URL"),
    ("new home", "New home topic indicated by URL"),
    ("single family", "Single-family home topic indicated by URL"),
    ("homes for sale", "Homes for sale indicated by URL"),
    ("houses for sale", "Houses for sale indicated by URL"),
    ("house for sale", "House for sale indicated by URL"),
    ("home for sale", "Home for sale indicated by URL"),
    ("townhome for sale", "Townhome for sale indicated by URL"),
    ("townhomes for sale", "Townhomes for sale indicated by URL"),
    ("condo for sale", "Condo for sale indicated by URL"),
    ("condos for sale", "Condos for sale indicated by URL"),
    ("property for sale", "Property for sale indicated by URL"),
    ("real estate for sale", "Real estate for sale indicated by URL"),
    ("land for sale", "Land for sale indicated by URL"),
    ("lots for sale", "Residential lot for sale indicated by URL"),
    ("first time home", "First-time homebuyer topic indicated by URL"),
    ("first time buyer", "First-time homebuyer topic indicated by URL"),
    ("home buying", "Home-buying topic indicated by URL"),
    ("buying a home", "Home-buying topic indicated by URL"),
    ("buying a house", "Home-buying topic indicated by URL"),
    ("mortgage rate", "Mortgage rate topic indicated by URL"),
    ("mortgage rates", "Mortgage rates topic indicated by URL"),
    ("down payment", "Down payment topic indicated by URL"),
    ("closing cost", "Closing costs topic indicated by URL"),
    ("closing costs", "Closing costs topic indicated by URL"),
    ("home loan", "Home loan topic indicated by URL"),
    ("capital gains tax", "Home-sale tax topic indicated by URL"),
    ("property tax", "Property tax topic indicated by URL"),
)

MODERATE_POSITIVE_PHRASES: Tuple[Tuple[str, str], ...] = (
    ("real estate", "Real estate topic indicated by URL"),
    ("housing market", "Housing market topic indicated by URL"),
    ("home design", "Home design topic indicated by URL"),
    ("interior design", "Interior design topic indicated by URL"),
    ("decorating ideas", "Home decorating topic indicated by URL"),
    ("kitchen remodel", "Kitchen renovation topic indicated by URL"),
    ("bathroom remodel", "Bathroom renovation topic indicated by URL"),
    ("kitchen backsplash", "Kitchen design topic indicated by URL"),
    ("paint color", "Home paint/design topic indicated by URL"),
    ("paint colors", "Home paint/design topic indicated by URL"),
    ("color trends", "Home design trend indicated by URL"),
    ("floor plan", "Floor plan topic indicated by URL"),
    ("floor plans", "Floor plan topic indicated by URL"),
    ("ranch home", "Ranch-style home topic indicated by URL"),
    ("ranch homes", "Ranch-style home topic indicated by URL"),
    ("ranch house", "Ranch-style house topic indicated by URL"),
    ("ranch style", "Ranch-style architecture topic indicated by URL"),
    ("backyard design", "Backyard design topic indicated by URL"),
    ("backyard ideas", "Backyard design ideas indicated by URL"),
    ("backyard landscaping", "Backyard landscaping topic indicated by URL"),
    ("backyard renovation", "Backyard renovation topic indicated by URL"),
    ("backyard remodel", "Backyard remodel topic indicated by URL"),
    ("backyard patio", "Backyard patio topic indicated by URL"),
    ("backyard makeover", "Backyard makeover topic indicated by URL"),
    ("backyard oasis", "Backyard design topic indicated by URL"),
    ("backyard deck", "Backyard deck topic indicated by URL"),
    ("backyard garden", "Backyard landscaping/garden topic indicated by URL"),
    ("best places to live", "Relocation/neighborhood guide indicated by URL"),
    ("moving guide", "Relocation topic indicated by URL"),
    ("neighborhood guide", "Neighborhood guide indicated by URL"),
    ("neighbourhood guide", "Neighborhood guide indicated by URL"),
    ("curb appeal", "Landscaping/exterior design topic indicated by URL"),
    ("home inspection", "Home-buying inspection topic indicated by URL"),
    ("home builder", "Homebuilder topic indicated by URL"),
    ("housing starts", "New-construction market indicator in URL"),
    ("building a house", "Homebuilding topic indicated by URL"),
    ("build a house", "Homebuilding topic indicated by URL"),
    ("home equity", "Home-financing topic indicated by URL"),
    ("equity loan", "Home-financing topic indicated by URL"),
)

# Multi-word exclusion phrases (used instead of ambiguous single first names/words).
EXCLUSION_PHRASES: Tuple[Tuple[str, str, str], ...] = (
    ("taylor swift", "celebrity", "Celebrity news indicated by 'taylor swift'"),
    ("chris pratt", "celebrity", "Celebrity news indicated by 'chris pratt'"),
    ("paris hilton", "celebrity", "Celebrity news indicated by 'paris hilton'"),
    ("prince harry", "celebrity", "Celebrity news indicated by 'prince harry'"),
    ("meghan markle", "celebrity", "Celebrity news indicated by 'meghan markle'"),
    ("kim kardashian", "celebrity", "Celebrity news indicated by 'kim kardashian'"),
    ("kylie jenner", "celebrity", "Celebrity news indicated by 'kylie jenner'"),
    ("kendall jenner", "celebrity", "Celebrity news indicated by 'kendall jenner'"),
    ("kanye west", "celebrity", "Celebrity news indicated by 'kanye west'"),
    ("celebrity real estate", "celebrity", "Celebrity real estate news indicated by URL"),
)

POSITIVE_TOKENS_STRONG: frozenset[str] = frozenset(
    {
        "townhome", "townhomes", "townhouse", "townhouses", "homebuilder", "homebuilders",
        "mortgage", "mortgages", "refinance", "refinancing", "preapproval", "preapproved",
        "heloc", "escrow", "realtor",
    }
)

POSITIVE_TOKENS_MODERATE: frozenset[str] = frozenset(
    {
        "renovation", "renovations", "renovate", "remodel", "remodeling", "remodels",
        "landscaping", "landscape", "patio", "decking", "pergola",
        "decor", "decorating", "interiors", "architecture", "floorplan", "floorplans",
        "relocation", "relocate", "neighborhood", "neighbourhood", "suburbs", "suburb",
        "barndominium", "blueprint", "flooring", "cabinetry", "cabinets", "countertop",
        "countertops", "backsplash", "roofing", "siding", "drywall", "insulation",
        "hoa", "zoning", "appraisal", "homeownership", "homeowner", "homeowners",
        "duplex", "bungalow", "craftsman", "colonial", "mansion",
    }
)

# Peripheral "home life" topics that are NOT strong home-buying / design / renovation signals.
PERIPHERAL_HOME_TOKENS: frozenset[str] = frozenset(
    {
        "cleaning", "clean", "flies", "gnats", "mice", "pests", "bugs", "roach", "roaches",
        "ants", "spiders", "mold", "laundry", "stain", "stains", "napkin", "folding",
        "craft", "crafts", "christmas", "halloween", "easter", "thanksgiving", "holiday",
        "cactus", "houseplant", "closet", "purge", "organizer", "organizers", "declutter",
        "entertaining", "hosting",
    }
)

# Keyword-level exclusions mapped to brief categories.
EXCLUSION_TOKEN_GROUPS: Tuple[Tuple[str, str, frozenset[str]], ...] = (
    ("recipes_cooking", "Recipe or cooking content", frozenset({
        "recipe", "recipes", "cooking", "cook", "bake", "baking", "cookies", "cookie",
        "cake", "soup", "salad", "pasta", "chicken", "beef", "dinner", "breakfast",
        "lunch", "dessert", "desserts", "cocktail", "cocktails", "smoothie", "muffin",
        "muffins", "bread", "chili", "casserole", "appetizer", "appetizers", "grilling",
        "meatballs", "brownies", "pancakes", "sausage", "steak", "tacos", "macaroni",
    })),
    ("gifts_shopping", "Gift guide or shopping roundup", frozenset({
        "gift", "gifts", "shopping", "deals", "coupon", "coupons", "discounts", "roundup",
        "stocking", "stuffers", "editors-choice",
    })),
    ("celebrity", "Celebrity or gossip news", frozenset({
        "celebrity", "celebs", "celebrities", "gossip", "paparazzi", "hollywood",
        "oscar", "oscars", "grammy", "grammys", "divorce", "breakup", "dating",
        "actor", "actress", "singer", "rapper", "billionaire", "wwe",
    })),
    ("sports", "Sports content", frozenset({
        "sports", "sport", "nfl", "nba", "mlb", "nhl", "ncaa", "fifa", "uefa", "espn",
        "soccer", "football", "baseball", "basketball", "hockey", "tennis", "golf",
        "boxing", "mma", "ufc", "nascar", "olympics", "playoffs", "touchdown", "roster",
        "standings", "fantasy", "betting", "odds", "scores", "wrestling", "quarterback",
        "pitcher", "goalkeeper", "striker", "formula1", "moto", "cricket", "rugby",
    })),
    ("gaming", "Gaming or puzzle content", frozenset({
        "game", "games", "gaming", "gamer", "xbox", "playstation", "ps2", "ps3", "ps4", "ps5",
        "nintendo", "steam", "esports", "minecraft", "fortnite", "valorant", "roblox",
        "gta", "elden", "zelda", "pokemon", "mahjong", "solitaire", "crossword", "sudoku",
        "checkers", "chess", "wordle", "puzzle", "puzzles", "quiz", "quizzes", "trivia",
        "boss", "walkthrough", "matchmaking", "fandom", "wiki", "bosses", "multiplayer",
        "oneblock", "bloxd", "aim",
    })),
    ("politics", "Politics content", frozenset({
        "politics", "political", "election", "elections", "trump", "biden", "harris",
        "democrat", "democrats", "republican", "republicans", "gop", "senate", "congress",
        "parliament", "president", "whitehouse", "tariff", "tariffs", "impeachment",
        "legislation", "missile", "korea", "ukraine", "israel", "gaza", "geopolitics",
    })),
    ("crime", "Crime content", frozenset({
        "crime", "murder", "homicide", "shooting", "shootings", "arrested", "arrest",
        "police", "indictment", "manslaughter", "robbery", "assault", "burglary",
        "felony", "prison", "jail", "cartel", "scammer", "suspect", "stabbing", "evict",
    })),
    ("weather", "Weather content", frozenset({
        "weather", "forecast", "hurricane", "tornado", "blizzard", "thunderstorm",
        "heatwave", "radar", "doppler", "snowfall", "rainfall", "temperature", "monsoon",
    })),
    ("commercial_real_estate", "Commercial real estate content", frozenset({
        "warehouse", "warehouses", "coworking", "retail", "commercial", "cre", "industrial",
    })),
    ("rental_only", "Rental-only content", frozenset({
        "rent", "rental", "rentals", "renter", "renters", "apartment", "apartments",
        "lease", "leasing", "tenant", "tenants", "landlord", "roommate", "roommates",
        "airbnb", "vrbo", "sublet",
    })),
)

# Domain lists used as secondary signals (never overriding explicit path/slug clues).
REAL_ESTATE_LISTING_DOMAINS: frozenset[str] = frozenset(
    {"realtor.com", "zillow.com", "redfin.com", "trulia.com", "homes.com", "movoto.com", "hotpads.com", "apartments.com"}
)
NON_US_LISTING_DOMAINS: frozenset[str] = frozenset(
    {"rightmove.co.uk", "remax.ca", "zoopla.co.uk", "domain.com.au", "realestate.com.au", "trinidadrealestate.co.tt"}
)
HOME_LIFESTYLE_DOMAINS: frozenset[str] = frozenset(
    {
        "goodhousekeeping.com", "homesandgardens.com", "housebeautiful.com", "countryliving.com",
        "veranda.com", "bhg.com", "realsimple.com", "architecturaldigest.com", "thespruce.com",
        "hgtv.com", "bobvila.com", "thisoldhouse.com", "houzz.com", "theoldhouselife.com",
        "barndominiumlife.com", "apartmenttherapy.com", "elledecor.com", "dwell.com",
        "familyhandyman.com", "livability.com", "jerseydigs.com",
    }
)
EXCLUDED_SPECIALIST_DOMAINS: Tuple[Tuple[str, str, frozenset[str]], ...] = (
    ("recipes_cooking", "Recipe/food publisher", frozenset({
        "allrecipes.com", "delish.com", "foodnetwork.com", "epicurious.com", "bonappetit.com",
        "seriouseats.com", "simplyrecipes.com", "sugarspunrun.com", "cookiesandcups.com",
        "tasteofhome.com", "eatingwell.com", "eater.com", "tudogostoso.com.br", "cozinhalegal.com.br",
        "dontgobaconmyheart.co.uk", "mydinner.co.uk", "recettes.qc.ca",
    })),
    ("sports", "Sports publisher", frozenset({
        "espn.com", "si.com", "sofascore.com", "givemesport.com", "teamrankings.com",
        "cbssports.com", "bleacherreport.com", "theathletic.com", "fangraphs.com",
        "sportowefakty.wp.pl", "przegladsportowy.onet.pl", "ole.com.ar", "aspor.com.tr",
    })),
    ("gaming", "Gaming/wiki publisher", frozenset({
        "ign.com", "eurogamer.net", "pushsquare.com", "rockpapershotgun.com", "gamespot.com",
        "polygon.com", "kotaku.com", "fandom.com", "fextralife.com", "bloxd.io",
        "mahjong.com", "mindgames.com", "faceit.com", "tracker.gg", "humanbenchmark.com",
        "247checkers.com",
    })),
    ("weather", "Weather publisher", frozenset({"weather.com", "accuweather.com", "wunderground.com", "meteored.com.ar"})),
    ("celebrity", "Celebrity/entertainment publisher", frozenset({"people.com", "tmz.com", "eonline.com", "usmagazine.com", "pagesix.com"})),
    ("rental_only", "Rental-only listing site", frozenset({"apartments.com", "rent.com", "apartmentguide.com", "hotpads.com"})),
)

_COMPILED_PATH_EXCLUSIONS = tuple(
    (re.compile(pattern, re.IGNORECASE), category, desc)
    for pattern, category, desc in STRONG_PATH_EXCLUSIONS
)


def _clamp_score(value: float) -> int:
    return max(0, min(100, int(round(value))))


def _band_for_score(score: int) -> str:
    if score >= RELEVANT_THRESHOLD:
        return "relevant"
    if score < IRRELEVANT_THRESHOLD:
        return "irrelevant"
    return "uncertain"


def _normalize_for_phrases(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def _phrase_in_text(phrase: str, haystack: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", haystack) is not None


def _is_listing_location_or_address(parsed: ParsedURL) -> bool:
    """Return True for Realtor/Zillow segments that represent place or street names."""
    if not parsed.segments:
        return False
    first = parsed.segments[0].lower()
    if parsed.base_domain == "realtor.com" and first in {
        "realestateandhomes-search",
        "realestateandhomes-detail",
        "newhomecommunities",
    }:
        return True
    if parsed.base_domain == "zillow.com" and first in {"homedetails", "homes"}:
        return True
    return False


def score_url(url_or_parsed: Union[str, ParsedURL]) -> dict:
    """Return a transparent URL-only relevance assessment.

    Output schema:
        {
            "score": int (0..100),
            "band": "relevant" | "uncertain" | "irrelevant",
            "reason": str,
            "evidence": list[str],
            "needs_review": bool,
        }
    """
    parsed = url_or_parsed if isinstance(url_or_parsed, ParsedURL) else parse_url(url_or_parsed)

    # 1. Insufficient URL evidence stays uncertain (unknown != irrelevant).
    if parsed.insufficient_url_evidence or not parsed.host:
        return {
            "score": BASE_SCORE,
            "band": "uncertain",
            "reason": "Insufficient URL evidence to judge relevance",
            "evidence": ["insufficient_url_evidence", parsed.host] if parsed.host else ["insufficient_url_evidence"],
            "needs_review": True,
        }

    path_lower = parsed.path.lower()
    content_tokens = list(parsed.path_tokens) + list(parsed.slug_tokens)
    content_token_set = set(content_tokens)
    content_text = _normalize_for_phrases(parsed.path)
    is_non_us_tld = parsed.public_suffix in NON_US_PUBLIC_SUFFIXES

    evidence: list[str] = []
    pos_points = 0
    neg_points = 0
    pos_reasons: list[str] = []
    neg_reasons: list[str] = []
    neg_categories: set[str] = set()
    has_strong_path_positive = False
    has_strong_path_exclusion = False

    # 2. Check explicit glued positive listing paths (e.g., realtor.com/realestateandhomes-search).
    for pattern, desc, points in STRONG_POSITIVE_PATH_PATTERNS:
        if pattern in path_lower:
            pos_points = max(pos_points, points)
            pos_reasons.append(desc)
            evidence.append(pattern)
            has_strong_path_positive = True

    # Special case: zillow.com/homes (or /homes/for_sale) without rental tokens.
    if parsed.base_domain == "zillow.com" and parsed.segments and parsed.segments[0].lower() == "homes":
        if "rent" not in content_text and "rental" not in content_text:
            pos_points = max(pos_points, 38)
            pos_reasons.append("Zillow home-sale path indicated by URL")
            evidence.append("zillow.com/homes")
            has_strong_path_positive = True

    # 3. Check strong path-level exclusions (these override domain defaults).
    is_location_address_early = _is_listing_location_or_address(parsed)
    for regex, category, desc in _COMPILED_PATH_EXCLUSIONS:
        if is_location_address_early and category in {"weather", "sports"}:
            continue
        if regex.search(path_lower):
            neg_points = max(neg_points, 42)
            neg_categories.add(category)
            neg_reasons.append(desc)
            match = regex.search(path_lower)
            if match:
                evidence.append(match.group(0).strip("/"))
            has_strong_path_exclusion = True

    # 4. Non-US real estate listing sites (e.g. rightmove.co.uk, remax.ca).
    # A ccTLD alone does not prove every page's geography, so only treat the domain
    # as an explicit non-US listing exclusion when the URL path indicates listings
    # or rentals; otherwise let it fall through to review as a ccTLD clue.
    if parsed.base_domain in NON_US_LISTING_DOMAINS:
        has_listing_path = any(
            kw in path_lower
            for kw in ("property-for-sale", "property-to-rent", "real-estate", "homes-for-sale", "listings", "rentals")
        )
        if has_listing_path:
            neg_points = max(neg_points, 40)
            neg_categories.add("non_us_listings")
            neg_reasons.append(f"Non-US property listing path on {parsed.base_domain}")
            evidence.append(parsed.base_domain)
            has_strong_path_exclusion = True
        else:
            evidence.append(f".{parsed.public_suffix}")

    # 5. Check multi-word positive phrases on path/slug.
    if content_text:
        for phrase, desc in STRONG_POSITIVE_PHRASES:
            if _phrase_in_text(phrase, content_text):
                pos_points = max(pos_points, 34)
                pos_reasons.append(desc)
                evidence.append(phrase)
        for phrase, desc in MODERATE_POSITIVE_PHRASES:
            if _phrase_in_text(phrase, content_text):
                pos_points = max(pos_points, 24)
                pos_reasons.append(desc)
                evidence.append(phrase)

    # 6. Check token-level positives (excluding "realtor" domain token from overriding paths).
    for tok in content_tokens:
        if tok in POSITIVE_TOKENS_STRONG and tok != "realtor":
            pos_points = max(pos_points, 32)
            pos_reasons.append(f"Core home-buying/financing term '{tok}' in URL")
            evidence.append(tok)
        elif tok in POSITIVE_TOKENS_MODERATE:
            pos_points = max(pos_points, 20)
            pos_reasons.append(f"Adjacent home topic term '{tok}' in URL")
            evidence.append(tok)

    # 7. Check multi-word exclusion phrases (e.g. full celebrity names) and token exclusions.
    # Suppress weather/sports collisions inside identifiable Realtor/Zillow location or
    # street-address segments (e.g., "hurricane_wv", "24-sport-hill-st").
    is_location_address = _is_listing_location_or_address(parsed)
    if content_text:
        for phrase, category, desc in EXCLUSION_PHRASES:
            if _phrase_in_text(phrase, content_text):
                neg_points = max(neg_points, 38)
                neg_categories.add(category)
                neg_reasons.append(desc)
                evidence.append(phrase)

    for category, desc, token_set in EXCLUSION_TOKEN_GROUPS:
        if is_location_address and category in {"weather", "sports"}:
            continue
        hits = [tok for tok in content_tokens if tok in token_set]
        if hits:
            # Give "fandom"/"wiki" slightly lower standalone penalty only if paired with positive? Still excluded by brief.
            weight = 38 if category in {"rental_only", "commercial_real_estate", "recipes_cooking", "sports", "gaming", "politics", "crime", "weather"} else 34
            neg_points = max(neg_points, weight)
            neg_categories.add(category)
            neg_reasons.append(f"{desc} indicated by '{hits[0]}'")
            evidence.append(hits[0])

    # Guard: "commercial" alone in a positive home-design context shouldn't be skipped,
    # while "commercial" + real estate/property/lease is clearly commercial real estate.
    # (Already handled via EXCLUSION_TOKEN_GROUPS with evidence kept transparent.)

    # 8. Check peripheral home-life tokens (crafts, pests, cleaning, holidays) on home sites.
    # These are not explicitly excluded by the brief, so keep them uncertain for review
    # rather than silently marking them irrelevant.
    peripheral_hits = [tok for tok in content_tokens if tok in PERIPHERAL_HOME_TOKENS]
    if peripheral_hits and not has_strong_path_positive and pos_points <= 24:
        neg_points = max(neg_points, 10)
        neg_categories.add("peripheral_home_life")
        neg_reasons.append(f"Peripheral household/holiday/craft topic ('{peripheral_hits[0]}'), not core home-buying")
        evidence.append(peripheral_hits[0])

    # 9. Specialist excluded domains (secondary signal — overridden only by strong positive paths).
    for category, desc, dom_set in EXCLUDED_SPECIALIST_DOMAINS:
        if parsed.base_domain in dom_set:
            neg_points = max(neg_points, 36)
            neg_categories.add(category)
            neg_reasons.append(f"{desc} ({parsed.base_domain})")
            evidence.append(parsed.base_domain)

    # Deduplicate evidence preserving order.
    seen_ev: set[str] = set()
    unique_evidence = []
    for item in evidence:
        if item and item not in seen_ev:
            seen_ev.add(item)
            unique_evidence.append(item)

    # 10. Combine signals carefully, preserving uncertainty for mixed or opaque URLs.
    # Special case: explicit strong path exclusions (rentals, international, celebrity-real-estate)
    # win over positive tokens like "real-estate" or "homes".
    if has_strong_path_exclusion and not (has_strong_path_positive and "rental_only" not in neg_categories and "non_us_listings" not in neg_categories):
        score = _clamp_score(BASE_SCORE - max(neg_points, 38))
        return {
            "score": score,
            "band": _band_for_score(score),
            "reason": neg_reasons[0],
            "evidence": unique_evidence[:6],
            "needs_review": False,
        }

    # Mixed positive + negative signals: stay uncertain and flag for review instead of guessing!
    if pos_points >= 20 and neg_points >= 10:
        # Slight tilt when one side is noticeably stronger, but keep in uncertain band [40, 65].
        raw = BASE_SCORE + (pos_points - neg_points) * 0.4
        score = max(40, min(65, _clamp_score(raw)))
        reason = f"Mixed signals: {pos_reasons[0]}; also {neg_reasons[0].lower()}"
        return {
            "score": score,
            "band": "uncertain",
            "reason": reason,
            "evidence": unique_evidence[:6],
            "needs_review": True,
        }

    # Clear positive signal with no meaningful negative conflict.
    if pos_points > 0 and neg_points == 0:
        # Non-US ccTLD on a non-listing content page (e.g. idealhome.co.uk) -> uncertain for US campaign.
        if is_non_us_tld:
            score = max(45, min(62, _clamp_score(BASE_SCORE + pos_points * 0.3)))
            return {
                "score": score,
                "band": "uncertain",
                "reason": f"{pos_reasons[0]}, but non-US domain suffix (.{parsed.public_suffix})",
                "evidence": (unique_evidence + [f".{parsed.public_suffix}"])[:6],
                "needs_review": True,
            }
        # Slight boost for dedicated US real-estate domains on already-positive URLs only.
        bonus = 2 if parsed.base_domain in REAL_ESTATE_LISTING_DOMAINS else 0
        # Slight caution if the URL is a bare word like "mansion" without clear buying/design context.
        if pos_points == 20 and content_token_set == {"mansion"}:
            return {
                "score": 55,
                "band": "uncertain",
                "reason": "Ambiguous luxury-home term without buying or design context",
                "evidence": unique_evidence[:6],
                "needs_review": True,
            }
        score = _clamp_score(BASE_SCORE + pos_points + bonus)
        return {
            "score": score,
            "band": _band_for_score(score),
            "reason": pos_reasons[0],
            "evidence": unique_evidence[:6],
            "needs_review": False,
        }

    # Clear negative signal with no positive conflict.
    if neg_points > 0 and pos_points == 0:
        score = _clamp_score(BASE_SCORE - neg_points)
        return {
            "score": score,
            "band": _band_for_score(score),
            "reason": neg_reasons[0],
            "evidence": unique_evidence[:6],
            "needs_review": score >= IRRELEVANT_THRESHOLD,
        }

    # No strong path/slug signal: domain alone cannot make a page relevant or irrelevant!
    if parsed.base_domain in REAL_ESTATE_LISTING_DOMAINS:
        return {
            "score": 58,
            "band": "uncertain",
            "reason": "Real-estate domain, but URL path lacks specific for-sale or topic evidence",
            "evidence": [parsed.base_domain],
            "needs_review": True,
        }
    if parsed.base_domain in HOME_LIFESTYLE_DOMAINS:
        return {
            "score": 54,
            "band": "uncertain",
            "reason": "Home/lifestyle domain, but URL lacks specific buying, design, or renovation clues",
            "evidence": [parsed.base_domain],
            "needs_review": True,
        }

    # Default for opaque video IDs, generic news URLs, root domains, and unknown topics.
    return {
        "score": BASE_SCORE,
        "band": "uncertain",
        "reason": "No clear relevant or excluded topic clues in URL",
        "evidence": [parsed.base_domain] + list(content_tokens[:3]),
        "needs_review": True,
    }


def summarize_log(path: Path) -> dict:
    """Summarize URL-only baseline bands both per URL and weighted by sampled_count."""
    url_bands: Counter[str] = Counter()
    req_bands: Counter[str] = Counter()
    review_urls = 0
    review_reqs = 0
    total_urls = 0
    total_reqs = 0

    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            count = int(row["sampled_count"])
            result = score_url(row["url"])
            band = result["band"]
            url_bands[band] += 1
            req_bands[band] += count
            total_urls += 1
            total_reqs += count
            if result["needs_review"]:
                review_urls += 1
                review_reqs += count

    return {
        "total_urls": total_urls,
        "total_reqs": total_reqs,
        "url_bands": dict(url_bands),
        "req_bands": dict(req_bands),
        "review_urls": review_urls,
        "review_reqs": review_reqs,
    }


def _print_summary(label: str, stats: dict) -> None:
    print(f"\n=== {label} ===")
    print(f"Total: {stats['total_urls']:,} URLs | {stats['total_reqs']:,} sampled requests")
    for band in ("relevant", "uncertain", "irrelevant"):
        u = stats["url_bands"].get(band, 0)
        r = stats["req_bands"].get(band, 0)
        up = (100.0 * u / stats["total_urls"]) if stats["total_urls"] else 0.0
        rp = (100.0 * r / stats["total_reqs"]) if stats["total_reqs"] else 0.0
        print(f"  {band:10s}: {u:6,} URLs ({up:5.1f}%) | {r:7,} reqs ({rp:5.1f}%)")
    rp_rev = (100.0 * stats["review_reqs"] / stats["total_reqs"]) if stats["total_reqs"] else 0.0
    print(f"  needs_review: {stats['review_urls']:,} URLs | {stats['review_reqs']:,} reqs ({rp_rev:.1f}%)")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the URL-only relevance baseline summary.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    _print_summary("match_log.csv", summarize_log(args.data_dir / "match_log.csv"))
    _print_summary("miss_log.csv", summarize_log(args.data_dir / "miss_log.csv"))
