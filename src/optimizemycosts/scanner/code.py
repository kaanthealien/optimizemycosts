"""Application-code scanner.

Targets the AI layer of the brief: finds calls to foreign LLM providers
(openai, anthropic, google), flags expensive models used for simple tasks,
and raises KVKK risk when personal-data-looking content is sent abroad.

Python is parsed with the stdlib ``ast`` module (precise). TypeScript /
JavaScript is scanned with targeted regexes (good-enough coverage without a
full JS parser dependency). Nothing is ever sent off the machine.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from optimizemycosts.config import (
    CHEAP_ALTERNATIVES,
    EXPENSIVE_MODELS,
    FOREIGN_LLM_PROVIDERS,
)
from optimizemycosts.models import Category, Finding, Severity

# File globs each code scanner handles.
PY_GLOBS = ("*.py",)
TS_GLOBS = ("*.ts", "*.tsx", "*.js", "*.jsx", "*.mjs")

# Heuristic personal-data signals (Turkish context aware).
PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("email address", re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")),
    ("Turkish phone number", re.compile(r"\+?90\d{10}")),
    ("Turkish ID number (T.C. Kimlik No)", re.compile(r"\b\d{11}\b")),
    ("IBAN (TR)", re.compile(r"\bTR\d{2}\s?\d{4}(?:\s?\d{4}){4,6}\d{0,2}\b")),
    ("Turkish VAT number (VKN)", re.compile(r"\b\d{10}\b")),
]
PII_KEYWORDS = (
    "kimlik",
    "tc no",
    "vergi",
    "pasaport",
    "ad soyad",
    "phone",
    "telefon",
    "patient",
    "hasta",
    "customer email",
)

# Map import roots to provider keys in FOREIGN_LLM_PROVIDERS.
PROVIDER_IMPORTS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google.generativeai": "gemini",
    "google.genai": "gemini",
    "vertexai": "gemini",
    "azure.cognitiveservices.speech": "azure_openai",
}
BOTO3_IMPORTS = ("boto3",)

# Matches model names passed as string literals, e.g. model="gpt-4o".
MODEL_LITERAL_RE = re.compile(
    r'["\']((?:gpt-4o|gpt-4-turbo|gpt-4|gpt-3\.5|o1|o3|claude-3-opus'
    r"|claude-3-5-sonnet|claude-3-haiku|gemini-1\.5-pro|gemini-2)"
    r'[\w.-]*)["\']'
)


class _PyVisitor(ast.NodeVisitor):
    """Collect provider usage, model names, and personal-data string literals."""

    def __init__(self) -> None:
        self.providers: set[str] = set()
        self.boto3_used: bool = False
        self.model_uses: list[tuple[str, int]] = []  # (model, line)
        self.pii_hits: list[tuple[str, int]] = []  # (label, line)
        self.pii_keyword_lines: list[int] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".")[0]
            if alias.name in PROVIDER_IMPORTS or root in PROVIDER_IMPORTS:
                self.providers.add(
                    PROVIDER_IMPORTS.get(alias.name, PROVIDER_IMPORTS.get(root, root))
                )
            if alias.name in BOTO3_IMPORTS or root in BOTO3_IMPORTS:
                self.boto3_used = True
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        root = mod.split(".")[0]
        if mod in PROVIDER_IMPORTS or root in PROVIDER_IMPORTS:
            self.providers.add(PROVIDER_IMPORTS.get(mod, PROVIDER_IMPORTS.get(root, root)))
        if mod in BOTO3_IMPORTS or root in BOTO3_IMPORTS:
            self.boto3_used = True
        self.generic_visit(node)

    def _model_from_kwargs(self, keywords: list[ast.keyword]) -> str | None:
        for kw in keywords:
            if kw.arg == "model" and isinstance(kw.value, ast.Constant):
                return str(kw.value.value)
        return None

    def visit_Call(self, node: ast.Call) -> None:
        model = self._model_from_kwargs(getattr(node, "keywords", []))
        if model:
            self.model_uses.append((model, node.lineno))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            text = node.value
            for label, pat in PII_PATTERNS:
                if pat.search(text):
                    self.pii_hits.append((label, node.lineno))
                    break
            low = text.lower()
            if any(kw in low for kw in PII_KEYWORDS):
                self.pii_keyword_lines.append(node.lineno)
        self.generic_visit(node)


class CodeScanner:
    name = "code"

    def scan(self, root: Path) -> list[Finding]:
        findings: list[Finding] = []
        globs = list(PY_GLOBS) + list(TS_GLOBS)
        seen: set[Path] = set()
        for pattern in globs:
            for path in root.rglob(pattern):
                if path in seen or any(
                    part in {"node_modules", ".venv", "venv", "__pycache__", ".git"}
                    for part in path.parts
                ):
                    continue
                seen.add(path)
                if path.suffix == ".py":
                    findings.extend(self._scan_python(path, root))
                else:
                    findings.extend(self._scan_ts(path, root))
        return findings

    # --- Python -----------------------------------------------------------

    def _scan_python(self, path: Path, root: Path) -> list[Finding]:
        try:
            source = path.read_text()
            tree = ast.parse(source, filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            return []
        rel = str(path.relative_to(root))
        visitor = _PyVisitor()
        visitor.visit(tree)

        findings: list[Finding] = []
        for model, line in visitor.model_uses:
            findings.extend(
                self._model_findings(model, rel, line, visitor.providers)
            )
        findings.extend(
            self._kvkk_findings(
                rel,
                visitor.providers,
                visitor.pii_hits,
                visitor.pii_keyword_lines,
                language="python",
            )
        )
        if visitor.boto3_used:
            findings.append(
                Finding(
                    category=Category.DATA_TRANSFER,
                    severity=Severity.LOW,
                    title="boto3 AWS SDK usage detected",
                    description=(
                        "Direct boto3 usage found. Confirm resources are provisioned "
                        "via IaC, not ad-hoc scripts, to avoid untracked spend."
                    ),
                    file=rel,
                    recommendation="Move resource creation into Terraform and use boto3 only for runtime data plane calls.",
                )
            )
        return findings

    # --- TypeScript / JavaScript -----------------------------------------

    def _scan_ts(self, path: Path, root: Path) -> list[Finding]:
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            return []
        rel = str(path.relative_to(root))
        findings: list[Finding] = []

        providers: set[str] = set()
        if "from \"openai\"" in text or 'from "openai"' in text or "require('openai')" in text:
            providers.add("openai")
        if "from \"@anthropic" in text or "require('anthropic')" in text:
            providers.add("anthropic")
        if "google/generativeai" in text or "@google/generative-ai" in text:
            providers.add("gemini")
        if "aws-sdk" in text or "@aws-sdk" in text:
            findings.append(
                Finding(
                    category=Category.DATA_TRANSFER,
                    severity=Severity.LOW,
                    title="AWS SDK usage detected",
                    description="AWS SDK calls found; ensure resources are provisioned via IaC.",
                    file=rel,
                    recommendation="Prefer IaC for resource lifecycle; keep SDK for data plane only.",
                )
            )

        for match in MODEL_LITERAL_RE.finditer(text):
            model = match.group(1)
            line = text.count("\n", 0, match.start()) + 1
            findings.extend(self._model_findings(model, rel, line, providers))

        pii_hits = []
        for label, pat in PII_PATTERNS:
            for m in pat.finditer(text):
                pii_hits.append((label, text.count("\n", 0, m.start()) + 1))
        kw_lines = [
            text.count("\n", 0, m.start()) + 1
            for kw in PII_KEYWORDS
            for m in re.finditer(re.escape(kw), text, re.IGNORECASE)
        ]
        findings.extend(self._kvkk_findings(rel, providers, pii_hits, kw_lines, "TS/JS"))
        return findings

    # --- shared finding builders -----------------------------------------

    def _model_findings(
        self, model: str, file: str, line: int, providers: set[str]
    ) -> list[Finding]:
        out: list[Finding] = []
        key = model.lower()
        if key in EXPENSIVE_MODELS or model.lower() in EXPENSIVE_MODELS:
            alt = CHEAP_ALTERNATIVES.get(key) or CHEAP_ALTERNATIVES.get(model.lower())
            out.append(
                Finding(
                    category=Category.AI_MODEL_CHOICE,
                    severity=Severity.MEDIUM,
                    title=f"Expensive model '{model}' may be overkill",
                    description=(
                        f"'{model}' is used. For summarize/classify/FAQ tasks a "
                        f"smaller model suffices."
                    ),
                    file=file,
                    line=line,
                    recommendation=(
                        f"Switch to '{alt}' or a local quantized model for simple tasks."
                        if alt
                        else "Switch to a smaller model for simple tasks."
                    ),
                    meta={"model": model, "alternative": alt},
                )
            )
        return out

    def _kvkk_findings(
        self,
        file: str,
        providers: set[str],
        pii_hits: list[tuple[str, int]],
        kw_lines: list[int],
        language: str,
    ) -> list[Finding]:
        foreign = [p for p in providers if p in FOREIGN_LLM_PROVIDERS]
        if not foreign:
            return []

        out: list[Finding] = []
        sensitive = bool(pii_hits) or bool(kw_lines)
        if sensitive:
            sev = Severity.HIGH
            samples = ", ".join(label for label, _ in pii_hits[:3]) or "personal-data keywords"
            out.append(
                Finding(
                    category=Category.KVKK_RISK,
                    severity=sev,
                    title="Personal data likely sent to a foreign LLM provider (KVKK)",
                    description=(
                        f"This file uses {', '.join(foreign)} and contains "
                        f"personal-data signals ({samples}). Sending personal "
                        "data abroad without a legal basis and explicit consent "
                        "breaches KVKK Art. 9."
                    ),
                    file=file,
                    line=(pii_hits[0][1] if pii_hits else (kw_lines[0] if kw_lines else 0)),
                    recommendation=(
                        "Strip/redact PII before the call, route through a "
                        "TR-hosted gateway, or use a local quantized model "
                        "(Phi-4-mini / Llama 4-bit) so data never leaves the machine."
                    ),
                )
            )
        else:
            sev = Severity.LOW
            info = FOREIGN_LLM_PROVIDERS[foreign[0]]
            out.append(
                Finding(
                    category=Category.KVKK_RISK,
                    severity=sev,
                    title=f"LLM calls route data to {info['country']} provider",
                    description=(
                        f"Using {', '.join(foreign)} means prompts transit "
                        f"{info['country']}. Verify no personal data is included."
                    ),
                    file=file,
                    recommendation=(
                        "Audit prompts for PII; prefer a local quantized model for "
                        "any task touching personal data."
                    ),
                )
            )
        return out
