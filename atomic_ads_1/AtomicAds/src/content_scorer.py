"""Stage 4: score successfully crawled page content against the campaign brief.

Produces transparent diagnostic comparisons between URL-only scores and
page-content scores. This is diagnostic evidence, NOT proven accuracy.

`scored_from` contract:
- "crawl"        : page fetch succeeded (`status == "ok"`) with readable content
                   used in the final score.
- "crawl_failed" : fetch was attempted/cached but failed, was blocked, timed out,
                   hit a gate/paywall, or returned insufficient content; retains
                   the exact URL-only score, band, and reason.
- "url"          : URL was not crawled (ineligible or budget-deferred).
"""

from __future__ import annotations

import re
from typing import Optional

from src.url_scorer import (
    BASE_SCORE,
    IRRELEVANT_THRESHOLD,
    RELEVANT_THRESHOLD,
    _band_for_score,
    _clamp_score,
    score_url,
)

# Multi-word phrases checked against title, meta description, headings, and body excerpt.
CONTENT_STRONG_POSITIVE: tuple[tuple[str, str], ...] = (
    ("new construction", "New construction content"),
    ("new homes", "New homes content"),
    ("new home builder", "Homebuilder content"),
    ("home builder", "Homebuilder content"),
    ("homebuilder", "Homebuilder content"),
    ("single-family home", "Single-family home content"),
    ("single family home", "Single-family home content"),
    ("townhome", "Townhome content"),
    ("townhomes", "Townhome content"),
    ("homes for sale", "Homes-for-sale content"),
    ("houses for sale", "Houses-for-sale content"),
    ("first-time homebuyer", "First-time buyer content"),
    ("first time homebuyer", "First-time buyer content"),
    ("first-time buyer", "First-time buyer content"),
    ("mortgage rate", "Mortgage rate content"),
    ("mortgage rates", "Mortgage rates content"),
    ("down payment", "Down payment content"),
    ("closing costs", "Closing costs content"),
    ("home loan", "Home loan content"),
    ("buying a home", "Home-buying guide"),
    ("buying a house", "Home-buying guide"),
    ("home makeover", "Home makeover/renovation content"),
    ("kitchen remodel", "Kitchen remodel content"),
    ("bathroom remodel", "Bathroom remodel content"),
    ("floor plan", "Floor plan content"),
    ("neighborhood guide", "Neighborhood guide"),
    ("neighbourhood guide", "Neighborhood guide"),
)

CONTENT_MODERATE_POSITIVE: tuple[tuple[str, str], ...] = (
    ("bathroom paint", "Bathroom paint/design content"),
    ("bedroom paint", "Bedroom paint/design content"),
    ("paint color", "Paint color/design content"),
    ("paint colors", "Paint color/design content"),
    ("interior design", "Interior design content"),
    ("home design", "Home design content"),
    ("backsplash", "Kitchen design content"),
    ("renovation", "Renovation content"),
    ("remodel", "Remodel content"),
    ("landscaping", "Landscaping content"),
    ("relocation", "Relocation content"),
    ("mortgage", "Mortgage content"),
    ("home equity", "Home-financing content"),
    ("property tax", "Property tax content"),
    ("curb appeal", "Exterior/curb appeal content"),
    ("homeowner", "Homeowner topic"),
)

