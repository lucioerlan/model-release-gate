# Model Release Gate

A candidate can improve average accuracy while breaking cases that the current model gets right. This release controller measures both effects, checks the price of the improvement and exposes a small share of live traffic before cutover.

[Decision model](docs/design.md) · [Kubernetes runbook](docs/operations.md) · [Argo WorkflowTemplate](chart/templates/workflow.yaml) · [Failure cases](tests/test_gate.py)

~~~mermaid
flowchart LR
  R[Paired replay] --> Q[Quality and privacy]
  R --> C[Cost and latency]
  Q --> A[Argo decision]
  C --> A
  A -->|Both pass and promotion enabled| G[Guarded rollout]
  G -->|Check identity and readiness| K[KServe predictors]
  G -->|Conditional patch| H[Gateway API HTTPRoute]
  H --> S[Stable]
  H --> N[Candidate]
  G -->|Two windows| P[Prometheus]
  P --> D[Promote or roll back]
  D --> H
~~~

## Reproduce a release decision

Python 3.11 or later is sufficient for the offline path. Each generated case has an expected answer and two recorded outputs. The fixture generator makes no network calls.

~~~sh
python examples/replay.py pass > replay.local.json
python -m gate.evidence replay.local.json
python examples/replay.py regression > regression.local.json
python -m gate.evidence regression.local.json
~~~

The second check should return 1. Only the restricted population loses previously correct answers. Review the upper confidence bound on lost cases alongside the lower bound on candidate accuracy.

| Fixture | Expected decision | Signal |
| --- | --- | --- |
| `pass` | Pass | Both segments and both budgets meet policy |
| `regression` | Hold | Previously correct answers fail in one population |
| `privacy` | Hold | One flagged candidate result |
| `cost` | Hold | Same request mix, more than 5% extra spending |

A malformed replay exits 2. The JSON report includes release fingerprints, a digest of the input bytes, counts, bounds and reason codes. It omits the response text. Run `python -m unittest discover -s tests` to inspect the contracts locally.

## Move from replay to live traffic

The [chart](chart) installs a namespace-scoped workflow template with two parallel checks. The default role can only report workflow task results. An operator must explicitly enable the rollout stage, pin the image and evidence digests and prepare an existing route, two KServe deployments and a trusted metrics endpoint.

The controller changes traffic from 100% stable to 5% candidate. Two complete observation windows must meet traffic, latency and error thresholds before the switch to 100% candidate. An owned rollback uses a conditional patch. A lost worker can leave a live split, so read the [recovery procedure](docs/operations.md) before enabling traffic changes.

This implementation evaluates exact-match decisions such as tool routing and abstention. Privacy flags come from an upstream scorer. Synthetic cases demonstrate the contract and cannot certify a production release.
