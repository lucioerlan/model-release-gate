# Deployment and incident response

## Start in evaluation mode

Use a dedicated namespace with Argo Workflows installed, namespace-scoped workflow permissions, a network policy capable CNI and approved image storage. The workflow uses the executor's projected service account token. Restrict workflow creation, edits and pod execution to trusted operators. Configure API server egress for your cluster's service translation and DNS. The sample CIDR is reserved for documentation.

~~~sh
export NS=model-serving
export IMAGE=registry.example.org/platform/release-gate:0.2.0
docker build -t "$IMAGE" .
docker push "$IMAGE"
python examples/replay.py pass > replay.local.json
kubectl -n "$NS" create configmap approved-replay --from-file=replay.json=replay.local.json
helm upgrade --install answer chart -n "$NS" --set-string image="$IMAGE" \
  --set-string network.apiCidr="$API_SERVER_CIDR"
argo submit -n "$NS" --from workflowtemplate/answer-gate --watch
~~~

Set the image registry, namespace and API CIDR before running the commands. Prefer immutable, content-addressed ConfigMaps for each release. Use sanitized replay data. ConfigMaps are readable by other principals with namespace permissions. Archive the JSON report, digest, workflow UID, policy version and route changes before expiring completed workflows. Workflow logs contain aggregate data.

## Enable promotion under change control

1. Deploy two separate KServe Standard predictors in the same namespace, using the [example](../examples/service.yaml) as a shape reference. Replace the image, name, digest and probe with the reviewed artifacts. Confirm their generated Service names end in `-predictor` and accept HTTP on port 80. Require a private serving network with mesh transport security and block direct client access to the predictors.
2. Create a Gateway API v1 [route](../examples/route.yaml) on a private Gateway that supports weights. Check that it has exactly one parent and a single rule. Suppress competing reconcilers. Both services must be Ready. Confirm the baseline uses 100% of traffic.
3. Expose a trusted, read-only Prometheus proxy over HTTPS. Mount its CA in the configured ConfigMap under `ca.crt`. Adjust the host, namespace selector, pod labels and destination port to match the proxy. Restrict proxy access to the serving namespace and return only authorized time series.
4. Export `release_requests_total` with labels `namespace`, `service`, `digest` and `outcome`. Initialize both `ok` and `error` counters at zero. Export a classic `release_duration_seconds_bucket` histogram with matching identity labels and the `le` dimension. Service means the InferenceService resource name, digest includes the SHA-256 prefix. Use a scrape interval of 15 seconds or less. Validate that a five percent split can supply 100 observations in two minutes. This needs roughly 17 total requests per second before headroom.
5. Install [alerts](../deploy/alerts.yml) after mapping the HTTPRoute owner annotation to a numeric `kube_httproute_release_locked` gauge with your cluster inventory exporter. Set it to 1 whenever the owner differs from idle. Test missing-gauge detection in the platform monitoring stack. Keep the stable deployment warm throughout the observation and rollback periods.
6. Use a new reviewed evidence ConfigMap and set `evidence.configMap`, `evidence.sha256`, `image` pinned by digest and `promotion.enabled=true`. Supply the reviewed overrides to Helm. Submit the workflow once. Reject synthetic evidence at admission. Only the release controller should have permission to instantiate this template.

## Recovery

| Symptom | Action |
| --- | --- |
| Hold or invalid replay | Inspect reason codes, labels, digest and segment size. Keep baseline traffic unchanged. |
| API patch conflict | Read owner, UID, generation, route conditions and weights. Wait for any active owner. |
| Missing monitoring data | Check proxy certificate, labels, scrape age, histogram buckets and error zero initialization. |
| Worker lost, lock stalled or ambiguous PATCH response | Stop other writers and inspect actual Gateway routing and audit events before changing ownership. |
| Full cutover acknowledged | Inspect the observing events for stage `full`. Keep the prior model serving until `promoted` or `rolled_back`. |
| Stable predictor changed | Stop competing reconcilers. Check the original baseline digest, generation and readiness before manually restoring traffic. |

For manual recovery, verify the original stable digest and readiness first. Confirm the writer is gone and record the current route object. Build a JSON Patch with tests for its UID, resourceVersion, owner and ordered backend list. Replace the two weights with 100 and 0, then set the owner to idle in the same transaction. Review the patch with another operator and use `kubectl patch httproute answer --type=json --patch-file=recovery.local.json` in the correct namespace. A rejected test requires a fresh inspection. Verify current-generation acceptance, stable request counters and candidate traffic falling to zero.

The worker attempts rollback during handled failures. Hard termination and loss of API connectivity can prevent cleanup. There is no automatic lock expiry. A successful release leaves the original backend order at 0 and 100. For the next release, prepare a reviewed route update that places the current serving version first at 100 and the next candidate second at zero.

## Timing and capacity

The sample phase waits 275 seconds in total. One full-load window adds 150 seconds. Each additional window adds 125 seconds. Allow for route propagation, metrics queries and predictor checks on top of these waits. The default workflow deadline is 40 minutes with a 330-second pod termination grace period for recovery. The lock alert waits 25 minutes. Hard timeouts and API outages can still leave an owned route.

Both predictors must have enough capacity for the entire request volume during this period. Reserve resources for the overlap and include them in deployment cost estimates. Check the workflow log for `cutover_acknowledged`, the numbered `observing` events and the final release of ownership before scaling down either deployment.
