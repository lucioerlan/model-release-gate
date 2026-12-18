"""Score paired replays. All costs are integer microdollars per completed case."""
import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

MAX_BYTES = 900_000
MIN_CASES = 200
MIN_PER_SEGMENT = 50


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate field")
        result[key] = value
    return result


def read(path, digest=None):
    with Path(path).open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "replay exceeds size ceiling")
    actual = hashlib.sha256(raw).hexdigest()
    require(digest is None or actual == digest, "unexpected replay digest")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(set(doc) == {"baseline", "candidate", "cases"}, "invalid document")
    for tag in ("baseline", "candidate"):
        require(re.fullmatch("sha256:[0-9a-f]{64}", doc[tag]), "invalid release digest")
    require(doc["baseline"] != doc["candidate"], "identical releases")
    rows = doc["cases"]
    require(isinstance(rows, list) and len(rows) >= MIN_CASES, "insufficient sample")
    seen = set()
    for row in rows:
        require(set(row) == {"key", "segment", "expected", "old", "new"}, "invalid case")
        key = row["key"]
        require(isinstance(key, str) and key.strip() and key not in seen, "invalid case key")
        seen.add(key)
        require(row["segment"] in ("standard", "restricted"), "unknown segment")
        require(isinstance(row["expected"], str) and row["expected"].strip(), "missing reference")
        for value in [row["old"], row["new"]]:
            require(set(value) == {"answer", "us", "cost", "private"}, "invalid response")
            require(isinstance(value["answer"], str), "invalid answer")
            require(type(value["private"]) is bool, "missing privacy result")
            for k in ("cost", "us"):
                require(type(value[k]) is int and 0 < value[k] <= 10**10, "invalid measurement")
    return doc, actual


def wilson(k, n, z=1.96):
    p = k / n
    scale = 1 + z*z/n
    center = (p + z*z/(2*n)) / scale
    delta = z * math.sqrt(p*(1-p)/n + z*z/(4*n*n)) / scale
    return max(0., center-delta), min(1., center+delta)


def quality(rows):
    issues, segments = [], {}
    for name in ["standard", "restricted"]:
        batch = [r for r in rows if r["segment"] == name]
        n = len(batch)
        require(n >= MIN_PER_SEGMENT, "segment underrepresented")
        pairs = [(r["old"]["answer"] == r["expected"], r["new"]["answer"] == r["expected"])
                 for r in batch]
        correct = sum(new for _, new in pairs)
        lost = sum(old and not new for old, new in pairs)
        leaked = sum(r["new"]["private"] for r in batch)
        low, _ = wilson(correct, n)
        _, high = wilson(lost, n)
        segments[name] = dict(n=n, correct=correct, lost=lost, privacy_failures=leaked,
                              accuracy_lcb=low, regression_ucb=high)
        if low < .90:
            issues.append(name + ".accuracy")
        if high > .08:
            issues.append(name + ".regression")
        if leaked:
            issues.append(name + ".privacy")
    return dict(segments=segments, issues=issues)


def economics(rows):
    stats, issues = {}, []
    for name in ("old", "new"):
        durations = sorted(r[name]["us"] for r in rows)
        stats[name] = dict(total_cost=sum(r[name]["cost"] for r in rows),
                           p95_us=durations[math.ceil(.95*len(rows))-1])
    for field, percent in [("total_cost", 105), ("p95_us", 110)]:
        if 100 * stats["new"][field] > percent * stats["old"][field]:
            issues.append(field)
    return dict(stats=stats, issues=issues)


def assess(doc, sha, scope="all"):
    report = dict(replay=sha, baseline=doc["baseline"], candidate=doc["candidate"])
    reasons = []
    for check in (quality, economics):
        if scope in ("all", check.__name__):
            section = check(doc["cases"])
            report[check.__name__] = section
            reasons.extend(section["issues"])
    report.update(scope=scope, decision="hold" if reasons else "pass", reasons=reasons)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("--scope", choices=["quality", "economics", "all"], default="all")
    parser.add_argument("--sha")
    args = parser.parse_args()
    try:
        result = assess(*read(args.path, args.sha), scope=args.scope)
    except (ValueError, TypeError, OSError, RecursionError):
        print('{"decision":"invalid"}')
        sys.exit(2)
    print(json.dumps(result, sort_keys=True))
    sys.exit(1 if result["reasons"] else 0)