CONTENT_EXCLUSIONS: tuple[tuple[str, str, str], ...] = (
    # Sports
    ("scoreboards", "sports", "Sports coverage detected in page content"),
    ("soccer, nfl", "sports", "Sports coverage detected in page content"),
    ("nfl, nba", "sports", "Sports coverage detected in page content"),
    ("live events, scoreboards", "sports", "Sports coverage detected in page content"),
    ("sports coverage", "sports", "Sports coverage detected in page content"),
    # Celebrity / Hollywood
    ("old hollywood stars", "celebrity", "Celebrity trivia detected in page content"),
    ("marilyn monroe", "celebrity", "Celebrity trivia detected in page content"),
    ("elvis presley", "celebrity", "Celebrity trivia detected in page content"),
    ("frank sinatra", "celebrity", "Celebrity trivia detected in page content"),
    ("hollywood makeover", "celebrity", "Entertainment/film-set story detected in page content"),
    ("film crew", "celebrity", "Entertainment/film-set story detected in page content"),
    ("hollywood actors", "celebrity", "Celebrity/actor property story detected in page content"),
    ("once owned by hollywood", "celebrity", "Celebrity real estate story detected in page content"),
    ("stars' old", "celebrity", "Celebrity real estate story detected in page content"),
    ("wealthy clients spending", "celebrity", "Ultra-luxury lifestyle feature detected in page content"),
    ("$125k christmas trees", "celebrity", "Ultra-luxury holiday feature detected in page content"),
    # Commercial / industrial / public housing payroll
    ("industrial campus", "commercial_real_estate", "Commercial/industrial real estate detected in page content"),
    ("capital partners", "commercial_real_estate", "Institutional/commercial real estate detected in page content"),
    ("office building", "commercial_real_estate", "Commercial real estate detected in page content"),
    ("public housing", "municipal_labor", "Public-housing payroll/overtime news detected in page content"),
    ("payroll records", "municipal_labor", "Municipal payroll/overtime news detected in page content"),
    ("overtime", "municipal_labor", "Overtime/labor news detected in page content"),
    ("jails", "municipal_labor", "Municipal/jail labor news detected in page content"),
    # Non-US listings / ultra-luxury / rentals
    ("london's", "non_us_listings", "Non-US (London) property listing detected in page content"),
    ("london home", "non_us_listings", "Non-US (London) property listing detected in page content"),
    ("mayfair", "non_us_listings", "Non-US (London) property listing detected in page content"),
    ("$110 million", "ultra_luxury_non_us", "Ultra-luxury $110M listing detected in page content"),
    ("for rent", "rental_only", "Rental-only listing detected in page content"),
    ("apartments for rent", "rental_only", "Rental-only listing detected in page content"),
    # Recipes / cooking / gifts / weather / politics / crime / gaming / RV
    ("ingredients", "recipes_cooking", "Recipe content detected in page content"),
    ("prep time", "recipes_cooking", "Recipe content detected in page content"),
    ("gift guide", "gifts_shopping", "Gift guide detected in page content"),
    ("rv christmas", "non_residential_holiday", "RV holiday decor detected in page content"),
    ("mini christmas trees", "holiday_decor", "Seasonal mini Christmas tree decor detected"),
    ("christmas tree ideas", "holiday_decor", "Seasonal Christmas tree decor detected"),
    ("hanging christmas lights on your tree", "holiday_decor", "Seasonal Christmas tree lights tutorial detected"),
    ("rustic christmas decorating", "holiday_decor", "Seasonal Christmas decor detected"),
    ("outdoor christmas decorating", "holiday_decor", "Seasonal Christmas decor detected"),
    ("christmas decoration ideas", "holiday_decor", "Seasonal Christmas decor detected"),
    ("christmas decorating ideas", "holiday_decor", "Seasonal Christmas decor detected"),
    ("winter porch decor", "holiday_decor", "Seasonal winter porch decor detected"),
    # Household cleaning chores
    ("how to clean greasy kitchen cabinets", "household_cleaning", "Routine cleaning guide detected"),
    ("how to clean vinyl plank flooring", "household_cleaning", "Routine cleaning guide detected"),
)


def _match_phrase(phrase: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text) is not None


def score_page_content(title: str, meta_description: str, headings: list[str] | str, text_excerpt: str) -> dict:
    """Score extracted page content against the US homebuilder campaign brief."""
    heading_text = " ".join(headings) if isinstance(headings, list) else str(headings or "")
    title_l = f"{title} {heading_text}".lower()
    meta_l = (meta_description or "").lower()
    body_l = (text_excerpt or "").lower()

    if not f"{title_l}{meta_l}{body_l}".strip():
        return {
            "score": BASE_SCORE,
            "band": "uncertain",
            "reason": "No readable page content available",
            "evidence": [],
        }

    pos_points = 0
    neg_points = 0
    best_pos_reason = ""
    best_neg_reason = ""
    has_title_or_meta_pos = False
    evidence: list[str] = []
    neg_cats: set[str] = set()

    def _update_pos(pts: int, reason: str, ev: str, from_head: bool) -> None:
        nonlocal pos_points, best_pos_reason, has_title_or_meta_pos
        if from_head:
            has_title_or_meta_pos = True
        if pts > pos_points:
            pos_points = pts
            best_pos_reason = reason
        evidence.append(ev)

    def _scan_positive(phrases, base_pts):
        for phrase, desc in phrases:
            if _match_phrase(phrase, title_l):
                _update_pos(base_pts + 10, f"{desc} (title/heading)", f"title:{phrase}", from_head=True)
            elif _match_phrase(phrase, meta_l):
                _update_pos(base_pts + 4, f"{desc} (meta)", f"meta:{phrase}", from_head=True)
            elif _match_phrase(phrase, body_l):
                # Body-only matches are weaker because passing mentions or related-links
                # widgets can mention unrelated topics.
                _update_pos(min(base_pts - 6, 16), f"{desc} (body)", f"body:{phrase}", from_head=False)

    _scan_positive(CONTENT_STRONG_POSITIVE, 30)
    _scan_positive(CONTENT_MODERATE_POSITIVE, 22)

    for phrase, cat, desc in CONTENT_EXCLUSIONS:
        hit_zone = None
        if _match_phrase(phrase, title_l):
            hit_zone = "title"
            pts = 40
        elif _match_phrase(phrase, meta_l):
            hit_zone = "meta"
            pts = 36
        elif _match_phrase(phrase, body_l):
            hit_zone = "body"
            pts = 26
        if hit_zone:
            # Seasonal holiday decor & cleaning are softer/borderline than explicit exclusions
            if cat in {"holiday_decor", "household_cleaning", "non_residential_holiday"}:
                pts = min(pts, 28 if cat != "non_residential_holiday" else 34)
            if pts > neg_points:
                neg_points = pts
                best_neg_reason = f"{desc} ({hit_zone})"
            neg_cats.add(cat)
            evidence.append(f"{hit_zone}:{phrase}")

    # Deduplicate evidence preserving order.
    dedup_ev: list[str] = []
    for item in evidence:
        if item not in dedup_ev:
            dedup_ev.append(item)

    # Decide score transparently:
    hard_excl = neg_cats - {"holiday_decor", "household_cleaning"}
    if hard_excl and neg_points >= 30:
        score = _clamp_score(BASE_SCORE - max(neg_points, 36))
        return {"score": score, "band": _band_for_score(score), "reason": best_neg_reason, "evidence": dedup_ev[:6]}

    if neg_cats & {"holiday_decor", "household_cleaning"} and not any(
        ev.startswith("title:") and ("paint" in ev or "makeover" in ev or "remodel" in ev or "mortgage" in ev)
        for ev in dedup_ev
    ):
        score = _clamp_score(BASE_SCORE - 18)  # 32 -> low/off-core seasonal or cleaning chore
        return {"score": score, "band": _band_for_score(score), "reason": best_neg_reason, "evidence": dedup_ev[:6]}

    if pos_points > 0 and neg_points == 0:
        # Never promote a page to "relevant" on body-only passing mentions alone.
        if not has_title_or_meta_pos:
            score = min(66, _clamp_score(BASE_SCORE + pos_points))
            return {
                "score": score,
                "band": "uncertain",
                "reason": f"Weak body-only signal (needs review): {best_pos_reason}",
                "evidence": dedup_ev[:6],
            }
        score = _clamp_score(BASE_SCORE + pos_points)
        return {"score": score, "band": _band_for_score(score), "reason": best_pos_reason, "evidence": dedup_ev[:6]}

    if pos_points > 0 and neg_points > 0:
        raw = BASE_SCORE + (pos_points - neg_points) * 0.45
        score = max(40, min(65, _clamp_score(raw)))
        return {
            "score": score,
            "band": "uncertain",
            "reason": f"Mixed page content: {best_pos_reason}; {best_neg_reason.lower()}",
            "evidence": dedup_ev[:6],
        }

    if neg_points > 0:
        score = _clamp_score(BASE_SCORE - neg_points)
        return {"score": score, "band": _band_for_score(score), "reason": best_neg_reason, "evidence": dedup_ev[:6]}

    return {
        "score": BASE_SCORE,
        "band": "uncertain",
        "reason": "Fetched page content lacks clear relevant or excluded signals",
        "evidence": [],
    }


