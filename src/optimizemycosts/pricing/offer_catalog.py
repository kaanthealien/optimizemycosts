"""Generic on-demand access to AWS public Price List offers."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import ijson
from ijson.common import ObjectBuilder

from optimizemycosts.pricing.catalog_builder import _normalize_region
from optimizemycosts.pricing.usage import _usage_type_pattern

_BASE = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws"
_CODE = re.compile(r"[A-Za-z0-9]{1,128}")
_REGION = re.compile(r"[a-z0-9][a-z0-9-]{0,80}")
_ATTRIBUTE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}")
_TTL = timedelta(hours=24)
_MAX_INDEX_BYTES = 5 * 1024 * 1024
_MAX_OFFER_BYTES = 2 * 1024 * 1024 * 1024


class OfferCatalogError(Exception):
    """A public offer or its cache could not be used."""


class OfferCatalog:
    """Discover official offers and index individual service/region files."""

    def __init__(
        self, *, cache_dir: Path | None = None, offline: bool = False,
        retries: int = 0, request_delay: float = 0, max_offer_bytes: int = _MAX_OFFER_BYTES,
    ) -> None:
        root = cache_dir or Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        self.root = root.expanduser().resolve() / "optimizemycosts" / "offer-catalog-v2"
        self.offline = offline
        self.retries = retries
        self.request_delay = request_delay
        self.max_offer_bytes = max_offer_bytes
        self.warnings: list[str] = []

    @staticmethod
    def _fresh(path: Path) -> bool:
        return datetime.now(timezone.utc) - datetime.fromtimestamp(
            path.stat().st_mtime, timezone.utc
        ) < _TTL

    def _download(self, url: str, output, max_bytes: int) -> None:
        for attempt in range(self.retries + 1):
            output.seek(0)
            output.truncate()
            size = 0
            try:
                if self.request_delay:
                    time.sleep(self.request_delay)
                with httpx.stream("GET", url, follow_redirects=False, timeout=60.0) as response:
                    response.raise_for_status()
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise ValueError(f"Download exceeds {max_bytes} bytes.")
                        output.write(chunk)
                return
            except httpx.HTTPError as exc:
                retryable = (
                    not isinstance(exc, httpx.HTTPStatusError)
                    or exc.response.status_code == 429
                    or 500 <= exc.response.status_code < 600
                )
                if attempt >= self.retries or not retryable:
                    raise
                time.sleep(2**attempt)

    @staticmethod
    def _read_index(path: Path, field: str) -> dict[str, Any]:
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get(field), dict):
            raise ValueError(f"Invalid AWS {field} index.")
        if field == "offers" and any(
            not isinstance(code, str)
            or not _CODE.fullmatch(code)
            or not isinstance(entry, dict)
            or entry.get("offerCode") != code
            for code, entry in data[field].items()
        ):
            raise ValueError("Invalid AWS offer index entries.")
        if field == "regions" and any(
            not isinstance(code, str)
            or not _REGION.fullmatch(code)
            or not isinstance(entry, dict)
            or entry.get("regionCode") != code
            for code, entry in data[field].items()
        ):
            raise ValueError("Invalid AWS region index entries.")
        return data

    def _index(
        self, path: Path, url: str, field: str, *, refresh: bool = False
    ) -> dict[str, Any]:
        cached = None
        try:
            cached = self._read_index(path, field)
            if not refresh and self._fresh(path):
                return cached
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.warnings.append(f"Invalid cached {field} index: {path.name}.")
        if self.offline:
            if cached is None:
                raise OfferCatalogError(f"No valid cached {field} index; offline mode cannot download it.")
            self.warnings.append(f"Using stale cached {field} index in offline mode.")
            return cached
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                self._download(url, output, _MAX_INDEX_BYTES)
            result = self._read_index(temporary, field)
            os.replace(temporary, path)
            temporary = None
            return result
        except (httpx.HTTPError, OSError, ValueError) as exc:
            if cached is not None and not refresh:
                self.warnings.append(f"Could not refresh {field} index ({type(exc).__name__}); using stale cache.")
                return cached
            raise OfferCatalogError(f"Could not download {field} index: {type(exc).__name__}: {exc}") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def services(self, *, refresh: bool = False) -> dict[str, Any]:
        return self._index(
            self.root / "services.json", f"{_BASE}/index.json", "offers", refresh=refresh
        )

    def regions(self, service: str, *, refresh: bool = False) -> dict[str, Any]:
        if not _CODE.fullmatch(service):
            raise OfferCatalogError("Invalid AWS offer code.")
        services = self.services()["offers"]
        if service not in services:
            raise OfferCatalogError(f"AWS offer code {service!r} is not in the service index.")
        return self._index(
            self.root / "regions" / f"{service}.json",
            f"{_BASE}/{service}/current/region_index.json",
            "regions",
            refresh=refresh,
        )

    @staticmethod
    def region_version(service: str, region: str, entry: dict[str, Any]) -> str:
        url = entry.get("currentVersionUrl")
        expected = rf"/offers/v1\.0/aws/{re.escape(service)}/([0-9]{{1,32}})/{re.escape(region)}/index\.json"
        match = re.fullmatch(expected, url) if isinstance(url, str) else None
        if match is None:
            raise OfferCatalogError(f"Invalid or missing versioned URL for {service}/{region}.")
        return match.group(1)

    @staticmethod
    def _cache_metadata(path: Path, service: str, region: str) -> dict[str, str]:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            metadata = dict(db.execute("SELECT key, value FROM metadata"))
            if (
                metadata.get("schema_version") != "2"
                or metadata.get("offerCode") != service
                or metadata.get("region") != region
                or not metadata.get("publicationDate")
                or not db.execute("SELECT 1 FROM products LIMIT 1").fetchone()
            ):
                raise ValueError("Invalid regional offer cache.")
            db.execute("SELECT term_type, sku, payload FROM terms LIMIT 0")
            return metadata

    @staticmethod
    def _build_database(raw: Path, output: Path, service: str, region: str) -> None:
        metadata: dict[str, str] = {"schema_version": "2", "region": region}
        product_count = 0
        saw_products = False
        saw_terms = False
        with closing(sqlite3.connect(output)) as db, raw.open("rb") as stream:
            db.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("CREATE TABLE products (sku TEXT PRIMARY KEY, payload BLOB NOT NULL)")
            db.execute(
                "CREATE TABLE terms (term_type TEXT NOT NULL, sku TEXT NOT NULL, "
                "payload BLOB NOT NULL, PRIMARY KEY (term_type, sku))"
            )
            db.execute("CREATE INDEX terms_sku ON terms (sku)")
            builder: ObjectBuilder | None = None
            depth = 0
            target: tuple[str, ...] = ()
            for prefix, event, value in ijson.parse(stream, use_float=True):
                if builder is not None:
                    builder.event(event, value)
                    if event in {"start_map", "start_array"}:
                        depth += 1
                    elif event in {"end_map", "end_array"}:
                        depth -= 1
                    if depth == 0:
                        payload = zlib.compress(
                            json.dumps(builder.value, separators=(",", ":"), ensure_ascii=True).encode()
                        )
                        if target[0] == "products":
                            db.execute("INSERT INTO products VALUES (?, ?)", (target[1], payload))
                            product_count += 1
                        else:
                            db.execute("INSERT INTO terms VALUES (?, ?, ?)", (target[1], target[2], payload))
                        builder = None
                    continue
                if prefix in {"offerCode", "publicationDate", "version", "formatVersion"} and event == "string":
                    metadata[prefix] = value
                elif prefix == "products" and event == "start_map":
                    saw_products = True
                elif prefix == "terms" and event == "start_map":
                    saw_terms = True
                elif event == "start_map":
                    parts = prefix.split(".")
                    if len(parts) == 2 and parts[0] == "products":
                        target = ("products", parts[1])
                    elif len(parts) == 3 and parts[0] == "terms":
                        target = ("terms", parts[1], parts[2])
                    else:
                        continue
                    builder = ObjectBuilder()
                    builder.event(event, value)
                    depth = 1
            if (
                builder is not None
                or metadata.get("offerCode") != service
                or not metadata.get("publicationDate")
                or not saw_products
                or not saw_terms
                or not product_count
            ):
                raise ValueError("Incomplete or mismatched AWS offer.")
            db.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
            db.commit()

    def fetch(
        self, service: str, region: str, *, version: str | None = None
    ) -> tuple[Path, dict[str, str]]:
        if not _REGION.fullmatch(region):
            raise OfferCatalogError("Invalid AWS region or price-list location code.")
        regions = self.regions(service)["regions"]
        if region not in regions:
            raise OfferCatalogError(f"AWS does not list {region!r} for offer {service!r}.")
        if version is not None and self.region_version(service, region, regions[region]) != version:
            raise OfferCatalogError(f"Version mismatch in the region index for {service}/{region}.")
        path = self.root / "offers" / service / f"{region}.sqlite3"
        cached = None
        try:
            cached = self._cache_metadata(path, service, region)
            if version is not None and cached.get("version") == version and not self.offline:
                os.utime(path, None)
                return path, cached
            if version is None and self._fresh(path):
                return path, cached
        except sqlite3.OperationalError as exc:
            if path.exists():
                self.warnings.append(f"Invalid cached offer {service}/{region}: {type(exc).__name__}.")
        except (sqlite3.DatabaseError, OSError, ValueError) as exc:
            self.warnings.append(f"Invalid cached offer {service}/{region}: {type(exc).__name__}.")
        if self.offline:
            if cached is None:
                raise OfferCatalogError(f"No valid cached offer for {service}/{region} in offline mode.")
            self.warnings.append(f"Using stale cached offer {service}/{region} in offline mode.")
            return path, cached
        raw_path = None
        database_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as raw:
                raw_path = Path(raw.name)
                release = version if version is not None else "current"
                self._download(
                    f"{_BASE}/{service}/{release}/{region}/index.json", raw, self.max_offer_bytes
                )
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                database_path = Path(output.name)
            self._build_database(raw_path, database_path, service, region)
            metadata = self._cache_metadata(database_path, service, region)
            if version is not None and metadata.get("version") != version:
                raise ValueError("AWS offer version does not match the region index.")
            os.replace(database_path, path)
            database_path = None
            return path, metadata
        except (httpx.HTTPError, OSError, ValueError, sqlite3.Error, ijson.JSONError) as exc:
            if cached is not None and version is None:
                self.warnings.append(
                    f"Could not refresh {service}/{region} ({type(exc).__name__}); using stale cache."
                )
                return path, cached
            raise OfferCatalogError(
                f"Could not index {service}/{region}: {type(exc).__name__}: {exc}"
            ) from exc
        finally:
            if raw_path is not None:
                raw_path.unlink(missing_ok=True)
            if database_path is not None:
                database_path.unlink(missing_ok=True)

    def modeled_prices(
        self, service: str, region: str
    ) -> tuple[list[dict[str, Any]], str, datetime] | None:
        """Read supported modeled dimensions from an existing generic cache."""
        if not _CODE.fullmatch(service) or not _REGION.fullmatch(region):
            raise OfferCatalogError("Invalid AWS offer or location code.")
        path = self.root / "offers" / service / f"{region}.sqlite3"
        if not path.is_file():
            return None
        try:
            metadata = self._cache_metadata(path, service, region)
            checked_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if not self._fresh(path):
                if not self.offline:
                    return None
                self.warnings.append(f"Using stale cached offer {service}/{region} in offline mode.")
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                products = (
                    (sku, json.loads(zlib.decompress(payload)))
                    for sku, payload in db.execute("SELECT sku, payload FROM products")
                )
                terms = (
                    (sku, json.loads(zlib.decompress(payload)))
                    for sku, payload in db.execute(
                        "SELECT sku, payload FROM terms WHERE term_type = ?", ("OnDemand",)
                    )
                )
                rows = _normalize_region(products, terms, region, metadata["publicationDate"])
            return rows, metadata["publicationDate"], checked_at
        except (sqlite3.Error, OSError, ValueError, zlib.error, KeyError, TypeError, AttributeError) as exc:
            raise OfferCatalogError(
                f"Invalid cached offer {service}/{region}: {type(exc).__name__}: {exc}"
            ) from exc

    def prices(
        self,
        service: str,
        region: str,
        *,
        sku: str | None = None,
        product_family: str | None = None,
        attributes: dict[str, str] | None = None,
        usage_suffix: str | tuple[str, ...] | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        if not 1 <= limit <= 100 or offset < 0:
            raise OfferCatalogError("Limit must be 1–100 and offset must be non-negative.")
        conditions = []
        params: list[Any] = []
        if sku is not None:
            conditions.append("sku = ?")
            params.append(sku)
        if product_family is not None:
            conditions.append("json_extract(payload_json(payload), '$.productFamily') = ?")
            params.append(product_family)
        for key, value in (attributes or {}).items():
            if not _ATTRIBUTE.fullmatch(key):
                raise OfferCatalogError(f"Invalid product attribute name: {key!r}.")
            conditions.append("json_extract(payload_json(payload), ?) = ?")
            params.extend((f"$.attributes.{key}", value))
        patterns: tuple[re.Pattern[str], ...] = ()
        if usage_suffix is not None:
            suffixes = (usage_suffix,) if isinstance(usage_suffix, str) else usage_suffix
            if not isinstance(suffixes, tuple) or not suffixes or any(
                not isinstance(suffix, str) or not suffix or len(suffix) > 512 for suffix in suffixes
            ):
                raise OfferCatalogError("Invalid usage type suffix.")
            patterns = tuple(_usage_type_pattern(region, suffix) for suffix in suffixes)
            conditions.append("usage_type_match(json_extract(payload_json(payload), '$.attributes.usagetype')) = 1")
        path, metadata = self.fetch(service, region)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                db.create_function(
                    "payload_json", 1, lambda value: zlib.decompress(value).decode("utf-8"),
                    deterministic=True,
                )
                if patterns:
                    db.create_function(
                        "usage_type_match", 1,
                        lambda value: int(isinstance(value, str) and any(pattern.fullmatch(value) for pattern in patterns)),
                        deterministic=True,
                    )
                rows = db.execute(
                    f"SELECT sku, payload FROM products{where} ORDER BY sku LIMIT ? OFFSET ?",
                    (*params, limit + 1, offset),
                ).fetchall()
                products = []
                for product_sku, payload in rows[:limit]:
                    terms = {
                        term_type: json.loads(zlib.decompress(term_payload))
                        for term_type, term_payload in db.execute(
                            "SELECT term_type, payload FROM terms WHERE sku = ? ORDER BY term_type",
                            (product_sku,),
                        )
                    }
                    products.append({"product": json.loads(zlib.decompress(payload)), "terms": terms})
        except (sqlite3.Error, ValueError, zlib.error) as exc:
            raise OfferCatalogError(f"Could not query cached offer: {type(exc).__name__}: {exc}") from exc
        return {
            "offer_code": service,
            "region": region,
            "publication_date": metadata["publicationDate"],
            "version": metadata.get("version"),
            "offset": offset,
            "next_offset": offset + limit if len(rows) > limit else None,
            "products": products,
            "warnings": self.warnings,
        }
