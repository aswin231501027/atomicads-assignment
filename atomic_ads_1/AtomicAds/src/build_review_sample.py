"""Build a reproducible, stratified 140-URL manual review sample (70 dev / 70 test).

Each stratum mixes high-volume URLs (by sampled_count) and randomly sampled URLs
so the review covers both high-impact traffic and less obvious long-tail cases.
Human labels are left blank so they can be assigned independently without
copying model predictions.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
import random

from src.url_parser import parse_url
from src.url_scorer import NON_US_PUBLIC_SUFFIXES, score_url

REVIEW_COLUMNS = [
    "split",
    "source_log",
    "url",
    "sampled_count",
    "stratum",
    "model_score",
    "predicted_band",
    "needs_review",
    "human_label",
    "evidence_source",
    "explanation",
]


def _load_log(path: Path, source_log: str) -> list[dict]:
    records = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            url = row["url"].strip()
            parsed = parse_url(url)
            scored = score_url(parsed)
            records.append(
                {
                    "source_log": source_log,
                    "url": url,
                    "sampled_count": int(row["sampled_count"]),
                    "parsed": parsed,
                    "model_score": scored["score"],
                    "predicted_band": scored["band"],
                    "needs_review": scored["needs_review"],
                    "model_reason": scored["reason"],
                }
            )
    return records


def _pick_mixed(pool: list[dict], total_needed: int, top_k: int, rng: random.Random, used: set[str]) -> list[dict]:
    available = [r for r in pool if r["url"] not in used]
    if not available:
        return []
    chosen: list[dict] = []

    # High-volume share first
    by_vol = sorted(available, key=lambda r: (-r["sampled_count"], r["url"]))
    for rec in by_vol[: min(top_k, total_needed)]:
        chosen.append(rec)
        used.add(rec["url"])

    # Random draw from remainder
    remainder = [r for r in available if r["url"] not in used]
    rng.shuffle(remainder)
    for rec in remainder[: max(0, total_needed - len(chosen))]:
        chosen.append(rec)
        used.add(rec["url"])
    return chosen


def _split_pair(items: list[dict], per_split: int, rng: random.Random) -> tuple[list[dict], list[dict]]:
    # Shuffle before alternating so high-volume and random rows are balanced across dev and test.
    shuffled = list(items)
    rng.shuffle(shuffled)
    dev = shuffled[:per_split]
    test = shuffled[per_split : per_split * 2]
    return dev, test


def build_samples(data_dir: Path, seed: int = 42) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    matches = _load_log(data_dir / "match_log.csv", "match_log")
    misses = _load_log(data_dir / "miss_log.csv", "miss_log")

    def is_realtor(r):
        return r["parsed"].base_domain == "realtor.com"

    def is_realtor_listing(r):
        return is_realtor(r) and any(
            k in r["url"] for k in ("realestateandhomes-search", "realestateandhomes-detail", "newhomecommunities", "realestateforsale")
        )

    def is_realtor_noncore(r):
        return is_realtor(r) and not is_realtor_listing(r)

    def is_peripheral_reason(r):
        return "Peripheral household" in r["model_reason"] or "peripheral household" in r["model_reason"]

    def is_opaque_or_root(r):
        p = r["parsed"]
        return (
            p.insufficient_url_evidence
            or p.depth == 0
            or "video-page" in r["url"]
            or (p.has_id_pattern and len(p.slug_tokens) <= 2)
        )

    def is_cctld_or_news_re(r):
        return (
            r["parsed"].public_suffix in NON_US_PUBLIC_SUFFIXES
            or r["parsed"].base_domain in {"nypost.com", "jerseydigs.com"}
        )

    strata = [
        ("match_realtor_listings", [r for r in matches if is_realtor_listing(r)], 6, 4),
        ("match_realtor_noncore", [r for r in matches if is_realtor_noncore(r)], 5, 4),
        ("match_cctld_or_ambiguous", [r for r in matches if is_cctld_or_news_re(r)], 5, 4),
        ("match_relevant_non_realtor", [r for r in matches if not is_realtor(r) and r["predicted_band"] == "relevant"], 7, 6),
        ("match_uncertain_peripheral", [r for r in matches if r["predicted_band"] == "uncertain" and is_peripheral_reason(r)], 6, 6),
        ("match_uncertain_other", [r for r in matches if r["predicted_band"] == "uncertain" and not is_peripheral_reason(r)], 6, 4),
        ("match_irrelevant_non_realtor", [r for r in matches if not is_realtor(r) and r["predicted_band"] == "irrelevant"], 6, 4),
        ("miss_predicted_relevant", [r for r in misses if r["predicted_band"] == "relevant"], 7, 6),
        ("miss_opaque_or_root", [r for r in misses if is_opaque_or_root(r) and r["predicted_band"] == "uncertain"], 6, 6),
        ("miss_uncertain_high_vol", [r for r in misses if r["predicted_band"] == "uncertain" and not is_opaque_or_root(r)], 5, 10),
        ("miss_uncertain_random", [r for r in misses if r["predicted_band"] == "uncertain" and not is_opaque_or_root(r)], 5, 0),
        ("miss_irrelevant_random", [r for r in misses if r["predicted_band"] == "irrelevant"], 6, 4),
    ]

    used: set[str] = set()
    dev_rows: list[dict] = []
    test_rows: list[dict] = []

    for name, pool, per_split, top_k in strata:
        picked = _pick_mixed(pool, per_split * 2, top_k, rng, used)
        d_items, t_items = _split_pair(picked, per_split, rng)
        for split_name, bucket, target in (("dev", d_items, dev_rows), ("test", t_items, test_rows)):
            for rec in bucket:
                target.append(
                    {
                        "split": split_name,
                        "source_log": rec["source_log"],
                        "url": rec["url"],
                        "sampled_count": rec["sampled_count"],
                        "stratum": name,
                        "model_score": rec["model_score"],
                        "predicted_band": rec["predicted_band"],
                        "needs_review": str(rec["needs_review"]),
                        "human_label": "",
                        "evidence_source": "",
                        "explanation": "",
                    }
                )

    return dev_rows, test_rows


def _write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--out-dir", type=Path, default=Path("outputs"))
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    dev_rows, test_rows = build_samples(args.data_dir, seed=args.seed)
    _write_csv(args.out_dir / "review_dev.csv", dev_rows)
    _write_csv(args.out_dir / "review_test.csv", test_rows)
    print(f"Wrote {len(dev_rows)} dev rows to {args.out_dir / 'review_dev.csv'}")
    print(f"Wrote {len(test_rows)} test rows to {args.out_dir / 'review_test.csv'}")


if __name__ == "__main__":
    main()
