"""Blind interactive CLI reviewer for `outputs/review_final_unseen.csv`.

Hides `final_score`, `predicted_band`, and `scored_from` completely while you
label each row so predictions never anchor human judgement. Saves to disk after
every row so you can quit (`q`) and resume anytime.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from src.crawler import load_cached_pages

LABEL_KEYS = {
    "r": "relevant",
    "relevant": "relevant",
    "i": "irrelevant",
    "irrelevant": "irrelevant",
    "u": "uncertain",
    "uncertain": "uncertain",
}
EVIDENCE_KEYS = {
    "u": "url_only",
    "url": "url_only",
    "url_only": "url_only",
    "p": "page_content",
    "page": "page_content",
    "page_content": "page_content",
}


def _load_rows(path: Path) -> tuple[list[str], list[dict]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def _save_rows(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=Path("outputs/review_final_unseen.csv"))
    parser.add_argument("--cache-dir", type=Path, default=Path("cache"))
    args = parser.parse_args()

    fieldnames, rows = _load_rows(args.file)
    cached = load_cached_pages(args.cache_dir)

    pending = [idx for idx, r in enumerate(rows) if not r.get("human_label", "").strip()]
    done_count = len(rows) - len(pending)
    print(f"Blind review: {done_count}/{len(rows)} already labelled, {len(pending)} remaining.")
    print("Model predictions are HIDDEN. Keys: [r]elevant / [i]rrelevant / [u]ncertain / [s]kip / [q]uit.\n")

    for idx in pending:
        row = rows[idx]
        url = row["url"].strip()
        crawl = cached.get(url)
        has_page = bool(crawl and crawl.get("status") == "ok" and (crawl.get("title") or crawl.get("text_excerpt")))

        print("=" * 78)
        print(f"Row {idx + 1}/{len(rows)} | log={row.get('source_log', '')} | sampled_count={row.get('sampled_count', '')}")
        print(f"URL: {url}")
        if has_page:
            print("Permitted cached page evidence:")
            if crawl.get("title"):
                print(f"  Title : {crawl['title']}")
            if crawl.get("meta_description"):
                print(f"  Meta  : {crawl['meta_description'][:220]}")
            if crawl.get("headings"):
                print(f"  Heads : {' | '.join(crawl['headings'][:4])}")
            if crawl.get("text_excerpt"):
                print(f"  Text  : {crawl['text_excerpt'][:320]}")
        else:
            print("Permitted cached page evidence: (none cached — judge from URL only; choose uncertain if unclear)")

        while True:
            raw_lbl = input("Label [r/i/u/s/q]: ").strip().lower()
            if raw_lbl == "q":
                print(f"\nSaved. Progress: {sum(1 for r in rows if r.get('human_label', '').strip())}/{len(rows)}.")
                return 0
            if raw_lbl == "s":
                print("Skipped.\n")
                break
            label = LABEL_KEYS.get(raw_lbl)
            if not label:
                print("Please enter r (relevant), i (irrelevant), u (uncertain), s (skip), or q (quit).")
                continue

            default_ev = "page_content" if has_page else "url_only"
            while True:
                prompt_ev = f"Evidence source [u=url_only, p=page_content] (default {default_ev}): "
                raw_ev = input(prompt_ev).strip().lower()
                if not raw_ev:
                    ev_source = default_ev
                    break
                ev_source = EVIDENCE_KEYS.get(raw_ev, "")
                if ev_source:
                    break
                print("Please enter u (url_only) or p (page_content).")

            explanation = input("Short reasoning: ").strip()
            while not explanation:
                explanation = input("Please enter a brief explanation: ").strip()

            row["human_label"] = label
            row["evidence_source"] = ev_source
            row["explanation"] = explanation
            _save_rows(args.file, fieldnames, rows)
            print(f"Saved row {idx + 1}: {label} ({ev_source}).\n")
            break

    print(f"Finished! {sum(1 for r in rows if r.get('human_label', '').strip())}/{len(rows)} rows labelled in {args.file}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
