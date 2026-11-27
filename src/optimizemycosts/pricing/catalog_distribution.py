"""Export and consume immutable, locally hosted SQLite catalog shards."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError

_CODE = re.compile(r"[A-Za-z0-9]{1,128}")
_REGION = re.compile(r"[a-z0-9][a-z0-9-]{0,80}")
_HASH = re.compile(r"[a-f0-9]{64}")
_MAX_MANIFEST = 10 * 1024 * 1024
_MAX_SHARD = 2 * 1024**3


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _validate_manifest(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("offers"), dict):
        raise OfferCatalogError("Invalid distributed catalog manifest.")
    for service, regions in data["offers"].items():
        if not isinstance(service, str) or not _CODE.fullmatch(service) or not isinstance(regions, dict):
            raise OfferCatalogError("Invalid service in distributed catalog manifest.")
        for region, entry in regions.items():
            if (
                not isinstance(region, str) or not _REGION.fullmatch(region)
                or not isinstance(entry, dict)
                or not isinstance(entry.get("sha256"), str) or not _HASH.fullmatch(entry["sha256"])
                or type(entry.get("size")) is not int or not 0 < entry["size"] <= _MAX_SHARD
                or not isinstance(entry.get("version"), str) or not re.fullmatch(r"[0-9]{1,32}", entry["version"])
                or not isinstance(entry.get("publication_date"), str) or not entry["publication_date"]
                or not isinstance(entry.get("checked_at"), str)
            ):
                raise OfferCatalogError("Invalid offer in distributed catalog manifest.")
            try:
                checked_at = datetime.fromisoformat(entry["checked_at"])
                if checked_at.tzinfo is None:
                    raise ValueError("Missing timezone")
            except ValueError as exc:
                raise OfferCatalogError("Invalid offer check time in distributed catalog manifest.") from exc
    return data


def export_catalog(
    catalog: OfferCatalog, output: Path, *, selected_versions: dict[tuple[str, str], str] | None = None,
) -> dict:
    output = output.expanduser().resolve()
    if output.is_relative_to(catalog.root) or catalog.root.is_relative_to(output):
        raise OfferCatalogError("Export directory must be separate from the source cache.")
    if output.exists() and not output.is_dir():
        raise OfferCatalogError("Export path must be a directory.")
    if output.exists() and any(output.iterdir()) and not (output / "manifest.json").is_file():
        raise OfferCatalogError("Export directory must be empty or contain an existing catalog manifest.")
    if (output / "manifest.json").exists():
        try:
            _validate_manifest(json.loads((output / "manifest.json").read_bytes()))
        except (OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not read existing export manifest: {exc}") from exc
    if selected_versions is None:
        sources = sorted((catalog.root / "offers").glob("*/*.sqlite3"))
    else:
        for service, region in selected_versions:
            if not _CODE.fullmatch(service) or not _REGION.fullmatch(region):
                raise OfferCatalogError("Invalid selected source cache path.")
        sources = [
            catalog.root / "offers" / service / f"{region}.sqlite3"
            for service, region in sorted(selected_versions)
        ]
    if not sources:
        raise OfferCatalogError("No cached offers to export; run catalog preload first.")
    objects = output / "objects"
    try:
        output.mkdir(parents=True, exist_ok=True)
        objects.mkdir(exist_ok=True)
    except OSError as exc:
        raise OfferCatalogError(f"Could not create export directory: {exc}") from exc
    offers: dict[str, dict[str, dict]] = {}
    for path in sources:
        service, region = path.parent.name, path.stem
        if (
            not _CODE.fullmatch(service) or not _REGION.fullmatch(region)
            or not path.resolve().is_relative_to(catalog.root / "offers")
        ):
            raise OfferCatalogError("Invalid source cache path.")
        try:
            metadata = catalog._cache_metadata(path, service, region)
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("SQLite integrity check failed.")
            version = metadata.get("version", "")
            if not re.fullmatch(r"[0-9]{1,32}", version):
                raise ValueError("Missing or invalid AWS version.")
            if selected_versions is not None and version != selected_versions[(service, region)]:
                raise ValueError("Cached version changed after AWS index refresh.")
            size = path.stat().st_size
            if not 0 < size <= _MAX_SHARD:
                raise ValueError("SQLite shard exceeds the distribution size limit.")
            digest = _digest(path)
            dest = objects / f"{digest}.sqlite3"
            if dest.exists():
                if dest.stat().st_size != size or _digest(dest) != digest:
                    raise ValueError("Existing shard does not match its checksum.")
            else:
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=objects, delete=False) as out, path.open("rb") as source:
                        temporary = Path(out.name)
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            out.write(chunk)
                    if temporary.stat().st_size != size or _digest(temporary) != digest:
                        raise ValueError("Source cache changed during export.")
                    os.replace(temporary, dest)
                    temporary = None
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            copied_metadata = catalog._cache_metadata(dest, service, region)
            if copied_metadata != metadata:
                raise ValueError("Source cache metadata changed during export.")
            offers.setdefault(service, {})[region] = {
                "sha256": digest, "size": size, "version": version,
                "publication_date": metadata["publicationDate"],
                "checked_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
            }
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not export {service}/{region}: {exc}") from exc
    manifest = {"schema_version": 1, "offers": offers}
    encoded = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
    if len(encoded) > _MAX_MANIFEST:
        raise OfferCatalogError("Distributed catalog manifest exceeds size limit.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output, delete=False) as out:
            temporary = Path(out.name)
            out.write(encoded)
        os.replace(temporary, output / "manifest.json")
        temporary = None
    except OSError as exc:
        raise OfferCatalogError(f"Could not publish catalog manifest: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"directory": str(output), "offers": sum(len(regions) for regions in offers.values())}


class DistributedCatalog:
    """Fetch only manifest-selected shards, without contacting AWS."""

    def __init__(self, base_url: str, *, cache_dir: Path | None = None, offline: bool = False) -> None:
        try:
            parts = urlsplit(base_url)
            _ = parts.port
        except ValueError as exc:
            raise OfferCatalogError(f"Invalid catalog URL: {exc}") from exc
        if (
            parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment
            or (parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"})
        ):
            raise OfferCatalogError("Catalog URL must be HTTPS or a localhost HTTP URL, without credentials or query.")
        self.base_url = base_url.rstrip("/")
        root = cache_dir or Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        self.cache_dir = root.expanduser().resolve() / "optimizemycosts" / "distributed-v1" / hashlib.sha256(
            self.base_url.encode()
        ).hexdigest()
        self.offline = offline
        self._manifest: dict | None = None
        self.warnings: list[str] = []
        self.catalog = OfferCatalog(cache_dir=self.cache_dir, offline=True)

    def _download(self, url: str, output, maximum: int) -> None:
        size = 0
        with httpx.stream("GET", url, follow_redirects=False, timeout=60.0) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > maximum:
                    raise ValueError("Catalog download exceeds size limit.")
                output.write(chunk)

    def manifest(self) -> dict:
        if self._manifest is not None:
            return self._manifest
        path = self.cache_dir / "manifest.json"
        try:
            if path.is_file() and (self.offline or OfferCatalog._fresh(path)):
                data = _validate_manifest(json.loads(path.read_bytes()))
                if not OfferCatalog._fresh(path):
                    self.warnings.append("Using stale distributed catalog manifest in offline mode.")
                self._manifest = data
                return data
            if self.offline:
                raise OfferCatalogError("No cached distributed catalog manifest in offline mode.")
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=self.cache_dir, delete=False) as out:
                    temporary = Path(out.name)
                    self._download(f"{self.base_url}/manifest.json", out, _MAX_MANIFEST)
                data = _validate_manifest(json.loads(temporary.read_bytes()))
                os.replace(temporary, path)
                temporary = None
                self._manifest = data
                return data
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not load distributed catalog manifest: {type(exc).__name__}: {exc}") from exc

    def _entry(self, service: str, region: str) -> dict:
        manifest = self.manifest()
        entry = manifest["offers"].get(service, {}).get(region)
        if entry is None:
            raise OfferCatalogError(f"Distributed catalog does not contain {service}/{region}.")
        return entry

    def regions(self, service: str) -> dict:
        if not _CODE.fullmatch(service):
            raise OfferCatalogError("Invalid service.")
        regions = self.manifest()["offers"].get(service)
        if regions is None:
            raise OfferCatalogError(f"Distributed catalog does not contain service {service}.")
        return {"regions": {region: {"regionCode": region} for region in regions}}

    def _download_shard(self, entry: dict, output) -> None:
        self._download(f"{self.base_url}/objects/{entry['sha256']}.sqlite3", output, entry["size"])

    def fetch(self, service: str, region: str) -> Path:
        if not _CODE.fullmatch(service) or not _REGION.fullmatch(region):
            raise OfferCatalogError("Invalid service or region.")
        entry = self._entry(service, region)
        checked_at = datetime.fromisoformat(entry["checked_at"])
        if datetime.now(timezone.utc) - checked_at > timedelta(hours=24):
            self.warnings.append(f"Distributed offer {service}/{region} has not been checked in 24 hours.")
        path = self.catalog.root / "offers" / service / f"{region}.sqlite3"
        try:
            if path.is_file() and path.stat().st_size == entry["size"] and _digest(path) == entry["sha256"]:
                metadata = self.catalog._cache_metadata(path, service, region)
                if metadata.get("version") != entry["version"] or metadata.get("publicationDate") != entry["publication_date"]:
                    raise ValueError("Cached shard metadata does not match the manifest.")
                return path
            if self.offline:
                raise OfferCatalogError(f"No valid cached distributed offer for {service}/{region} in offline mode.")
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
                    temporary = Path(out.name)
                    self._download_shard(entry, out)
                if temporary.stat().st_size != entry["size"] or _digest(temporary) != entry["sha256"]:
                    raise ValueError("Shard size or SHA-256 mismatch.")
                metadata = self.catalog._cache_metadata(temporary, service, region)
                if metadata.get("version") != entry["version"] or metadata.get("publicationDate") != entry["publication_date"]:
                    raise ValueError("Shard metadata does not match the manifest.")
                os.replace(temporary, path)
                temporary = None
                return path
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        except (httpx.HTTPError, sqlite3.Error, OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not load distributed offer {service}/{region}: {type(exc).__name__}: {exc}") from exc

    def prices(
        self, service: str, region: str, *, sku: str | None = None,
        product_family: str | None = None, attributes: dict[str, str] | None = None,
        usage_suffix: str | tuple[str, ...] | None = None,
        limit: int = 20, offset: int = 0,
    ) -> dict:
        reader = _DistributedOfferReader(self)
        return reader.prices(
            service, region, sku=sku, product_family=product_family,
            attributes=attributes, usage_suffix=usage_suffix, limit=limit, offset=offset,
        )


def open_distributed_catalog(
    url: str, *, cache_dir: Path | None = None, offline: bool = False,
) -> DistributedCatalog:
    if url.startswith(("oci+https://", "oci+http://")):
        from optimizemycosts.pricing.catalog_registry import RegistryCatalog

        return RegistryCatalog(url, cache_dir=cache_dir, offline=offline)
    return DistributedCatalog(url, cache_dir=cache_dir, offline=offline)


class _DistributedOfferReader(OfferCatalog):
    def __init__(self, distribution: DistributedCatalog) -> None:
        super().__init__(cache_dir=distribution.cache_dir, offline=True)
        self.distribution = distribution

    def fetch(
        self, service: str, region: str, *, version: str | None = None
    ) -> tuple[Path, dict[str, str]]:
        if version is not None:
            raise OfferCatalogError("Explicit AWS versions are not supported by distributed catalogs.")
        path = self.distribution.fetch(service, region)
        self.warnings.extend(self.distribution.warnings)
        try:
            return path, self._cache_metadata(path, service, region)
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not read distributed offer metadata: {exc}") from exc
