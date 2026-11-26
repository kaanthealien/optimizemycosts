"""Refresh AWS offers and prepare a complete local OCI catalog snapshot."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from optimizemycosts.pricing.catalog_distribution import export_catalog
from optimizemycosts.pricing.catalog_oci import _export_oci_catalog, validate_oci_output
from optimizemycosts.pricing.catalog_preload import preload_catalog
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError


def prepare_oci_catalog(
    catalog: OfferCatalog, output: Path, services: list[str] | None, regions: list[str] | None, *,
    progress: Callable[[dict[str, str]], None] | None = None, workers: int = 1,
) -> dict[str, Any]:
    output = output.expanduser().resolve()
    if output.is_relative_to(catalog.root) or catalog.root.is_relative_to(output):
        raise OfferCatalogError("OCI output must be separate from the source cache.")
    validate_oci_output(output)
    result = preload_catalog(catalog, services, regions, progress=progress, allow_empty_regions=True, workers=workers)
    if result["counts"]["error"] or result["counts"]["not_listed"]:
        return {"preload": result, "oci": None}
    selected = {
        (row["offer_code"], row["region"]): row["version"]
        for row in result["results"] if row["status"] in {"downloaded", "unchanged"}
    }
    if not selected:
        raise OfferCatalogError("No published service/location offers were selected.")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="omc-catalog-export-", dir=output.parent) as temp:
            export = Path(temp) / "export"
            export_catalog(catalog, export, selected_versions=selected)
            oci = _export_oci_catalog(export, output, consume=True)
    except OSError as exc:
        raise OfferCatalogError(f"Could not prepare OCI catalog: {exc}") from exc
    return {"preload": result, "oci": oci}
