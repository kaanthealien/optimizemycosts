"""Scanner interface contract.

Every scanner takes a project root and returns a list of Findings. They run
fully locally and never send source code anywhere — this is the Zero-Trust
guarantee the product is built around.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from optimizemycosts.models import Finding


@runtime_checkable
class Scanner(Protocol):
    """Parses a subset of the codebase and emits Findings."""

    name: str

    def scan(self, root: Path) -> list[Finding]:
        """Walk ``root`` and return findings for everything this scanner covers."""
        ...
