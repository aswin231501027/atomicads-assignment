# Contextual targeting feedback loop

Private assignment snapshot for a US homebuilder. Keep the input logs, cached excerpts and review files private. Start with WRITEUP.pdf. WRITEUP.md contains the same text.

## Reproduce offline

Use Python 3.12 or newer from the extracted project root. Tested with Python 3.14. No third-party dependencies, credentials or network access are required for scoring, evaluation or tests.

```sh
python -m unittest discover -s tests
python -m src.pipeline --data-dir data --cache-dir cache --out-dir outputs
python -m src.validate_outputs --data-dir data --out-dir outputs
python -m src.check_snapshot
python -m src.evaluate_review --final outputs/review_final_unseen.csv --show-disagreements
python -m src.cost
```

The three CSV inputs are unchanged. The pipeline uses the supplied cache to replay page evidence and review/recommendation_review.csv to apply recorded editorial decisions. Both are necessary to reproduce the submitted snapshot. The code writes scored_matches.csv, scored_misses.csv and recommendations.csv under outputs. The diagnostics directory includes the audit, crawl comparison, simulation and saved evaluation. A fresh output directory will need the supplied review files for evaluation.

## How to inspect or change decisions

- src/matcher.py uses the longest slash-boundary target. src/url_parser.py and src/url_scorer.py implement feature extraction and thresholds. src/content_scorer.py handles cached evidence and failures.
- src/pipeline.py generates candidates, applies the review and replays both logs. The unedited candidates and reasons occupy the first seven columns of review/recommendation_review.csv. The final three fields give the decision, checked scope and rationale. Retain means keep the proposed action. Hold and reject stay out of the action CSV. Editing a decision and rerunning the pipeline changes the simulation. The ledger is specific to the three input hashes and matching candidate statistics. Other data produces raw proposals requiring new review. No changes are deployed.
- src/check_snapshot.py independently checks the submitted inputs, prefix assignments, review disjointness and all 26 candidate aggregates. Its counts apply to this snapshot only.
- The 90 rows are AI-assisted assessments. The legacy human_label column holds the review label for compatibility. The reviewer column identifies its origin. No human verification is claimed. Earlier dev and test files are AI-labeled development material. Predictions were accessible. The review is neither blind nor representative. Some reviewed pages overlap the candidate audit, so the review evaluates the scorer only.
- For an independent human pass, hide predictions, stratum, source log and existing labels, then use cached content where available. Mark ambiguous evidence uncertain. Run the evaluator on the separate file using --final. The sample builder defaults to a separate blank file.

## Crawl history

The original crawl reports are historical records. The initial 50 selections include 26 robots failures. The follow-up retried 21 after fixing same-site robots redirects. The other five became ineligible after address parsing changed. Their failure records were restored from crawl_results.csv so every original attempt is represented. Three stored Client Challenge responses are treated as blocked during replay. The original stratum names reflect the pre-correction sample. Use content_rescore_comparison.csv for final statuses.

To inspect a new plan without fetching, run `python -m src.crawler --data-dir data --max-total 50 --max-per-domain 5 --plan-only` in a working copy. Omitting --plan-only enables live requests. The crawler uses a descriptive agent, robots checks, domain throttling and persistent success/failure caching. A seven-day refresh policy is a production proposal. The submitted offline snapshot does not expire.

## Cost assumptions

Run src.cost for arithmetic and sensitivity. Treat 100M requests as a daily scenario, since the log period is unspecified. The supplied top URLs are selected separately from matches and misses. Neither their mix nor eligibility rate is a population estimate. Costs assume existing bid infrastructure and exclude labor, paid APIs and model inference. Downloaded page bytes are inbound traffic. Actual network charges depend on the deployment. The earlier optional token estimate omitted output pricing and is excluded because the pipeline uses no LLM at runtime.
