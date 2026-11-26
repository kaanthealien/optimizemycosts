"""Package a distributed catalog as a local OCI image layout."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from optimizemycosts.pricing.catalog_distribution import _MAX_MANIFEST, _digest, _validate_manifest
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError

_INDEX = "application/vnd.oci.image.index.v1+json"
_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
_EMPTY = "application/vnd.oci.empty.v1+json"
_ARTIFACT = "application/vnd.optimizemycosts.catalog.service.v1"
_SHARD = "application/vnd.optimizemycosts.catalog.sqlite.v1"
_ANNOTATION = "io.optimizemycosts.catalog."


def validate_oci_output(output: Path) -> None:
    if output.exists() and not output.is_dir():
        raise OfferCatalogError("OCI output must be a directory.")
    if output.exists() and any(output.iterdir()):
        try:
            layout = json.loads((output / "oci-layout").read_bytes())
            index = json.loads((output / "index.json").read_bytes())
        except (OSError, ValueError) as exc:
            raise OfferCatalogError("OCI output must be empty or an existing catalog OCI layout.") from exc
        if (
            layout != {"imageLayoutVersion": "1.0.0"} or not isinstance(index, dict)
            or not isinstance(index.get("annotations"), dict)
            or index.get("annotations", {}).get(_ANNOTATION + "layout") != "1"
        ):
            raise OfferCatalogError("OCI output must be empty or an existing catalog OCI layout.")


def export_oci_catalog(source: Path, output: Path) -> dict:
    """Create an OCI layout from an existing, validated catalog export."""
    return _export_oci_catalog(source, output, consume=False)


def _export_oci_catalog(source: Path, output: Path, *, consume: bool) -> dict:
    """Consume only disposable exports; never pass a persistent source with consume=True."""
    source = source.expanduser().resolve()
    output = output.expanduser().resolve()
    if source.is_relative_to(output) or output.is_relative_to(source):
        raise OfferCatalogError("OCI output must be separate from the catalog export.")
    try:
        manifest_path = source / "manifest.json"
        if manifest_path.stat().st_size > _MAX_MANIFEST:
            raise OfferCatalogError("Distributed catalog manifest exceeds size limit.")
        data = _validate_manifest(json.loads(manifest_path.read_bytes()))
        if not data["offers"] or any(not regions for regions in data["offers"].values()):
            raise OfferCatalogError("The catalog export has no offers.")
        validate_oci_output(output)
        blobs = output / "blobs" / "sha256"
        blobs.mkdir(parents=True, exist_ok=True)

        def replace_json(path: Path, value: dict) -> None:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=output, delete=False) as file:
                    temporary = Path(file.name)
                    file.write(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
                os.replace(temporary, path)
                temporary = None
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

        if not (output / "index.json").exists():
            replace_json(output / "oci-layout", {"imageLayoutVersion": "1.0.0"})
            replace_json(output / "index.json", {
                "schemaVersion": 2, "mediaType": _INDEX, "manifests": [],
                "annotations": {_ANNOTATION + "layout": "1"},
            })

        def write_blob(content: bytes, media_type: str) -> dict:
            digest = hashlib.sha256(content).hexdigest()
            write_object(blobs / digest, content)
            return {"mediaType": media_type, "digest": f"sha256:{digest}", "size": len(content)}

        def write_object(destination: Path, content: bytes) -> None:
            if destination.exists():
                if destination.stat().st_size != len(content) or _digest(destination) != destination.name:
                    raise ValueError(f"Existing OCI blob {destination.name} is corrupt.")
                return
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=blobs, delete=False) as file:
                    temporary = Path(file.name)
                    file.write(content)
                os.replace(temporary, destination)
                temporary = None
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

        config = write_blob(b"{}", _EMPTY)
        services = []
        count = 0
        for service, regions in sorted(data["offers"].items()):
            layers = []
            for region, entry in sorted(regions.items()):
                digest = entry["sha256"]
                shard = source / "objects" / f"{digest}.sqlite3"
                if not shard.resolve().is_relative_to(source / "objects"):
                    raise ValueError("Invalid catalog shard path.")
                dest = blobs / digest
                if consume and not shard.exists() and dest.is_file():
                    shard = dest
                if shard.stat().st_size != entry["size"] or _digest(shard) != digest:
                    raise ValueError(f"Invalid catalog shard {service}/{region}.")
                metadata = OfferCatalog._cache_metadata(shard, service, region)
                if metadata.get("version") != entry["version"] or metadata.get("publicationDate") != entry["publication_date"]:
                    raise ValueError(f"Catalog shard metadata mismatch for {service}/{region}.")
                with closing(sqlite3.connect(f"{shard.as_uri()}?mode=ro", uri=True)) as db:
                    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise ValueError(f"Invalid SQLite shard {service}/{region}.")
                if dest.exists():
                    if dest.stat().st_size != entry["size"] or _digest(dest) != digest:
                        raise ValueError(f"Existing OCI blob {digest} is corrupt.")
                else:
                    moved = False
                    if consume:
                        try:
                            os.replace(shard, dest)
                            moved = True
                        except OSError as exc:
                            if exc.errno != errno.EXDEV:
                                raise
                        if moved and (dest.stat().st_size != entry["size"] or _digest(dest) != digest):
                            dest.unlink()
                            raise ValueError(f"Catalog shard changed during export: {service}/{region}.")
                    if not moved:
                        temporary = None
                        try:
                            with tempfile.NamedTemporaryFile(dir=blobs, delete=False) as out, shard.open("rb") as src:
                                temporary = Path(out.name)
                                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                                    out.write(chunk)
                            if temporary.stat().st_size != entry["size"] or _digest(temporary) != digest:
                                raise ValueError(f"Catalog shard changed during export: {service}/{region}.")
                            os.replace(temporary, dest)
                            temporary = None
                        finally:
                            if temporary is not None:
                                temporary.unlink(missing_ok=True)
                        if consume:
                            shard.unlink()
                layers.append({
                    "mediaType": _SHARD,
                    "digest": f"sha256:{digest}",
                    "size": entry["size"],
                    "annotations": {
                        _ANNOTATION + "region": region,
                        _ANNOTATION + "version": entry["version"],
                        _ANNOTATION + "publication_date": entry["publication_date"],
                        _ANNOTATION + "checked_at": entry["checked_at"],
                    },
                })
                count += 1
            service_manifest = {
                "schemaVersion": 2, "mediaType": _MANIFEST, "artifactType": _ARTIFACT,
                "config": config, "layers": layers,
            }
            descriptor = write_blob(
                json.dumps(service_manifest, sort_keys=True, separators=(",", ":")).encode(), _MANIFEST
            )
            descriptor["annotations"] = {_ANNOTATION + "service": service}
            services.append(descriptor)
        catalog_index = {"schemaVersion": 2, "mediaType": _INDEX, "manifests": services}
        descriptor = write_blob(
            json.dumps(catalog_index, sort_keys=True, separators=(",", ":")).encode(), _INDEX
        )
        descriptor["annotations"] = {"org.opencontainers.image.ref.name": "latest"}
        index = {
            "schemaVersion": 2, "mediaType": _INDEX, "manifests": [descriptor],
            "annotations": {_ANNOTATION + "layout": "1"},
        }
        replace_json(output / "index.json", index)
        return {"directory": str(output), "offers": count, "services": len(services),
                "digest": descriptor["digest"]}
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise OfferCatalogError(f"Could not export OCI catalog: {type(exc).__name__}: {exc}") from exc
