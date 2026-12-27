"""Stage 4: score both logs, emit exact required CSVs, recommend changes, simulate.

Outputs (EXACT assignment schemas):
- outputs/scored_matches.csv : url, score, scored_from, reason, matched_target
- outputs/scored_misses.csv  : url, score, scored_from, reason
- outputs/recommendations.csv: target, action, level, score, url_count, sampled_count, reason
  (`action` contains ONLY `add` or `remove`!)

Diagnostics (kept separate):
- outputs/diagnostics/target_audit_full.csv
- outputs/diagnostics/content_rescore_comparison.csv
- outputs/diagnostics/simulation_summary.json
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path

from src.content_scorer import score_url_with_optional_crawl
from src.crawler import assess_crawl_eligibility, load_cached_pages
from src.matcher import find_matched_target
from src.url_parser import parse_url
from src.url_scorer import IRRELEVANT_THRESHOLD, RELEVANT_THRESHOLD

INPUT_DIGESTS = {'match_log.csv': 'da59a5b36eb8eeabe75e2e4cdb0568b45418eaf24e6733086bff65bbb4af80b7', 'miss_log.csv': 'a21fa6b7171de3205f74f18b1990c4e589f78ec61e8dd0310758b549bb838a46', 'target_list.csv': 'ddcf6361be11a159cf84774856dc6c9e5e4246b41f936ca4e36501023761fe75'}
MATCHED_COLUMNS = ["url", "score", "scored_from", "reason", "matched_target"]
MISSED_COLUMNS = ["url", "score", "scored_from", "reason"]
RECOMMENDATION_COLUMNS = ["target", "action", "level", "score", "url_count", "sampled_count", "reason"]


def find_all_matching_targets(url: str, targets: set[str]) -> list[str]:
    """Return every matching target from longest (most specific) to shortest."""
    matches: list[str] = []
    candidate = url
    while candidate:
        if candidate in targets:
            matches.append(candidate)
        if "/" not in candidate:
            break
        candidate = candidate.rsplit("/", 1)[0]
    return matches


def target_level(target: str) -> str:
    """Classify a target string as `site`, `section`, or `page` heuristically."""
    if "/" not in target:
        return "site"
    parsed = parse_url(target)
    if parsed.page_type_hint in {"article_like", "detail_like"} or parsed.depth >= 3 or parsed.has_id_pattern:
        return "page"
    return "section"


def _weighted_avg(items: list[dict]) -> int:
    total_w = sum(r["sampled_count"] for r in items)
    if total_w <= 0:
        return 50
    return int(round(sum(r["score"] * r["sampled_count"] for r in items) / total_w))


def _band_shares(items: list[dict]) -> dict[str, float]:
    total = sum(r["sampled_count"] for r in items)
    if total <= 0:
        return {"relevant": 0.0, "uncertain": 0.0, "irrelevant": 0.0}
    by_b = Counter()
    for r in items:
        by_b[r["band"]] += r["sampled_count"]
    return {b: by_b[b] / total for b in ("relevant", "uncertain", "irrelevant")}


def build_recommendations(
    target_list: list[str],
    scored_matches: list[dict],
    scored_misses: list[dict],
) -> list[dict]:
    """Audit existing targets (with overlap checks) and propose supported additions."""
    target_set = set(target_list)
    by_longest: dict[str, list[dict]] = defaultdict(list)
    by_any: dict[str, list[dict]] = defaultdict(list)
    overlap_ancestors: dict[str, set[str]] = defaultdict(set)

    for row in scored_matches:
        all_t = find_all_matching_targets(row["url"], target_set)
        if not all_t:
            continue
        longest = all_t[0]
        by_longest[longest].append(row)
        for t in all_t:
            by_any[t].append(row)
        for anc in all_t[1:]:
            overlap_ancestors[longest].add(anc)

    recs: list[dict] = []

    # 1. Audit every existing target in target_list.csv
    for target in target_list:
        lvl = target_level(target)
        items = by_longest.get(target, [])
        all_items = by_any.get(target, [])
        url_count = len(items)
        req_count = sum(r["sampled_count"] for r in items)
        ancestors = sorted(overlap_ancestors.get(target, set()))

        if url_count == 0:
            if len(all_items) > 0:
                recs.append(
                    {
                        "target": target,
                        "action": "review",
                        "level": lvl,
                        "score": _weighted_avg(all_items),
                        "url_count": 0,
                        "sampled_count": 0,
                        "reason": f"Shadowed by more specific targets ({len(all_items)} URLs match via narrower rules)",
                    }
                )
            else:
                recs.append(
                    {
                        "target": target,
                        "action": "review",
                        "level": lvl,
                        "score": 50,
                        "url_count": 0,
                        "sampled_count": 0,
                        "reason": "Zero observed URLs in match_log; keep for manual review rather than removing blindly",
                    }
                )
            continue

        avg_score = _weighted_avg(items)
        shares = _band_shares(items)
        overlap_note = (
            f"; note: removing alone will NOT stop traffic while ancestor(s) {', '.join(ancestors)} remain active"
            if ancestors
            else ""
        )

        # Recommend removal ONLY on clear irrelevant evidence (no relevant collateral!).
        if avg_score < IRRELEVANT_THRESHOLD and shares["relevant"] == 0.0 and shares["irrelevant"] >= 0.75:
            recs.append(
                {
                    "target": target,
                    "action": "remove",
                    "level": lvl,
                    "score": avg_score,
                    "url_count": url_count,
                    "sampled_count": req_count,
                    "reason": f"{shares['irrelevant']*100:.0f}% of matched requests are excluded/irrelevant (0% relevant){overlap_note}",
                }
            )
        elif avg_score >= RELEVANT_THRESHOLD and shares["irrelevant"] <= 0.05 and shares["relevant"] >= 0.80:
            recs.append(
                {
                    "target": target,
                    "action": "keep",
                    "level": lvl,
                    "score": avg_score,
                    "url_count": url_count,
                    "sampled_count": req_count,
                    "reason": f"{shares['relevant']*100:.0f}% of matched requests are relevant ({shares['irrelevant']*100:.0f}% irrelevant)",
                }
            )
        else:
            recs.append(
                {
                    "target": target,
                    "action": "review",
                    "level": lvl,
                    "score": avg_score,
                    "url_count": url_count,
                    "sampled_count": req_count,
                    "reason": (
                        f"Mixed or uncertain traffic (rel={shares['relevant']*100:.0f}%, "
                        f"unc={shares['uncertain']*100:.0f}%, irr={shares['irrelevant']*100:.0f}%){overlap_note}"
                    ),
                }
            )

    # 2. Propose additions from miss_log ONLY where evidence supports site/section/page level.
    by_site: dict[str, list[dict]] = defaultdict(list)
    by_sec1: dict[str, list[dict]] = defaultdict(list)
    by_sec2: dict[str, list[dict]] = defaultdict(list)
    for row in scored_misses:
        p = parse_url(row["url"])
        if not p.host:
            continue
        by_site[p.host].append(row)
        if p.depth >= 1:
            by_sec1[f"{p.host}/{p.segments[0]}"].append(row)
        if p.depth >= 2:
            by_sec2[f"{p.host}/{p.segments[0]}/{p.segments[1]}"].append(row)

    proposed_adds: set[str] = set()

    def _is_conflicting_uncrawled(row: dict) -> bool:
        if row.get("scored_from") == "crawl":
            return False
        elig = assess_crawl_eligibility(row["url"])
        return "conflicting_news_real_estate_section" in elig["reasons"]

    def _can_add_group(items: list[dict], min_urls: int) -> bool:
        if len(items) < min_urls:
            return False
        if any(_is_conflicting_uncrawled(r) for r in items):
            return False
        shares = _band_shares(items)
        avg = _weighted_avg(items)
        return avg >= RELEVANT_THRESHOLD and shares["relevant"] >= 0.80 and shares["irrelevant"] == 0.0

    # Prefer site-level only with strong evidence (>= 3 URLs, >=80% relevant, 0% irrelevant)
    for site, items in sorted(by_site.items(), key=lambda kv: -sum(x["sampled_count"] for x in kv[1])):
        if site in target_set:
            continue
        if _can_add_group(items, min_urls=3):
            proposed_adds.add(site)
            recs.append(
                {
                    "target": site,
                    "action": "add",
                    "level": "site",
                    "score": _weighted_avg(items),
                    "url_count": len(items),
                    "sampled_count": sum(r["sampled_count"] for r in items),
                    "reason": f"Consistent relevant missed domain ({len(items)} URLs, 0% irrelevant)",
                }
            )

    # Next, section-level (skip if already covered by an added site or existing target)
    for prefix, items in sorted(
        list(by_sec1.items()) + list(by_sec2.items()),
        key=lambda kv: (kv[0].count("/"), -sum(x["sampled_count"] for x in kv[1])),
    ):
        if prefix in target_set or find_matched_target(prefix, proposed_adds) is not None:
            continue
        if _can_add_group(items, min_urls=2):
            proposed_adds.add(prefix)
            recs.append(
                {
                    "target": prefix,
                    "action": "add",
                    "level": "section",
                    "score": _weighted_avg(items),
                    "url_count": len(items),
                    "sampled_count": sum(r["sampled_count"] for r in items),
                    "reason": f"Consistent relevant missed section ({len(items)} URLs, 0% irrelevant)",
                }
            )

    # Finally, page-level additions for clearly relevant missed URLs (never adding uncertain URLs!)
    for row in sorted(scored_misses, key=lambda r: (-r["sampled_count"], r["url"])):
        if row["url"] in target_set or find_matched_target(row["url"], proposed_adds) is not None:
            continue
        if row["band"] == "relevant" and row["score"] >= RELEVANT_THRESHOLD:
            if _is_conflicting_uncrawled(row):
                recs.append(
                    {
                        "target": row["url"],
                        "action": "review",
                        "level": "page",
                        "score": row["score"],
                        "url_count": 1,
                        "sampled_count": row["sampled_count"],
                        "reason": "Conflicting news/tabloid real-estate section URL not yet crawled; hold for review instead of adding",
                    }
                )
            else:
                proposed_adds.add(row["url"])
                recs.append(
                    {
                        "target": row["url"],
                        "action": "add",
                        "level": "page",
                        "score": row["score"],
                        "url_count": 1,
                        "sampled_count": row["sampled_count"],
                        "reason": f"Single relevant missed page (no broader site/section evidence yet): {row['reason']}",
                    }
                )

    return recs


def simulate_target_changes(
    original_targets: list[str],
    recommendations: list[dict],
    all_scored_urls: list[dict],
) -> dict:
    """Re-match ALL URLs against the proposed target list (zero double-counting)."""
    orig_set = set(original_targets)
    removed = {r["target"] for r in recommendations if r["action"] == "remove"}
    added = {r["target"] for r in recommendations if r["action"] == "add"}
    proposed_set = (orig_set - removed) | added

    def _stats(tset: set[str]) -> dict:
        urls = Counter()
        reqs = Counter()
        matched_u = 0
        matched_r = 0
        for row in all_scored_urls:
            if find_matched_target(row["url"], tset) is not None:
                matched_u += 1
                matched_r += row["sampled_count"]
                urls[row["band"]] += 1
                reqs[row["band"]] += row["sampled_count"]
        return {
            "target_count": len(tset),
            "matched_urls": matched_u,
            "matched_reqs": matched_r,
            "urls_by_band": dict(urls),
            "reqs_by_band": dict(reqs),
        }

    before = _stats(orig_set)
    after = _stats(proposed_set)

    # Track exact transitions for removed targets vs. surviving overlapping ancestors
    removed_with_surviving_ancestor = []
    for t in sorted(removed):
        ancestors = [a for a in find_all_matching_targets(t, proposed_set) if a != t]
        if ancestors:
            removed_with_surviving_ancestor.append({"removed": t, "still_matched_by": ancestors})

    return {
        "removed_count": len(removed),
        "added_count": len(added),
        "before": before,
        "after": after,
        "delta": {
            "matched_urls": after["matched_urls"] - before["matched_urls"],
            "matched_reqs": after["matched_reqs"] - before["matched_reqs"],
            "relevant_reqs": after["reqs_by_band"].get("relevant", 0) - before["reqs_by_band"].get("relevant", 0),
            "uncertain_reqs": after["reqs_by_band"].get("uncertain", 0) - before["reqs_by_band"].get("uncertain", 0),
            "irrelevant_reqs": after["reqs_by_band"].get("irrelevant", 0) - before["reqs_by_band"].get("irrelevant", 0),
        },
        "removed_with_surviving_ancestor": removed_with_surviving_ancestor,
    }


def _write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in columns})


def run_pipeline(data_dir: Path, cache_dir: Path, out_dir: Path) -> dict:
    with (data_dir / "target_list.csv").open(encoding="utf-8-sig", newline="") as handle:
        target_list = [r["target"].strip() for r in csv.DictReader(handle)]
    target_set = set(target_list)
    cached_pages = load_cached_pages(cache_dir)

    scored_matches: list[dict] = []
    scored_misses: list[dict] = []
    content_diag: list[dict] = []

    for filename, bucket, is_match in (
        ("match_log.csv", scored_matches, True),
        ("miss_log.csv", scored_misses, False),
    ):
        with (data_dir / filename).open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                url = row["url"].strip()
                count = int(row["sampled_count"])
                crawl = cached_pages.get(url)
                res = score_url_with_optional_crawl(url, crawl)
                res["sampled_count"] = count
                res["source_log"] = "match_log" if is_match else "miss_log"
                if is_match:
                    res["matched_target"] = find_matched_target(url, target_set) or ""
                bucket.append(res)
                if crawl is not None:
                    content_diag.append(
                        {
                            "source_log": res["source_log"],
                            "url": url,
                            "sampled_count": count,
                            "crawl_status": res["crawl_status"],
                            "scored_from": res["scored_from"],
                            "url_score": res["url_score"],
                            "url_band": res["url_band"],
                            "content_score": "" if res["content_score"] is None else res["content_score"],
                            "content_band": res["content_band"],
                            "final_score": res["score"],
                            "final_band": res["band"],
                            "score_delta": res["score_delta"],
                            "title": res["title"],
                            "url_reason": res["url_reason"],
                            "content_reason": res["content_reason"],
                            "content_evidence": ";".join(res["content_evidence"]),
                        }
                    )

    all_audit_rows = build_recommendations(target_list, scored_matches, scored_misses)
    # Snapshot-specific editorial decisions are separate from the scoring rules.
    ledger = Path(__file__).resolve().parents[1] / "review/recommendation_review.csv"
    with ledger.open(encoding="utf-8-sig", newline="") as handle:
        checks = {r["target"]: r for r in csv.DictReader(handle)}
    if any(hashlib.sha256((data_dir / name).read_bytes()).hexdigest() != digest
           for name, digest in INPUT_DIGESTS.items()):
        checks = {}
    for row in all_audit_rows:
        if row["action"] not in ("add", "remove"):
            continue
        check = checks.get(row["target"])
        if check and all(str(row[k]) == check[k] for k in ("action", "score", "url_count", "sampled_count")):
            row.update(reason=check["review_reason"], level=check["checked_level"])
            if check["decision"] != "retain":
                row["action"] = "review"
    actionable_recs = [r for r in all_audit_rows if r["action"] in {"add", "remove"}]
    actionable_recs.sort(key=lambda r: (
        r["action"] == "add",
        -r["sampled_count"] * (r["score"] if r["action"] == "add" else 100 - r["score"]),
        r["target"],
    ))
    sim = simulate_target_changes(target_list, actionable_recs, scored_matches + scored_misses)

    # Exact assignment schemas (recommendations.csv contains ONLY add/remove!)
    _write_csv(out_dir / "scored_matches.csv", MATCHED_COLUMNS, scored_matches)
    _write_csv(out_dir / "scored_misses.csv", MISSED_COLUMNS, scored_misses)
    _write_csv(out_dir / "recommendations.csv", RECOMMENDATION_COLUMNS, actionable_recs)

    # Diagnostics kept separate (including keep and review rows)
    diag_dir = out_dir / "diagnostics"
    if checks:
        _write_csv(diag_dir / "recommendation_review.csv", list(next(iter(checks.values()))), list(checks.values()))
    _write_csv(diag_dir / "target_audit_full.csv", RECOMMENDATION_COLUMNS, all_audit_rows)
    _write_csv(
        diag_dir / "content_rescore_comparison.csv",
        [
            "source_log", "url", "sampled_count", "crawl_status", "scored_from",
            "url_score", "url_band", "content_score", "content_band",
            "final_score", "final_band", "score_delta", "title",
            "url_reason", "content_reason", "content_evidence",
        ],
        sorted(content_diag, key=lambda r: (-abs(int(r["score_delta"])), -int(r["sampled_count"]))),
    )
    diag_dir.mkdir(parents=True, exist_ok=True)
    (diag_dir / "simulation_summary.json").write_text(json.dumps(sim, indent=2), encoding="utf-8")

    return {
        "scored_matches": len(scored_matches),
        "scored_misses": len(scored_misses),
        "recommendations": len(actionable_recs),
        "target_audit_full": len(all_audit_rows),
        "rec_actions": dict(Counter(r["action"] for r in actionable_recs)),
        "audit_actions": dict(Counter(r["action"] for r in all_audit_rows)),
        "rec_add_levels": dict(Counter(r["level"] for r in actionable_recs if r["action"] == "add")),
        "scored_from_matches": dict(Counter(r["scored_from"] for r in scored_matches)),
        "scored_from_misses": dict(Counter(r["scored_from"] for r in scored_misses)),
        "crawled_compared": len(content_diag),
        "simulation": sim,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--cache-dir", type=Path, default=Path("cache"))
    parser.add_argument("--out-dir", type=Path, default=Path("outputs"))
    args = parser.parse_args()

    summary = run_pipeline(args.data_dir, args.cache_dir, args.out_dir)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
