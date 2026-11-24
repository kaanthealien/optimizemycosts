"""Application-code scanner.

Targets the AI layer of the brief: finds calls to external LLM providers
(openai, anthropic, google) and flags expensive models used for simple tasks.

Data-handling risks are assessed structurally rather than by guessing whether
source code contains personal data. A hardcoded credential is flagged as a
secret, and external LLM calls are reported for review. Source scanning cannot
determine runtime prompt contents, provider processing locations, or legal
compliance.

Python is parsed with the stdlib ``ast`` module (precise). TypeScript /
JavaScript is scanned with targeted regexes. Nothing is ever sent off the
machine, and secret values are never printed — only their location.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from optimizemycosts.config import (
    CHEAP_ALTERNATIVES,
    EXPENSIVE_MODELS,
    EXTERNAL_LLM_PROVIDERS,
)
from optimizemycosts.models import Category, Finding, Severity

PY_GLOBS = ("*.py",)
TS_GLOBS = ("*.ts", "*.tsx", "*.js", "*.jsx", "*.mjs")

# AWS access key id literal — this IS realistically hardcoded in source.
AWS_ACCESS_KEY_ID_RE = re.compile(r"AKIA[0-9A-Z]{16}")

# Identifier fragments that mark an assignment/keyword as a credential.
SECRET_NAME_FRAGMENTS = (
    "api_key",
    "apikey",
    "api_keys",
    "secret",
    "secret_key",
    "password",
    "passwd",
    "pwd",
    "token",
    "access_key",
    "access_key_id",
    "aws_access_key_id",
    "aws_secret_access_key",
    "openai_api_key",
    "anthropic_api_key",
    "client_secret",
    "private_key",
    "bearer",
    "authorization",
)

# Values that are obviously placeholders, not real secrets.
PLACEHOLDER_SECRET_VALUES = {
    "", "none", "null", "todo", "xxx", "changeme", "change_me", "replace_me",
    "placeholder", "example", "your_key", "your-key", "your_api_key",
    "your-api-key", "your_secret", "test", "demo", "string", "secret",
    "password", "api_key", "redacted", "...", "na", "n/a", "<api_key>",
    "<your-key>", "<secret>", "sk-your-key", "your_openai_api_key",
}

# Real credential providers and their key prefixes.
SECRET_PREFIXES = (
    "sk-",          # OpenAI
    "sk-ant-",      # Anthropic
    "akia", "asia", # AWS access key id
    "ghp_", "gho_", "github_pat_",  # GitHub
    "glpat-",       # GitLab
    "xox",          # Slack
    "aiza",         # Google API key (AIza...)
)

# Map import roots to provider keys in EXTERNAL_LLM_PROVIDERS.
PROVIDER_IMPORTS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google.generativeai": "gemini",
    "google.genai": "gemini",
    "vertexai": "gemini",
    "azure.cognitiveservices.speech": "azure_openai",
}
BOTO3_IMPORTS = ("boto3",)

# Matches model IDs from supported providers; only configured expensive models
# produce recommendations.
MODEL_LITERAL_RE = re.compile(
    r"""["']((?:gpt-[\w.-]+|o\d+[\w.-]*|claude-[\w.-]+|gemini-[\w.-]+))["']""",
    re.IGNORECASE,
)

# Hardcoded secret assignment in TS/JS, e.g. const apiKey = "sk-...".
TS_SECRET_RE = re.compile(
    r'(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*[:=]\s*["\']([^"\']{6,})["\']'
)
TS_SECRET_KW_RE = re.compile(
    r'\b([A-Za-z_$][\w$]*(?:api[_-]?key|secret|password|token|access[_-]?key)[A-Za-z_$\w]*)'
    r'\s*:\s*["\']([^"\']{6,})["\']',
    re.IGNORECASE,
)


def _looks_secret(name: str) -> bool:
    low = name.lower()
    return any(frag in low for frag in SECRET_NAME_FRAGMENTS)


def _is_real_secret(value: str) -> bool:
    v = value.strip()
    if len(v) < 8:
        return False
    if v.lower() in PLACEHOLDER_SECRET_VALUES:
        return False
    if v.startswith("<") and v.endswith(">"):
        return False
    low = v.lower()
    if low.startswith("your-") or low.startswith("your_"):
        return False
    # Template placeholders like ${VAR} / {{VAR}} are not literals.
    if "${" in v or "{{" in v:
        return False
    # Real credentials have a known provider prefix...
    if any(low.startswith(p) for p in SECRET_PREFIXES):
        return True
    # ...or contain digits...
    if any(c.isdigit() for c in v):
        return True
    # ...or are long mixed-case blobs (base64/hex keys, not readable labels).
    has_upper = any(c.isupper() for c in v)
    has_lower = any(c.islower() for c in v)
    return bool(has_upper and has_lower and len(v) >= 16)


