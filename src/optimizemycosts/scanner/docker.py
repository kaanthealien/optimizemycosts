"""Docker scanner — parses Dockerfile and docker-compose files.

Cost-relevant Docker signals are narrower than Terraform's. We flag GPU
reservations on always-on services (candidates for spot or local quantized
models), missing resource limits (no ceiling = unpredictable spend), and
non-reproducible ``:latest`` base images.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from optimizemycosts.models import Category, Finding, Severity

COMPOSE_FILES = (
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
)
DOCKERFILE_GLOBS = ("Dockerfile", "Dockerfile.*", "*.Dockerfile")


class DockerScanner:
    name = "docker"

    def scan(self, root: Path) -> list[Finding]:
        findings: list[Finding] = []
        findings.extend(self._scan_compose(root))
        findings.extend(self._scan_dockerfiles(root))
        return findings

    # --- compose ----------------------------------------------------------

    def _scan_compose(self, root: Path) -> list[Finding]:
        out: list[Finding] = []
        for name in COMPOSE_FILES:
            for path in root.rglob(name):
                if ".git" in path.parts:
                    continue
                try:
                    data = yaml.safe_load(path.read_text())
                except (yaml.YAMLError, UnicodeDecodeError):
                    continue
                if not isinstance(data, dict):
                    continue
                rel = str(path.relative_to(root))
                for svc_name, svc in (data.get("services") or {}).items():
                    if not isinstance(svc, dict):
                        continue
                    out.extend(self._scan_service(svc_name, svc, rel))
        return out

    def _scan_service(self, name: str, svc: dict, file: str) -> list[Finding]:
        out: list[Finding] = []
        deploy = svc.get("deploy") or {}
        reservations = (deploy.get("resources") or {}).get("reservations") or {}
        devices = reservations.get("devices") or []

        gpu_device = any(
            isinstance(d, dict)
            and (str(d.get("driver", "")).lower() == "nvidia" or "gpu" in str(d.get("capabilities", [])).lower())
            for d in devices
        )
        if gpu_device:
            out.append(
                Finding(
                    category=Category.OVER_PROVISIONING,
                    severity=Severity.MEDIUM,
                    title=f"GPU reserved for always-on service '{name}'",
                    description=(
                        f"'{name}' reserves a GPU. Always-on GPU containers are "
                        "expensive; inference workloads may fit a local quantized "
                        "model on CPU."
                    ),
                    file=file,
                    resource_name=name,
                    recommendation="Evaluate a local quantized model or GPU spot pricing; remove the reservation if unused.",
                )
            )

        limits = (deploy.get("resources") or {}).get("limits")
        if limits is None:
            # Only nag for services that look like long-running app containers.
            has_limits = bool(limits)
            if not has_limits and (svc.get("image") or svc.get("build")):
                out.append(
                    Finding(
                        category=Category.OVER_PROVISIONING,
                        severity=Severity.LOW,
                        title=f"Service '{name}' has no resource limits",
                        description=(
                            "No cpu/mem limits set; a runaway process can inflate "
                            "host sizing and cost."
                        ),
                        file=file,
                        resource_name=name,
                        recommendation="Set deploy.resources.limits (cpus, memory).",
                    )
                )
        return out

    # --- Dockerfile -------------------------------------------------------

    def _scan_dockerfiles(self, root: Path) -> list[Finding]:
        out: list[Finding] = []
        seen: set[Path] = set()
        for pat in DOCKERFILE_GLOBS:
            for path in root.rglob(pat):
                if path in seen or ".git" in path.parts:
                    continue
                seen.add(path)
                out.extend(self._scan_one_dockerfile(path, root))
        return out

    def _scan_one_dockerfile(self, path: Path, root: Path) -> list[Finding]:
        out: list[Finding] = []
        try:
            lines = path.read_text().splitlines()
        except UnicodeDecodeError:
            return []
        rel = str(path.relative_to(root))
        for i, raw in enumerate(lines, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.upper().startswith("FROM "):
                image = line.split(None, 1)[1].split()[0]
                tag = image.rsplit(":", 1)[-1] if ":" in image else ""
                if tag in ("latest", ""):
                    out.append(
                        Finding(
                            category=Category.STORAGE,
                            severity=Severity.LOW,
                            title=f"Non-pinned base image '{image}'",
                            description=(
                                "Pinning avoids surprise rebuilds from upstream "
                                "changes; unpinned images also drift in size/cost."
                            ),
                            file=rel,
                            line=i,
                            recommendation="Pin to a specific tag and digest, e.g. python:3.12-slim@sha256:...",
                        )
                    )
        return out
