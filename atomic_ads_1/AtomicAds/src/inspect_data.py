"""Validate the supplied CSVs and check their target-list matching assumptions."""
import argparse
import csv
from collections import Counter
from pathlib import Path

from src.matcher import find_matched_target


def read_csv(path, required_columns):
    if not path.is_file():
        raise FileNotFoundError(f"Missing {path}. Place the three supplied CSVs in the data folder.")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not set(required_columns).issubset(reader.fieldnames):
            raise ValueError(f"{path}: expected columns {required_columns}, found {reader.fieldnames}")
        rows = list(reader)
    for index, row in enumerate(rows, start=2):
        for column in required_columns:
            if not row[column] or not row[column].strip():
                raise ValueError(f"{path}, line {index}: missing {column}")
        if "sampled_count" in required_columns:
            try:
                count = int(row["sampled_count"])
            except ValueError as exc:
                raise ValueError(f"{path}, line {index}: sampled_count must be an integer") from exc
            if count < 0:
                raise ValueError(f"{path}, line {index}: sampled_count must be non-negative")
            row["sampled_count"] = count
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    targets = read_csv(args.data_dir / "target_list.csv", ["target"])
    matches = read_csv(args.data_dir / "match_log.csv", ["url", "sampled_count"])
    misses = read_csv(args.data_dir / "miss_log.csv", ["url", "sampled_count"])
    target_set = {row["target"] for row in targets}
    for label, rows, key in [("Targets", targets, "target"), ("Match URLs", matches, "url"), ("Miss URLs", misses, "url")]:
        duplicates = len(rows) - len({row[key] for row in rows})
        domains = len({row[key].split("/", 1)[0] for row in rows})
        print(f"{label}: {len(rows):,} rows; {domains:,} domains; {duplicates:,} duplicates")
    for label, rows in [("Matches", matches), ("Misses", misses)]:
        print(f"{label} sampled bid requests: {sum(row['sampled_count'] for row in rows):,}")
    unmatched_matches = [row["url"] for row in matches if find_matched_target(row["url"], target_set) is None]
    matched_misses = [row["url"] for row in misses if find_matched_target(row["url"], target_set) is not None]
    print(f"Match rows with no matching target: {len(unmatched_matches):,}")
    print(f"Miss rows with a matching target: {len(matched_misses):,}")
    print("Top 5 match domains by sampled requests:")
    domain_counts = Counter()
    for row in matches:
        domain_counts[row["url"].split("/", 1)[0]] += row["sampled_count"]
    for domain, count in domain_counts.most_common(5):
        print(f"  {domain}: {count:,}")
    if unmatched_matches or matched_misses:
        print("WARNING: matching assumptions do not hold for every row; inspect input formatting.")
        return 1
    print("Matching checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
