# Decision model and concurrency

## Evidence boundary

One JSON file contains two release fingerprints and at least 200 unique paired cases. See [the generator](../examples/replay.py). Each fingerprint identifies an immutable release manifest covering the model weights, serving image, prompt version and retrieval configuration. A trusted build process must bind that manifest to the matching KServe annotation. The rollout checks the declared identity and has no ability to attest weights loaded in memory.

The evaluator accepts a maximum of 900,000 bytes. It rejects repeated keys, unknown fields, empty references, missing privacy labels and nonpositive timings or costs. Match the SHA-256 of the exact file bytes, including the trailing newline. Restrict evidence publication and digest selection to different principals. A digest supplied alongside arbitrary inputs offers no provenance on its own.

## Paired quality and cost

For each of the standard and restricted segments, require at least 50 items. Count exact matches and losses independently. A loss means an old match and a new miss on the same key. Divide each count by the number of cases in the segment. A corrected baseline error cannot cancel a loss.

For a proportion p from n cases, use Wilson bounds with z = 1.96.

~~~text
center = (p + z² / (2n)) / (1 + z² / n)
width  = z × sqrt(p(1-p)/n + z²/(4n²)) / (1 + z² / n)
~~~

The candidate accuracy lower bound must reach 90%. The loss upper bound must stay at or below 8%. A flagged disclosure blocks the release. The bounds describe individual sampled proportions. They assume independent cases and carry no simultaneous coverage guarantee across segments. Split repeated conversations by source before creating evidence. Track evaluator drift outside this gate.

Cost uses sums of integer microdollars over identical cases. The maximum increase is 5%. The empirical p95 uses the nearest rank on integer microseconds with a 10% increase limit. Neither economic limit adjusts for sampling variance. Rerun unstable benchmarks with a predeclared sample plan.

## Ownership and failure boundaries

Argo executes independent evaluations. A promotion worker rechecks both against the pinned replay. The route owner transitions from idle to workflow UID and back to idle. Each patch tests resourceVersion, owner and both original backend references. The sample and promotion steps reject changes in the KServe resource UIDs or generations. The route must have a single parent reporting Accepted and ResolvedRefs at the current generation.

Kubernetes cannot transact across three separate resources. A deployment can race with the final check. Freeze predictor mutations during a rollout and exclude this route's managed fields from GitOps reconciliation. RBAC scopes patch access to one route. Admission policy must constrain which fields may change and who can submit workflows with the release account.

Promotion retains the workflow lock through the last healthy full-load observation. Rollback retains it until the Gateway acknowledges stable weights and the controller rechecks the original stable predictor. A rollback interrupted before the final unlock can leave a 100% stable route marked as owned. Inspect the live route and writer before releasing it.

Each traffic stage starts observation 150 seconds after route acknowledgement, then waits 125 seconds between checks. Two checks cover sample traffic. The configured one to three checks at full traffic begin a fresh observation period. Each window uses one pinned query timestamp across all measurements. Two-minute queries require at least 100 estimated requests, an error ratio at most 1% and p95 at most 1.2 seconds. The worker checks freshness separately for success counters, error counters and latency buckets. It rejects samples older than 30 seconds and observations taking 30 seconds or more. Missing signals fail closed. A silently missing subset of replicas may go undetected, so monitor scrape coverage separately.

## Final state transitions

The worker validates both predictors, the owner, backend references, route identity and current-generation acceptance before every observation and again before switching traffic or releasing the lock. A failure at either weight can enter recovery. Rollback only requires the original stable predictor to remain ready and unchanged. Candidate outages should allow recovery. A changed stable deployment needs operator review.

The weight patch and the observation window cannot be atomic. Full traffic reaches the candidate throughout the final checks. A low-volume failure can take the entire window to detect. Keep independent fast error alerts and an operator on call for any release with a strict availability budget.
