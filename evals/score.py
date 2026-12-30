"""Compare a ranking with your own labels.

labels.json: {"c01": 2, "c02": 0, ...} where 0 is irrelevant, 1 interesting and 2 must-read.
scores.json: the file that every run saves in data/runs/<date>/<time>/.
"""
import json
import math
import sys
from pathlib import Path


def metrics(labels: dict[str, int], picked: list[str]) -> dict[str, float]:
    if not picked:
        return {"picked": 0, "precision": 0.0, "recall": 0.0, "ndcg": 0.0}
    grades = [int(labels.get(i, 0)) for i in picked]
    good = sum(v > 0 for v in labels.values())
    gain = lambda values: sum((2 ** v - 1) / math.log2(n + 2) for n, v in enumerate(values))
    ideal = gain(sorted(labels.values(), reverse=True)[: len(picked)])
    hits = sum(g > 0 for g in grades)
    return {"picked": len(picked), "precision": round(hits / len(picked), 3),
            "recall": round(hits / good, 3) if good else 0.0, "ndcg": round(gain(grades) / ideal, 3) if ideal else 0.0}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python evals/score.py labels.json scores.json")
    labels, scores = (json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:])
    print(json.dumps(metrics(labels, [r["id"] for r in scores if r["decision"] == "picked"]), indent=2))
