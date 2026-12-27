"""Independent checks for the delivered snapshot. Run from the repository root."""
import csv
from collections import Counter
from pathlib import Path
from statistics import mean


def read(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def band(score):
    return "relevant" if int(score) >= 70 else "irrelevant" if int(score) < 40 else "uncertain"


def prefixes(url):
    parts = url.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts)+1)]


def main():
    targets = {r["target"] for r in read("data/target_list.csv")}
    assert len(targets) == 1000
    scores, weights = {}, {}
    for kind, suffix in [("match", "matches"), ("miss", "misses")]:
        raw = read(f"data/{kind}_log.csv")
        scored = read(f"outputs/scored_{suffix}.csv")
        assert len(raw) == len(scored) == 10000
        for a,b in zip(raw, scored):
            url = a["url"]
            assert url == b["url"] and url not in scores
            hits = [p for p in prefixes(url) if p in targets]
            assert bool(hits) == (kind == "match")
            assert b.get("matched_target") == (hits[-1] if hits else None)
            scores[url], weights[url] = b, int(a["sampled_count"])
        print(kind, Counter(band(r["score"]) for r in scored), mean(int(r["score"]) for r in scored))
    review = read("outputs/review_final_unseen.csv")
    old = {r["url"] for name in ("dev","test") for r in read(f"outputs/review_{name}.csv")}
    assert len(review) == len({r["url"] for r in review} - old) == 90
    for r in review:
        s = scores[r["url"]]
        assert s["score"] == r["final_score"] and band(s["score"]) == r["predicted_band"]
        assert s["scored_from"] == r["scored_from"] and weights[r["url"]] == int(r["sampled_count"])
        assert r["human_label"] in ("relevant","uncertain","irrelevant") and r["explanation"]
        assert r["evidence_source"] == ("page_content" if s["scored_from"] == "crawl" else "url_only")
    print(Counter(r["evidence_source"] for r in review))
    checks = read("outputs/diagnostics/recommendation_review.csv")
    recs = read("outputs/recommendations.csv")
    assert len(checks) == len({r["target"] for r in checks}) == 26
    assert {r["target"] for r in checks if r["decision"]=="retain"} == {r["target"] for r in recs}
    print(Counter(r["decision"] for r in checks))
    for r in checks:
        t = r["target"]
        assert (t in targets) == (r["action"]=="remove")
        urls = [u for u in scores if u == t or u.startswith(t + "/")]
        w = sum(weights[u] for u in urls)
        assert (len(urls),w) == (int(r["url_count"]),int(r["sampled_count"])), t
        assert round(sum(weights[u]*int(scores[u]["score"]) for u in urls)/w) == int(r["score"])
    ok = [r for r in read("outputs/diagnostics/content_rescore_comparison.csv") if r["scored_from"]=="crawl"]
    print(len(ok), "readable", Counter((r["url_band"], r["final_band"]) for r in ok))
    for f in ("crawl_plan","crawl_results","crawl_followup_results"):
        rows = read("outputs/diagnostics/"+f+".csv")
        print(f,len(rows), Counter(r.get("crawl_status",r.get("selected")) for r in rows))
    print("Snapshot checks passed.")


if __name__ == "__main__":
    main()
