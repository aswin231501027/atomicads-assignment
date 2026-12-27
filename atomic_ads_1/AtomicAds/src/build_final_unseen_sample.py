"""Build a fresh, unseen final evaluation sample strictly disjoint from dev/test CSVs.

Leaves `human_label`, `evidence_source`, and `explanation` blank for PERSONAL
review (do NOT treat assistant-generated labels as verified ground truth).
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
import random

from src.crawler import load_cached_pages
from src.content_scorer import score_url_with_optional_crawl
from src.url_parser import parse_url

COLUMNS = [
    "source_log",
    "url",
    "sampled_count",
    "stratum",
    "final_score",
    "predicted_band",
    "scored_from",
    "crawl_status",
    "fetched_title",
    "human_label",
    "evidence_source",
    "explanation",
]


def _load_excluded_urls(paths: list[Path]) -> set[str]:
    excluded: set[str] = set()
    for p in paths:
        if p.is_file():
            with p.open(encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    if row.get("url"):
                        excluded.add(row["url"].strip())
    return excluded


def build_unseen_sample(data_dir: Path, cache_dir: Path, out_path: Path, exclude_paths: list[Path], seed: int = 2026) -> int:
    rng = random.Random(seed)
    excluded = _load_excluded_urls(exclude_paths)
    cached = load_cached_pages(cache_dir)

    pools: dict[str, list[dict]] = {
        "match_relevant_realtor": [],
        "match_relevant_non_realtor": [],
        "match_uncertain": [],
        "match_irrelevant": [],
        "miss_relevant": [],
        "miss_uncertain": [],
        "miss_irrelevant": [],
        "crawled_ok_unseen": [],
    }

    for fn, src in (("match_log.csv", "match_log"), ("miss_log.csv", "miss_log")):
        with (data_dir / fn).open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                url = row["url"].strip()
                if url in excluded:
                    continue
                crawl = cached.get(url)
                res = score_url_with_optional_crawl(url, crawl)
                p = parse_url(url)
                rec = {
                    "source_log": src,
                    "url": url,
                    "sampled_count": int(row["sampled_count"]),
                    "final_score": res["score"],
                    "predicted_band": res["band"],
                    "scored_from": res["scored_from"],
                    "crawl_status": res["crawl_status"],
                    "fetched_title": res["title"],
                    "human_label": "",
                    "evidence_source": "",
                    "explanation": "",
                }
                if crawl and crawl.get("status") == "ok":
                    pools["crawled_ok_unseen"].append(rec)
                if src == "match_log":
                    if res["band"] == "relevant":
                        key = "match_relevant_realtor" if p.base_domain == "realtor.com" else "match_relevant_non_realtor"
                        pools[key].append(rec)
                    elif res["band"] == "uncertain":
                        pools["match_uncertain"].append(rec)
                    else:
                        pools["match_irrelevant"].append(rec)
                else:
                    if res["band"] == "relevant":
                        pools["miss_relevant"].append(rec)
                    elif res["band"] == "uncertain":
                        pools["miss_uncertain"].append(rec)
                    else:
                        pools["miss_irrelevant"].append(rec)

    quotas = [
        ("crawled_ok_unseen", 10, 4),
        ("match_relevant_realtor", 10, 3),
        ("match_relevant_non_realtor", 10, 4),
        ("match_uncertain", 10, 4),
        ("match_irrelevant", 10, 4),
        ("miss_relevant", 10, 4),
        ("miss_uncertain", 15, 5),
        ("miss_irrelevant", 15, 4),
    ]

    used: set[str] = set()
    rows: list[dict] = []
    for name, need, top_k in quotas:
        avail = [r for r in pools[name] if r["url"] not in used]
        by_vol = sorted(avail, key=lambda r: (-r["sampled_count"], r["url"]))
        chosen: list[dict] = []
        for r in by_vol[: min(top_k, need)]:
            chosen.append(r)
            used.add(r["url"])
        rem = [r for r in avail if r["url"] not in used]
        rng.shuffle(rem)
        for r in rem[: max(0, need - len(chosen))]:
            chosen.append(r)
            used.add(r["url"])
        for r in chosen:
            r["stratum"] = name
            rows.append(r)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--cache-dir", type=Path, default=Path("cache"))
    parser.add_argument("--out", type=Path, default=Path("outputs/review_blank.csv"))
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument(
        "--exclude",
        type=Path,
        nargs="*",
        default=[Path("outputs/review_dev.csv"), Path("outputs/review_test.csv")],
    )
    args = parser.parse_args()
    count = build_unseen_sample(args.data_dir, args.cache_dir, args.out, args.exclude, seed=args.seed)
    print(f"Wrote {count} fresh unseen rows (labels left blank for personal review) to {args.out}")


if __name__ == "__main__":
    main()
