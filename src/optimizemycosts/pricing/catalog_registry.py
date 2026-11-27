"""Read selected catalog shards from an OCI registry."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from optimizemycosts.pricing.catalog_distribution import (
    _CODE, _HASH, _MAX_MANIFEST, _MAX_SHARD, DistributedCatalog, _digest, _validate_manifest,
)
from optimizemycosts.pricing.catalog_oci import _ANNOTATION, _ARTIFACT, _INDEX, _MANIFEST, _SHARD
from optimizemycosts.pricing.offer_catalog import OfferCatalog, OfferCatalogError

_REPOSITORY = re.compile(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


class RegistryCatalog(DistributedCatalog):
    """Consume catalog OCI indexes without downloading unrelated layers."""

    def __init__(self, url: str, *, cache_dir: Path | None = None, offline: bool = False) -> None:
        base_url = url.removeprefix("oci+")
        try:
            parts = urlsplit(base_url)
            port = parts.port
        except ValueError as exc:
            raise OfferCatalogError(f"Invalid OCI catalog URL: {exc}") from exc
        host = parts.hostname
        if (
            parts.username is not None or parts.password is not None or parts.query or parts.fragment
            or not host
            or not (
                (parts.scheme == "https" and host == "ghcr.io" and port in (None, 443))
                or (parts.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"})
            )
        ):
            raise OfferCatalogError("OCI catalog URL must use HTTPS on ghcr.io or HTTP on localhost.")
        name, separator, tag = parts.path.lstrip("/").rpartition(":")
        repository = name if separator else parts.path.lstrip("/")
        self.tag = tag if separator else "latest"
        if not _REPOSITORY.fullmatch(repository) or not _TAG.fullmatch(self.tag):
            raise OfferCatalogError("Invalid OCI catalog repository or tag.")
        self.repository = repository
        self.registry = "https://ghcr.io" if host == "ghcr.io" else f"{parts.scheme}://{parts.netloc}"
        self._token: str | None = None
        super().__init__(base_url, cache_dir=cache_dir, offline=offline)
        self.cache_dir = self.cache_dir.parent / hashlib.sha256(url.encode()).hexdigest()
        self.catalog = OfferCatalog(cache_dir=self.cache_dir, offline=True)

    def _registry_token(self) -> str:
        username = os.environ.get("OPTIMIZEMYCOSTS_GHCR_USERNAME")
        password = os.environ.get("OPTIMIZEMYCOSTS_GHCR_TOKEN")
        if bool(username) != bool(password):
            raise ValueError("Both OPTIMIZEMYCOSTS_GHCR_USERNAME and OPTIMIZEMYCOSTS_GHCR_TOKEN are required.")
        auth = (username, password) if username and password else None
        with httpx.stream(
            "GET", "https://ghcr.io/token",
            params={"service": "ghcr.io", "scope": f"repository:{self.repository}:pull"},
            auth=auth, follow_redirects=False, timeout=60.0,
        ) as response:
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > 16384:
                    raise ValueError("OCI token response exceeds size limit.")
        data = json.loads(content)
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token or len(token) > 8192:
            raise ValueError("Invalid OCI registry token.")
        return token

    def _registry_download(self, path: str, output, maximum: int, *, media_type: str | None = None) -> None:
        try:
            self._stream_registry(path, output, maximum, media_type=media_type)
        except httpx.HTTPError as exc:
            raise ValueError(f"OCI registry request failed: {type(exc).__name__}") from exc

    def _stream_registry(self, path: str, output, maximum: int, *, media_type: str | None = None) -> None:
        url = f"{self.registry}/v2/{self.repository}/{path}"
        headers = {"Accept-Encoding": "identity"}
        if media_type:
            headers["Accept"] = media_type
        for attempt in range(2):
            request_headers = dict(headers)
            if self._token:
                request_headers["Authorization"] = f"Bearer {self._token}"
            with httpx.stream("GET", url, headers=request_headers, follow_redirects=False, timeout=60.0) as response:
                if response.status_code == 401 and self.registry == "https://ghcr.io" and attempt == 0:
                    self._token = self._registry_token()
                    continue
                if response.status_code in {301, 302, 303, 307, 308} and path.startswith("blobs/"):
                    location = response.headers.get("location", "")
                    target = urlsplit(location)
                    if (
                        self.registry != "https://ghcr.io" or target.scheme != "https"
                        or target.hostname != "pkg-containers.githubusercontent.com"
                        or target.username is not None or target.password is not None
                        or target.port not in (None, 443) or target.fragment
                    ):
                        raise ValueError("Unsupported OCI blob redirect.")
                    with httpx.stream(
                        "GET", location, headers={"Accept-Encoding": "identity"},
                        follow_redirects=False, timeout=60.0,
                    ) as redirected:
                        self._write_response(redirected, output, maximum)
                    return
                self._write_response(response, output, maximum)
                return
        raise ValueError("OCI registry authentication failed.")

    @staticmethod
    def _write_response(response: httpx.Response, output, maximum: int) -> None:
        response.raise_for_status()
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > maximum:
                raise ValueError("OCI download exceeds size limit.")
            output.write(chunk)

    @staticmethod
    def _descriptor(value: object, media_type: str, maximum: int) -> dict:
        if not isinstance(value, dict):
            raise ValueError("Invalid OCI descriptor.")
        digest = value.get("digest")
        if (
            value.get("mediaType") != media_type or not isinstance(digest, str)
            or not digest.startswith("sha256:") or not _HASH.fullmatch(digest[7:])
            or type(value.get("size")) is not int or not 0 < value["size"] <= maximum
        ):
            raise ValueError("Invalid OCI descriptor.")
        return value

    @classmethod
    def _index_services(cls, data: object) -> dict[str, dict]:
        if (
            not isinstance(data, dict) or data.get("schemaVersion") != 2
            or data.get("mediaType") != _INDEX or not isinstance(data.get("manifests"), list)
        ):
            raise ValueError("Invalid OCI catalog index.")
        services = {}
        for raw in data["manifests"]:
            desc = cls._descriptor(raw, _MANIFEST, _MAX_MANIFEST)
            annotations = desc.get("annotations")
            service = annotations.get(_ANNOTATION + "service") if isinstance(annotations, dict) else None
            if not isinstance(service, str) or not _CODE.fullmatch(service) or service in services:
                raise ValueError("Invalid or duplicate service in OCI catalog index.")
            services[service] = desc
        return services

    def _index(self) -> dict[str, dict]:
        if self._manifest is not None:
            return self._manifest
        path = self.cache_dir / "oci-index.json"
        try:
            if path.is_file() and (self.offline or OfferCatalog._fresh(path)):
                services = self._index_services(json.loads(path.read_bytes()))
                if not OfferCatalog._fresh(path):
                    self.warnings.append("Using stale OCI catalog index in offline mode.")
            else:
                if self.offline:
                    raise OfferCatalogError("No cached OCI catalog index in offline mode.")
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.cache_dir, delete=False) as out:
                        temporary = Path(out.name)
                        self._registry_download(f"manifests/{self.tag}", out, _MAX_MANIFEST, media_type=_INDEX)
                    services = self._index_services(json.loads(temporary.read_bytes()))
                    os.replace(temporary, path)
                    temporary = None
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            self._manifest = services
            return services
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not load OCI catalog index: {type(exc).__name__}: {exc}") from exc

    def _service_manifest(self, service: str, desc: dict) -> dict:
        digest = desc["digest"][7:]
        path = self.cache_dir / "oci-manifests" / f"{digest}.json"
        try:
            valid_cache = path.is_file() and path.stat().st_size == desc["size"] and _digest(path) == digest
            if not valid_cache:
                if self.offline:
                    raise OfferCatalogError(f"No valid cached OCI manifest for {service} in offline mode.")
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
                        temporary = Path(out.name)
                        self._registry_download(
                            f"manifests/sha256:{digest}", out, desc["size"], media_type=_MANIFEST
                        )
                    if temporary.stat().st_size != desc["size"] or _digest(temporary) != digest:
                        raise ValueError("OCI service manifest size or SHA-256 mismatch.")
                    data = self._service_entries(service, json.loads(temporary.read_bytes()))
                    os.replace(temporary, path)
                    temporary = None
                    return data
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            return self._service_entries(service, json.loads(path.read_bytes()))
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise OfferCatalogError(f"Could not load OCI service manifest {service}: {type(exc).__name__}: {exc}") from exc

    @classmethod
    def _service_entries(cls, service: str, data: object) -> dict:
        if (
            not isinstance(data, dict) or data.get("schemaVersion") != 2
            or data.get("mediaType") != _MANIFEST or data.get("artifactType") != _ARTIFACT
            or not isinstance(data.get("layers"), list)
        ):
            raise ValueError("Invalid OCI service manifest.")
        regions = {}
        for raw in data["layers"]:
            layer = cls._descriptor(raw, _SHARD, _MAX_SHARD)
            annotations = layer.get("annotations")
            if not isinstance(annotations, dict):
                raise ValueError("Invalid OCI shard annotations.")
            region = annotations.get(_ANNOTATION + "region")
            if not isinstance(region, str) or region in regions:
                raise ValueError("Invalid or duplicate OCI region.")
            regions[region] = {
                "sha256": layer["digest"][7:], "size": layer["size"],
                "version": annotations.get(_ANNOTATION + "version"),
                "publication_date": annotations.get(_ANNOTATION + "publication_date"),
                "checked_at": annotations.get(_ANNOTATION + "checked_at"),
            }
        _validate_manifest({"schema_version": 1, "offers": {service: regions}})
        return regions

    def regions(self, service: str) -> dict:
        desc = self._index().get(service)
        if desc is None:
            raise OfferCatalogError(f"OCI catalog does not contain service {service}.")
        regions = self._service_manifest(service, desc)
        return {"regions": {region: {"regionCode": region} for region in regions}}

    def _entry(self, service: str, region: str) -> dict:
        desc = self._index().get(service)
        if desc is None:
            raise OfferCatalogError(f"OCI catalog does not contain service {service}.")
        entry = self._service_manifest(service, desc).get(region)
        if entry is None:
            raise OfferCatalogError(f"OCI catalog does not contain {service}/{region}.")
        return entry

    def _download_shard(self, entry: dict, output) -> None:
        self._registry_download(f"blobs/sha256:{entry['sha256']}", output, entry["size"])
