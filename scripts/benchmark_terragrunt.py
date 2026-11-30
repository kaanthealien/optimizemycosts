"""Measure offline static estimation of a synthetic multi-unit Terragrunt tree."""

import argparse
import json
import tempfile
import time
from collections import Counter
from pathlib import Path

from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.scanner.static_cost import estimate_root_module


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--units", type=int, default=500)
    args = parser.parse_args()
    if not 1 <= args.units <= 10000:
        parser.error("--units must be between 1 and 10000")
    with tempfile.TemporaryDirectory(prefix="omc-benchmark-") as directory:
        root = Path(directory)
        module = root / "module"
        module.mkdir()
        (module / "main.tf").write_text(
            'resource "aws_instance" "server" { instance_type = "t3.micro" }\n', encoding="utf-8"
        )
        live = root / "live"
        live.mkdir()
        for index in range(args.units):
            unit = live / f"unit-{index:05d}"
            unit.mkdir()
            (unit / "terragrunt.hcl").write_text(
                'terraform { source = "../../module" }\n', encoding="utf-8"
            )
        cache = live / ".terragrunt-cache" / "copied-unit"
        cache.mkdir(parents=True)
        (cache / "terragrunt.hcl").write_text('terraform { source = "./missing" }\n', encoding="utf-8")
        pricing = PublicCatalogPricing(region="eu-central-1", offline=True)
        start = time.perf_counter()
        result = estimate_root_module(live, pricing)
        elapsed = time.perf_counter() - start
        rows = result["resources"]
        counts = dict(sorted(Counter(row["status"] for row in rows).items()))
        if len(rows) != args.units or counts != {"partial": args.units}:
            raise RuntimeError(f"Unexpected benchmark results: {len(rows)} resources; {counts}")
        print(json.dumps({
            "units": args.units, "resources": len(rows), "statuses": counts,
            "elapsed_seconds": round(elapsed, 6), "cache_unit_skipped": True,
        }, sort_keys=True))


if __name__ == "__main__":
    main()
