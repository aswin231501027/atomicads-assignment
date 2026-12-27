# Which pages reach homebuyers?

A US homebuilder needs buyers in the next 6 to 18 months. The clearest opportunity is to remove two foreign property sites and test seven individual pages. The score measures topic fit. It cannot establish a visitor's age, location or purchase timeline.

## How the score works

For each URL, the parser separates host, path and slug, normalizes abbreviations and discounts dates, IDs and extensions. Rules start at 50 and use the strongest topic signals. Listings and mortgages carry more weight than decor. Explicit exclusions such as rentals override generic housing words. With no training labels, these rules give buyers a reason they can inspect.

A score of 70 or more needs a positive signal. Below 40 requires exclusion evidence. The middle band reserves weak or conflicting cases for review. These are decision thresholds, not probabilities. The longest slash-delimited prefix identifies the responsible target.

| Log | Relevant | Review | Irrelevant | Mean score |
|---|---|---|---|---|
| 10,000 matches | 8,967 | 702 | 331 | 83.9 |
| 10,000 misses | 32 | 4,868 | 5,100 | 29.8 |

## What the crawl changed

Thin, ambiguous or conflicting URLs, including mixed real estate news, made 5,653 eligible. The original run used robots checks and a descriptive agent. It prioritized 50 by risk and volume, capped at five per domain. A robots redirect fix allowed 21 retries. Across 50 distinct URLs, 34 yielded readable content and 16 kept URL scores after failures, including three challenge screens initially counted as successes.

Titles and headings outweigh descriptions and body mentions. Of 34 initially uncertain URLs, 22 fell below 40, three reached 70 and nine stayed uncertain. Bathroom paint ideas rose from 56 to 90 after the title confirmed a makeover. An industrial campus sale fell from 44 to 10. Mold testing stayed at 66 because a passing paint reference was weak evidence.

## What the 90 reviews show

The AI-assisted review used 79 URLs alone and 11 cached pages. It marked 30 relevant, 45 irrelevant and 15 uncertain. The stratified sample excludes earlier review URLs, but shared evidence and visible predictions limit independence. This is a diagnostic without human ground truth.

| Clear judgments | Precision | Recall | Model abstentions |
|---|---|---|---|
| 75 URLs | 85.2% (23/27) | 76.7% (23/30) | 18 of 75 |
| 2,232 sampled requests | 86.5% | 66.4% | 576 of 2,232 |

Recall counts abstentions as missed positives. Four seasonal decorating guides scored 32 despite the brief including decor. Two stock articles scored 74 because their paths said real estate. High-volume errors hurt weighted recall.

<!-- pagebreak -->

# Which targets should change?

Keep 11 of 26 proposals for buyer approval. Hold nine for more evidence and reject six. The two foreign sites account for 1,009 of the 1,041 sampled requests proposed for removal.

## Where to cut and expand

Remove remax.ca (689 requests) and rightmove.co.uk (320). Canadian province paths and UK locations support the geographic exclusion. Also remove a white elephant gift guide (18) and a Brooklyn renter profile (14). Keep Country Living's real estate section pending more observations. One celebrity retrospective cannot justify dropping the section.

Add seven pages covering mortgage payoff, modern home design, paint, porch styling and three decorating topics. The largest is a design trends article (14 requests). Reject wildlife relocation and town hall renovation. Neither concerns households moving or renovating a home.

| Sampled requests | Current | Proposed | Change |
|---|---|---|---|
| Relevant | 170,697 | 170,771 | +74 |
| Uncertain | 15,885 | 15,773 | -112 |
| Irrelevant | 6,543 | 5,614 | -929 |
| Total matched | 193,125 | 192,158 | -967 |

Replaying both logs against 1,003 targets counts each URL once. The 1-in-10 sample suggests roughly 9,290 fewer irrelevant requests in the observed inventory. This estimate depends on the scorer and does not measure conversions.

## How to run the loop

Aggregate nightly. Score entries by rounded request-weighted mean. Flag removals below 40 with at least 75% irrelevant traffic and zero relevant traffic. Consider pages at 70+, holding conflicting news for verification. Broader additions need a mean of 70+, at least 80% relevant traffic, zero irrelevant traffic and at least two section URLs or three site URLs. Rank by volume times score for adds or times (100 minus score) for cuts.

Weekly, have ad operations check scope and overlap against the original brief. Version changes, cap expansion and test against an unchanged randomized control. Track qualified leads per dollar, relevant reach and audited waste. Roll back if lead efficiency or precision declines.

## Scale, latency and next steps

Assume 100M requests per day (20% matched), 200,000 unique URLs and 28.265% eligibility. With 80% cache hits, 11,306 daily fetches take about 94 minutes at two per second across domains. Respect robots and one request per second per domain. Cache successes and failures for seven days in production. Serve precomputed rules with a sub-5 ms lookup goal.

Budget $95 to $195 monthly for compute ($80 to $150), storage ($10 to $20) and networking ($5 to $25), excluding labor. At 150 KB per page, monthly downloads total 50.9 GB. These costs are planning allowances. Next week, collect blind human labels, separate seasonal design from shopping and benchmark cache hits and latency.

