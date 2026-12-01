#!/usr/bin/env python3
"""Measure static coverage over a corpus of local Terraform examples.

Each ``<repo>/examples/*`` directory under CORPUS is estimated as a root module (offline) and the
statuses and unknown reasons are aggregated. Typical corpus: shallow clones of the
terraform-aws-modules repositories (their examples use local ``../../`` module sources).

Usage: python -m scripts.corpus_coverage CORPUS [--top 20]
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def _estimate(example: Path) -> dict | str:
    result = subprocess.run(
        [sys.executable, "-m", "optimizemycosts", "estimate", str(example), "--offline", "--json"],
        capture_output=True, text=True, check=False,
    )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        return lines[-2] if len(lines) > 1 else "no output"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    examples = sorted(path for path in args.corpus.glob("*/examples/*") if path.is_dir())
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(_estimate, examples))
    statuses: collections.Counter = collections.Counter()
    reasons: collections.Counter = collections.Counter()
    types: collections.Counter = collections.Counter()
    failures = 0
    for result in results:
        if isinstance(result, str):
            failures += 1
            continue
        for row in result["resources"]:
            statuses[row["status"]] += 1
            if row["status"] == "unknown":
                reasons[re.sub(r"/\S+", "<path>", row.get("reason") or "")[:90]] += 1
                types[row.get("resource_type") or "module"] += 1
    created = sum(statuses.values()) - statuses["not-created"]
    print(f"examples: {len(examples)}, failed: {failures}")
    print(f"resources: {sum(statuses.values())}, statuses: {dict(statuses)}")
    if created:
        print(f"classified (created resources not unknown): {100 * (created - statuses['unknown']) / created:.1f}%")
    print("unknown reasons:")
    for reason, count in reasons.most_common(args.top):
        print(f"  {count:5} {reason}")
    print("unknown types:", ", ".join(f"{name}:{count}" for name, count in types.most_common(args.top)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
