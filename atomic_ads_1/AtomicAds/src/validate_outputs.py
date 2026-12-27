"""Validate the three required assignment CSV outputs and diagnostic consistency."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from src.matcher import find_matched_target

EXPECTED_SCHEMAS = {
    "scored_matches.csv": ["url", "score", "scored_from", "reason", "matched_target"],
    "scored_misses.csv": ["url", "score", "scored_from", "reason"],
    "recommendations.csv": ["target", "action", "level", "score", "url_count", "sampled_count", "reason"],
}
VALID_SCORED_FROM = {"url", "crawl", "crawl_failed"}
VALID_ACTIONS = {"add", "remove"}
VALID_LEVELS = {"site", "section", "page"}


def _check_int_range(value: str, lo: int, hi: int | None, ctx: str) -> int:
    try:
        num = int(value)
    except ValueError as exc:
        raise ValueError(f"{ctx}: expected integer, got {value!r}") from exc
    if str(num) != value.strip():
        raise ValueError(f"{ctx}: expected plain integer, got {value!r}")
    if num < lo or (hi is not None and num > hi):
        raise ValueError(f"{ctx}: {num} out of allowed range [{lo}, {hi}]")
    return num


def validate_outputs(data_dir: Path, out_dir: Path) -> dict:
    with (data_dir / "target_list.csv").open(encoding="utf-8-sig", newline="") as handle:
        target_set = {r["target"].strip() for r in csv.DictReader(handle)}

    summary: dict = {}

    # 1. scored_matches.csv
    sm_path = out_dir / "scored_matches.csv"
    with sm_path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != EXPECTED_SCHEMAS["scored_matches.csv"]:
            raise ValueError(f"scored_matches.csv header mismatch: {reader.fieldnames}")
        sm_rows = list(reader)
    if len(sm_rows) != 10000:
        raise ValueError(f"scored_matches.csv expected 10,000 rows, got {len(sm_rows)}")
    seen_sm = set()
    for i, r in enumerate(sm_rows, start=2):
        if not r["url"].strip() or not r["reason"].strip() or not r["matched_target"].strip():
            raise ValueError(f"scored_matches.csv line {i}: empty required field")
        if r["url"] in seen_sm:
            raise ValueError(f"scored_matches.csv line {i}: duplicate url {r['url']}")
        seen_sm.add(r["url"])
        _check_int_range(r["score"], 0, 100, f"scored_matches.csv line {i} score")
        if r["scored_from"] not in VALID_SCORED_FROM:
            raise ValueError(f"scored_matches.csv line {i}: invalid scored_from {r['scored_from']!r}")
        expected_mt = find_matched_target(r["url"], target_set)
        if r["matched_target"] != expected_mt:
            raise ValueError(f"scored_matches.csv line {i}: matched_target {r['matched_target']!r} != {expected_mt!r}")
    summary["scored_matches"] = len(sm_rows)

    # 2. scored_misses.csv
    sx_path = out_dir / "scored_misses.csv"
    with sx_path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != EXPECTED_SCHEMAS["scored_misses.csv"]:
            raise ValueError(f"scored_misses.csv header mismatch: {reader.fieldnames}")
        sx_rows = list(reader)
    if len(sx_rows) != 10000:
        raise ValueError(f"scored_misses.csv expected 10,000 rows, got {len(sx_rows)}")
    seen_sx = set()
    for i, r in enumerate(sx_rows, start=2):
        if not r["url"].strip() or not r["reason"].strip():
            raise ValueError(f"scored_misses.csv line {i}: empty required field")
        if r["url"] in seen_sx:
            raise ValueError(f"scored_misses.csv line {i}: duplicate url {r['url']}")
        seen_sx.add(r["url"])
        _check_int_range(r["score"], 0, 100, f"scored_misses.csv line {i} score")
        if r["scored_from"] not in VALID_SCORED_FROM:
            raise ValueError(f"scored_misses.csv line {i}: invalid scored_from {r['scored_from']!r}")
    summary["scored_misses"] = len(sx_rows)

    # 3. recommendations.csv (ONLY add / remove!)
    rec_path = out_dir / "recommendations.csv"
    with rec_path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != EXPECTED_SCHEMAS["recommendations.csv"]:
            raise ValueError(f"recommendations.csv header mismatch: {reader.fieldnames}")
        rec_rows = list(reader)
    if not rec_rows:
        raise ValueError("recommendations.csv is empty")
    seen_targets = set()
    adds = 0
    removes = 0
    for i, r in enumerate(rec_rows, start=2):
        if not r["target"].strip() or not r["reason"].strip():
            raise ValueError(f"recommendations.csv line {i}: empty required field")
        if r["target"] in seen_targets:
            raise ValueError(f"recommendations.csv line {i}: duplicate target {r['target']}")
        seen_targets.add(r["target"])
        if r["action"] not in VALID_ACTIONS:
            raise ValueError(f"recommendations.csv line {i}: invalid action {r['action']!r} (only add/remove allowed)")
        if r["level"] not in VALID_LEVELS:
            raise ValueError(f"recommendations.csv line {i}: invalid level {r['level']!r}")
        _check_int_range(r["score"], 0, 100, f"recommendations.csv line {i} score")
        _check_int_range(r["url_count"], 0, None, f"recommendations.csv line {i} url_count")
        _check_int_range(r["sampled_count"], 0, None, f"recommendations.csv line {i} sampled_count")
        if r["action"] == "add":
            adds += 1
        else:
            removes += 1
    summary["recommendations"] = {"total": len(rec_rows), "add": adds, "remove": removes}

    # 4. Cross-check diagnostic full audit file if present
    audit_path = out_dir / "diagnostics" / "target_audit_full.csv"
    if audit_path.is_file():
        with audit_path.open(encoding="utf-8", newline="") as handle:
            audit_rows = list(csv.DictReader(handle))
        audit_actionable = [r for r in audit_rows if r["action"] in VALID_ACTIONS]
        if len(audit_actionable) != len(rec_rows):
            raise ValueError(
                f"target_audit_full.csv actionable count ({len(audit_actionable)}) != recommendations.csv ({len(rec_rows)})"
            )
        summary["target_audit_full"] = {
            "total": len(audit_rows),
            "keep": sum(1 for r in audit_rows if r["action"] == "keep"),
            "review": sum(1 for r in audit_rows if r["action"] == "review"),
            "add": sum(1 for r in audit_rows if r["action"] == "add"),
            "remove": sum(1 for r in audit_rows if r["action"] == "remove"),
        }

    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--out-dir", type=Path, default=Path("outputs"))
    args = parser.parse_args()
    summary = validate_outputs(args.data_dir, args.out_dir)
    print("Output validation passed:", summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
