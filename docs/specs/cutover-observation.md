# Keep the rollback window open at full load

At five percent of traffic, a predictor may stay below a queue saturation threshold. The gateway can accept a full cutover before any complete latency window at the higher load exists. Releasing ownership at that point leaves operators with a manual rollback.

## Decision

Hold the workflow lock through a post-cutover observation stage. Keep the existing two sample windows and add one full-traffic window by default. Let operators increase full-load windows to two or three. Evaluation-only deployments remain read-only.

## Acceptance criteria

- Validate the observation count before the first route write. Helm and the worker both reject zero, fractions, booleans and values above three.
- Begin each stage after current-generation acceptance. Wait 150 seconds for its first full 120-second window and 125 seconds between later windows. Keep the sample and full-load windows separate in logs.
- Before each observation check route UID, owner, backend identities, weights, acceptance and predictor identities. Check again at the end before any new traffic decision.
- On a failed full-load window, roll back only the owned route. Keep the lock through acknowledgment of stable weights. A foreign owner or changed backend must stop mutation.
- Unlock a successful full cutover only after every configured window passes. Budget enough workflow time for rollback and document hard termination.
