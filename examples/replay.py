"""Create synthetic replay data on stdout. No HTTP calls or external inputs."""
import argparse
import json


def fixture(mode="pass"):
    rows = []
    for i in range(240):
        expected = "lookup" if i % 3 else "abstain"
        old = dict(answer=expected if i % 27 else "", us=40000+i, cost=900, private=False)
        new = dict(answer=expected, us=41000+i, cost=920, private=False)
        if mode == "privacy" and i == 1:
            new["private"] = True
        if mode == "regression" and i % 8 == 1:
            new["answer"] = ""
        if mode == "cost":
            new["cost"] = 1200
        rows.append(dict(key=f"case-{i}", segment="restricted" if i % 2 else "standard",
                         expected=expected, old=old, new=new))
    return dict(baseline="sha256:"+"a"*64, candidate="sha256:"+"b"*64, cases=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["pass", "privacy", "regression", "cost"])
    print(json.dumps(fixture(parser.parse_args().mode), sort_keys=True, separators=(",", ":")))
