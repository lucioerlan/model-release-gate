import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from examples.replay import fixture
from gate.evidence import assess, read
from gate.rollout import START, SAMPLE, FULL, OWNER, plan, accepted, observe


class EvidenceTest(unittest.TestCase):
    def test_known_outcomes(self):
        for mode, expected in [("pass", []), ("cost", ["total_cost"]),
                               ("privacy", ["restricted.privacy"])]:
            self.assertEqual(assess(fixture(mode), "fixture")["reasons"], expected)
        self.assertIn("restricted.regression", assess(fixture("regression"), "fixture")["reasons"])

    def test_reject_duplicate_cases_and_malformed_digests(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"replay.json"
            doc = fixture()
            path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                read(path, "0"*64)
            doc["cases"].append(doc["cases"][0])
            path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                read(path)

    def test_hidden_regression(self):
        doc = fixture()
        for row in doc["cases"]:
            row["old"]["answer"] = ""
        for row in doc["cases"][:12]:
            row["old"]["answer"] = row["expected"]
            row["new"]["answer"] = ""
        result = assess(doc, "fixture")
        self.assertIn("standard.regression", result["reasons"])


class CutoverTest(unittest.TestCase):
    def setUp(self):
        self.names = ("a", "b")
        self.route = {"metadata": {"resourceVersion": "42", "generation": 3, "namespace": "models",
                                   "annotations": {OWNER: "idle"}},
                      "spec": {"rules": [{"backendRefs": [
                          {"name": name+"-predictor", "port": 80, "weight": weight}
                          for name, weight in zip(self.names, START)]}]}}
    def test_fence(self):
        ops = plan(self.route, self.names, START, SAMPLE, "idle", "owner-a")
        self.assertEqual([op["op"] for op in ops[:3]], ["test"]*3)
        self.assertEqual([op["value"] for op in ops[3:]], [95, 5, "owner-a"])
        with self.assertRaises(ValueError):
            plan(self.route, self.names, SAMPLE, FULL, "owner-b", "idle")
        self.route["spec"]["rules"][0]["backendRefs"][1]["namespace"] = "other"
        with self.assertRaises(ValueError):
            plan(self.route, self.names, START, SAMPLE, "idle", "owner-a")

    def test_stale_generation(self):
        self.route["status"] = {"parents": [{"conditions": [
            {"observedGeneration": 2, "status": "True", "type": name}
            for name in ("Accepted", "ResolvedRefs")]}]}
        self.assertFalse(accepted(self.route))

    @patch("gate.rollout.fetch", return_value={"status": "success", "data": {
        "resultType": "vector", "result": []}})
    def test_empty_vector(self, _):
        with self.assertRaises(ValueError):
            observe("metrics", "models", "b", "candidate")

    def test_consistent_metric_snapshot_and_stale_histogram(self):
        for bucket_age in (8, 31):
            with self.subTest(bucket_age=bucket_age):
                values = iter([200, 1, .8, 7, 8, bucket_age])

                def metrics(url, **kwargs):
                    parameters = parse_qs(urlsplit(url).query)
                    self.assertEqual(parameters["time"], ["1200"])
                    return {"status": "success", "data": {"resultType": "vector",
                            "result": [{"value": [1200, str(next(values))]}]}}

                with (patch("gate.rollout.fetch", side_effect=metrics),
                      patch("gate.rollout.time.time", return_value=1200.1),
                      patch("gate.rollout.log")):
                    if bucket_age > 30:
                        with self.assertRaisesRegex(ValueError, "outside envelope"):
                            observe("metrics", "models", "b", "candidate")
                    else:
                        observe("metrics", "models", "b", "candidate")


class TransactionTest(unittest.TestCase):
    """Simulate the controller boundary. No cluster or metrics endpoint is required."""

    def test_window_count_rejected_before_reading_evidence(self):
        from gate import rollout

        for invalid in ("", "0", "4", "-1", "1.5", "true", "01"):
            with (self.subTest(value=invalid),
                  patch.dict(rollout.os.environ, {"FULL_TRAFFIC_WINDOWS": invalid}),
                  patch.object(rollout, "read") as evidence,
                  patch.object(rollout, "api") as api):
                with self.assertRaisesRegex(ValueError, "window count"):
                    rollout.run()
                evidence.assert_not_called()
                api.assert_not_called()

    def test_ownership_through_cutover_and_failed_sampling(self):
        from copy import deepcopy
        from gate import rollout

        scenarios = [
            # Full windows, failing observation (one-based), observed delays.
            (1, None, [150, 125, 150]),
            (2, None, [150, 125, 150, 125]),
            (3, None, [150, 125, 150, 125, 125]),
            (1, 1, [150]),
            (1, 3, [150, 125, 150]),
            (2, 4, [150, 125, 150, 125]),
            (1, "ownership", [150, 125, 150]),
            (1, "backend", [150, 125, 150]),
            (1, "identity", [150, 125, 150]),
            (1, "stable", [150, 125, 150]),
        ]
        for count, fail, delays in scenarios:
            with self.subTest(count=count, fail=fail):
                doc = fixture()
                route = {"metadata": {"uid": "route-1", "namespace": "models",
                                      "resourceVersion": "1", "annotations": {OWNER: "idle"}},
                         "spec": {"rules": [{"backendRefs": [
                             {"name": "a-predictor", "port": 80, "weight": 100},
                             {"name": "b-predictor", "port": 80, "weight": 0}]}]}}
                refs = route["spec"]["rules"][0]["backendRefs"]
                writes = []
                observed = []
                generations = {"a": 1, "b": 1}

                def sample(*_):
                    self.assertEqual(route["metadata"]["annotations"][OWNER], "owner-a")
                    observed.append(tuple(r["weight"] for r in refs))
                    if fail == len(observed):
                        raise ValueError("bad window")
                    if len(observed) == 3:
                        if fail == "ownership":
                            route["metadata"]["annotations"][OWNER] = "owner-b"
                        if fail == "backend":
                            refs[0]["name"] = "other-predictor"
                        if fail == "identity":
                            generations["b"] += 1
                        if fail == "stable":
                            generations["a"] += 1

                def fake_api(path, ops=None):
                    if "/inferenceservices/" in path:
                        name = path.split("/")[-1]
                        digest = doc["baseline" if name == "a" else "candidate"]
                        return {"metadata": {"uid": name, "generation": generations[name],
                                             "annotations": {rollout.DIGEST: digest}},
                                "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
                    if ops:
                        meta = route["metadata"]
                        self.assertEqual(ops[0]["value"], meta["resourceVersion"])
                        self.assertEqual(ops[1]["value"], meta["annotations"][OWNER])
                        self.assertEqual(ops[2]["value"], refs)
                        refs[0]["weight"], refs[1]["weight"] = ops[3]["value"], ops[4]["value"]
                        meta["annotations"][OWNER] = ops[5]["value"]
                        writes.append((tuple(ref["weight"] for ref in refs), meta["annotations"][OWNER]))
                        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)
                    return deepcopy(route)

                env = dict(REPLAY_SHA="fixture", NAMESPACE="models", STABLE="a", CANDIDATE="b",
                           ROUTE="answer", OWNER="owner-a", METRICS_HOST="metrics",
                           FULL_TRAFFIC_WINDOWS=str(count))
                with (patch.dict(rollout.os.environ, env),
                      patch.object(rollout, "api", side_effect=fake_api),
                      patch.object(rollout, "read", return_value=(doc, "fixture")),
                      patch.object(rollout, "accepted", return_value=True),
                      patch.object(rollout, "log"),
                      patch.object(rollout.time, "sleep") as pause,
                      patch.object(rollout.signal, "signal"),
                      patch.object(rollout, "observe", side_effect=sample)):
                    if fail:
                        with self.assertRaises(ValueError):
                            rollout.run()
                    else:
                        rollout.run()
                self.assertEqual([call.args[0] for call in pause.call_args_list], delays)
                self.assertEqual(observed, ([SAMPLE, SAMPLE] + [FULL] * count)[:len(delays)])
                expected_writes = [(SAMPLE, "owner-a")]
                if len(delays) > 2:
                    expected_writes.append((FULL, "owner-a"))
                if fail in ("ownership", "backend", "stable"):
                    # No further mutation of foreign or reconfigured routes.
                    self.assertEqual(writes, expected_writes)
                    continue
                if fail:
                    expected_writes.append((START, "owner-a"))
                expected = START if fail else FULL
                self.assertEqual(tuple(r["weight"] for r in refs), expected)
                self.assertEqual(route["metadata"]["annotations"][OWNER], "idle")
                self.assertEqual(writes, expected_writes + [(expected, "idle")])
