"""One writer per Gateway API route. Kubernetes metadata binds each canary to a workflow."""
import json
import math
import os
import re
import signal
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from gate.evidence import assess, read, require

MOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
OWNER = "release.example.org/owner"
DIGEST = "release.example.org/digest"
OWNER_PATH = "/metadata/annotations/release.example.org~1owner"
BASE = "https://kubernetes.default.svc"
START, SAMPLE, FULL = (100, 0), (95, 5), (0, 100)


def log(event, **fields):
    print(json.dumps(dict(event=event, **fields)), flush=True)


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("redirect blocked")


def fetch(url, headers=None, body=None, ca=None):
    req = urllib.request.Request(url, headers=headers or {}, method="PATCH" if body else "GET",
                                 data=json.dumps(body).encode() if body else None)
    ctx = ssl.create_default_context(cafile=ca)
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirects,
                                        urllib.request.HTTPSHandler(context=ctx))
    with client.open(req, timeout=8) as stream:
        data = stream.read(2_000_001)
    require(len(data) <= 2_000_000, "response too large")
    return json.loads(data)


def api(path, patch=None):
    headers = {"Authorization": "Bearer " + (MOUNT / "token").read_text().strip()}
    if patch:
        headers["Content-Type"] = "application/json-patch+json"
    return fetch(BASE + path, headers, patch, str(MOUNT / "ca.crt"))


def plan(route, names, expected, target, owner, next_owner):
    meta = route["metadata"]
    require(meta["annotations"][OWNER] == owner, "route already owned")
    require(not meta.get("deletionTimestamp"), "route terminating")
    rules = route["spec"]["rules"]
    require(len(rules) == 1 and not rules[0].get("filters"), "unexpected route rules")
    refs = rules[0]["backendRefs"]
    require(len(refs) == 2, "unexpected backend count")
    for ref, name, weight in zip(refs, names, expected, strict=True):
        require(ref["name"] == name + "-predictor" and ref.get("weight") == weight,
                "backend name or weight drift")
        require(ref.get("kind", "Service") == "Service" and not ref.get("group") and
                ref.get("namespace", meta["namespace"]) == meta["namespace"] and
                not ref.get("filters") and ref.get("port") == 80, "unexpected backend target")
    ops = [dict(op="test", path="/metadata/resourceVersion", value=meta["resourceVersion"]),
           dict(op="test", path=OWNER_PATH, value=owner),
           dict(op="test", path="/spec/rules/0/backendRefs", value=refs)]
    for index, weight in enumerate(target):
        ops.append(dict(op="replace", path=f"/spec/rules/0/backendRefs/{index}/weight",
                        value=weight))
    ops.append(dict(op="replace", path=OWNER_PATH, value=next_owner))
    return ops


def accepted(route):
    parents = route.get("status", {}).get("parents", [])
    if len(parents) != 1:
        return False
    ready = {x["type"] for x in parents[0]["conditions"]
             if x.get("status") == "True" and x.get("observedGeneration") == route["metadata"]["generation"]}
    return {"Accepted", "ResolvedRefs"} <= ready


def ready(svc, digest):
    meta = svc["metadata"]
    status = svc["status"]
    generation = meta["generation"]
    require(status.get("observedGeneration", generation) == generation, "predictor status stale")
    flags = {x["type"]: x["status"] for x in status["conditions"]
             if x.get("observedGeneration", generation) == generation}
    require(not meta.get("deletionTimestamp") and meta["annotations"][DIGEST] == digest
            and flags.get("Ready") == "True", "unready or mismatched predictor")
    return meta["uid"], meta["generation"]


def observe(host, namespace, candidate, digest):
    selector = f'namespace="{namespace}",service="{candidate}",digest="{digest}"'
    # Freeze one evaluation instant for every query in this window.
    instant = int(time.time())
    def query(expr):
        params = urllib.parse.urlencode({"query": expr, "time": instant})
        result = fetch("https://" + host + "/api/v1/query?" + params, ca="/trust/ca.crt")
        require(result["status"] == "success" and not result.get("warnings")
                and result["data"]["resultType"] == "vector", "metrics query failed")
        [series] = result["data"]["result"]
        ts, value = series["value"]
        value = float(value)
        require(math.isfinite(value) and abs(instant-float(ts)) < 1, "invalid metrics")
        return value
    def delta(extra):
        return query("sum(increase(release_requests_total{" + selector + extra + "}[2m]))")
    count = delta("")
    errors = delta(',outcome="error"')
    latency = query("histogram_quantile(0.95, sum by (le) (rate(release_duration_seconds_bucket{" +
                    selector + "}[2m])))")
    ages = []
    for series in ('release_requests_total{' + selector + ',outcome="ok"}',
                   'release_requests_total{' + selector + ',outcome="error"}',
                   'release_duration_seconds_bucket{' + selector + '}'):
        ages.append(query("max(time() - timestamp(" + series + "))"))
    age = max(ages)
    log("window", requests=count, errors=errors, p95_seconds=latency, age_seconds=age)
    require(count >= 100 and 0 <= errors <= count * .01 and 0 <= latency <= 1.2
            and min(ages) >= 0 and age <= 30 and 0 <= time.time() - instant < 30,
            "canary outside envelope")


