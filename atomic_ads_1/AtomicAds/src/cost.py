"""Planning scenarios in decimal GB and USD. No vendor prices assumed."""
from pathlib import Path


def main():
    urls = 200_000
    eligible = urls * 5653 / 20_000
    files = list(Path("cache/pages").glob("*.json"))
    size = sum(p.stat().st_size for p in files) / len(files)
    print(f"100M daily requests, 20M matched, 80M missed. {eligible:,.0f} eligible URLs/day.")
    for hit in (0.6, 0.8, 0.9):
        daily = eligible * (1 - hit)
        monthly = daily * 30
        print(f"{hit:.0%} hit rate | {daily:,.0f} fetches/day | {monthly:,.0f}/month | "
              f"{monthly * 150_000 / 1e9:.2f} GB inbound at 150 KB/page | "
              f"{daily / 2 / 60:.1f} minutes at 2 pages/s across domains")
    print(f"Mean cached record {size:,.0f} bytes. At 80% hits, seven days of fresh records "
          f"occupy {eligible * .2 * 7 * size / 1e9:.3f} GB before metadata and backups.")
    budgets = {"compute and queue": (80,150), "storage and backups": (10,20), "network": (5,25)}
    print("Monthly USD assumptions", budgets)
    print("Monthly range", [sum(bounds) for bounds in zip(*budgets.values())])


if __name__ == "__main__":
    main()
