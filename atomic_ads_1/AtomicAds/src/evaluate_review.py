"""Evaluate scorer predictions against reviewed CSV sets.

Reports, separately for unweighted URL counts and sampled_count-weighted traffic:
- 3x3 confusion matrix (human label x predicted band)
- counts/shares left uncertain (by human and by model)
- precision and recall for the `relevant` class on clearly labelled
  (`relevant` / `irrelevant`) examples, both excluding model abstentions and
  treating model `uncertain` predictions conservatively as not-relevant

Because the review sets are deliberately stratified (mixing high-volume and
random draws), reported metrics are diagnostic only and are NOT representative
of all traffic without stratum-probability reweighting.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from pathlib import Path

VALID_LABELS = ("relevant", "uncertain", "irrelevant")


def _load_reviewed(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for idx, row in enumerate(csv.DictReader(handle), start=2):
            label = row["human_label"].strip().lower()
            pred = row["predicted_band"].strip().lower()
            if label not in VALID_LABELS:
                raise ValueError(f"{path}, line {idx}: invalid human_label {label!r}")
            if pred not in VALID_LABELS:
                raise ValueError(f"{path}, line {idx}: invalid predicted_band {pred!r}")
            if not row["evidence_source"].strip() or not row["explanation"].strip():
                raise ValueError(f"{path}, line {idx}: missing evidence_source or explanation")
            row["human_label"] = label
            row["predicted_band"] = pred
            row["sampled_count"] = int(row["sampled_count"])
            rows.append(row)
    return rows


def _ratio(num: int, den: int) -> str:
    return f"{(100.0 * num / den):.1f}% ({num:,}/{den:,})" if den else "N/A (0/0)"


def _metrics_block(rows: list[dict], weight_key: str | None) -> dict:
    def w(r: dict) -> int:
        return 1 if weight_key is None else r[weight_key]

    cm: Counter[tuple[str, str]] = Counter()
    human_counts: Counter[str] = Counter()
    pred_counts: Counter[str] = Counter()
    total = 0
    for r in rows:
        weight = w(r)
        cm[(r["human_label"], r["predicted_band"])] += weight
        human_counts[r["human_label"]] += weight
        pred_counts[r["predicted_band"]] += weight
        total += weight

    # Clearly labelled (human is relevant or irrelevant)
    tp = cm[("relevant", "relevant")]
    fp = cm[("irrelevant", "relevant")]
    fn_hard = cm[("relevant", "irrelevant")]
    fn_unc = cm[("relevant", "uncertain")]
    tn = cm[("irrelevant", "irrelevant")]
    tn_unc = cm[("irrelevant", "uncertain")]

    return {
        "total": total,
        "cm": cm,
        "human_counts": human_counts,
        "pred_counts": pred_counts,
        "tp": tp,
        "fp": fp,
        "fn_hard": fn_hard,
        "fn_unc": fn_unc,
        "tn": tn,
        "tn_unc": tn_unc,
    }


def _print_metrics(title: str, m: dict) -> None:
    print(f"\n--- {title} (total={m['total']:,}) ---")
    print("Confusion matrix (rows=review, cols=predicted):")
    print(f"  {'review/pred':12s} | {'relevant':>10s} | {'uncertain':>10s} | {'irrelevant':>10s}")
    for h in VALID_LABELS:
        print(
            f"  {h:12s} | {m['cm'][(h, 'relevant')]:10,} | "
            f"{m['cm'][(h, 'uncertain')]:10,} | {m['cm'][(h, 'irrelevant')]:10,}"
        )
    print(
        f"Left uncertain by reviewer: {_ratio(m['human_counts']['uncertain'], m['total'])} | "
        f"by model: {_ratio(m['pred_counts']['uncertain'], m['total'])}"
    )
    clear_total = m["tp"] + m["fp"] + m["fn_hard"] + m["fn_unc"] + m["tn"] + m["tn_unc"]
    abstain_on_clear = m["fn_unc"] + m["tn_unc"]
    print(f"Abstained (model=uncertain) on clearly labelled rows: {_ratio(abstain_on_clear, clear_total)}")
    print("Relevant-class metrics on clearly labelled examples (review in {relevant, irrelevant}):")
    print(f"  Precision (pred=relevant):                     {_ratio(m['tp'], m['tp'] + m['fp'])}")
    print(f"  Recall (excluding model=uncertain abstentions): {_ratio(m['tp'], m['tp'] + m['fn_hard'])}")
    print(f"  Recall (treating model=uncertain as not-rel):   {_ratio(m['tp'], m['tp'] + m['fn_hard'] + m['fn_unc'])}")


def evaluate_file(path: Path, show_disagreements: bool = False) -> None:
    rows = _load_reviewed(path)
    print(f"\n================ {path.name} ({len(rows)} URLs) ================")
    _print_metrics("Unweighted (per URL)", _metrics_block(rows, None))
    _print_metrics("Weighted (by sampled_count)", _metrics_block(rows, "sampled_count"))
    if show_disagreements:
        print("\nDisagreements (review != predicted):")
        for r in rows:
            if r["human_label"] != r["predicted_band"]:
                print(
                    f"  [{r['sampled_count']:3d}] review={r['human_label']:10s} "
                    f"pred={r['predicted_band']:10s} ({r.get('final_score', r.get('model_score')):>3s}) | "
                    f"{r['url']} -- {r['explanation']}"
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev", type=Path, default=Path("outputs/review_dev.csv"))
    parser.add_argument("--test", type=Path, default=Path("outputs/review_test.csv"))
    parser.add_argument("--show-disagreements", action="store_true")
    parser.add_argument("--final", type=Path)
    args = parser.parse_args()

    print(
        "NOTE: Sample is deliberately stratified (high-volume + random draws). "
        "Metrics below are diagnostic only and are NOT representative of all traffic "
        "without stratum-probability reweighting."
    )
    if args.final:
        evaluate_file(args.final, args.show_disagreements)
        return
    if args.dev.is_file():
        evaluate_file(args.dev, show_disagreements=args.show_disagreements)
    if args.test.is_file():
        evaluate_file(args.test, show_disagreements=args.show_disagreements)


if __name__ == "__main__":
    main()