def full_windows(value):
    require(value in ("1", "2", "3"), "invalid full-traffic window count")
    return int(value)


def run():
    env = os.environ
    windows = full_windows(env.get("FULL_TRAFFIC_WINDOWS", "1"))
    doc, sha = read("/evidence/replay.json", env["REPLAY_SHA"])
    result = assess(doc, sha)
    log("evidence", **result)
    require(result["decision"] == "pass", "evidence rejected")
    namespace, route_name, owner = env["NAMESPACE"], env["ROUTE"], env["OWNER"]
    names = (env["STABLE"], env["CANDIDATE"])
    for name in [namespace, route_name, owner, *names]:
        require(re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", name), "invalid name")
    require(owner != "idle" and names[0] != names[1], "invalid identity")
    require(re.fullmatch(r"[a-z0-9.-]+(:[0-9]+)?", env["METRICS_HOST"]), "invalid metrics host")
    route_path = f"/apis/gateway.networking.k8s.io/v1/namespaces/{namespace}/httproutes/{route_name}"

    def identity(name, key):
        path = f"/apis/serving.kserve.io/v1beta1/namespaces/{namespace}/inferenceservices/{name}"
        return ready(api(path), doc[key])

    def identities():
        return identity(names[0], "baseline"), identity(names[1], "candidate")

    services = identities()
    original = api(route_path)
    uid = original["metadata"]["uid"]
    require(accepted(original), "route conditions stale")
    def current():
        obj = api(route_path)
        require(obj["metadata"]["uid"] == uid, "route replaced")
        return obj
    def wait_ready(weights, expected_owner):
        for _ in range(18):
            obj = current()
            plan(obj, names, weights, weights, expected_owner, expected_owner)
            if accepted(obj):
                return
            time.sleep(5)
        raise RuntimeError("route controller timeout")

    def verified(weights):
        require(services == identities(), "service drift")
        obj = current()
        plan(obj, names, weights, weights, owner, owner)
        require(accepted(obj), "route no longer accepted")
        return obj

    def monitor(stage, weights, count):
        for index in range(1, count + 1):
            # A new stage gets its own propagation allowance and complete window.
            time.sleep(150 if index == 1 else 125)
            verified(weights)
            log("observing", stage=stage, window=index, windows=count, owner=owner)
            observe(env["METRICS_HOST"], namespace, names[1], doc["candidate"])
        # Fence traffic changes against drift during the last metrics call.
        return verified(weights)

    patch = plan(original, names, START, SAMPLE, "idle", owner)
    log("starting", owner=owner, route_uid=uid)
    try:
        api(route_path, patch)
        wait_ready(SAMPLE, owner)
        log("sampling", owner=owner)
        sampled = monitor("sample", SAMPLE, 2)
        api(route_path, plan(sampled, names, SAMPLE, FULL, owner, owner))
        wait_ready(FULL, owner)
        log("cutover_acknowledged", owner=owner, windows=windows)
        full = monitor("full", FULL, windows)
        api(route_path, plan(full, names, FULL, FULL, owner, "idle"))
        log("promoted", owner=owner)
    except BaseException:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        obj = current()
        if obj["metadata"]["annotations"][OWNER] == owner:
            actual = tuple(x["weight"] for x in obj["spec"]["rules"][0]["backendRefs"])
            require(actual in (SAMPLE, FULL), "unexpected rollback state")
            # A failed candidate must never block recovery. An untrusted stable
            # destination requires human intervention while the lock is held.
            require(identity(names[0], "baseline") == services[0], "rollback target changed")
            api(route_path, plan(obj, names, actual, START, owner, owner))
            log("rollback_requested", owner=owner)
            wait_ready(START, owner)
            require(identity(names[0], "baseline") == services[0], "rollback target changed")
            stable = current()
            require(accepted(stable), "rollback acceptance changed")
            api(route_path, plan(stable, names, START, START, owner, "idle"))
            log("rolled_back", owner=owner)
        else:
            log("no_owned_route", owner=owner)
        raise


def stop(*_):
    raise InterruptedError("termination requested")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    try:
        run()
    except Exception as error:
        log("failed", reason=type(error).__name__)
        sys.exit(1)
