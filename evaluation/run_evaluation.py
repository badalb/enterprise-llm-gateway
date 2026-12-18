import argparse
import asyncio
import json
from pathlib import Path

from evaluation.evaluator import DATASET, evaluate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--report", type=Path, default=DATASET.with_name("report.json"))
    args = parser.parse_args()
    report = asyncio.run(evaluate(args.dataset))
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "scenarios"}, indent=2))
    for row in report["scenarios"]:
        if not row["passed"]:
            print(row["id"], row["violations"], row["checks"])
    return 0 if report["gate"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