class _PyVisitor(ast.NodeVisitor):
    """Collect provider usage, model names, and hardcoded credentials."""

    def __init__(self) -> None:
        self.providers: set[str] = set()
        self.boto3_used: bool = False
        self.model_uses: list[tuple[str, int]] = []  # (model, line)
        self.secrets: list[tuple[str, int]] = []  # (name, line)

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

    def visit_Assign(self, node: ast.Assign) -> None:
        for tgt in node.targets:
            if isinstance(tgt, ast.Name) and _looks_secret(tgt.id):
                if (
                    isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                    and _is_real_secret(node.value.value)
                ):
                    self.secrets.append((tgt.id, node.lineno))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        for kw in node.keywords:
            if kw.arg and _looks_secret(kw.arg):
                if (
                    isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                    and _is_real_secret(kw.value.value)
                ):
                    self.secrets.append((kw.arg, node.lineno))
        model = None
        for kw in node.keywords:
            if kw.arg == "model" and isinstance(kw.value, ast.Constant):
                model = str(kw.value.value)
        if model:
            self.model_uses.append((model, node.lineno))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        # Catch AWS access key ids embedded in any string literal.
        if isinstance(node.value, str) and AWS_ACCESS_KEY_ID_RE.search(node.value):
            self.secrets.append(("aws_access_key_id", node.lineno))
        self.generic_visit(node)


class CodeScanner:
    name = "code"

    def scan(self, root: Path) -> list[Finding]:
        findings: list[Finding] = []
        globs = list(PY_GLOBS) + list(TS_GLOBS)
        seen: set[Path] = set()
        for pattern in globs:
            for path in root.rglob(pattern):
                if (
                    path in seen
                    or path.name.startswith("test_")
                    or path.name.endswith(("_test.py", ".spec.ts", ".test.ts", ".spec.js", ".test.js"))
                    or any(
                        part in {"node_modules", ".venv", "venv", "__pycache__", ".git"}
                        for part in path.parts
                    )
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
        findings.extend(
            self._secret_findings(rel, visitor.secrets)
        )
        for model, line in visitor.model_uses:
            findings.extend(self._model_findings(model, rel, line))
        findings.extend(
            self._compliance_findings(rel, visitor.providers, visitor.secrets)
        )
        if visitor.boto3_used and not rel.startswith("src/optimizemycosts/"):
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
        if 'from "openai"' in text or "require('openai')" in text:
            providers.add("openai")
        if 'from "anthropic' in text or "require('anthropic')" in text:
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

        secrets: list[tuple[str, int]] = []
        for m in TS_SECRET_RE.finditer(text):
            name, value = m.group(1), m.group(2)
            if _looks_secret(name) and _is_real_secret(value):
                secrets.append((name, text.count("\n", 0, m.start()) + 1))
        for m in TS_SECRET_KW_RE.finditer(text):
            secrets.append((m.group(1), text.count("\n", 0, m.start()) + 1))
        for m in AWS_ACCESS_KEY_ID_RE.finditer(text):
            secrets.append(("aws_access_key_id", text.count("\n", 0, m.start()) + 1))

        findings.extend(self._secret_findings(rel, secrets))
        for match in MODEL_LITERAL_RE.finditer(text):
            model = match.group(1)
            line = text.count("\n", 0, match.start()) + 1
            findings.extend(self._model_findings(model, rel, line, providers))
        findings.extend(self._compliance_findings(rel, providers, secrets))
        return findings

    # --- shared finding builders -----------------------------------------

    def _secret_findings(
        self, file: str, secrets: list[tuple[str, int]]
    ) -> list[Finding]:
        out: list[Finding] = []
        seen_lines: set[tuple[str, int]] = set()
        for name, line in secrets:
            key = (name, line)
            if key in seen_lines:
                continue
            seen_lines.add(key)
            out.append(
                Finding(
                    category=Category.HARDCODED_SECRET,
                    severity=Severity.HIGH,
                    title=f"Hardcoded credential '{name}'",
                    description=(
                        f"'{name}' is assigned a literal secret value in source. "
                        "Hardcoded keys leak via git history and cannot be rotated "
                        "or scoped — a common cause of runaway cloud/LLM spend."
                    ),
                    file=file,
                    line=line,
                    recommendation=(
                        "Move the key to an env var or a secrets manager; if it is "
                        "already committed, rotate it immediately."
                    ),
                )
            )
        return out

    def _model_findings(
        self, model: str, file: str, line: int, providers: set[str] | None = None
    ) -> list[Finding]:
        providers = providers or set()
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

    def _compliance_findings(
        self,
        file: str,
        providers: set[str],
        secrets: list[tuple[str, int]],
    ) -> list[Finding]:
        external = [p for p in providers if p in EXTERNAL_LLM_PROVIDERS]
        if not external:
            return []

        out: list[Finding] = []
        provider_names = ", ".join(external)
        if secrets:
            out.append(
                Finding(
                    category=Category.COMPLIANCE_RISK,
                    severity=Severity.HIGH,
                    title="Hardcoded credential + external LLM call",
                    description=(
                        f"This file uses {provider_names} and contains a hardcoded "
                        "credential. Prompts are sent to an external provider, but "
                        "source scanning cannot determine their contents or where "
                        "requests are processed. Review provider data handling and "
                        "applicable privacy requirements."
                    ),
                    file=file,
                    line=secrets[0][1] if secrets else 0,
                    recommendation=(
                        "Move the key to an environment variable or secrets manager; "
                        "review prompt contents, provider processing settings, and "
                        "applicable privacy requirements before sending sensitive data."
                    ),
                )
            )
        else:
            out.append(
                Finding(
                    category=Category.COMPLIANCE_RISK,
                    severity=Severity.MEDIUM,
                    title="External LLM calls may send prompt data to a provider",
                    description=(
                        f"This file calls {provider_names}. Whether prompts contain "
                        "personal or regulated data, and where requests are processed, "
                        "cannot be determined from source alone."
                    ),
                    file=file,
                    recommendation=(
                        "Review actual prompts and provider data-handling and "
                        "processing-location settings before sending sensitive data."
                    ),
                )
            )
        return out
