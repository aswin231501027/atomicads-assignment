"""Generate a self-contained, offline local HTML dashboard for AtomicAds.

Reads data/, cache/pages/, review/, and outputs/ without modifying any snapshot
files or making any external network requests. Run from the project root:

    python build_dashboard.py
"""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def read_csv(rel_path: str) -> list[dict[str, str]]:
    with (ROOT / rel_path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def band_of(score: int) -> str:
    if score >= 70:
        return "relevant"
    if score < 40:
        return "irrelevant"
    return "uncertain"


def load_cached_pages() -> dict[str, dict]:
    pages_dir = ROOT / "cache" / "pages"
    by_url: dict[str, dict] = {}
    if not pages_dir.exists():
        return by_url
    for path in pages_dir.glob("*.json"):
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        url = obj.get("url")
        if not url:
            continue
        by_url[url] = {
            "status": obj.get("status", ""),
            "http_status": obj.get("http_status", ""),
            "robots_status": obj.get("robots_status", ""),
            "failure_reason": obj.get("failure_reason", ""),
            "title": obj.get("title", ""),
            "meta_description": obj.get("meta_description", ""),
            "headings": (obj.get("headings") or [])[:8],
            "text_excerpt": (obj.get("text_excerpt") or "")[:900],
            "word_count": obj.get("word_count", 0),
            "fetched_at": obj.get("fetched_at", ""),
        }
    return by_url


def build_payload() -> dict:
    # Raw weights & target list
    match_weights = {r["url"]: int(r["sampled_count"]) for r in read_csv("data/match_log.csv")}
    miss_weights = {r["url"]: int(r["sampled_count"]) for r in read_csv("data/miss_log.csv")}
    targets = [r["target"] for r in read_csv("data/target_list.csv")]

    # Deduplicate reasons for compact embedding of all 20,000 scored URLs
    reasons: list[str] = []
    reason_idx: dict[str, int] = {}

    def get_reason_id(text: str) -> int:
        if text not in reason_idx:
            reason_idx[text] = len(reasons)
            reasons.append(text)
        return reason_idx[text]

    # Scored logs: compact tuple format:
    # [url, score, log_id(0=match,1=miss), src_id(0=url,1=crawl,2=crawl_failed), weight, matched_target, reason_id]
    src_map = {"url": 0, "crawl": 1, "crawl_failed": 2}
    urls_rows: list[list] = []
    url_lookup: dict[str, dict] = {}
    match_hist = [0] * 11  # 0-9, 10-19, ..., 90-99, 100
    miss_hist = [0] * 11
    match_bands = Counter()
    miss_bands = Counter()
    match_src = Counter()
    miss_src = Counter()
    match_sum = 0
    miss_sum = 0

    for row in read_csv("outputs/scored_matches.csv"):
        u = row["url"]
        s = int(row["score"])
        w = match_weights[u]
        sf = row["scored_from"]
        mt = row.get("matched_target", "")
        b = band_of(s)
        match_bands[b] += 1
        match_src[sf] += 1
        match_sum += s
        match_hist[min(10, max(0, s // 10))] += 1
        rid = get_reason_id(row["reason"])
        urls_rows.append([u, s, 0, src_map.get(sf, 0), w, mt, rid])
        url_lookup[u] = {"s": s, "w": w, "b": b, "sf": sf, "mt": mt, "r": row["reason"], "log": "match"}

    for row in read_csv("outputs/scored_misses.csv"):
        u = row["url"]
        s = int(row["score"])
        w = miss_weights[u]
        sf = row["scored_from"]
        b = band_of(s)
        miss_bands[b] += 1
        miss_src[sf] += 1
        miss_sum += s
        miss_hist[min(10, max(0, s // 10))] += 1
        rid = get_reason_id(row["reason"])
        urls_rows.append([u, s, 1, src_map.get(sf, 0), w, "", rid])
        url_lookup[u] = {"s": s, "w": w, "b": b, "sf": sf, "mt": "", "r": row["reason"], "log": "miss"}

    # Simulation summary
    simulation = json.loads((ROOT / "outputs/diagnostics/simulation_summary.json").read_text(encoding="utf-8"))

    # Recommendations (26 candidates) with matching URL samples for expansion + live sim
    rec_rows = read_csv("review/recommendation_review.csv")
    candidate_urls: dict[str, list[dict]] = {}
    rec_items: list[dict] = []
    # Also compute exact URL list belonging to each candidate target prefix
    all_urls_list = list(url_lookup.keys())
    for row in rec_rows:
        t = row["target"]
        matched = [u for u in all_urls_list if u == t or u.startswith(t + "/")]
        matched.sort(key=lambda u: (-url_lookup[u]["w"], u))
        candidate_urls[t] = [
            {
                "u": u,
                "s": url_lookup[u]["s"],
                "b": url_lookup[u]["b"],
                "w": url_lookup[u]["w"],
                "sf": url_lookup[u]["sf"],
                "log": url_lookup[u]["log"],
                "r": url_lookup[u]["r"],
            }
            for u in matched
        ]
        rec_items.append(
            {
                "target": t,
                "action": row["action"],
                "level": row["level"],
                "score": int(row["score"]),
                "url_count": int(row["url_count"]),
                "sampled_count": int(row["sampled_count"]),
                "reason": row["reason"],
                "decision": row["decision"],
                "checked_level": row["checked_level"],
                "review_reason": row["review_reason"],
                "urls": candidate_urls[t][:60],
                "urls_truncated": len(matched) > 60,
            }
        )

    # Compact array of ONLY the URLs that could ever be affected by toggling any of the 26 candidates
    # (for instant exact live simulation in the browser!)
    cand_set = {r["target"] for r in rec_rows}
    affected_urls: set[str] = set()
    for t in cand_set:
        for u in all_urls_list:
            if u == t or u.startswith(t + "/"):
                affected_urls.add(u)
    affected_compact = []
    for u in sorted(affected_urls):
        info = url_lookup[u]
        # Find all base targets matching this URL (so removing one correctly checks surviving ancestors)
        affected_compact.append([u, info["s"], info["w"], info["b"], info["log"]])

    # Base targets that are ancestors of any affected URL
    target_set = set(targets)
    relevant_base_targets: set[str] = set()
    for u in affected_urls:
        parts = u.split("/")
        for n in range(1, len(parts) + 1):
            p = "/".join(parts[:n])
            if p in target_set:
                relevant_base_targets.add(p)

    # Crawl comparison (50) + cached page details
    cached_pages = load_cached_pages()
    crawl_items: list[dict] = []
    for row in read_csv("outputs/diagnostics/content_rescore_comparison.csv"):
        u = row["url"]
        c_score = int(row["content_score"]) if row["content_score"] not in ("", None) else None
        crawl_items.append(
            {
                "source_log": row["source_log"],
                "url": u,
                "sampled_count": int(row["sampled_count"]),
                "crawl_status": row["crawl_status"],
                "scored_from": row["scored_from"],
                "url_score": int(row["url_score"]),
                "url_band": row["url_band"],
                "content_score": c_score,
                "content_band": row["content_band"],
                "final_score": int(row["final_score"]),
                "final_band": row["final_band"],
                "score_delta": int(row["score_delta"]),
                "title": row["title"],
                "url_reason": row["url_reason"],
                "content_reason": row["content_reason"],
                "content_evidence": row["content_evidence"],
                "cache": cached_pages.get(u),
            }
        )
    crawl_items.sort(key=lambda x: (-abs(x["score_delta"]), -x["sampled_count"]))

    # Final unseen review (90)
    review_items: list[dict] = []
    for row in read_csv("outputs/review_final_unseen.csv"):
        u = row["url"]
        review_items.append(
            {
                "source_log": row["source_log"],
                "url": u,
                "sampled_count": int(row["sampled_count"]),
                "stratum": row["stratum"],
                "final_score": int(row["final_score"]),
                "predicted_band": row["predicted_band"],
                "scored_from": row["scored_from"],
                "crawl_status": row["crawl_status"],
                "fetched_title": row["fetched_title"],
                "human_label": row["human_label"],
                "evidence_source": row["evidence_source"],
                "explanation": row["explanation"],
                "reviewer": row["reviewer"],
                "cache": cached_pages.get(u),
            }
        )

    # Target audit counts
    audit_actions = Counter(r["action"] for r in read_csv("outputs/diagnostics/target_audit_full.csv"))

    # Analytics aggregations (domains, waste/opportunity, crawl status, Lorenz curve)
    def host_of(url: str) -> str:
        return url.split("/", 1)[0].lower()

    dom_match: dict[str, dict] = {}
    dom_miss: dict[str, dict] = {}
    match_band_reqs = Counter()
    miss_band_reqs = Counter()
    match_w_list: list[int] = []
    miss_w_list: list[int] = []

    for u, s, log_id, src_id, w, mt, rid in urls_rows:
        h = host_of(u)
        b = band_of(s)
        if log_id == 0:
            match_band_reqs[b] += w
            match_w_list.append(w)
            bucket = dom_match.setdefault(h, {"d": h, "urls": 0, "reqs": 0, "rel": 0, "unc": 0, "irr": 0})
        else:
            miss_band_reqs[b] += w
            miss_w_list.append(w)
            bucket = dom_miss.setdefault(h, {"d": h, "urls": 0, "reqs": 0, "rel": 0, "unc": 0, "irr": 0})
        bucket["urls"] += 1
        bucket["reqs"] += w
        key = "rel" if b == "relevant" else "irr" if b == "irrelevant" else "unc"
        bucket[key] += w

    top_match_domains = sorted(dom_match.values(), key=lambda x: (-x["reqs"], x["d"]))[:15]
    top_miss_domains = sorted(dom_miss.values(), key=lambda x: (-x["reqs"], x["d"]))[:15]
    top_waste_domains = sorted(
        (x for x in dom_match.values() if x["irr"] > 0), key=lambda x: (-x["irr"], x["d"])
    )[:12]
    top_opp_domains = sorted(
        (x for x in dom_miss.values() if x["rel"] > 0), key=lambda x: (-x["rel"], x["d"])
    )[:12]

    def lorenz_curve(weights: list[int]) -> dict:
        s_w = sorted(weights, reverse=True)
        total = max(1, sum(s_w))
        n = len(s_w)
        pts = []
        running = 0
        # 21 evenly spaced points (0%, 5%, ..., 100%)
        targets_idx = {round(i * n / 20): i * 5 for i in range(21)}
        pts.append([0, 0.0])
        for idx, val in enumerate(s_w, 1):
            running += val
            if idx in targets_idx:
                pct_x = targets_idx[idx]
                if pct_x > 0:
                    pts.append([pct_x, round((running / total) * 100, 1)])
        def share_at(pct: int) -> float:
            k = max(1, round(n * pct / 100))
            return round((sum(s_w[:k]) / total) * 100, 1)
        return {
            "total_reqs": sum(s_w),
            "pts": pts,
            "top_10": share_at(10),
            "top_20": share_at(20),
            "top_50": share_at(50),
        }

    crawl_status_counts = Counter(c["crawl_status"] for c in crawl_items)

    # Snapshot meta
    cost_text = (ROOT / "outputs/diagnostics/cost.txt").read_text(encoding="utf-8").strip()

    return {
        "meta": {
            "total_targets": len(targets),
            "match_count": len(match_weights),
            "miss_count": len(miss_weights),
            "match_mean": round(match_sum / len(match_weights), 2),
            "miss_mean": round(miss_sum / len(miss_weights), 2),
            "match_bands": dict(match_bands),
            "miss_bands": dict(miss_bands),
            "match_band_reqs": dict(match_band_reqs),
            "miss_band_reqs": dict(miss_band_reqs),
            "match_src": dict(match_src),
            "miss_src": dict(miss_src),
            "match_hist": match_hist,
            "miss_hist": miss_hist,
            "audit_actions": dict(audit_actions),
            "cost_text": cost_text,
            "cost_scenarios": [
                {"hit_rate": 60, "fetches_day": 22612, "fetches_month": 678360, "gb_month": 101.75, "minutes_day": 188.4, "monthly_low": 110, "monthly_high": 225, "note": "Higher fetch load"},
                {"hit_rate": 80, "fetches_day": 11306, "fetches_month": 339180, "gb_month": 50.88, "minutes_day": 94.2, "monthly_low": 95, "monthly_high": 195, "note": "Baseline plan"},
                {"hit_rate": 90, "fetches_day": 5653, "fetches_month": 169590, "gb_month": 25.44, "minutes_day": 47.1, "monthly_low": 88, "monthly_high": 180, "note": "Mature cache"},
            ],
            "data_digest": hashlib.sha256(
                "".join(sorted(targets)).encode("utf-8")
            ).hexdigest()[:12],
        },
        "analytics": {
            "top_match_domains": top_match_domains,
            "top_miss_domains": top_miss_domains,
            "top_waste_domains": top_waste_domains,
            "top_opp_domains": top_opp_domains,
            "unique_match_domains": len(dom_match),
            "unique_miss_domains": len(dom_miss),
            "crawl_status_counts": dict(crawl_status_counts),
            "lorenz_match": lorenz_curve(match_w_list),
            "lorenz_miss": lorenz_curve(miss_w_list),
        },
        "simulation": simulation,
        "recommendations": rec_items,
        "affected_urls": affected_compact,
        "relevant_base_targets": sorted(relevant_base_targets),
        "crawl": crawl_items,
        "review": review_items,
        "reasons": reasons,
        "urls": urls_rows,
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>AtomicAds — Contextual Targeting Review</title>
<style>
  :root {
    color-scheme: light;
    --bg: #f6f5f0;
    --surface: #ffffff;
    --surface-2: #fbfaf7;
    --header-bg: rgba(255, 255, 255, 0.94);
    --row-hover: #faf9f5;
    --row-expanded: #f8f7f2;
    --border: #e3e0d6;
    --border-strong: #cbc6b8;
    --ink: #18181b;
    --ink-2: #52525b;
    --ink-3: #71717a;
    --accent: #1e3a5f;
    --accent-hover: #162c49;
    --accent-soft: #edf2f7;
    --accent-bd: #c6d5e7;
    --rel: #0f766e;
    --rel-bg: #e6f5f3;
    --rel-bd: #b8e1dc;
    --unc: #b45309;
    --unc-bg: #fef3e2;
    --unc-bd: #f5d3a1;
    --unc-ink: #7c3a04;
    --irr: #b91c1c;
    --irr-bg: #fceaea;
    --irr-bd: #f1bcbc;
    --hist-match: #1e3a5f;
    --hist-miss: #94a3b8;
    --hist-axis: #cbc6b8;
    --hist-text: #71717a;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    --radius: 10px;
    --shadow: 0 1px 2px rgba(24, 24, 27, 0.04);
  }
  :root[data-theme="dark"] {
    color-scheme: dark;
    --bg: #0f1115;
    --surface: #171a21;
    --surface-2: #1d222b;
    --header-bg: rgba(23, 26, 33, 0.92);
    --row-hover: #1e232d;
    --row-expanded: #222834;
    --border: #2a3140;
    --border-strong: #3a4457;
    --ink: #eef0f4;
    --ink-2: #b4bccb;
    --ink-3: #8a94a8;
    --accent: #60a5fa;
    --accent-hover: #3b82f6;
    --accent-soft: #1a2940;
    --accent-bd: #2e4b73;
    --rel: #34d399;
    --rel-bg: #0f2c24;
    --rel-bd: #1f5445;
    --unc: #fbbf24;
    --unc-bg: #2e2410;
    --unc-bd: #5e471c;
    --unc-ink: #fcd34d;
    --irr: #f87171;
    --irr-bg: #31171a;
    --irr-bd: #632b31;
    --hist-match: #60a5fa;
    --hist-miss: #64748b;
    --hist-axis: #3a4457;
    --hist-text: #8a94a8;
    --shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
  }
  :root[data-theme="dark"] .btn.primary,
  :root[data-theme="dark"] .seg button.active,
  :root[data-theme="dark"] .brand-mark { color: #0b0e14; }
  :root[data-theme="dark"] .seg button.active.rel { background: #0f766e; color: #fff; }
  :root[data-theme="dark"] .seg button.active.unc { background: #b45309; color: #fff; }
  :root[data-theme="dark"] .seg button.active.irr { background: #b91c1c; color: #fff; }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--ink); font-family: var(--sans); font-size: 14px; line-height: 1.45; transition: background 0.15s, color 0.15s; }
  a { color: var(--accent); text-decoration: none; }
  a:hover { text-decoration: underline; }
  button, select, input { font-family: inherit; font-size: 13px; }
  .mono { font-family: var(--mono); font-size: 12px; }
  .num { font-variant-numeric: tabular-nums; }
  .muted { color: var(--ink-2); }
  .subtle { color: var(--ink-3); font-size: 12px; }

  header {
    position: sticky; top: 0; z-index: 40;
    background: var(--header-bg);
    backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--border);
  }
  .header-inner {
    max-width: 1280px; margin: 0 auto; padding: 14px 20px 0;
  }
  .brand-row {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    padding-bottom: 12px;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand-mark {
    width: 30px; height: 30px; border-radius: 8px;
    background: var(--accent); color: #fff;
    display: grid; place-items: center; font-weight: 700; font-size: 13px; letter-spacing: -0.02em;
  }
  .brand h1 { margin: 0; font-size: 16px; font-weight: 700; letter-spacing: -0.015em; }
  .brand p { margin: 0; font-size: 12px; color: var(--ink-2); }
  .badges { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .pill {
    display: inline-flex; align-items: center; gap: 5px;
    padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 600;
    border: 1px solid var(--border); background: var(--surface-2); color: var(--ink-2);
    white-space: nowrap;
  }
  .pill.rel { background: var(--rel-bg); color: var(--rel); border-color: var(--rel-bd); }
  .pill.unc { background: var(--unc-bg); color: var(--unc); border-color: var(--unc-bd); }
  .pill.irr { background: var(--irr-bg); color: var(--irr); border-color: var(--irr-bd); }
  .pill.acc { background: var(--accent-soft); color: var(--accent); border-color: var(--accent-bd); }
  .theme-btn {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 4px 10px; border-radius: 999px; font-size: 11.5px; font-weight: 600;
    border: 1px solid var(--border-strong); background: var(--surface-2); color: var(--ink);
    cursor: pointer; transition: background 0.12s, border-color 0.12s;
  }
  .theme-btn:hover { background: var(--accent-soft); border-color: var(--accent); }

  nav.tabs { display: flex; gap: 2px; overflow-x: auto; }
  nav.tabs button {
    border: none; background: transparent; cursor: pointer;
    padding: 9px 14px; font-size: 13px; font-weight: 600; color: var(--ink-2);
    border-bottom: 2px solid transparent; white-space: nowrap;
    transition: color 0.15s, border-color 0.15s;
  }
  nav.tabs button:hover { color: var(--ink); }
  nav.tabs button.active { color: var(--accent); border-bottom-color: var(--accent); }
  nav.tabs .count {
    margin-left: 5px; font-size: 11px; font-weight: 600;
    padding: 1px 6px; border-radius: 999px; background: var(--bg); color: var(--ink-2);
  }
  nav.tabs button.active .count { background: var(--accent-soft); color: var(--accent); }

  main { max-width: 1280px; margin: 0 auto; padding: 20px; }
  .panel { display: none; }
  .panel.active { display: block; }

  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius); box-shadow: var(--shadow); padding: 16px 18px;
  }
  .card h2 { margin: 0 0 4px; font-size: 15px; font-weight: 700; letter-spacing: -0.01em; }
  .card h3 { margin: 0 0 8px; font-size: 13px; font-weight: 700; color: var(--ink-2); text-transform: uppercase; letter-spacing: 0.04em; }
  .card-sub { margin: 0 0 14px; font-size: 12px; color: var(--ink-2); }

  .grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
  .grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
  .grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }
  .stack { display: flex; flex-direction: column; gap: 14px; }
  @media (max-width: 960px) {
    .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .grid-2, .grid-3 { grid-template-columns: 1fr; }
  }
  @media (max-width: 560px) {
    .grid-4 { grid-template-columns: 1fr; }
  }

  .kpi-label { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--ink-3); }
  .kpi-value { font-size: 26px; font-weight: 700; letter-spacing: -0.02em; margin: 4px 0 2px; font-variant-numeric: tabular-nums; }
  .kpi-meta { font-size: 12px; color: var(--ink-2); }
  .kpi-value.rel { color: var(--rel); }
  .kpi-value.irr { color: var(--irr); }
  .kpi-value.unc { color: var(--unc); }

  .toolbar {
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between;
    margin-bottom: 12px;
  }
  .toolbar-group { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  input[type="text"], input[type="search"], select {
    padding: 6px 10px; border: 1px solid var(--border-strong); border-radius: 7px;
    background: var(--surface); color: var(--ink);
  }
  input[type="search"]:focus, input[type="text"]:focus, select:focus {
    outline: 2px solid var(--accent-bd); border-color: var(--accent);
  }
  .btn {
    padding: 6px 12px; border: 1px solid var(--border-strong); border-radius: 7px;
    background: var(--surface); color: var(--ink); cursor: pointer; font-weight: 600;
    transition: background 0.12s, border-color 0.12s;
  }
  .btn:hover { background: var(--surface-2); border-color: var(--ink-3); }
  .btn.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  .btn.primary:hover { background: var(--accent-hover); }
  .btn.sm { padding: 4px 9px; font-size: 12px; }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }

  .seg {
    display: inline-flex; border: 1px solid var(--border-strong); border-radius: 7px; overflow: hidden;
    background: var(--surface);
  }
  .seg button {
    border: none; background: transparent; padding: 5px 10px; font-size: 12px; font-weight: 600;
    color: var(--ink-2); cursor: pointer; border-right: 1px solid var(--border);
  }
  .seg button:last-child { border-right: none; }
  .seg button.active { background: var(--accent); color: #fff; }
  .seg button.active.rel { background: var(--rel); color: #fff; }
  .seg button.active.unc { background: var(--unc); color: #fff; }
  .seg button.active.irr { background: var(--irr); color: #fff; }

  table { width: 100%; border-collapse: collapse; }
  th, td {
    text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  th {
    font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--ink-3); background: var(--surface-2); white-space: nowrap;
  }
  th.sortable { cursor: pointer; user-select: none; }
  th.sortable:hover { color: var(--ink); }
  tbody tr:last-child td { border-bottom: none; }
  tr.clickable { cursor: pointer; }
  tr.clickable:hover td { background: var(--row-hover); }
  tr.expanded td { background: var(--row-expanded); }
  .table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 8px; }
  .table-wrap table { border: none; }

  .sim-banner {
    display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)) auto; gap: 12px; align-items: center;
    background: var(--surface); border: 1px solid var(--accent-bd); border-left: 4px solid var(--accent);
    border-radius: var(--radius); padding: 12px 16px; margin-bottom: 14px;
  }
  @media (max-width: 960px) { .sim-banner { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
  @media (max-width: 560px) { .sim-banner { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .sim-stat-label { font-size: 11px; color: var(--ink-3); font-weight: 600; text-transform: uppercase; }
  .sim-stat-val { font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .sim-stat-delta { font-size: 11px; font-weight: 700; }

  .bar-stack {
    display: flex; height: 22px; width: 100%; border-radius: 6px; overflow: hidden;
    background: var(--bg); border: 1px solid var(--border);
  }
  .bar-seg.rel { background: var(--rel); }
  .bar-seg.unc { background: var(--unc); }
  .bar-seg.irr { background: var(--irr); }
  .legend { display: flex; gap: 14px; flex-wrap: wrap; font-size: 12px; color: var(--ink-2); }
  .legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 5px; vertical-align: middle; }

  .shift-track {
    position: relative; height: 20px; width: 180px; min-width: 140px;
    background: linear-gradient(90deg, var(--irr-bg) 0%, var(--irr-bg) 40%, var(--unc-bg) 40%, var(--unc-bg) 70%, var(--rel-bg) 70%, var(--rel-bg) 100%);
    border: 1px solid var(--border); border-radius: 999px;
  }
  .shift-line { position: absolute; top: 9px; height: 2px; background: var(--ink-2); }
  .shift-dot { position: absolute; top: 4px; width: 10px; height: 10px; border-radius: 50%; transform: translateX(-50%); }
  .shift-dot.old { background: var(--surface); border: 2px solid var(--ink-2); }
  .shift-dot.new { background: var(--ink); border: 2px solid var(--surface); }
  .shift-dot.new.rel { background: var(--rel); }
  .shift-dot.new.unc { background: var(--unc); }
  .shift-dot.new.irr { background: var(--irr); }

  .cm-grid { width: 100%; border-collapse: collapse; table-layout: fixed; }
  .cm-grid th, .cm-grid td { text-align: center; padding: 12px 8px; border: 1px solid var(--border); }
  .cm-cell-val { font-size: 20px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .cm-cell-sub { font-size: 11px; color: var(--ink-2); }

  .detail-box {
    background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px;
    padding: 12px 14px; font-size: 13px;
  }
  .excerpt {
    background: var(--surface); border: 1px solid var(--border); border-radius: 6px;
    padding: 10px 12px; font-size: 12.5px; color: var(--ink-2);
    max-height: 200px; overflow-y: auto; line-height: 1.5;
  }
  .url-cell { word-break: break-all; font-family: var(--mono); font-size: 12px; max-width: 440px; }
  .reason-cell { max-width: 340px; font-size: 12.5px; color: var(--ink-2); }
  .notice {
    padding: 9px 12px; border-radius: 8px; font-size: 12px;
    background: var(--unc-bg); border: 1px solid var(--unc-bd); color: var(--unc-ink);
  }
  .notice.info { background: var(--accent-soft); border-color: var(--accent-bd); color: var(--accent); }
  .progress-wrap { height: 8px; background: var(--bg); border-radius: 999px; overflow: hidden; border: 1px solid var(--border); }
  .progress-bar { height: 100%; background: var(--accent); transition: width 0.2s; }
  .blind-card { max-width: 780px; margin: 0 auto; }
  .pager { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 12px; flex-wrap: wrap; }
  .cost-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
  @media (max-width: 680px) { .cost-grid { grid-template-columns: 1fr; } }
  .cost-opt {
    border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; cursor: pointer;
    background: var(--surface-2); transition: border-color 0.12s, background 0.12s;
  }
  .cost-opt.active { border-color: var(--accent); background: var(--accent-soft); }
  footer {
    max-width: 1280px; margin: 16px auto 32px; padding: 0 20px;
    font-size: 12px; color: var(--ink-3); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
  }
  .tag-chip {
    display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 11px;
    background: var(--bg); border: 1px solid var(--border); color: var(--ink-2);
    margin: 1px 3px 1px 0; font-family: var(--mono);
  }
  .svg-tip {
    position: fixed; z-index: 100; pointer-events: none; opacity: 0;
    background: var(--surface); color: var(--ink); border: 1px solid var(--border-strong);
    border-radius: 8px; padding: 7px 10px; font-size: 12px; line-height: 1.4;
    box-shadow: 0 6px 20px rgba(0,0,0,0.18); max-width: 300px;
    transition: opacity 0.08s ease;
  }
  .svg-tip.show { opacity: 1; }
  .svg-interactive { cursor: pointer; }
  .svg-interactive:hover { opacity: 0.86; }
  .donut-wrap { display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
  .donut-legend { display: flex; flex-direction: column; gap: 6px; flex: 1; min-width: 170px; font-size: 12.5px; }
  .donut-leg-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .donut-leg-left { display: flex; align-items: center; gap: 7px; color: var(--ink-2); }
  .donut-swatch { width: 10px; height: 10px; border-radius: 3px; flex-shrink: 0; }
  .hbar-list { display: flex; flex-direction: column; gap: 7px; }
  .hbar-row {
    display: grid; grid-template-columns: minmax(120px, 190px) 1fr 64px; gap: 10px; align-items: center;
    padding: 3px 6px; border-radius: 6px; cursor: pointer; transition: background 0.1s;
  }
  .hbar-row:hover { background: var(--row-hover); }
  .hbar-label { font-family: var(--mono); font-size: 11.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ink); }
  .hbar-track { height: 14px; border-radius: 4px; background: var(--bg); overflow: hidden; display: flex; border: 1px solid var(--border); }
  .hbar-val { font-size: 11.5px; font-weight: 700; text-align: right; font-variant-numeric: tabular-nums; color: var(--ink-2); }
  @media (max-width: 560px) {
    .hbar-row { grid-template-columns: 115px 1fr 52px; gap: 6px; }
  }
</style>
<script>
  try {
    const t = localStorage.getItem("atomic_ads_theme_v1") || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    document.documentElement.setAttribute("data-theme", t);
  } catch {}
</script>
</head>
<body>
<header>
  <div class="header-inner">
    <div class="brand-row">
      <div class="brand">
        <div class="brand-mark">AA</div>
        <div>
          <h1>AtomicAds — Contextual Targeting Review</h1>
          <p>US homebuilder targeting audit · offline interactive viewer</p>
        </div>
      </div>
      <div class="badges">
        <span class="pill acc">Local · No Network</span>
        <span class="pill">20,000 URLs</span>
        <span class="pill">Snapshot <span class="mono" id="digest-pill"></span></span>
        <button class="theme-btn" id="theme-toggle" type="button" aria-label="Toggle dark mode"></button>
      </div>
    </div>
    <nav class="tabs" id="main-tabs">
      <button class="active" data-tab="overview">Overview</button>
      <button data-tab="analytics">Analytics</button>
      <button data-tab="recs">Recommendations <span class="count">26</span></button>
      <button data-tab="crawl">Crawl Evidence <span class="count">50</span></button>
      <button data-tab="review">Evaluation &amp; Blind Review <span class="count">90</span></button>
      <button data-tab="explorer">URL Explorer <span class="count">20k</span></button>
    </nav>
  </div>
</header>

<main>
  <!-- TAB 1: OVERVIEW -->
  <section class="panel active" id="tab-overview">
    <div class="stack">
      <div class="grid-4" id="kpi-row"></div>

      <div class="grid-2">
        <div class="card">
          <h2>Before vs. After Simulation</h2>
          <p class="card-sub">Replaying both 10,000-URL logs against the proposed target list (longest slash-boundary match).</p>
          <div id="sim-bars" class="stack" style="gap: 12px;"></div>
          <div class="legend" style="margin-top: 12px;">
            <span><i style="background: var(--rel);"></i>Relevant (≥70)</span>
            <span><i style="background: var(--unc);"></i>Uncertain (40–69)</span>
            <span><i style="background: var(--irr);"></i>Irrelevant (&lt;40)</span>
          </div>
        </div>

        <div class="card">
          <h2>Score Distribution</h2>
          <p class="card-sub">Click any band button below to jump straight to those URLs in the Explorer.</p>
          <div id="hist-svg"></div>
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-top:10px;">
            <div class="legend">
              <span><i style="background: var(--hist-match);"></i>Match log (10,000 · mean <span id="match-mean"></span>)</span>
              <span><i style="background: var(--hist-miss);"></i>Miss log (10,000 · mean <span id="miss-mean"></span>)</span>
            </div>
            <div class="toolbar-group">
              <button class="btn sm" onclick="jumpExplorer('match','irrelevant')">Match Irrelevant</button>
              <button class="btn sm" onclick="jumpExplorer('miss','relevant')">Miss Relevant</button>
            </div>
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h2>Operating Cost Scenarios (100M reqs/day)</h2>
          <p class="card-sub">Planning allowance excluding labor, paid APIs, and LLM inference (no runtime LLM used).</p>
          <div class="cost-grid" id="cost-cards"></div>
          <div id="cost-detail" class="subtle" style="margin-top: 10px;"></div>
        </div>

        <div class="card">
          <h2>Key Snapshot Takeaways</h2>
          <p class="card-sub">Grounded in the submitted 1-in-10 sampled logs and AI-assisted editorial review.</p>
          <ul style="margin: 0; padding-left: 18px; color: var(--ink-2); display: flex; flex-direction: column; gap: 6px; font-size: 13px;">
            <li><strong>Cut foreign &amp; off-brief spend:</strong> Removing <span class="mono">remax.ca</span> (689 reqs) and <span class="mono">rightmove.co.uk</span> (320 reqs) accounts for <strong>1,009 of 1,041</strong> sampled requests proposed for removal.</li>
            <li><strong>Expand cautiously:</strong> Seven individual page additions (mortgage payoff, modern home design, paint, porch &amp; decor) add <strong>+74 relevant requests</strong> without loosening entire sections.</li>
            <li><strong>Crawl value:</strong> Out of 34 readable ambiguous pages, <strong>22 fell below 40</strong>, <strong>3 rose to 70+</strong>, and <strong>9 stayed uncertain</strong>.</li>
            <li><strong>Review caveat:</strong> The 90 evaluations are AI-assisted (not blind human ground truth). Use the <em>Blind Review</em> tab to collect independent human labels.</li>
          </ul>
          <div style="margin-top: 14px; display: flex; gap: 8px; flex-wrap: wrap;">
            <button class="btn primary sm" onclick="switchTab('recs')">Review 26 Candidates</button>
            <button class="btn sm" onclick="switchTab('crawl')">Inspect 50 Crawls</button>
            <button class="btn sm" onclick="switchTab('review')">Start Blind Human Pass</button>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB: ANALYTICS -->
  <section class="panel" id="tab-analytics">
    <div class="stack">
      <div class="grid-4" id="analytics-kpis"></div>

      <div class="card">
        <div class="toolbar">
          <div>
            <h2>Top 15 Domains by Sampled Requests</h2>
            <p class="card-sub" style="margin-bottom:0;">Relevance mix per domain. Click any row to inspect its URLs in the Explorer.</p>
          </div>
          <div class="seg" id="dom-log-toggle">
            <button class="active" data-val="match">Match Log</button>
            <button data-val="miss">Miss Log</button>
          </div>
        </div>
        <div id="dom-top-chart" class="hbar-list"></div>
        <div class="legend" style="margin-top: 12px;">
          <span><i style="background: var(--rel);"></i>Relevant (≥70)</span>
          <span><i style="background: var(--unc);"></i>Uncertain (40–69)</span>
          <span><i style="background: var(--irr);"></i>Irrelevant (&lt;40)</span>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h2>Waste Leaderboard (Match Log)</h2>
          <p class="card-sub">Top domains ranked by <strong>irrelevant</strong> sampled requests (<span class="mono">score &lt; 40</span>). Click to filter.</p>
          <div id="dom-waste-chart" class="hbar-list"></div>
        </div>
        <div class="card">
          <h2>Opportunity Leaderboard (Miss Log)</h2>
          <p class="card-sub">Top un-targeted domains with <strong>relevant</strong> sampled requests (<span class="mono">score ≥ 70</span>). Click to filter.</p>
          <div id="dom-opp-chart" class="hbar-list"></div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h2>Crawl Score Shift Scatter (34 Readable Pages)</h2>
          <p class="card-sub">URL-only score (X) vs. content-adjusted final score (Y). Points below the diagonal dropped. Click any dot to inspect cached evidence.</p>
          <div id="crawl-scatter-svg"></div>
        </div>

        <div class="card">
          <h2>Traffic Concentration Curve (Pareto)</h2>
          <p class="card-sub">Cumulative % of sampled requests captured by the top % of URLs sorted by volume.</p>
          <div id="lorenz-svg"></div>
          <div id="lorenz-stats" class="subtle" style="margin-top:8px;"></div>
        </div>
      </div>

      <div class="card">
        <div class="toolbar">
          <div>
            <h2>Candidate Impact Chart (26 Recommendations)</h2>
            <p class="card-sub" style="margin-bottom:0;">Sampled requests per proposed change, colored by your live decision (<strong style="color:var(--rel)">Retain</strong> / <strong style="color:var(--unc)">Hold</strong> / <strong style="color:var(--irr)">Reject</strong>).</p>
          </div>
          <button class="btn sm" onclick="switchTab('recs')">Edit Decisions</button>
        </div>
        <div class="grid-2" id="cand-impact-charts"></div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h2>Target Audit Breakdown (1,032 Entries)</h2>
          <p class="card-sub">Action distribution across the full target audit output.</p>
          <div id="donut-audit" class="donut-wrap"></div>
        </div>
        <div class="card">
          <h2>Crawl Status Breakdown (50 Attempts)</h2>
          <p class="card-sub">Final crawl outcome after same-site robots redirect fix and challenge detection.</p>
          <div id="donut-crawl" class="donut-wrap"></div>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 2: RECOMMENDATIONS -->
  <section class="panel" id="tab-recs">
    <div class="sim-banner" id="live-sim-banner"></div>

    <div class="card">
      <div class="toolbar">
        <div>
          <h2>Candidate Recommendations (26)</h2>
          <p class="card-sub" style="margin-bottom:0;">Toggle <strong>retain / hold / reject</strong> on any row to simulate the exact impact on targets and requests in real time.</p>
        </div>
        <div class="toolbar-group">
          <button class="btn sm" id="btn-reset-recs">Reset to Snapshot</button>
          <button class="btn primary sm" id="btn-export-recs">Export CSV</button>
        </div>
      </div>

      <div class="toolbar">
        <div class="toolbar-group">
          <div class="seg" id="rec-action-filter">
            <button class="active" data-val="all">All Actions</button>
            <button data-val="remove">Remove (11)</button>
            <button data-val="add">Add (15)</button>
          </div>
          <div class="seg" id="rec-dec-filter">
            <button class="active" data-val="all">All Decisions</button>
            <button data-val="retain">Retain</button>
            <button data-val="hold">Hold</button>
            <button data-val="reject">Reject</button>
          </div>
        </div>
        <input type="search" id="rec-search" placeholder="Filter target or rationale..." style="min-width: 240px;" />
      </div>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Action</th>
              <th>Target &amp; Scope</th>
              <th style="text-align:right;">Score</th>
              <th style="text-align:right;">URLs</th>
              <th style="text-align:right;">Reqs</th>
              <th>Editorial Rationale</th>
              <th>Decision</th>
            </tr>
          </thead>
          <tbody id="rec-tbody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 3: CRAWL EVIDENCE -->
  <section class="panel" id="tab-crawl">
    <div class="card">
      <div class="toolbar">
        <div>
          <h2>Crawl Rescore Comparison (50 URLs)</h2>
          <p class="card-sub" style="margin-bottom:0;">Click any row to inspect the cached HTML title, meta description, headings, and text excerpt.</p>
        </div>
        <div class="toolbar-group" id="crawl-summary-pills"></div>
      </div>

      <div class="toolbar">
        <div class="seg" id="crawl-filter">
          <button class="active" data-val="all">All (50)</button>
          <button data-val="ok">Readable (34)</button>
          <button data-val="failed">Blocked/Failed (16)</button>
          <button data-val="rose">Score Rose</button>
          <button data-val="dropped">Score Dropped</button>
          <button data-val="unchanged">Unchanged</button>
        </div>
        <input type="search" id="crawl-search" placeholder="Search URL, title, or evidence..." style="min-width: 260px;" />
      </div>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>URL &amp; Title</th>
              <th>Status</th>
              <th>URL → Final Shift</th>
              <th style="text-align:right;">Delta</th>
              <th style="text-align:right;">Reqs</th>
              <th>Content Reason</th>
            </tr>
          </thead>
          <tbody id="crawl-tbody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 4: EVALUATION & BLIND REVIEW -->
  <section class="panel" id="tab-review">
    <div class="stack">
      <div class="card">
        <div class="toolbar" style="margin-bottom: 0;">
          <div>
            <h2>90-URL Evaluation &amp; Blind Human Review</h2>
            <p class="card-sub" style="margin-bottom:0;">Diagnostic metrics use the supplied AI-assisted labels. Switch to Blind Labeling to record independent human judgments locally.</p>
          </div>
          <div class="seg" id="review-mode-toggle">
            <button class="active" data-mode="eval">Diagnostics</button>
            <button data-mode="blind">Blind Labeling</button>
          </div>
        </div>
      </div>

      <!-- Eval mode -->
      <div id="review-eval-pane" class="stack">
        <div class="notice">
          <strong>Diagnostic only:</strong> This 90-URL sample is stratified (high-volume + random draws) and AI-assisted with visible predictions — not a blind or traffic-representative accuracy claim.
        </div>

        <div class="grid-2">
          <div class="card">
            <div class="toolbar">
              <h2 style="margin:0;">Confusion Matrix</h2>
              <div class="seg" id="cm-weight-toggle">
                <button class="active" data-w="url">Unweighted (90 URLs)</button>
                <button data-w="req">Weighted (2,527 reqs)</button>
              </div>
            </div>
            <div id="cm-container"></div>
          </div>

          <div class="card">
            <h2>Summary Metrics</h2>
            <p class="card-sub">Computed on clearly labeled rows (review ∈ {relevant, irrelevant}).</p>
            <div id="eval-metrics" class="stack" style="gap: 10px;"></div>
          </div>
        </div>

        <div class="card">
          <div class="toolbar">
            <div>
              <h2>Reviewed URLs &amp; Disagreements</h2>
              <p class="card-sub" style="margin-bottom:0;">Compare recorded review label against the scorer's predicted band.</p>
            </div>
            <div class="toolbar-group">
              <div class="seg" id="eval-filter">
                <button class="active" data-val="disagree">Disagreements</button>
                <button data-val="all">All 90</button>
                <button data-val="agree">Agreements</button>
              </div>
              <input type="search" id="eval-search" placeholder="Filter URL or explanation..." />
            </div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>URL</th>
                  <th style="text-align:right;">Reqs</th>
                  <th>Review</th>
                  <th>Predicted</th>
                  <th>Evidence</th>
                  <th>Explanation</th>
                </tr>
              </thead>
              <tbody id="eval-tbody"></tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- Blind mode -->
      <div id="review-blind-pane" style="display:none;">
        <div class="card blind-card stack">
          <div class="toolbar" style="margin-bottom: 0;">
            <div>
              <h2>Blind Human Pass</h2>
              <p class="card-sub" style="margin-bottom:0;">Predictions, stratum, source log, and AI labels are hidden. Judgments save automatically in your browser.</p>
            </div>
            <div class="toolbar-group">
              <button class="btn sm" id="btn-blind-reset">Clear Labels</button>
              <button class="btn primary sm" id="btn-blind-export">Export CSV</button>
            </div>
          </div>

          <div>
            <div style="display:flex; justify-content:space-between; font-size:12px; color:var(--ink-2); margin-bottom:4px;">
              <span id="blind-progress-text">0 / 90 labeled</span>
              <span id="blind-index-text">Item 1 of 90</span>
            </div>
            <div class="progress-wrap"><div class="progress-bar" id="blind-progress-bar" style="width:0%"></div></div>
          </div>

          <div class="detail-box stack" style="gap: 10px;" id="blind-card-body"></div>

          <div style="display:flex; flex-direction:column; gap:8px;">
            <label class="subtle" for="blind-note">Optional note / rationale</label>
            <input type="text" id="blind-note" placeholder="Why is this relevant, irrelevant, or uncertain for a US homebuyer?" />
          </div>

          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
            <div class="toolbar-group">
              <button class="btn" style="background:var(--rel-bg);color:var(--rel);border-color:var(--rel-bd);" onclick="saveBlindLabel('relevant')">1 · Relevant</button>
              <button class="btn" style="background:var(--unc-bg);color:var(--unc);border-color:var(--unc-bd);" onclick="saveBlindLabel('uncertain')">2 · Uncertain</button>
              <button class="btn" style="background:var(--irr-bg);color:var(--irr);border-color:var(--irr-bd);" onclick="saveBlindLabel('irrelevant')">3 · Irrelevant</button>
            </div>
            <div class="toolbar-group">
              <button class="btn sm" id="blind-prev">← Prev</button>
              <button class="btn sm" id="blind-next">Next →</button>
              <button class="btn sm" id="blind-jump-unlabeled">Next Unlabeled</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 5: URL EXPLORER -->
  <section class="panel" id="tab-explorer">
    <div class="card">
      <div class="toolbar">
        <div>
          <h2>URL Explorer (20,000 Scored URLs)</h2>
          <p class="card-sub" style="margin-bottom:0;">Search, filter, and sort both <span class="mono">scored_matches.csv</span> and <span class="mono">scored_misses.csv</span> locally.</p>
        </div>
        <span class="pill" id="exp-count-pill">20,000 rows</span>
      </div>

      <div class="toolbar">
        <div class="toolbar-group">
          <input type="search" id="exp-search" placeholder="Search URL, domain, target, or reason..." style="min-width: 280px;" />
          <select id="exp-log">
            <option value="all">All Logs (20k)</option>
            <option value="match">Matches (10k)</option>
            <option value="miss">Misses (10k)</option>
          </select>
          <select id="exp-band">
            <option value="all">All Bands</option>
            <option value="relevant">Relevant (≥70)</option>
            <option value="uncertain">Uncertain (40–69)</option>
            <option value="irrelevant">Irrelevant (&lt;40)</option>
          </select>
          <select id="exp-src">
            <option value="all">All Sources</option>
            <option value="url">URL only</option>
            <option value="crawl">Crawl (ok)</option>
            <option value="crawl_failed">Crawl failed</option>
          </select>
        </div>
        <select id="exp-sort">
          <option value="w_desc">Sort: Requests ↓</option>
          <option value="s_desc">Sort: Score ↓</option>
          <option value="s_asc">Sort: Score ↑</option>
          <option value="u_asc">Sort: URL A→Z</option>
        </select>
      </div>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Log</th>
              <th>URL</th>
              <th style="text-align:right;">Score</th>
              <th style="text-align:right;">Reqs</th>
              <th>Source</th>
              <th>Matched Target</th>
              <th>Reason</th>
            </tr>
          </thead>
          <tbody id="exp-tbody"></tbody>
        </table>
      </div>

      <div class="pager">
        <span class="subtle" id="exp-page-info"></span>
        <div class="toolbar-group">
          <button class="btn sm" id="exp-prev">← Prev</button>
          <button class="btn sm" id="exp-next">Next →</button>
        </div>
      </div>
    </div>
  </section>
</main>

<footer>
  <span>Private local snapshot · Keep input logs, cached excerpts, and review files private.</span>
  <span>Built from <span class="mono">outputs/</span>, <span class="mono">review/</span>, <span class="mono">cache/pages/</span> — zero external requests.</span>
</footer>
<div class="svg-tip" id="svg-tip"></div>

<script>
const DATA = __PAYLOAD__;

const fmt = (n) => Number(n).toLocaleString("en-US");
const fmtDelta = (n) => (n > 0 ? "+" : "") + fmt(n);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const bandOf = (s) => (s >= 70 ? "relevant" : s < 40 ? "irrelevant" : "uncertain");
const bandCls = (b) => (b === "relevant" ? "rel" : b === "irrelevant" ? "irr" : "unc");

// ---- Tabs ----
function switchTab(id) {
  document.querySelectorAll("#main-tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === id));
  document.querySelectorAll("main > section.panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + id));
  window.scrollTo({ top: 0, behavior: "instant" });
}
document.querySelectorAll("#main-tabs button").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// ---- State ----
const decisions = {};
DATA.recommendations.forEach((r) => { decisions[r.target] = r.decision; });
let recActionFilter = "all";
let recDecFilter = "all";
let recExpanded = new Set();

let crawlFilter = "all";
let crawlExpanded = new Set();

let cmWeight = "url";
let evalFilter = "disagree";

const BLIND_KEY = "atomic_ads_blind_labels_v1_" + DATA.meta.data_digest;
let blindLabels = {};
try { blindLabels = JSON.parse(localStorage.getItem(BLIND_KEY) || "{}"); } catch {}
let blindIdx = 0;

let expPage = 0;
const EXP_PAGE_SIZE = 50;
let expFiltered = DATA.urls;

// ---- Live simulation (exact slash-boundary prefix rule from src/matcher.py) ----
const BASE_SET = new Set(DATA.relevant_base_targets);
const ALL_CAND_TARGETS = new Set(DATA.recommendations.map((r) => r.target));

function longestMatch(url, targetSet) {
  let c = url;
  while (c) {
    if (targetSet.has(c)) return c;
    const i = c.lastIndexOf("/");
    if (i < 0) break;
    c = c.slice(0, i);
  }
  return null;
}

function computeLiveSim() {
  // Start from the baseline snapshot simulation and adjust only affected URLs
  const baseBefore = DATA.simulation.before;
  const activeSet = new Set(BASE_SET);
  let removedCount = 0;
  let addedCount = 0;

  for (const r of DATA.recommendations) {
    if (decisions[r.target] === "retain") {
      if (r.action === "remove") {
        activeSet.delete(r.target);
        removedCount++;
      } else {
        activeSet.add(r.target);
        addedCount++;
      }
    }
  }

  let dUrls = 0, dReqs = 0;
  const dBandsReqs = { relevant: 0, uncertain: 0, irrelevant: 0 };
  const dBandsUrls = { relevant: 0, uncertain: 0, irrelevant: 0 };

  for (const [u, score, w, band, log] of DATA.affected_urls) {
    const wasMatched = log === "match";
    const nowMatched = longestMatch(u, activeSet) !== null;
    if (wasMatched && !nowMatched) {
      dUrls -= 1; dReqs -= w; dBandsReqs[band] -= w; dBandsUrls[band] -= 1;
    } else if (!wasMatched && nowMatched) {
      dUrls += 1; dReqs += w; dBandsReqs[band] += w; dBandsUrls[band] += 1;
    }
  }

  return {
    removedCount,
    addedCount,
    targetCount: baseBefore.target_count - removedCount + addedCount,
    matchedUrls: baseBefore.matched_urls + dUrls,
    matchedReqs: baseBefore.matched_reqs + dReqs,
    reqsByBand: {
      relevant: baseBefore.reqs_by_band.relevant + dBandsReqs.relevant,
      uncertain: baseBefore.reqs_by_band.uncertain + dBandsReqs.uncertain,
      irrelevant: baseBefore.reqs_by_band.irrelevant + dBandsReqs.irrelevant,
    },
    delta: {
      urls: dUrls,
      reqs: dReqs,
      relevant: dBandsReqs.relevant,
      uncertain: dBandsReqs.uncertain,
      irrelevant: dBandsReqs.irrelevant,
    },
  };
}

// ---- Tab 1: Overview ----
function renderOverview() {
  document.getElementById("digest-pill").textContent = DATA.meta.data_digest;
  document.getElementById("match-mean").textContent = DATA.meta.match_mean;
  document.getElementById("miss-mean").textContent = DATA.meta.miss_mean;

  const sim = computeLiveSim();
  const kpis = [
    { label: "Targets", value: `${fmt(DATA.meta.total_targets)} → ${fmt(sim.targetCount)}`, meta: `${sim.removedCount} removed · ${sim.addedCount} added`, cls: "" },
    { label: "Relevant Requests Δ", value: fmtDelta(sim.delta.relevant), meta: `${fmt(sim.reqsByBand.relevant)} total relevant`, cls: "rel" },
    { label: "Irrelevant Requests Δ", value: fmtDelta(sim.delta.irrelevant), meta: `~${fmt(Math.abs(sim.delta.irrelevant) * 10)} est. full inventory`, cls: "irr" },
    { label: "Mean Score (Match / Miss)", value: `${DATA.meta.match_mean} / ${DATA.meta.miss_mean}`, meta: `${fmt(DATA.meta.match_bands.relevant)} relevant matches · ${fmt(DATA.meta.miss_bands.irrelevant)} irrelevant misses`, cls: "" },
  ];
  document.getElementById("kpi-row").innerHTML = kpis.map((k) => `
    <div class="card">
      <div class="kpi-label">${esc(k.label)}</div>
      <div class="kpi-value ${k.cls}">${esc(k.value)}</div>
      <div class="kpi-meta">${esc(k.meta)}</div>
    </div>
  `).join("");

  // Before / After stacked bars
  const b = DATA.simulation.before;
  const barRow = (title, obj, total) => {
    const pRel = (obj.relevant / total) * 100;
    const pUnc = (obj.uncertain / total) * 100;
    const pIrr = (obj.irrelevant / total) * 100;
    return `
      <div>
        <div style="display:flex; justify-content:space-between; font-size:12px; margin-bottom:4px;">
          <strong>${esc(title)}</strong>
          <span class="num muted">${fmt(total)} matched reqs</span>
        </div>
        <div class="bar-stack">
          <div class="bar-seg rel" style="width:${pRel.toFixed(2)}%" title="Relevant: ${fmt(obj.relevant)} (${pRel.toFixed(1)}%)"></div>
          <div class="bar-seg unc" style="width:${pUnc.toFixed(2)}%" title="Uncertain: ${fmt(obj.uncertain)} (${pUnc.toFixed(1)}%)"></div>
          <div class="bar-seg irr" style="width:${pIrr.toFixed(2)}%" title="Irrelevant: ${fmt(obj.irrelevant)} (${pIrr.toFixed(1)}%)"></div>
        </div>
        <div style="display:flex; gap:14px; font-size:11.5px; margin-top:4px;" class="num muted">
          <span>Rel: <strong>${fmt(obj.relevant)}</strong> (${pRel.toFixed(1)}%)</span>
          <span>Unc: <strong>${fmt(obj.uncertain)}</strong> (${pUnc.toFixed(1)}%)</span>
          <span>Irr: <strong>${fmt(obj.irrelevant)}</strong> (${pIrr.toFixed(1)}%)</span>
        </div>
      </div>`;
  };
  document.getElementById("sim-bars").innerHTML =
    barRow("Current (1,000 targets)", b.reqs_by_band, b.matched_reqs) +
    barRow(`Proposed (${fmt(sim.targetCount)} targets)`, sim.reqsByBand, sim.matchedReqs) +
    `<div style="display:grid; grid-template-columns:repeat(3,1fr); gap:8px; padding-top:6px; border-top:1px solid var(--border); font-size:12px;">
       <div><span class="subtle">Relevant Δ</span><br><strong class="num" style="color:var(--rel)">${fmtDelta(sim.delta.relevant)}</strong></div>
       <div><span class="subtle">Uncertain Δ</span><br><strong class="num" style="color:var(--unc)">${fmtDelta(sim.delta.uncertain)}</strong></div>
       <div><span class="subtle">Irrelevant Δ</span><br><strong class="num" style="color:var(--irr)">${fmtDelta(sim.delta.irrelevant)}</strong></div>
     </div>`;

  // SVG Histogram
  const mh = DATA.meta.match_hist;
  const nh = DATA.meta.miss_hist;
  const maxV = Math.max(...mh, ...nh, 1);
  const W = 540, H = 180, padL = 34, padB = 26, padT = 10, padR = 8;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const groupW = plotW / 11;
  const barW = groupW * 0.36;
  let bars = "";
  for (let i = 0; i < 11; i++) {
    const x0 = padL + i * groupW;
    const h1 = (mh[i] / maxV) * plotH;
    const h2 = (nh[i] / maxV) * plotH;
    const lbl = i === 10 ? "100" : `${i * 10}`;
    bars += `
      <rect x="${(x0 + 2).toFixed(1)}" y="${(padT + plotH - h1).toFixed(1)}" width="${barW.toFixed(1)}" height="${h1.toFixed(1)}" rx="2" fill="var(--hist-match)">
        <title>Match ${i === 10 ? "100" : `${i*10}–${i*10+9}`}: ${fmt(mh[i])}</title>
      </rect>
      <rect x="${(x0 + 4 + barW).toFixed(1)}" y="${(padT + plotH - h2).toFixed(1)}" width="${barW.toFixed(1)}" height="${h2.toFixed(1)}" rx="2" fill="var(--hist-miss)">
        <title>Miss ${i === 10 ? "100" : `${i*10}–${i*10+9}`}: ${fmt(nh[i])}</title>
      </rect>
      <text x="${(x0 + groupW / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10" fill="var(--hist-text)">${lbl}</text>`;
  }
  const threshLine = (score, color, label) => {
    const idx = score / 10;
    const x = padL + idx * groupW;
    return `<line x1="${x}" y1="${padT}" x2="${x}" y2="${padT + plotH}" stroke="${color}" stroke-dasharray="3,3" stroke-width="1.2"/>
            <text x="${x + 3}" y="${padT + 9}" font-size="9.5" font-weight="600" fill="${color}">${label}</text>`;
  };
  document.getElementById("hist-svg").innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" style="width:100%; height:auto; display:block;">
      <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="var(--hist-axis)"/>
      <text x="${padL - 4}" y="${padT + 8}" text-anchor="end" font-size="10" fill="var(--hist-text)">${Math.round(maxV/1000)}k</text>
      <text x="${padL - 4}" y="${padT + plotH}" text-anchor="end" font-size="10" fill="var(--hist-text)">0</text>
      ${bars}
      ${threshLine(40, "var(--irr)", "40")}
      ${threshLine(70, "var(--rel)", "70")}
    </svg>`;

  // Cost cards
  const scenarios = DATA.meta.cost_scenarios;
  window.selectedCost = window.selectedCost ?? 1;
  const renderCost = () => {
    document.getElementById("cost-cards").innerHTML = scenarios.map((c, idx) => `
      <div class="cost-opt ${idx === window.selectedCost ? "active" : ""}" onclick="window.selectedCost=${idx};renderOverview();">
        <div class="kpi-label">${c.hit_rate}% Cache Hits</div>
        <div style="font-size:18px;font-weight:700;margin:2px 0;" class="num">${fmt(c.fetches_day)}/day</div>
        <div class="subtle">${c.gb_month} GB/mo · ${c.minutes_day} min/day</div>
        <div style="font-size:11px;margin-top:4px;font-weight:600;color:var(--accent);">${c.note}</div>
      </div>`).join("");
    const sc = scenarios[window.selectedCost];
    document.getElementById("cost-detail").textContent =
      `56,530 eligible URLs/day · ${fmt(sc.fetches_month)} fetches/month · ${sc.gb_month} GB inbound at 150 KB/page · Baseline 80% monthly allowance: $95–$195 (compute $80–$150, storage $10–$20, network $5–$25).`;
  };
  renderCost();
}

// ---- Tab 2: Recommendations ----
function renderLiveSimBanner() {
  const sim = computeLiveSim();
  document.getElementById("live-sim-banner").innerHTML = `
    <div>
      <div class="sim-stat-label">Active Targets</div>
      <div class="sim-stat-val">${fmt(sim.targetCount)}</div>
      <div class="sim-stat-delta muted">-${sim.removedCount} rem / +${sim.addedCount} add</div>
    </div>
    <div>
      <div class="sim-stat-label">Matched URLs</div>
      <div class="sim-stat-val">${fmt(sim.matchedUrls)}</div>
      <div class="sim-stat-delta muted">${fmtDelta(sim.delta.urls)}</div>
    </div>
    <div>
      <div class="sim-stat-label">Relevant Reqs</div>
      <div class="sim-stat-val" style="color:var(--rel)">${fmt(sim.reqsByBand.relevant)}</div>
      <div class="sim-stat-delta" style="color:var(--rel)">${fmtDelta(sim.delta.relevant)}</div>
    </div>
    <div>
      <div class="sim-stat-label">Uncertain Reqs</div>
      <div class="sim-stat-val" style="color:var(--unc)">${fmt(sim.reqsByBand.uncertain)}</div>
      <div class="sim-stat-delta" style="color:var(--unc)">${fmtDelta(sim.delta.uncertain)}</div>
    </div>
    <div>
      <div class="sim-stat-label">Irrelevant Reqs</div>
      <div class="sim-stat-val" style="color:var(--irr)">${fmt(sim.reqsByBand.irrelevant)}</div>
      <div class="sim-stat-delta" style="color:var(--irr)">${fmtDelta(sim.delta.irrelevant)}</div>
    </div>
    <div>
      <button class="btn sm" onclick="switchTab('overview')">View Chart</button>
    </div>`;
}

function setDecision(target, dec) {
  decisions[target] = dec;
  renderLiveSimBanner();
  renderRecs();
  renderOverview();
  renderCandImpact();
}

function toggleRecExpand(target) {
  if (recExpanded.has(target)) recExpanded.delete(target);
  else recExpanded.add(target);
  renderRecs();
}

function renderRecs() {
  const q = document.getElementById("rec-search").value.trim().toLowerCase();
  const rows = DATA.recommendations.filter((r) => {
    if (recActionFilter !== "all" && r.action !== recActionFilter) return false;
    if (recDecFilter !== "all" && decisions[r.target] !== recDecFilter) return false;
    if (q && !(`${r.target} ${r.review_reason} ${r.reason}`.toLowerCase().includes(q))) return false;
    return true;
  });

  const tbody = document.getElementById("rec-tbody");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--ink-3);padding:24px;">No candidates match the current filters.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows.map((r) => {
    const dec = decisions[r.target];
    const isExp = recExpanded.has(r.target);
    const tEsc = esc(r.target).replace(/'/g, "\\'");
    let html = `
      <tr class="clickable ${isExp ? "expanded" : ""}" onclick="toggleRecExpand('${tEsc}')">
        <td><span class="pill ${r.action === "remove" ? "irr" : "rel"}">${esc(r.action)}</span></td>
        <td class="url-cell">
          <div style="font-weight:600;color:var(--ink);">${esc(r.target)}</div>
          <div class="subtle" style="font-family:var(--sans);">proposed: ${esc(r.level)} · checked: ${esc(r.checked_level)} · ${r.urls.length}${r.urls_truncated ? "+" : ""} URLs</div>
        </td>
        <td style="text-align:right;" class="num"><span class="pill ${bandCls(bandOf(r.score))}">${r.score}</span></td>
        <td style="text-align:right;" class="num">${fmt(r.url_count)}</td>
        <td style="text-align:right;" class="num"><strong>${fmt(r.sampled_count)}</strong></td>
        <td class="reason-cell">${esc(r.review_reason)}</td>
        <td onclick="event.stopPropagation();">
          <div class="seg">
            <button class="${dec === "retain" ? "active rel" : ""}" onclick="setDecision('${tEsc}','retain')">Retain</button>
            <button class="${dec === "hold" ? "active unc" : ""}" onclick="setDecision('${tEsc}','hold')">Hold</button>
            <button class="${dec === "reject" ? "active irr" : ""}" onclick="setDecision('${tEsc}','reject')">Reject</button>
          </div>
        </td>
      </tr>`;

    if (isExp) {
      const sampleRows = r.urls.slice(0, 15).map((u) => `
        <tr>
          <td class="url-cell">${esc(u.u)}</td>
          <td style="text-align:right;" class="num"><span class="pill ${bandCls(u.b)}">${u.s}</span></td>
          <td style="text-align:right;" class="num">${fmt(u.w)}</td>
          <td><span class="pill">${esc(u.sf)}</span></td>
          <td class="reason-cell">${esc(u.r)}</td>
        </tr>`).join("");
      html += `
        <tr class="expanded">
          <td colspan="7" style="padding: 12px 16px;">
            <div class="detail-box stack" style="gap: 10px;">
              <div><strong>Rule trigger:</strong> ${esc(r.reason)}</div>
              <div style="font-size:12px;color:var(--ink-2);">Showing top ${Math.min(15, r.urls.length)} of ${r.url_count} matching URLs:</div>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>URL</th><th style="text-align:right;">Score</th><th style="text-align:right;">Reqs</th><th>Source</th><th>Reason</th></tr></thead>
                  <tbody>${sampleRows}</tbody>
                </table>
              </div>
            </div>
          </td>
        </tr>`;
    }
    return html;
  }).join("");
}

document.querySelectorAll("#rec-action-filter button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#rec-action-filter button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); recActionFilter = b.dataset.val; renderRecs();
}));
document.querySelectorAll("#rec-dec-filter button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#rec-dec-filter button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); recDecFilter = b.dataset.val; renderRecs();
}));
document.getElementById("rec-search").addEventListener("input", renderRecs);
document.getElementById("btn-reset-recs").addEventListener("click", () => {
  DATA.recommendations.forEach((r) => { decisions[r.target] = r.decision; });
  renderLiveSimBanner(); renderRecs(); renderOverview(); renderCandImpact();
});
document.getElementById("btn-export-recs").addEventListener("click", () => {
  const csvEsc = (v) => {
    const s = String(v ?? "");
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const header = ["target","action","level","score","url_count","sampled_count","reason","decision","checked_level","review_reason"];
  const lines = [header.join(",")];
  for (const r of DATA.recommendations) {
    lines.push([r.target, r.action, r.level, r.score, r.url_count, r.sampled_count, r.reason, decisions[r.target], r.checked_level, r.review_reason].map(csvEsc).join(","));
  }
  downloadText("recommendation_review_updated.csv", lines.join("\n"));
});

// ---- Tab 3: Crawl Evidence ----
function renderCrawlSummary() {
  const ok = DATA.crawl.filter((c) => c.scored_from === "crawl").length;
  const failed = DATA.crawl.length - ok;
  const rose = DATA.crawl.filter((c) => c.score_delta > 0).length;
  const dropped = DATA.crawl.filter((c) => c.score_delta < 0).length;
  document.getElementById("crawl-summary-pills").innerHTML = `
    <span class="pill rel">${ok} readable</span>
    <span class="pill irr">${failed} failed</span>
    <span class="pill acc">↑ ${rose} / ↓ ${dropped}</span>`;
}

function toggleCrawlExpand(url) {
  if (crawlExpanded.has(url)) crawlExpanded.delete(url);
  else crawlExpanded.add(url);
  renderCrawl();
}

function renderCrawl() {
  const q = document.getElementById("crawl-search").value.trim().toLowerCase();
  const rows = DATA.crawl.filter((c) => {
    if (crawlFilter === "ok" && c.scored_from !== "crawl") return false;
    if (crawlFilter === "failed" && c.scored_from === "crawl") return false;
    if (crawlFilter === "rose" && !(c.score_delta > 0)) return false;
    if (crawlFilter === "dropped" && !(c.score_delta < 0)) return false;
    if (crawlFilter === "unchanged" && c.score_delta !== 0) return false;
    if (q && !(`${c.url} ${c.title} ${c.content_reason} ${c.content_evidence}`.toLowerCase().includes(q))) return false;
    return true;
  });

  const tbody = document.getElementById("crawl-tbody");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--ink-3);padding:24px;">No crawl records match.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows.map((c) => {
    const isExp = crawlExpanded.has(c.url);
    const uEsc = esc(c.url).replace(/'/g, "\\'");
    const p1 = Math.max(2, Math.min(98, c.url_score));
    const p2 = Math.max(2, Math.min(98, c.final_score));
    const left = Math.min(p1, p2);
    const width = Math.abs(p2 - p1);
    const dCls = c.score_delta > 0 ? "rel" : c.score_delta < 0 ? "irr" : "";
    let html = `
      <tr class="clickable ${isExp ? "expanded" : ""}" onclick="toggleCrawlExpand('${uEsc}')">
        <td class="url-cell">
          <div style="font-weight:600;color:var(--ink);">${esc(c.url)}</div>
          <div class="subtle" style="font-family:var(--sans);">${esc(c.title || "(no title)")}</div>
        </td>
        <td>
          <span class="pill ${c.scored_from === "crawl" ? "rel" : "irr"}">${esc(c.crawl_status)}</span>
          <div class="subtle" style="margin-top:2px;">${esc(c.source_log)}</div>
        </td>
        <td>
          <div class="shift-track" title="URL score ${c.url_score} → Final ${c.final_score}">
            <div class="shift-line" style="left:${left}%; width:${width}%;"></div>
            <div class="shift-dot old" style="left:${p1}%;"></div>
            <div class="shift-dot new ${bandCls(c.final_band)}" style="left:${p2}%;"></div>
          </div>
          <div class="subtle num" style="margin-top:3px;">${c.url_score} (${c.url_band}) → <strong>${c.final_score}</strong> (${c.final_band})</div>
        </td>
        <td style="text-align:right;" class="num"><span class="pill ${dCls}">${c.score_delta > 0 ? "+" : ""}${c.score_delta}</span></td>
        <td style="text-align:right;" class="num">${fmt(c.sampled_count)}</td>
        <td class="reason-cell">${esc(c.content_reason || c.url_reason)}</td>
      </tr>`;

    if (isExp) {
      const chips = (c.content_evidence || "").split(";").filter(Boolean).map((t) => `<span class="tag-chip">${esc(t.trim())}</span>`).join("");
      const cacheHtml = c.cache ? `
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;font-size:12px;">
          <div><strong>HTTP:</strong> ${esc(c.cache.http_status || "—")} · <strong>Robots:</strong> ${esc(c.cache.robots_status || "—")}</div>
          <div><strong>Words:</strong> ${fmt(c.cache.word_count || 0)} · <strong>Fetched:</strong> ${esc((c.cache.fetched_at || "").slice(0,10))}</div>
          ${c.cache.failure_reason ? `<div><strong>Failure:</strong> ${esc(c.cache.failure_reason)}</div>` : ""}
        </div>
        ${c.cache.meta_description ? `<div><strong>Meta description:</strong> <span class="muted">${esc(c.cache.meta_description)}</span></div>` : ""}
        ${c.cache.headings && c.cache.headings.length ? `<div><strong>Headings:</strong> ${c.cache.headings.map((h) => `<span class="tag-chip">${esc(h)}</span>`).join("")}</div>` : ""}
        ${c.cache.text_excerpt ? `<div><strong>Cached excerpt:</strong><div class="excerpt">${esc(c.cache.text_excerpt)}</div></div>` : ""}
      ` : `<div class="subtle">No cached page body stored for this URL.</div>`;
      html += `
        <tr class="expanded">
          <td colspan="6" style="padding:12px 16px;">
            <div class="detail-box stack" style="gap:8px;">
              <div><strong>URL reason:</strong> <span class="muted">${esc(c.url_reason)}</span></div>
              ${chips ? `<div><strong>Evidence signals:</strong> ${chips}</div>` : ""}
              ${cacheHtml}
            </div>
          </td>
        </tr>`;
    }
    return html;
  }).join("");
}

document.querySelectorAll("#crawl-filter button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#crawl-filter button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); crawlFilter = b.dataset.val; renderCrawl();
}));
document.getElementById("crawl-search").addEventListener("input", renderCrawl);

// ---- Tab 4: Evaluation & Blind Review ----
function renderEval() {
  const labels = ["relevant", "uncertain", "irrelevant"];
  const m = { relevant: { relevant: 0, uncertain: 0, irrelevant: 0 }, uncertain: { relevant: 0, uncertain: 0, irrelevant: 0 }, irrelevant: { relevant: 0, uncertain: 0, irrelevant: 0 } };
  let total = 0, revUnc = 0, modUnc = 0, abstainClear = 0, clearTotal = 0;

  for (const r of DATA.review) {
    const w = cmWeight === "req" ? r.sampled_count : 1;
    m[r.human_label][r.predicted_band] += w;
    total += w;
    if (r.human_label === "uncertain") revUnc += w;
    if (r.predicted_band === "uncertain") modUnc += w;
    if (r.human_label !== "uncertain") {
      clearTotal += w;
      if (r.predicted_band === "uncertain") abstainClear += w;
    }
  }

  const tp = m.relevant.relevant;
  const fp = m.irrelevant.relevant;
  const fnNoAbs = m.relevant.irrelevant;
  const fnAll = m.relevant.irrelevant + m.relevant.uncertain;
  const prec = tp / Math.max(1, tp + fp);
  const recNoAbs = tp / Math.max(1, tp + fnNoAbs);
  const recAll = tp / Math.max(1, tp + fnAll);

  const cellBg = (row, col, val) => {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    const ratio = val / Math.max(1, total);
    if (row === col) {
      return isDark
        ? `rgba(52,211,153,${(0.10 + ratio * 0.38).toFixed(2)})`
        : `rgba(15,118,110,${(0.08 + ratio * 0.45).toFixed(2)})`;
    }
    if (val <= 0) return "transparent";
    return isDark
      ? `rgba(248,113,113,${(0.08 + ratio * 0.35).toFixed(2)})`
      : `rgba(185,28,28,${(0.04 + ratio * 0.35).toFixed(2)})`;
  };

  document.getElementById("cm-container").innerHTML = `
    <table class="cm-grid">
      <thead>
        <tr>
          <th style="text-align:left;">Review \\ Pred</th>
          <th>Relevant</th>
          <th>Uncertain</th>
          <th>Irrelevant</th>
        </tr>
      </thead>
      <tbody>
        ${labels.map((rl) => `
          <tr>
            <th style="text-align:left; text-transform:capitalize;">${rl}</th>
            ${labels.map((pl) => {
              const v = m[rl][pl];
              return `<td style="background:${cellBg(rl, pl, v)};">
                <div class="cm-cell-val">${fmt(v)}</div>
                <div class="cm-cell-sub">${((v / Math.max(1, total)) * 100).toFixed(1)}%</div>
              </td>`;
            }).join("")}
          </tr>`).join("")}
      </tbody>
    </table>`;

  const metricBox = (lbl, val, sub, cls = "") => `
    <div style="display:flex;justify-content:space-between;align-items:baseline;padding:8px 12px;border:1px solid var(--border);border-radius:8px;background:var(--surface-2);">
      <div>
        <div style="font-size:12.5px;font-weight:600;">${lbl}</div>
        <div class="subtle">${sub}</div>
      </div>
      <div style="font-size:20px;font-weight:700;" class="num ${cls}">${val}</div>
    </div>`;

  document.getElementById("eval-metrics").innerHTML =
    metricBox("Precision (pred = relevant)", `${(prec * 100).toFixed(1)}%`, `${fmt(tp)} / ${fmt(tp + fp)}`, "rel") +
    metricBox("Recall (excl. abstentions)", `${(recNoAbs * 100).toFixed(1)}%`, `${fmt(tp)} / ${fmt(tp + fnNoAbs)}`) +
    metricBox("Recall (abstentions = miss)", `${(recAll * 100).toFixed(1)}%`, `${fmt(tp)} / ${fmt(tp + fnAll)}`) +
    metricBox("Model abstention rate", `${((abstainClear / Math.max(1, clearTotal)) * 100).toFixed(1)}%`, `${fmt(abstainClear)} / ${fmt(clearTotal)} clearly labeled`) +
    metricBox("Left uncertain (reviewer / model)", `${((revUnc / total) * 100).toFixed(1)}% / ${((modUnc / total) * 100).toFixed(1)}%`, `${fmt(revUnc)} / ${fmt(modUnc)} of ${fmt(total)}`);

  const q = document.getElementById("eval-search").value.trim().toLowerCase();
  const rows = DATA.review.filter((r) => {
    const dis = r.human_label !== r.predicted_band;
    if (evalFilter === "disagree" && !dis) return false;
    if (evalFilter === "agree" && dis) return false;
    if (q && !(`${r.url} ${r.explanation} ${r.fetched_title}`.toLowerCase().includes(q))) return false;
    return true;
  });

  document.getElementById("eval-tbody").innerHTML = rows.length ? rows.map((r) => `
    <tr>
      <td class="url-cell">
        <div style="font-weight:600;color:var(--ink);">${esc(r.url)}</div>
        ${r.fetched_title ? `<div class="subtle" style="font-family:var(--sans);">${esc(r.fetched_title)}</div>` : ""}
      </td>
      <td style="text-align:right;" class="num">${fmt(r.sampled_count)}</td>
      <td><span class="pill ${bandCls(r.human_label)}">${esc(r.human_label)}</span></td>
      <td><span class="pill ${bandCls(r.predicted_band)}">${esc(r.predicted_band)} (${r.final_score})</span></td>
      <td><span class="pill">${esc(r.evidence_source)}</span></td>
      <td class="reason-cell">${esc(r.explanation)}</td>
    </tr>`).join("") : `<tr><td colspan="6" style="text-align:center;color:var(--ink-3);padding:24px;">No rows match.</td></tr>`;
}

document.querySelectorAll("#cm-weight-toggle button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#cm-weight-toggle button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); cmWeight = b.dataset.w; renderEval();
}));
document.querySelectorAll("#eval-filter button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#eval-filter button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); evalFilter = b.dataset.val; renderEval();
}));
document.getElementById("eval-search").addEventListener("input", renderEval);

document.querySelectorAll("#review-mode-toggle button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#review-mode-toggle button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  const isBlind = b.dataset.mode === "blind";
  document.getElementById("review-eval-pane").style.display = isBlind ? "none" : "flex";
  document.getElementById("review-blind-pane").style.display = isBlind ? "block" : "none";
  if (isBlind) renderBlind();
}));

// ---- Blind Labeling ----
function renderBlind() {
  const total = DATA.review.length;
  const done = Object.keys(blindLabels).length;
  document.getElementById("blind-progress-text").textContent = `${done} / ${total} labeled`;
  document.getElementById("blind-index-text").textContent = `Item ${blindIdx + 1} of ${total}`;
  document.getElementById("blind-progress-bar").style.width = `${(done / total) * 100}%`;

  const r = DATA.review[blindIdx];
  const saved = blindLabels[r.url];
  const title = (r.cache && r.cache.title) || r.fetched_title || "";
  const bodyHtml = r.cache && r.cache.text_excerpt
    ? `<div class="excerpt">${esc(r.cache.text_excerpt)}</div>`
    : `<div class="subtle">No cached page content — judge from the URL path alone (or mark <em>uncertain</em>).</div>`;

  document.getElementById("blind-card-body").innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap;">
      <div class="mono" style="font-size:13px;font-weight:700;word-break:break-all;">${esc(r.url)}</div>
      ${saved ? `<span class="pill ${bandCls(saved.label)}">Saved: ${esc(saved.label)}</span>` : `<span class="pill">Unlabeled</span>`}
    </div>
    ${title ? `<div style="font-weight:600;color:var(--ink);">${esc(title)}</div>` : ""}
    ${r.cache && r.cache.meta_description ? `<div class="muted" style="font-size:12.5px;">${esc(r.cache.meta_description)}</div>` : ""}
    ${bodyHtml}`;
  document.getElementById("blind-note").value = saved ? saved.note || "" : "";
  document.getElementById("blind-prev").disabled = blindIdx === 0;
  document.getElementById("blind-next").disabled = blindIdx === total - 1;
}

function saveBlindLabel(label) {
  const r = DATA.review[blindIdx];
  const note = document.getElementById("blind-note").value.trim();
  blindLabels[r.url] = { label, note, ts: new Date().toISOString() };
  try { localStorage.setItem(BLIND_KEY, JSON.stringify(blindLabels)); } catch {}
  if (blindIdx < DATA.review.length - 1) blindIdx++;
  renderBlind();
}

document.getElementById("blind-prev").addEventListener("click", () => { if (blindIdx > 0) { blindIdx--; renderBlind(); } });
document.getElementById("blind-next").addEventListener("click", () => { if (blindIdx < DATA.review.length - 1) { blindIdx++; renderBlind(); } });
document.getElementById("blind-jump-unlabeled").addEventListener("click", () => {
  const next = DATA.review.findIndex((r, i) => i >= blindIdx && !blindLabels[r.url]);
  const any = next >= 0 ? next : DATA.review.findIndex((r) => !blindLabels[r.url]);
  if (any >= 0) { blindIdx = any; renderBlind(); }
});
document.getElementById("btn-blind-reset").addEventListener("click", () => {
  if (!confirm("Clear all locally saved blind labels?")) return;
  blindLabels = {};
  try { localStorage.removeItem(BLIND_KEY); } catch {}
  renderBlind();
});
document.getElementById("btn-blind-export").addEventListener("click", () => {
  const csvEsc = (v) => {
    const s = String(v ?? "");
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const header = ["source_log","url","sampled_count","stratum","final_score","predicted_band","scored_from","crawl_status","fetched_title","human_label","evidence_source","explanation","reviewer"];
  const lines = [header.join(",")];
  for (const r of DATA.review) {
    const saved = blindLabels[r.url];
    const lbl = saved ? saved.label : "";
    const note = saved ? saved.note : "";
    lines.push([r.source_log, r.url, r.sampled_count, r.stratum, r.final_score, r.predicted_band, r.scored_from, r.crawl_status, r.fetched_title, lbl, r.evidence_source, note, "Human (blind UI)"].map(csvEsc).join(","));
  }
  downloadText("review_human_blind.csv", lines.join("\n"));
});

// ---- Tab 5: URL Explorer ----
const SRC_NAMES = ["url", "crawl", "crawl_failed"];
function applyExplorerFilters() {
  const q = document.getElementById("exp-search").value.trim().toLowerCase();
  const logF = document.getElementById("exp-log").value;
  const bandF = document.getElementById("exp-band").value;
  const srcF = document.getElementById("exp-src").value;
  const sortF = document.getElementById("exp-sort").value;

  const out = [];
  for (const row of DATA.urls) {
    const [u, s, logId, srcId, w, mt, rid] = row;
    if (logF === "match" && logId !== 0) continue;
    if (logF === "miss" && logId !== 1) continue;
    if (bandF !== "all" && bandOf(s) !== bandF) continue;
    if (srcF !== "all" && SRC_NAMES[srcId] !== srcF) continue;
    if (q) {
      const reason = DATA.reasons[rid];
      if (!u.toLowerCase().includes(q) && !mt.toLowerCase().includes(q) && !reason.toLowerCase().includes(q)) continue;
    }
    out.push(row);
  }

  if (sortF === "w_desc") out.sort((a, b) => b[4] - a[4] || b[1] - a[1]);
  else if (sortF === "s_desc") out.sort((a, b) => b[1] - a[1] || b[4] - a[4]);
  else if (sortF === "s_asc") out.sort((a, b) => a[1] - b[1] || b[4] - a[4]);
  else if (sortF === "u_asc") out.sort((a, b) => a[0].localeCompare(b[0]));

  expFiltered = out;
  expPage = 0;
  renderExplorerPage();
}

function renderExplorerPage() {
  const total = expFiltered.length;
  const pages = Math.max(1, Math.ceil(total / EXP_PAGE_SIZE));
  const start = expPage * EXP_PAGE_SIZE;
  const slice = expFiltered.slice(start, start + EXP_PAGE_SIZE);

  document.getElementById("exp-count-pill").textContent = `${fmt(total)} rows`;
  document.getElementById("exp-page-info").textContent = total
    ? `Showing ${fmt(start + 1)}–${fmt(Math.min(start + EXP_PAGE_SIZE, total))} of ${fmt(total)} (page ${expPage + 1}/${pages})`
    : "No matching URLs";
  document.getElementById("exp-prev").disabled = expPage <= 0;
  document.getElementById("exp-next").disabled = expPage >= pages - 1;

  document.getElementById("exp-tbody").innerHTML = slice.length ? slice.map(([u, s, logId, srcId, w, mt, rid]) => `
    <tr>
      <td><span class="pill ${logId === 0 ? "acc" : ""}">${logId === 0 ? "match" : "miss"}</span></td>
      <td class="url-cell">${esc(u)}</td>
      <td style="text-align:right;" class="num"><span class="pill ${bandCls(bandOf(s))}">${s}</span></td>
      <td style="text-align:right;" class="num">${fmt(w)}</td>
      <td><span class="pill">${SRC_NAMES[srcId]}</span></td>
      <td class="url-cell" style="font-size:11.5px;color:var(--ink-2);">${mt ? esc(mt) : "—"}</td>
      <td class="reason-cell">${esc(DATA.reasons[rid])}</td>
    </tr>`).join("") : `<tr><td colspan="7" style="text-align:center;color:var(--ink-3);padding:24px;">No URLs match your search.</td></tr>`;
}

function jumpExplorer(logVal, bandVal) {
  document.getElementById("exp-log").value = logVal;
  document.getElementById("exp-band").value = bandVal;
  document.getElementById("exp-src").value = "all";
  document.getElementById("exp-search").value = "";
  applyExplorerFilters();
  switchTab("explorer");
}

let expTimer = null;
document.getElementById("exp-search").addEventListener("input", () => {
  clearTimeout(expTimer);
  expTimer = setTimeout(applyExplorerFilters, 160);
});
["exp-log", "exp-band", "exp-src", "exp-sort"].forEach((id) => {
  document.getElementById(id).addEventListener("change", applyExplorerFilters);
});
document.getElementById("exp-prev").addEventListener("click", () => { if (expPage > 0) { expPage--; renderExplorerPage(); } });
document.getElementById("exp-next").addEventListener("click", () => {
  if ((expPage + 1) * EXP_PAGE_SIZE < expFiltered.length) { expPage++; renderExplorerPage(); }
});

function downloadText(filename, text) {
  const blob = new Blob([text], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 200);
}

// ---- Floating tooltip helper ----
const tipEl = document.getElementById("svg-tip");
function showTip(evt, html) {
  tipEl.innerHTML = html;
  tipEl.classList.add("show");
  const x = Math.min(window.innerWidth - tipEl.offsetWidth - 12, evt.clientX + 14);
  const y = Math.min(window.innerHeight - tipEl.offsetHeight - 12, evt.clientY + 14);
  tipEl.style.left = Math.max(8, x) + "px";
  tipEl.style.top = Math.max(8, y) + "px";
}
function hideTip() { tipEl.classList.remove("show"); }

// ---- Tab: Analytics ----
let domLogMode = "match";

function jumpDomain(logVal, domain, bandVal = "all") {
  document.getElementById("exp-log").value = logVal;
  document.getElementById("exp-band").value = bandVal;
  document.getElementById("exp-src").value = "all";
  document.getElementById("exp-search").value = domain;
  applyExplorerFilters();
  switchTab("explorer");
}

function jumpCrawlUrl(url) {
  crawlFilter = "all";
  document.querySelectorAll("#crawl-filter button").forEach((b) => b.classList.toggle("active", b.dataset.val === "all"));
  document.getElementById("crawl-search").value = url;
  crawlExpanded.add(url);
  renderCrawl();
  switchTab("crawl");
}

function renderDonut(containerId, slices, centerLabel, centerSub) {
  const total = slices.reduce((a, s) => a + s.value, 0) || 1;
  const R = 52, C = 2 * Math.PI * R, cx = 70, cy = 70;
  let offset = 0;
  const arcs = slices.filter((s) => s.value > 0).map((s) => {
    const frac = s.value / total;
    const len = frac * C;
    const seg = `<circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="${s.color}" stroke-width="20"
      stroke-dasharray="${len.toFixed(2)} ${(C - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}"
      transform="rotate(-90 ${cx} ${cy})" class="svg-interactive"
      onmousemove="showTip(event, '<strong>${esc(s.label)}</strong><br>${fmt(s.value)} (${(frac*100).toFixed(1)}%)')"
      onmouseleave="hideTip()"/>`;
    offset += len;
    return seg;
  }).join("");

  const legend = slices.map((s) => {
    const pct = ((s.value / total) * 100).toFixed(1);
    return `<div class="donut-leg-row">
      <div class="donut-leg-left"><span class="donut-swatch" style="background:${s.color};"></span><span>${esc(s.label)}</span></div>
      <div class="num"><strong>${fmt(s.value)}</strong> <span class="subtle">(${pct}%)</span></div>
    </div>`;
  }).join("");

  document.getElementById(containerId).innerHTML = `
    <svg width="140" height="140" viewBox="0 0 140 140" style="flex-shrink:0;">
      <circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="var(--bg)" stroke-width="20"/>
      ${arcs}
      <text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="18" font-weight="700" fill="var(--ink)">${esc(centerLabel)}</text>
      <text x="${cx}" y="${cy + 14}" text-anchor="middle" font-size="10.5" fill="var(--ink-3)">${esc(centerSub)}</text>
    </svg>
    <div class="donut-legend">${legend}</div>`;
}

function renderDomTopChart() {
  const rows = domLogMode === "match" ? DATA.analytics.top_match_domains : DATA.analytics.top_miss_domains;
  const maxReq = Math.max(...rows.map((r) => r.reqs), 1);
  document.getElementById("dom-top-chart").innerHTML = rows.map((r) => {
    const scale = (r.reqs / maxReq) * 100;
    const pRel = (r.rel / r.reqs) * scale;
    const pUnc = (r.unc / r.reqs) * scale;
    const pIrr = (r.irr / r.reqs) * scale;
    const dEsc = esc(r.d).replace(/'/g, "\\'");
    const tip = `<strong>${esc(r.d)}</strong><br>${fmt(r.reqs)} reqs (${fmt(r.urls)} URLs)<br>Rel: ${fmt(r.rel)} · Unc: ${fmt(r.unc)} · Irr: ${fmt(r.irr)}`;
    return `
      <div class="hbar-row" onclick="jumpDomain('${domLogMode}','${dEsc}')" onmousemove="showTip(event, '${tip.replace(/'/g, "\\'")}')" onmouseleave="hideTip()">
        <div class="hbar-label">${esc(r.d)}</div>
        <div class="hbar-track">
          <div style="width:${pRel.toFixed(2)}%;background:var(--rel);"></div>
          <div style="width:${pUnc.toFixed(2)}%;background:var(--unc);"></div>
          <div style="width:${pIrr.toFixed(2)}%;background:var(--irr);"></div>
        </div>
        <div class="hbar-val">${fmt(r.reqs)}</div>
      </div>`;
  }).join("");
}

function renderCandImpact() {
  const renderList = (action, title, barLabel) => {
    const items = DATA.recommendations.filter((r) => r.action === action).sort((a, b) => b.sampled_count - a.sampled_count);
    const maxV = Math.max(...items.map((x) => x.sampled_count), 1);
    const colorOf = (dec) => dec === "retain" ? "var(--rel)" : dec === "hold" ? "var(--unc)" : "var(--irr)";
    return `
      <div>
        <h3 style="margin-bottom:8px;">${esc(title)} (${items.length})</h3>
        <div class="hbar-list">
          ${items.map((r) => {
            const dec = decisions[r.target];
            const pct = (r.sampled_count / maxV) * 100;
            const shortT = r.target.length > 34 ? r.target.slice(0, 32) + "…" : r.target;
            const tip = `<strong>${esc(r.target)}</strong><br>${barLabel}: ${fmt(r.sampled_count)} reqs (${r.url_count} URLs)<br>Decision: <strong>${dec}</strong> · Score: ${r.score}`;
            return `
              <div class="hbar-row" style="grid-template-columns:minmax(130px,200px) 1fr 56px;"
                   onclick="switchTab('recs')" onmousemove="showTip(event, '${tip.replace(/'/g, "\\'")}')" onmouseleave="hideTip()">
                <div class="hbar-label" title="${esc(r.target)}">${esc(shortT)}</div>
                <div class="hbar-track"><div style="width:${pct.toFixed(2)}%;background:${colorOf(dec)};"></div></div>
                <div class="hbar-val">${fmt(r.sampled_count)}</div>
              </div>`;
          }).join("")}
        </div>
      </div>`;
  };
  document.getElementById("cand-impact-charts").innerHTML =
    renderList("remove", "Proposed Removals", "Cut") +
    renderList("add", "Proposed Additions", "Add");
}

function renderAnalytics() {
  const a = DATA.analytics;
  const okCrawl = DATA.crawl.filter((c) => c.scored_from === "crawl");
  const kpis = [
    { label: "Unique Domains (Match / Miss)", value: `${fmt(a.unique_match_domains)} / ${fmt(a.unique_miss_domains)}`, meta: "Distinct hostnames across logs" },
    { label: "Match Traffic (Sampled Reqs)", value: fmt(a.lorenz_match.total_reqs), meta: `Top 10% URLs = ${a.lorenz_match.top_10}% of volume` },
    { label: "Miss Traffic (Sampled Reqs)", value: fmt(a.lorenz_miss.total_reqs), meta: `Top 10% URLs = ${a.lorenz_miss.top_10}% of volume` },
    { label: "Irrelevant Match Reqs", value: fmt(DATA.meta.match_band_reqs.irrelevant || 0), meta: `${(((DATA.meta.match_band_reqs.irrelevant || 0) / Math.max(1, a.lorenz_match.total_reqs)) * 100).toFixed(1)}% of matched requests`, cls: "irr" },
  ];
  document.getElementById("analytics-kpis").innerHTML = kpis.map((k) => `
    <div class="card">
      <div class="kpi-label">${esc(k.label)}</div>
      <div class="kpi-value ${k.cls || ""}" style="font-size:22px;">${esc(k.value)}</div>
      <div class="kpi-meta">${esc(k.meta)}</div>
    </div>`).join("");

  renderDomTopChart();

  // Waste leaderboard
  const maxWaste = Math.max(...a.top_waste_domains.map((x) => x.irr), 1);
  document.getElementById("dom-waste-chart").innerHTML = a.top_waste_domains.map((r) => {
    const dEsc = esc(r.d).replace(/'/g, "\\'");
    const tip = `<strong>${esc(r.d)}</strong><br>Irrelevant: ${fmt(r.irr)} / ${fmt(r.reqs)} reqs (${((r.irr/r.reqs)*100).toFixed(0)}%)`;
    return `
      <div class="hbar-row" onclick="jumpDomain('match','${dEsc}','irrelevant')" onmousemove="showTip(event, '${tip.replace(/'/g, "\\'")}')" onmouseleave="hideTip()">
        <div class="hbar-label">${esc(r.d)}</div>
        <div class="hbar-track"><div style="width:${((r.irr / maxWaste) * 100).toFixed(2)}%;background:var(--irr);"></div></div>
        <div class="hbar-val" style="color:var(--irr);">${fmt(r.irr)}</div>
      </div>`;
  }).join("");

  // Opportunity leaderboard
  const maxOpp = Math.max(...a.top_opp_domains.map((x) => x.rel), 1);
  document.getElementById("dom-opp-chart").innerHTML = a.top_opp_domains.map((r) => {
    const dEsc = esc(r.d).replace(/'/g, "\\'");
    const tip = `<strong>${esc(r.d)}</strong><br>Relevant missed: ${fmt(r.rel)} reqs (${r.urls} URLs total)`;
    return `
      <div class="hbar-row" onclick="jumpDomain('miss','${dEsc}','relevant')" onmousemove="showTip(event, '${tip.replace(/'/g, "\\'")}')" onmouseleave="hideTip()">
        <div class="hbar-label">${esc(r.d)}</div>
        <div class="hbar-track"><div style="width:${((r.rel / maxOpp) * 100).toFixed(2)}%;background:var(--rel);"></div></div>
        <div class="hbar-val" style="color:var(--rel);">${fmt(r.rel)}</div>
      </div>`;
  }).join("");

  // Crawl scatter plot (URL score vs final score)
  const SW = 460, SH = 290, pL = 42, pR = 16, pT = 16, pB = 34;
  const pw = SW - pL - pR, ph = SH - pT - pB;
  const sx = (v) => pL + (v / 100) * pw;
  const sy = (v) => pT + ph - (v / 100) * ph;
  const maxR = Math.max(...okCrawl.map((c) => c.sampled_count), 1);
  const dots = okCrawl.map((c) => {
    const r = 4.5 + Math.sqrt(c.sampled_count / maxR) * 8.5;
    const col = c.final_band === "relevant" ? "var(--rel)" : c.final_band === "irrelevant" ? "var(--irr)" : "var(--unc)";
    const uEsc = esc(c.url).replace(/'/g, "\\'");
    const tip = `<strong>${esc(c.url.length > 52 ? c.url.slice(0,50) + "…" : c.url)}</strong><br>URL: ${c.url_score} → Final: <strong>${c.final_score}</strong> (${c.score_delta > 0 ? "+" : ""}${c.score_delta})<br>${fmt(c.sampled_count)} reqs · ${esc(c.source_log)}`;
    return `<circle cx="${sx(c.url_score).toFixed(1)}" cy="${sy(c.final_score).toFixed(1)}" r="${r.toFixed(1)}"
      fill="${col}" fill-opacity="0.78" stroke="var(--surface)" stroke-width="1.2" class="svg-interactive"
      onclick="jumpCrawlUrl('${uEsc}')"
      onmousemove="showTip(event, '${tip.replace(/'/g, "\\'")}')" onmouseleave="hideTip()"/>`;
  }).join("");
  const gridTicks = [0, 20, 40, 60, 70, 80, 100].map((v) => `
    <line x1="${sx(v)}" y1="${pT}" x2="${sx(v)}" y2="${pT + ph}" stroke="var(--border)" stroke-width="${v===40||v===70?'1.1':'0.6'}" stroke-dasharray="${v===40||v===70?'3,3':''}"/>
    <line x1="${pL}" y1="${sy(v)}" x2="${pL + pw}" y2="${sy(v)}" stroke="var(--border)" stroke-width="${v===40||v===70?'1.1':'0.6'}" stroke-dasharray="${v===40||v===70?'3,3':''}"/>
    <text x="${sx(v)}" y="${SH - 16}" text-anchor="middle" font-size="9.5" fill="var(--hist-text)">${v}</text>
    <text x="${pL - 6}" y="${sy(v) + 3}" text-anchor="end" font-size="9.5" fill="var(--hist-text)">${v}</text>`).join("");
  document.getElementById("crawl-scatter-svg").innerHTML = `
    <svg viewBox="0 0 ${SW} ${SH}" style="width:100%;height:auto;display:block;">
      ${gridTicks}
      <line x1="${sx(0)}" y1="${sy(0)}" x2="${sx(100)}" y2="${sy(100)}" stroke="var(--ink-3)" stroke-dasharray="4,4" stroke-width="1"/>
      <text x="${sx(84)}" y="${sy(89)}" font-size="9.5" fill="var(--ink-3)">y = x (no change)</text>
      <text x="${pL + pw/2}" y="${SH - 2}" text-anchor="middle" font-size="10" fill="var(--ink-2)">Initial URL Score</text>
      <text x="12" y="${pT + ph/2}" text-anchor="middle" font-size="10" fill="var(--ink-2)" transform="rotate(-90 12 ${pT + ph/2})">Final Score (Content)</text>
      ${dots}
    </svg>`;

  // Lorenz / Pareto curve
  const LW = 460, LH = 250, lpL = 42, lpR = 16, lpT = 14, lpB = 34;
  const lpw = LW - lpL - lpR, lph = LH - lpT - lpB;
  const lx = (p) => lpL + (p / 100) * lpw;
  const ly = (p) => lpT + lph - (p / 100) * lph;
  const poly = (pts) => pts.map(([x, y]) => `${lx(x).toFixed(1)},${ly(y).toFixed(1)}`).join(" ");
  const lGrid = [0, 25, 50, 75, 100].map((v) => `
    <line x1="${lpL}" y1="${ly(v)}" x2="${lpL + lpw}" y2="${ly(v)}" stroke="var(--border)" stroke-width="0.7"/>
    <text x="${lpL - 6}" y="${ly(v) + 3}" text-anchor="end" font-size="9.5" fill="var(--hist-text)">${v}%</text>
    <text x="${lx(v)}" y="${LH - 16}" text-anchor="middle" font-size="9.5" fill="var(--hist-text)">${v}%</text>`).join("");
  document.getElementById("lorenz-svg").innerHTML = `
    <svg viewBox="0 0 ${LW} ${LH}" style="width:100%;height:auto;display:block;">
      ${lGrid}
      <line x1="${lx(0)}" y1="${ly(0)}" x2="${lx(100)}" y2="${ly(100)}" stroke="var(--ink-3)" stroke-dasharray="4,4" stroke-width="1"/>
      <polyline points="${poly(a.lorenz_match.pts)}" fill="none" stroke="var(--hist-match)" stroke-width="2.4"/>
      <polyline points="${poly(a.lorenz_miss.pts)}" fill="none" stroke="var(--hist-miss)" stroke-width="2.2"/>
      ${a.lorenz_match.pts.filter((_, i) => i % 2 === 0).map(([x, y]) => `<circle cx="${lx(x)}" cy="${ly(y)}" r="3.2" fill="var(--hist-match)" class="svg-interactive" onmousemove="showTip(event, '<strong>Match Log</strong><br>Top ${x}% URLs = ${y}% of reqs')" onmouseleave="hideTip()"/>`).join("")}
      ${a.lorenz_miss.pts.filter((_, i) => i % 2 === 0).map(([x, y]) => `<circle cx="${lx(x)}" cy="${ly(y)}" r="3" fill="var(--hist-miss)" class="svg-interactive" onmousemove="showTip(event, '<strong>Miss Log</strong><br>Top ${x}% URLs = ${y}% of reqs')" onmouseleave="hideTip()"/>`).join("")}
      <text x="${lpL + lpw/2}" y="${LH - 2}" text-anchor="middle" font-size="10" fill="var(--ink-2)">Top % of URLs (sorted by volume)</text>
    </svg>
    <div class="legend" style="margin-top:6px;">
      <span><i style="background:var(--hist-match);"></i>Match Log</span>
      <span><i style="background:var(--hist-miss);"></i>Miss Log</span>
      <span><i style="background:var(--ink-3);"></i>Uniform baseline</span>
    </div>`;
  document.getElementById("lorenz-stats").textContent =
    `Match log: top 10% = ${a.lorenz_match.top_10}%, top 20% = ${a.lorenz_match.top_20}%, top 50% = ${a.lorenz_match.top_50}% of requests.  Miss log: top 10% = ${a.lorenz_miss.top_10}%, top 20% = ${a.lorenz_miss.top_20}%, top 50% = ${a.lorenz_miss.top_50}%.`;

  renderCandImpact();

  // Donuts
  const aa = DATA.meta.audit_actions;
  renderDonut("donut-audit", [
    { label: "Review (zero traffic / hold)", value: aa.review || 0, color: "var(--unc)" },
    { label: "Keep (relevant)", value: aa.keep || 0, color: "var(--rel)" },
    { label: "Add (proposed pages)", value: aa.add || 0, color: "var(--accent)" },
    { label: "Remove (proposed cuts)", value: aa.remove || 0, color: "var(--irr)" },
  ], fmt((aa.review || 0) + (aa.keep || 0) + (aa.add || 0) + (aa.remove || 0)), "targets");

  const cs = a.crawl_status_counts;
  const statusPalette = {
    ok: "var(--rel)",
    blocked_robots_unavailable: "var(--irr)",
    blocked_robots_disallow: "var(--unc)",
    blocked_paywall_or_challenge: "#8b5cf6",
    blocked_http: "#ec4899",
    timeout: "var(--hist-miss)",
  };
  const statusSlices = Object.entries(cs).sort((x, y) => y[1] - x[1]).map(([k, v]) => ({
    label: k.replace(/_/g, " "),
    value: v,
    color: statusPalette[k] || "var(--accent)",
  }));
  renderDonut("donut-crawl", statusSlices, String(DATA.crawl.length), "crawls");
}

document.querySelectorAll("#dom-log-toggle button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#dom-log-toggle button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); domLogMode = b.dataset.val; renderDomTopChart();
}));

// ---- Theme toggle ----
const THEME_KEY = "atomic_ads_theme_v1";
const MOON_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
const SUN_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>';

function syncThemeBtn() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const btn = document.getElementById("theme-toggle");
  btn.innerHTML = cur === "dark" ? `${SUN_SVG} Light` : `${MOON_SVG} Night`;
  btn.title = cur === "dark" ? "Switch to light mode" : "Switch to night mode";
}
function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try { localStorage.setItem(THEME_KEY, next); } catch {}
  syncThemeBtn();
  renderEval();
}
document.getElementById("theme-toggle").addEventListener("click", toggleTheme);

// Initial render
syncThemeBtn();
renderOverview();
renderAnalytics();
renderLiveSimBanner();
renderRecs();
renderCrawlSummary();
renderCrawl();
renderEval();
applyExplorerFilters();
</script>
</body>
</html>
"""


def main() -> None:
    payload = build_payload()
    json_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__PAYLOAD__", json_str)
    out_path = ROOT / "dashboard.html"
    out_path.write_text(html, encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes)")
    print(
        f"Embedded: {len(payload['urls'])} URLs, {len(payload['recommendations'])} recommendations, "
        f"{len(payload['crawl'])} crawl comparisons, {len(payload['review'])} review rows, "
        f"{len(payload['affected_urls'])} affected sim URLs"
    )


if __name__ == "__main__":
    main()
