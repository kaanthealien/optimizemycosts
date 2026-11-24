"""Core data models shared across scanners, pricing, and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Severity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Category(str, Enum):
    """What kind of waste or risk a finding represents."""

    OVER_PROVISIONING = "over-provisioning"
    NETWORKING = "networking"
    STORAGE = "storage"
    AI_MODEL_CHOICE = "ai-model-choice"
    COMPLIANCE_RISK = "compliance-risk"
    DATA_TRANSFER = "data-transfer"
    HARDCODED_SECRET = "hardcoded-secret"
    COST_CHANGE = "cost-change"


class Currency(str, Enum):
    USD = "USD"
    TRY = "TRY"


@dataclass
class Finding:
    """A single cost issue or compliance risk detected in the user's code.

    Scanners produce these; the report layer renders them. Cost figures are
    optional because some findings (e.g. compliance risks) are qualitative.
    """

    category: Category
    severity: Severity
    title: str
    description: str
    file: str = ""
    line: int = 0
    recommendation: str = ""
    resource_type: str = ""
    resource_name: str = ""
    region: str = ""
    current_monthly_cost: Optional[float] = None
    optimized_monthly_cost: Optional[float] = None
    current_currency: Currency = Currency.USD
    evidence: str = ""
    assumptions: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    @property
    def estimated_monthly_savings(self) -> Optional[float]:
        """Savings derived from current vs. optimized cost, if both present."""
        if self.current_monthly_cost is None or self.optimized_monthly_cost is None:
            return None
        diff = self.current_monthly_cost - self.optimized_monthly_cost
        return round(diff, 2) if diff > 0 else None

    @property
    def estimated_monthly_change(self) -> Optional[float]:
        """Signed after-minus-before monthly change when both prices are known."""
        if self.current_monthly_cost is None or self.optimized_monthly_cost is None:
            return None
        return round(self.optimized_monthly_cost - self.current_monthly_cost, 2)

    def with_location(self, file: str, line: int = 0) -> "Finding":
        """Return a copy tagged with source location (builder-style)."""
        self.file = file
        self.line = line
        return self