def score_url_with_optional_crawl(raw_url: str, crawl_result: Optional[dict] = None) -> dict:
    """Combine URL-only score with cached crawl result following `scored_from` rules.

    - If `crawl_result` is None -> `scored_from="url"`.
    - If `crawl_result["status"] != "ok"` -> `scored_from="crawl_failed"`, retains exact URL score.
    - If `crawl_result["status"] == "ok"` with readable content -> `scored_from="crawl"`.
    """
    url_res = score_url(raw_url)
    base = {
        "url": raw_url,
        "url_score": url_res["score"],
        "url_band": url_res["band"],
        "url_reason": url_res["reason"],
        "content_score": None,
        "content_band": "",
        "content_reason": "",
        "content_evidence": [],
        "crawl_status": "",
        "title": "",
    }

    if crawl_result is None:
        return {
            **base,
            "score": url_res["score"],
            "band": url_res["band"],
            "scored_from": "url",
            "reason": url_res["reason"],
            "score_delta": 0,
        }

    c_status = crawl_result.get("status", "")
    title = crawl_result.get("title", "")
    meta = crawl_result.get("meta_description", "")
    headings = crawl_result.get("headings", [])
    excerpt = crawl_result.get("text_excerpt", "")

    if title.strip().lower() == "client challenge":
        c_status = "blocked_paywall_or_challenge"
    if c_status != "ok" or not f"{title}{meta}{excerpt}".strip():
        return {
            **base,
            "crawl_status": c_status or "failed",
            "title": title,
            "score": url_res["score"],
            "band": url_res["band"],
            "scored_from": "crawl_failed",
            "reason": f"{url_res['reason']} (crawl failed: {c_status or 'empty'})",
            "score_delta": 0,
        }

    c_res = score_page_content(title, meta, headings, excerpt)
    # Use content score as primary evidence when fetched cleanly; if content itself
    # has zero signal (score==50 & no evidence), blend conservatively with URL score.
    if c_res["evidence"]:
        final_score = c_res["score"]
        final_band = c_res["band"]
        final_reason = c_res["reason"]
    else:
        final_score = url_res["score"]
        final_band = url_res["band"]
        final_reason = f"{url_res['reason']} (page content had no additional topic signal)"

    return {
        **base,
        "content_score": c_res["score"],
        "content_band": c_res["band"],
        "content_reason": c_res["reason"],
        "content_evidence": c_res["evidence"],
        "crawl_status": c_status,
        "title": title,
        "score": final_score,
        "band": final_band,
        "scored_from": "crawl",
        "reason": final_reason,
        "score_delta": final_score - url_res["score"],
    }
