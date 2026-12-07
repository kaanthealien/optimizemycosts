"""Resolve a conservative, local-only subset of Terraform and Terragrunt."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import hcl2
import yaml
from lark.exceptions import LarkError

from optimizemycosts.scanner import expressions
from optimizemycosts.scanner.terraform import _scalar, _unquote

_REGION = re.compile(r"^[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+$")
_PROVIDER_REFERENCE = re.compile(r"^(?:\$\{(aws(?:\.[A-Za-z_][A-Za-z0-9_-]*)?)\}|(aws(?:\.[A-Za-z_][A-Za-z0-9_-]*)?))$")
_REFERENCE = re.compile(r"^\$\{(var|local|each|count|module)\.([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\}$")
_SKIP = {".terraform", ".terragrunt-cache", ".git", ".venv", "venv", "node_modules"}
ProviderRegions = dict[str, tuple[str | None, bool, bool]]


def _literal_region(value: object) -> str | None:
    region = _scalar(value)
    return region if isinstance(region, str) and _REGION.fullmatch(region) else None


def _provider_regions(documents: list[tuple[Path, dict]]) -> ProviderRegions:
    providers: ProviderRegions = {}
    for _, document in documents:
        blocks = document.get("provider", [])
        if isinstance(blocks, dict):
            blocks = [blocks]
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            for name, config in block.items():
                if _scalar(name) != "aws" or not isinstance(config, dict):
                    continue
                alias = _scalar(config.get("alias"))
                if alias is not None and (
                    not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", alias)
                ):
                    continue
                key = f"aws.{alias}" if alias else "aws"
                if key in providers:
                    providers[key] = (None, True, False)
                else:
                    providers[key] = (_literal_region(config.get("region")), "region" in config, True)
    return providers


def _resource_region(
    attributes: dict, providers: ProviderRegions, assumed_region: str, *, assume_unresolved: bool = False,
) -> tuple[str | None, str | None, str | None]:
    """(region, source, error). ``assume_unresolved`` applies the user's explicit --region to a provider
    region that is configured but cannot be resolved statically; the row reports it as user-assumed."""
    reference = "aws"
    if "provider" in attributes:
        value = _scalar(attributes["provider"])
        match = _PROVIDER_REFERENCE.fullmatch(value) if isinstance(value, str) else None
        if match is None:
            return None, None, "Explicit provider reference cannot be resolved."
        reference = match.group(1) or match.group(2)
        if reference != "aws" and reference not in providers:
            return None, None, "Explicit provider configuration cannot be resolved."
    if reference in providers and not providers[reference][2]:
        return None, None, "Duplicate provider configuration cannot be resolved."
    # In Terraform a null argument is the same as an omitted one, so region = null uses the provider.
    if "region" in attributes and _scalar(attributes["region"]) is not None:
        region = _literal_region(attributes["region"])
        if region is None:
            return None, None, "Explicit resource region cannot be resolved to a literal."
        return region, "resource", None
    if reference in providers:
        region, specified, _ = providers[reference]
        if region is not None:
            return region, "provider", None
        if specified or reference != "aws":
            if assume_unresolved:
                return assumed_region, "user-assumed", None
            return None, None, (
                "Provider region cannot be resolved to a literal; pass --region to assume one explicitly."
            )
    return assumed_region, "assumed", None


@dataclass
class StaticModule:
    prefix: str
    documents: list[tuple[Path, dict]]
    providers: ProviderRegions
    # Scopes of the module, so an expression that mixes var/local with each/count can still be resolved
    # when its instance context is known.
    variables: dict = field(default_factory=dict)
    locals: dict = field(default_factory=dict)


def _blocks(document: dict, kind: str) -> list[tuple[str, dict]]:
    blocks = document.get(kind, [])
    if isinstance(blocks, dict):
        blocks = [blocks]
    result = []
    if isinstance(blocks, list):
        for block in blocks:
            if isinstance(block, dict):
                result.extend(
                    (str(_unquote(name)), value)
                    for name, value in block.items()
                    if name != "__is_block__" and isinstance(value, dict)
                )
    return result


def _read_hcl(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as stream:
            result = hcl2.load(stream)
    except (OSError, UnicodeError, ValueError, LarkError, RecursionError) as exc:
        raise ValueError(f"Could not parse {path}: {exc}") from exc
    if not isinstance(result, dict):
        raise ValueError(f"Invalid HCL document: {path}.")
    return _strip_comments(result)


def _strip_comments(value: Any) -> Any:
    """python-hcl2 reports comments as ``__comments__``/``__inline_comments__`` keys; they are not configuration."""
    if isinstance(value, dict):
        return {
            key: _strip_comments(item) for key, item in value.items()
            if not (isinstance(key, str) and key.startswith("__") and key.endswith("comments__"))
        }
    if isinstance(value, list):
        return [_strip_comments(item) for item in value]
    return value


_CONVERSION = re.compile(
    r"^\$\{(tostring|tonumber)\(\s*((?:var|local|each|count)\.[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\)\}$"
)


def _convert(function: str, inner: Any, original: str) -> Any:
    """Apply tostring/tonumber to a resolved scalar; anything unresolved stays as the original text."""
    if isinstance(inner, bool) or not isinstance(inner, (str, int, float)):
        return original
    if isinstance(inner, str) and inner.startswith("${"):
        return original
    if function == "tostring":
        return str(inner)
    try:
        number = float(inner)
    except ValueError:
        return original
    if number != number or number in (float("inf"), float("-inf")):
        return original
    return int(number) if number.is_integer() else number


def _plain(value: Any) -> Any:
    """Drop python-hcl2 string quoting in a resolved value, including map keys."""
    if isinstance(value, str):
        return _unquote(value)
    if isinstance(value, dict):
        return {_unquote(key): _plain(item) for key, item in value.items() if key != "__is_block__"}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _resolve(value: Any, variables: dict, locals_: dict, context: dict | None = None) -> Any:
    if isinstance(value, str):
        match = _REFERENCE.fullmatch(_unquote(value))
        if match:
            scopes = {"var": variables, "local": locals_, **(context or {})}
            current: Any = scopes.get(match.group(1), {})
            for segment in match.group(2).split("."):
                if not isinstance(current, dict):
                    return value
                matching = [key for key in current if _unquote(key) == segment]
                if len(matching) != 1:
                    return value
                current = current[matching[0]]
            return current
        converted = _CONVERSION.fullmatch(_unquote(value))
        if converted:
            inner = _resolve("${" + converted.group(2) + "}", variables, locals_, context)
            return _convert(converted.group(1), inner, value)
        text = _unquote(value)
        if (
            isinstance(text, str) and text.startswith("${") and text.endswith("}")
            and any(marker in text for marker in "?=!<>&|()[]{}+-*/%")
        ):
            try:
                return expressions.evaluate(
                    text[2:-1], lambda ref: _plain(_resolve("${" + ref + "}", variables, locals_, context)),
                )
            except expressions.Unresolved:
                return value
        if isinstance(text, str) and "${" in text and "%{" not in text:
            try:
                return expressions.evaluate(
                    json.dumps(text), lambda ref: _plain(_resolve("${" + ref + "}", variables, locals_, context)),
                )
            except expressions.Unresolved:
                return value
        return value
    if isinstance(value, list):
        return [_resolve(item, variables, locals_, context) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, variables, locals_, context) for key, item in value.items()}
    return value


def _locals(documents: list[tuple[Path, dict]], variables: dict, context: dict | None = None) -> dict:
    raw = {}
    for _, document in documents:
        blocks = document.get("locals", [])
        if isinstance(blocks, dict):
            blocks = [blocks]
        if isinstance(blocks, list):
            for block in blocks:
                if isinstance(block, dict):
                    for key, value in block.items():
                        if key != "__is_block__":
                            name = str(_unquote(key))
                            if name in raw:
                                raise ValueError(f"Duplicate local definition: {name}.")
                            raw[name] = value
    resolved: dict[str, Any] = {}
    for _ in range(len(raw) + 1):
        next_values = {name: _resolve(value, variables, resolved, context) for name, value in raw.items()}
        if next_values == resolved:
            break
        resolved = next_values
    return resolved


def _optional_attribute_defaults(type_expression: object) -> tuple[str, dict[str, Any]]:
    if not isinstance(type_expression, str):
        return "object", {}
    text = type_expression.strip()
    if text.startswith("${") and text.endswith("}"):
        text = text[2:-1].strip()
    collection = "object"
    for kind in ("map", "list", "set"):
        if text.startswith(f"{kind}(") and text.endswith(")"):
            collection = kind
            text = text[len(kind) + 1:-1].strip()
            break
    if not (text.startswith("object({") and text.endswith("})")):
        return collection, {}
    body = text[len("object({"):-2]
    parts, depth, start, quote = [], 0, 0, False
    for index, char in enumerate(body):
        if char == '"':
            quote = not quote
        elif quote:
            continue
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char in ",\n" and depth == 0:
            parts.append(body[start:index])
            start = index + 1
    parts.append(body[start:])
    defaults = {}
    for part in parts:
        name, separator, expression = part.partition("=")
        expression = expression.strip()
        if not separator or not expression.startswith("optional(") or not expression.endswith(")"):
            continue
        inner = expression[len("optional("):-1]
        depth, quote, separator_index = 0, False, None
        for index, char in enumerate(inner):
            if char == '"':
                quote = not quote
            elif quote:
                continue
            elif char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
            elif char == "," and depth == 0:
                separator_index = index
                break
        if not name.strip().isidentifier():
            continue
        if separator_index is None:
            defaults[name.strip()] = None
            continue
        default_expression = inner[separator_index + 1:].strip()
        try:
            defaults[name.strip()] = expressions.evaluate(
                default_expression, lambda reference: "${" + reference + "}",
            )
        except expressions.Unresolved:
            continue
    return collection, defaults


def _module_variables(documents: list[tuple[Path, dict]], supplied: dict, *, unknown_defaults: bool = False) -> dict:
    variables = {}
    nonnullable_defaults = {}
    optional_attributes: dict[str, tuple[str, dict[str, Any]]] = {}
    for _, document in documents:
        for name, config in _blocks(document, "variable"):
            if name in variables:
                raise ValueError(f"Duplicate variable definition: {name}.")
            variables[name] = f"${{var.{name}}}" if unknown_defaults else config.get("default", f"${{var.{name}}}")
            if config.get("nullable") is False and config.get("default") is not None:
                nonnullable_defaults[name] = config["default"]
            optional_attributes[name] = _optional_attribute_defaults(config.get("type"))
    variables.update(supplied)
    for name, default in nonnullable_defaults.items():
        if variables.get(name) is None:
            variables[name] = default
    for name, (collection, attributes) in optional_attributes.items():
        value = variables.get(name)
        if not attributes:
            continue

        def apply_defaults(item: dict) -> dict:
            resolved = {**attributes, **item}
            resolved.update({key: default for key, default in attributes.items() if item.get(key) is None})
            return resolved

        if collection == "object" and isinstance(value, dict):
            variables[name] = apply_defaults(value)
        elif collection == "map" and isinstance(value, dict):
            variables[name] = {
                key: apply_defaults(item) if isinstance(item, dict) else item
                for key, item in value.items()
            }
        elif collection in {"list", "set"} and isinstance(value, list):
            variables[name] = [
                apply_defaults(item) if isinstance(item, dict) else item
                for item in value
            ]
    return variables


def _automatic_tfvars(root: Path) -> dict:
    paths = [root / "terraform.tfvars", root / "terraform.tfvars.json"]
    paths.extend(sorted([*root.glob("*.auto.tfvars"), *root.glob("*.auto.tfvars.json")]))
    values = {}
    for path in paths:
        if not path.is_file():
            continue
        if path.suffix == ".json":
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError) as exc:
                raise ValueError(f"Could not parse {path}: {exc}") from exc
            if not isinstance(document, dict):
                raise ValueError(f"Invalid variable file: {path}.")
        else:
            document = _read_hcl(path)
        values.update({str(_unquote(key)): value for key, value in document.items()})
    return values


def _local_source(base: Path, source: Any) -> Path | None:
    source = _scalar(source)
    if not isinstance(source, str) or not source.startswith(("./", "../")) or "${" in source:
        return None
    return (base / source).resolve()


_REGISTRY_HOST = "registry.terraform.io/"
_VERSION_PIN = re.compile(r"^=?\s*v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$")


def _normalize_source(source: str) -> str:
    """Terraform records public registry sources with their host; the configuration usually omits it."""
    return source[len(_REGISTRY_HOST):] if source.startswith(_REGISTRY_HOST) else source


def _split_remote_source(source: str) -> tuple[str, str, str | None] | None:
    """(base, subdirectory, ref) of a remote source such as ``git::https://host/repo.git//aws/eks?ref=v1``.

    Accepts ``ref`` and ``depth`` query parameters (plus ``version`` for ``tfr://`` registry sources);
    a subdirectory may not leave the source.
    """
    base, _, query = source.partition("?")
    is_tfr = base.startswith("tfr://")
    ref = None
    if query:
        for item in query.split("&"):
            key, _, value = item.partition("=")
            if (key == "ref" or (is_tfr and key == "version")) and value and ref is None:
                ref = value
            elif key != "depth":
                return None
    scheme = base.find("://")
    split = base.find("//", scheme + 3 if scheme >= 0 else 0)
    subdirectory = ""
    if split >= 0:
        base, subdirectory = base[:split], base[split + 2:].strip("/")
        if subdirectory == ".":
            subdirectory = ""
    if not base or any(part in {"", ".", ".."} for part in subdirectory.split("/") if subdirectory):
        return None
    return base, subdirectory, ref


@dataclass(frozen=True)
class _InstalledModule:
    source: str
    version: str | None
    directory: Path


def _installed_modules(root_module: Path) -> dict[str, _InstalledModule]:
    """Remote modules installed by ``terraform init`` (``.terraform/modules/modules.json``).

    Only entries whose directory stays inside ``.terraform/modules`` are used; local module
    entries are resolved from the configuration itself.
    """
    manifest = root_module / ".terraform" / "modules" / "modules.json"
    if not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    installed_root = (root_module / ".terraform" / "modules").resolve()
    result = {}
    for entry in data.get("Modules", []) if isinstance(data, dict) else []:
        if not isinstance(entry, dict):
            continue
        key, source, directory = entry.get("Key"), entry.get("Source"), entry.get("Dir")
        version = entry.get("Version")
        if not (isinstance(key, str) and key and isinstance(source, str) and isinstance(directory, str)):
            continue
        target = (root_module / directory).resolve()
        if target.is_relative_to(installed_root) and target.is_dir():
            result[key] = _InstalledModule(source, version if isinstance(version, str) else None, target)
    return result


def _terragrunt_cached_source(unit_dir: Path, source: str) -> tuple[Path | None, str | None]:
    """The working directory ``terragrunt init`` downloaded for a remote source, or a reason it is unusable."""
    parts = _split_remote_source(source)
    if parts is None:
        return None, "Terragrunt source query parameters other than ref are not supported."
    cache = unit_dir / ".terragrunt-cache"
    if not cache.is_dir():
        return None, None
    subdirectory = parts[1]
    candidates = []
    for download in sorted(path for path in cache.glob("*/*") if path.is_dir()):
        working = (download / subdirectory).resolve() if subdirectory else download.resolve()
        if working.is_relative_to(download.resolve()) and working.is_dir() and any(working.glob("*.tf")):
            candidates.append(working)
    if len(candidates) > 1:
        return None, (
            "Several .terragrunt-cache entries match this source; remove stale entries or run terragrunt init again."
        )
    return (candidates[0], None) if candidates else (None, None)


def load_module_source_map(path: Path) -> dict[str, Path]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate module source mapping: {key}.")
            result[key] = value
        return result

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read module source map: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError("Module source map must be a non-empty JSON object.")
    mappings = {}
    for source, target in data.items():
        if (
            not isinstance(source, str) or not source or source != source.strip()
            or source.startswith(("./", "../")) or "${" in source
            or not isinstance(target, str) or not target or target != target.strip()
        ):
            raise ValueError("Module source map requires literal remote source keys and local directory paths.")
        directory = (path.parent / target).resolve()
        if not directory.is_dir():
            raise ValueError(f"Mapped module directory is not available: {target}.")
        mappings[source] = directory
    return mappings


_TOKEN = re.compile(r'\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_][A-Za-z0-9_]*)|([(),]))')
_DATA_SUFFIXES = {".yaml", ".yml", ".json"}
_MAX_DATA_BYTES = 1 << 20


class _Unresolved(Exception):
    """An expression uses something the static Terragrunt evaluator does not support."""


def _repo_root(unit_dir: Path, root: Path) -> Path | None:
    repo = next((p for p in (unit_dir, *unit_dir.parents) if (p / ".git").exists()), None)
    if repo is None:
        return None
    resolved = repo.resolve()
    return resolved if resolved.is_relative_to(root) else None


def _evaluate_terragrunt_string(
    text: str, file_dir: Path, unit_dir: Path, root: Path, seen: frozenset[Path] = frozenset(),
) -> str:
    """Evaluate a string containing one or more `${...}` Terragrunt function interpolations."""
    if "${" not in text:
        return text
    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        start = text.find("${", pos)
        if start == -1:
            out.append(text[pos:])
            break
        out.append(text[pos:start])
        depth = 1
        i = start + 2
        in_str = False
        while i < length and depth > 0:
            ch = text[i]
            if in_str:
                if ch == "\\" and i + 1 < length:
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
            i += 1
        if depth != 0:
            raise _Unresolved
        val = _evaluate_terragrunt_expression(text[start:i], file_dir, unit_dir, root, seen)
        if not isinstance(val, str):
            raise _Unresolved
        out.append(val)
        pos = i
    return "".join(out)


def _evaluate_terragrunt_expression(
    text: str, file_dir: Path, unit_dir: Path, root: Path, seen: frozenset[Path] = frozenset(),
) -> Any:
    """Evaluate a small, side-effect-free subset of Terragrunt functions.

    Supported: merge(), yamldecode(), jsondecode(), file(), find_in_parent_folders(),
    get_terragrunt_dir(), get_repo_root(), dirname(), read_terragrunt_config() and string
    literals. File reads are strictly bounded inside the scanned root; anything else raises
    _Unresolved so the caller keeps the value unresolved.
    """
    if not (text.startswith("${") and text.endswith("}")):
        raise _Unresolved
    source = text[2:-1]
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(source):
        if source[position:].strip() == "":
            break
        match = _TOKEN.match(source, position)
        if match is None:
            raise _Unresolved
        if match.group(1) is not None:
            raw_str = json.loads(f'"{match.group(1)}"')
            if "%{" in raw_str:
                raise _Unresolved
            if "${" in raw_str:
                raw_str = _evaluate_terragrunt_string(raw_str, file_dir, unit_dir, root, seen)
            tokens.append(("str", raw_str))
        elif match.group(2) is not None:
            tokens.append(("name", match.group(2)))
        else:
            tokens.append(("punct", match.group(3)))
        position = match.end()
    index = 0

    def take() -> tuple[str, str]:
        nonlocal index
        if index >= len(tokens):
            raise _Unresolved
        index += 1
        return tokens[index - 1]

    def read_file(name: Any) -> str:
        if not isinstance(name, str) or "${" in name:
            raise _Unresolved
        target = (file_dir / name).resolve()
        if (
            target.suffix not in _DATA_SUFFIXES or not target.is_relative_to(root) or not target.is_file()
            or target.stat().st_size > _MAX_DATA_BYTES
        ):
            raise _Unresolved
        return target.read_text(encoding="utf-8")

    def read_config(name: Any) -> dict:
        if not isinstance(name, str) or "${" in name:
            raise _Unresolved
        target = (file_dir / name).resolve()
        if (
            target.suffix != ".hcl" or not target.is_relative_to(root) or not target.is_file()
            or target.stat().st_size > _MAX_DATA_BYTES or target in seen
        ):
            raise _Unresolved
        try:
            doc = _evaluate_locals(_read_hcl(target), target.parent, unit_dir, root, seen | {target})
            loc = _locals([(target, doc)], {})
        except ValueError as exc:
            raise _Unresolved from exc
        result: dict[str, Any] = {"locals": loc}
        raw_inputs = doc.get("inputs")
        if isinstance(raw_inputs, dict):
            result["inputs"] = {str(_unquote(k)): _resolve(v, {}, loc) for k, v in raw_inputs.items()}
        return result

    def expression() -> Any:
        kind, value = take()
        if kind == "str":
            return value
        if kind != "name" or take() != ("punct", "("):
            raise _Unresolved
        arguments: list[Any] = []
        if index < len(tokens) and tokens[index] == ("punct", ")"):
            take()
        else:
            while True:
                arguments.append(expression())
                separator = take()
                if separator == ("punct", ")"):
                    break
                if separator != ("punct", ","):
                    raise _Unresolved
        if value == "merge" and arguments and all(isinstance(item, dict) for item in arguments):
            result: dict = {}
            for item in arguments:
                result.update(item)
            return result
        if value == "yamldecode" and len(arguments) == 1 and isinstance(arguments[0], str):
            try:
                return yaml.safe_load(arguments[0])
            except yaml.YAMLError as exc:
                raise _Unresolved from exc
        if value == "jsondecode" and len(arguments) == 1 and isinstance(arguments[0], str):
            try:
                return json.loads(arguments[0])
            except json.JSONDecodeError as exc:
                raise _Unresolved from exc
        if value == "file" and len(arguments) == 1:
            return read_file(arguments[0])
        if value == "read_terragrunt_config" and len(arguments) == 1:
            return read_config(arguments[0])
        if value == "dirname" and len(arguments) == 1 and isinstance(arguments[0], str):
            return str(Path(arguments[0]).parent)
        if value == "get_terragrunt_dir" and not arguments:
            return str(unit_dir)
        if value == "get_repo_root" and not arguments:
            repo = _repo_root(unit_dir, root)
            if repo is None:
                raise _Unresolved
            return str(repo)
        if value == "find_in_parent_folders" and len(arguments) <= 1:
            name = arguments[0] if arguments else "terragrunt.hcl"
            if not isinstance(name, str) or "/" in name or "${" in name:
                raise _Unresolved
            found = next((p / name for p in unit_dir.parents if (p / name).exists()), None)
            if found is None or not found.resolve().is_relative_to(root):
                raise _Unresolved
            return str(found.resolve())
        raise _Unresolved

    result = expression()
    if index != len(tokens):
        raise _Unresolved
    return result


def _evaluate_locals(
    document: dict, file_dir: Path, unit_dir: Path, root: Path, seen: frozenset[Path] = frozenset(),
) -> dict:
    """Return the document with supported Terragrunt function calls in its locals evaluated."""
    blocks = document.get("locals")
    if not isinstance(blocks, list):
        return document
    evaluated = []
    for block in blocks:
        if not isinstance(block, dict):
            evaluated.append(block)
            continue
        new_block = {}
        for key, value in block.items():
            if isinstance(value, str) and "${" in value and "(" in value:
                try:
                    if value.startswith("${") and value.endswith("}"):
                        value = _evaluate_terragrunt_expression(value, file_dir, unit_dir, root, seen)
                    else:
                        value = _evaluate_terragrunt_string(value, file_dir, unit_dir, root, seen)
                except _Unresolved:
                    pass
            new_block[key] = value
        evaluated.append(new_block)
    return {**document, "locals": evaluated}


def _hook_copies(terraform: dict, unit_dir: Path, root: Path) -> list[Path] | None:
    """Directories a before_hook copies into the working directory, e.g. `cp -rf <dir> .`.

    Hooks without effect on plan (echo, other commands) are ignored; a cp whose source cannot be
    resolved to a directory inside the scanned root returns None so the unit stays unknown.
    """
    copies = []
    for _, hook in _blocks(terraform, "before_hook"):
        execute = [_unquote(item) for item in hook.get("execute", [])] if isinstance(hook.get("execute"), list) else None
        commands = {_unquote(item) for item in hook.get("commands", [])} if isinstance(hook.get("commands"), list) else set()
        if not execute or execute[0] != "cp" or not commands & {"plan", "apply"}:
            continue
        if len(execute) != 4 or execute[1] not in {"-r", "-rf", "-R", "-a"} or execute[3] != ".":
            return None
        source = execute[2]
        if isinstance(source, str) and source.startswith("${get_repo_root()}/"):
            repo = next((p for p in (unit_dir, *unit_dir.parents) if (p / ".git").exists()), None)
            if repo is None:
                return None
            source = str(repo / source[len("${get_repo_root()}/"):])
        elif isinstance(source, str) and source.startswith("${get_terragrunt_dir()}/"):
            source = str(unit_dir / source[len("${get_terragrunt_dir()}/"):])
        if not isinstance(source, str) or "${" in source:
            return None
        origin = (unit_dir / source).resolve()
        if not origin.is_dir() or not origin.is_relative_to(root):
            return None
        copies.append(origin)
    return copies


def _deep_merge(base: dict, override: dict) -> dict:
    """Terragrunt deep merge: maps merge recursively, lists concatenate, other values are overridden."""
    result = dict(base)
    for key, value in override.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            result[key] = _deep_merge(current, value)
        elif isinstance(current, list) and isinstance(value, list):
            result[key] = current + value
        else:
            result[key] = value
    return result


def _extra_arguments_affect_vars(terraform: Any) -> bool:
    """True when any extra_arguments block may supply -var/-var-file or cannot be statically checked."""
    if not isinstance(terraform, list):
        return False
    for block in terraform:
        if not isinstance(block, dict):
            continue
        for _, extra in _blocks(block, "extra_arguments"):
            if extra.get("required_var_files") or extra.get("optional_var_files"):
                return True
            args = extra.get("arguments")
            if args is None:
                continue
            if not isinstance(args, list):
                return True
            for item in args:
                val = _unquote(item)
                if not isinstance(val, str) or "${" in val:
                    return True
                if val in {"-var", "-var-file"} or val.startswith(("-var=", "-var-file=")):
                    return True
    return False


def _interpolate_generated_hcl(body: str, local_values: dict) -> str:
    """Substitute `${...}` interpolations in a Terragrunt generate heredoc before HCL2 parsing.

    Resolved string values are unquoted before insertion (and JSON-quoted when outside quotes).
    Unresolved `${...}` expressions that appear outside quotes in value positions (e.g.
    `[${local.x}]` or `tags = ${local.tags}`) are wrapped in quotes so HCL2 can parse the file
    while keeping the value unresolved downstream.
    """
    if "${" not in body:
        return body
    out: list[str] = []
    pos = 0
    length = len(body)
    in_quotes = False
    while pos < length:
        ch = body[pos]
        if ch == "\\" and in_quotes and pos + 1 < length:
            out.append(body[pos:pos + 2])
            pos += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
            out.append(ch)
            pos += 1
            continue
        if body.startswith("${", pos):
            depth = 1
            i = pos + 2
            inner_str = False
            while i < length and depth > 0:
                c = body[i]
                if inner_str:
                    if c == "\\" and i + 1 < length:
                        i += 2
                        continue
                    if c == '"':
                        inner_str = False
                else:
                    if c == '"':
                        inner_str = True
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                i += 1
            if depth != 0:
                out.append(body[pos:])
                break
            expr = body[pos:i]
            resolved = _resolve(expr, {}, local_values)
            unquoted = _unquote(resolved) if isinstance(resolved, str) else resolved
            if isinstance(unquoted, str) and "${" not in unquoted:
                out.append(unquoted)
            elif not in_quotes:
                # Only wrap unresolved interpolations in value position (after `=`, `[`, or `,`),
                # never standalone block-level lines that could inject arbitrary attributes/blocks.
                prev = "".join(out).rstrip()
                if prev.endswith(("=", "[", ",")):
                    out.append(json.dumps(expr))
                else:
                    out.append(expr)
            else:
                out.append(expr)
            pos = i
            continue
        out.append(ch)
        pos += 1
    return "".join(out)


def _terragrunt_document(
    path: Path, stack: set[Path], unit_dir: Path | None = None, root: Path | None = None,
) -> tuple[dict, list[tuple[Path, dict]], tuple[dict, Path, dict] | None, bool]:
    path = path.resolve()
    if path in stack:
        raise ValueError(f"Terragrunt include cycle at {path}.")
    unit_dir = (unit_dir or path.parent).resolve()
    root = (root or path.parent).resolve()
    document = _evaluate_locals(_read_hcl(path), path.parent, unit_dir, root)
    includes = _blocks(document, "include")
    raw_includes = document.get("include", [])
    if isinstance(raw_includes, dict):
        raw_includes = [raw_includes]
    if isinstance(raw_includes, list):
        includes.extend(("", block) for block in raw_includes if isinstance(block, dict) and "path" in block)
        if len(includes) != len(raw_includes):
            raise ValueError(f"Terragrunt include cannot be resolved: {path}.")
    else:
        raise ValueError(f"Terragrunt include cannot be resolved: {path}.")
    labels = [name for name, _ in includes]
    if len(set(labels)) != len(labels) or (len(labels) > 1 and "" in labels):
        raise ValueError(f"Terragrunt include labels are ambiguous: {path}.")
    inherited: dict = {}
    generated: list[tuple[Path, dict]] = []
    inherited_terraform: tuple[dict, Path, dict] | None = None
    unknown_inputs = False
    deep = False
    for _, include in includes:
        strategy = _scalar(include.get("merge_strategy", "shallow"))
        if strategy not in {"shallow", "deep", "no_merge"}:
            raise ValueError(f"Terragrunt include merge strategy is not supported: {path}.")
        if strategy == "no_merge":
            # The parent is only exposed, never merged; exposed values are not read here.
            continue
        deep = deep or strategy == "deep"
        include_path = _scalar(include.get("path"))
        match = re.fullmatch(r'\$\{find_in_parent_folders\((?:"([^"/]+)")?\)\}', include_path) if isinstance(include_path, str) else None
        if match:
            name = match.group(1) or "terragrunt.hcl"
            parent = next((p / name for p in path.parent.parents if (p / name).is_file()), None)
        elif isinstance(include_path, str) and "${" in include_path:
            try:
                evaluated_path = _evaluate_terragrunt_string(include_path, path.parent, unit_dir, root)
                candidate = Path(evaluated_path)
                if not candidate.is_absolute():
                    candidate = path.parent / candidate
                candidate = candidate.resolve()
                parent = candidate if candidate.is_relative_to(root) and candidate.is_file() else None
            except _Unresolved:
                parent = None
        else:
            parent = _local_source(path.parent, include_path)
        if parent is None or not parent.is_file():
            raise ValueError(f"Terragrunt include cannot be resolved: {path}.")
        parent_inputs, parent_generated, parent_terraform, parent_unknown = _terragrunt_document(
            parent, stack | {path}, unit_dir, root,
        )
        if generated and parent_generated:
            raise ValueError(f"Terragrunt inherited generate block merging is not supported: {path}.")
        inherited = _deep_merge(inherited, parent_inputs) if strategy == "deep" else {**inherited, **parent_inputs}
        generated.extend(parent_generated)
        if parent_terraform is not None:
            inherited_terraform = parent_terraform
        unknown_inputs = unknown_inputs or parent_unknown
    local_values = _locals([(path, document)], {})
    inputs = document.get("inputs", {})
    if isinstance(inputs, str):
        inputs = _resolve(inputs, {}, local_values)
    if isinstance(inputs, dict):
        own = {str(_unquote(key)): _resolve(value, {}, local_values) for key, value in inputs.items()}
        inherited = _deep_merge(inherited, own) if deep else {**inherited, **own}
    else:
        # Unresolved inputs (e.g. merge() with dynamic/env-dependent locals) could override module
        # variable defaults; mark unknown_inputs so unmentioned defaults stay unresolved rather than
        # dropping the entire unit.
        unknown_inputs = True
    generate_blocks = _blocks(document, "generate")
    if generated and generate_blocks:
        raise ValueError(f"Terragrunt inherited generate block merging is not supported: {path}.")
    for _, block in generate_blocks:
        disabled = _scalar(block.get("disable", False))
        if disabled is True:
            continue
        if disabled is not False:
            raise ValueError(f"Terragrunt generate disable value cannot be resolved: {path}.")
        target = _scalar(block.get("path"))
        if_exists = _scalar(block.get("if_exists"))
        content = _unquote(block.get("contents"))
        match = re.fullmatch(
            r"<<-?([A-Za-z_][A-Za-z0-9_]*)\n(.*?)\n[ \t]*\1\n?",
            content,
            re.DOTALL,
        ) if isinstance(content, str) else None
        if (
            not isinstance(target, str) or Path(target).name != target or not target.endswith(".tf")
            or if_exists not in {"skip", "overwrite", "overwrite_terragrunt", "error"}
            or match is None
        ):
            raise ValueError(f"Terragrunt generate block cannot be resolved: {path}.")
        interpolated = _interpolate_generated_hcl(match.group(2), local_values)
        try:
            parsed = hcl2.loads(interpolated)
        except (ValueError, LarkError) as exc:
            raise ValueError(f"Terragrunt generated HCL cannot be parsed: {path}: {exc}") from exc
        generated.append((Path(target), _resolve(parsed, {}, local_values)))
    terraform = document.get("terraform", [])
    if _extra_arguments_affect_vars(terraform):
        raise ValueError(f"Terragrunt extra_arguments are not statically resolved: {path}.")
    resolved_terraform = inherited_terraform
    if isinstance(terraform, list) and len(terraform) == 1 and isinstance(terraform[0], dict):
        if "source" in terraform[0] or resolved_terraform is None:
            resolved_terraform = (terraform[0], path.parent, local_values)
    elif terraform:
        raise ValueError(f"Terragrunt terraform source is not resolved: {path}.")
    return inherited, generated, resolved_terraform, unknown_inputs


def _instances(block: dict) -> list[tuple[str, dict]] | None:
    if "for_each" in block:
        values = block["for_each"]
        if "count" in block:
            return None
        result = []
        if isinstance(values, dict):
            items = [(key, value) for key, value in values.items()]
        elif isinstance(values, list):
            items = [(value, value) for value in values]
        else:
            return None
        if len(items) > 10000:
            return None
        for key, value in items:
            key = _unquote(key)
            if not isinstance(key, str) or "${" in key or "\\" in key:
                return None
            result.append((f"[{json.dumps(key, ensure_ascii=True)}]", {"each": {"key": key, "value": value}}))
        return result
    if "count" in block:
        count = _scalar(block["count"])
        if type(count) is not int or count < 0 or count > 10000:
            return None
        return [(f"[{index}]", {"count": {"index": index}}) for index in range(count)]
    return [("", {})]


def _fully_resolved(value: Any) -> bool:
    if isinstance(value, str):
        return "${" not in value and "%{" not in value
    if isinstance(value, dict):
        return all(_fully_resolved(key) and _fully_resolved(item) for key, item in value.items())
    if isinstance(value, list):
        return all(_fully_resolved(item) for item in value)
    return True


def _module_documents(directory: Path) -> list[tuple[Path, dict]] | None:
    """The parsed .tf files of a module, or None where the static evaluator does not support them."""
    paths = sorted(directory.glob("*.tf"))
    if not paths or any(directory.glob("*.tf.json")) or any(
        path.name == "override.tf" or path.name.endswith("_override.tf") for path in paths
    ):
        return None
    return [(path, _read_hcl(path)) for path in paths]


_OUTPUT_ROUNDS = 4


def resolve_static_project(
    root: Path, assumed_region: str, *, source_map: dict[str, Path] | None = None,
) -> tuple[list[StaticModule], list[dict], list[str]]:
    modules: list[StaticModule] = []
    unresolved: list[dict] = []
    warnings: list[str] = []

    overlays: dict[Path, Path] = {}

    def source_directory(base: Path, source: Any, *, versioned: bool = False) -> Path | None:
        local = _local_source(base, source)
        if local is not None:
            if not local.is_dir():
                for destination, origin in overlays.items():
                    if local.is_relative_to(destination):
                        return origin / local.relative_to(destination)
            return local
        value = _unquote(_scalar(source))
        if not isinstance(value, str) or "${" in value or source_map is None:
            return None
        mapped = source_map.get(value)
        if mapped is None:
            # Prefix mapping: a repository or registry address plus an optional //subdirectory.
            parts = _split_remote_source(value)
            if parts is not None:
                base, subdirectory, _ = parts
                repository = source_map.get(base) or source_map.get(_normalize_source(base))
                if repository is not None:
                    candidate = (repository / subdirectory).resolve() if subdirectory else repository
                    mapped = candidate if candidate.is_relative_to(repository) else None
        if mapped is not None:
            warning = (
                "A remote module source was mapped to a local directory by the user; source equivalence, "
                "ref and version constraints are not verified."
            )
            if warning not in warnings:
                warnings.append(warning)
        return mapped

    def installed_directory(installed: dict[str, _InstalledModule], key: str, block: dict) -> tuple[Path | None, str]:
        source = _unquote(_scalar(block.get("source")))
        entry = installed.get(key)
        if entry is None or not isinstance(source, str):
            return None, (
                "Remote module source is not available locally; run terraform init or map it with "
                "--module-source-map."
            )
        if _normalize_source(entry.source) != _normalize_source(source):
            return None, "The module installed in .terraform/modules has a different source; run terraform init."
        constraint = _unquote(_scalar(block.get("version")))
        pin = _VERSION_PIN.fullmatch(constraint.strip()) if isinstance(constraint, str) else None
        if pin is not None and entry.version is not None and pin.group(1) != entry.version:
            return None, "The module installed in .terraform/modules has a different version; run terraform init."
        warning = (
            "Remote modules were read from .terraform/modules as installed by terraform init; "
            "they reflect the last init, not necessarily the current constraints."
        )
        if warning not in warnings:
            warnings.append(warning)
        return entry.directory, ""

    def locate(directory: Path, block: dict, key: str, installed: dict[str, _InstalledModule]) -> tuple[Path | None, str]:
        """The local directory of a module call and, when there is none, the reason."""
        target = source_directory(directory, block.get("source"), versioned="version" in block)
        if target is None and _local_source(directory, block.get("source")) is None:
            return installed_directory(installed, key, block)
        return target, ""

    def module_inputs(block: dict) -> dict:
        return {
            str(_unquote(key)): value for key, value in block.items()
            if key not in {"source", "providers", "count", "for_each", "depends_on", "__is_block__"}
        }

    def module_outputs(
        directory: Path, documents: list[tuple[Path, dict]], variables: dict, key_path: str,
        installed: dict[str, _InstalledModule], stack: tuple[Path, ...],
    ) -> dict[str, dict]:
        """Fully resolved outputs of the single-instance module calls of one module, by call name.

        Only outputs whose value resolves completely from literal inputs are used; every other output
        is represented by its own unresolved reference, so it can never be mistaken for a known value.
        The calls are evaluated repeatedly because one call can take another call's output."""
        context: dict[str, dict] = {}
        try:
            for _ in range(_OUTPUT_ROUNDS):
                scope = {"module": context} if context else None
                locals_ = _locals(documents, variables, scope)
                found: dict[str, dict] = {}
                for _, document in [(path, _resolve(doc, variables, locals_, scope)) for path, doc in documents]:
                    for name, block in _blocks(document, "module"):
                        if "count" in block or "for_each" in block:
                            continue
                        key = f"{key_path}.{name}" if key_path else name
                        target, _reason = locate(directory, block, key, installed)
                        if target is None or not target.is_dir() or target.resolve() in stack:
                            continue
                        child_documents = _module_documents(target)
                        if child_documents is None:
                            continue
                        child_variables = _module_variables(child_documents, module_inputs(block))
                        child_context = module_outputs(
                            target, child_documents, child_variables, key, installed, stack + (target.resolve(),),
                        )
                        child_scope = {"module": child_context} if child_context else None
                        child_locals = _locals(child_documents, child_variables, child_scope)
                        outputs: dict[str, Any] = {}
                        for child_path, child_document in child_documents:
                            resolved_document = _resolve(child_document, child_variables, child_locals, child_scope)
                            for output_name, output in _blocks(resolved_document, "output"):
                                value = _plain(output.get("value")) if "value" in output else None
                                outputs[output_name] = (
                                    value if "value" in output and _fully_resolved(value)
                                    else f"${{module.{name}.{output_name}}}"
                                )
                        found[name] = outputs
                if found == context:
                    break
                context = found
        except ValueError:
            # The module is reported as unknown when it is visited; its outputs stay unresolved.
            return {}
        return context

    def unknown(address: str, reason: str) -> None:
        category = (
            "remote-module"
            if reason.startswith((
                "Remote module source is not available locally",
                "Terragrunt source is not available locally",
            ))
            else "unresolved"
        )
        unresolved.append({
            "address": address, "file": "", "region": None, "region_source": None,
            "status": "unknown", "monthly_usd": None, "reason": reason, "catalog_pricing": None,
            "unknown_category": category,
        })

    def visit(directory: Path, prefix: str, supplied: dict, inherited: ProviderRegions,
              stack: tuple[Path, ...], generated: list[tuple[Path, dict]], root_module: bool,
              key_path: str = "", installed: dict[str, _InstalledModule] | None = None,
              unknown_defaults: bool = False) -> None:
        directory = directory.resolve()
        if root_module:
            installed = _installed_modules(directory)
        installed = installed or {}
        if directory in stack:
            unknown(prefix or ".", "Local Terraform module cycle cannot be resolved.")
            return
        paths = sorted(directory.glob("*.tf"))
        if any(directory.glob("*.tf.json")) or any(
            path.name == "override.tf" or path.name.endswith("_override.tf") for path in paths
        ):
            unknown(prefix or ".", "Terraform JSON and override files are not supported.")
            return
        generated_names = [path.name for path, _ in generated]
        if len(set(generated_names)) != len(generated_names) or set(generated_names) & {path.name for path in paths}:
            unknown(prefix or ".", "Terragrunt generated files collide with other configuration files.")
            return
        if not paths:
            unknown(prefix or ".", "Local Terraform module source has no .tf files.")
            return
        documents = [(path, _read_hcl(path)) for path in paths] + generated
        if root_module:
            supplied = {**supplied, **_automatic_tfvars(directory)}
        variables = _module_variables(documents, supplied, unknown_defaults=unknown_defaults)
        outputs = module_outputs(directory, documents, variables, key_path, installed, stack + (directory,))
        scope = {"module": outputs} if outputs else None
        locals_ = _locals(documents, variables, scope)
        resolved = [(path, _resolve(doc, variables, locals_, scope)) for path, doc in documents]
        providers = {**inherited, **_provider_regions(resolved)}
        modules.append(StaticModule(prefix, resolved, providers, variables, locals_))
        for _, document in resolved:
            for name, block in _blocks(document, "module"):
                key = f"{key_path}.{name}" if key_path else name
                address = f"{prefix}.module.{name}" if prefix and not prefix.endswith("::") else f"{prefix}module.{name}"
                instances = _instances(block)
                if instances is None:
                    unknown(address, "Module count or for_each cannot be resolved.")
                    continue
                for suffix, context in instances:
                    instance_block = _resolve(block, {}, {}, context)
                    instance_address = address + suffix
                    target, reason = locate(directory, instance_block, key, installed)
                    if target is None and reason:
                        unknown(instance_address, reason)
                        continue
                    if target is None or not target.is_dir():
                        unknown(instance_address, "Module source is not an available local directory.")
                        continue
                    child_providers: ProviderRegions = {}
                    if "providers" in instance_block:
                        mapping = instance_block["providers"]
                        if not isinstance(mapping, dict):
                            child_providers["aws"] = (None, True, True)
                        else:
                            for child, parent in mapping.items():
                                child = str(_unquote(child))
                                parent = _scalar(parent)
                                match = _PROVIDER_REFERENCE.fullmatch(parent) if isinstance(parent, str) else None
                                if match and (child == "aws" or child.startswith("aws.")):
                                    parent_name = match.group(1) or match.group(2)
                                    child_providers[child] = providers.get(parent_name, (None, True, True))
                                    if parent_name == "aws" and parent_name not in providers:
                                        child_providers[child] = (assumed_region, False, True)
                            if "aws" not in child_providers:
                                child_providers["aws"] = (None, True, True)
                    elif "aws" in providers:
                        child_providers["aws"] = providers["aws"]
                    inputs = module_inputs(instance_block)
                    visit(
                        target, instance_address, inputs, child_providers, stack + (directory,), [], False,
                        key, installed,
                    )

    root = root.resolve()
    def walk_error(error: OSError) -> None:
        raise ValueError(f"Cannot read directory {error.filename}: {error.strerror}") from error

    units = []
    for directory, directories, files in os.walk(root, onerror=walk_error):
        directories[:] = sorted(name for name in directories if name not in _SKIP)
        if "terragrunt.hcl" in files:
            units.append(Path(directory) / "terragrunt.hcl")
    root_terraform = any(root.glob("*.tf")) or any(root.glob("*.tf.json"))
    if not units and not root_terraform:
        raise ValueError(f"No Terraform files or Terragrunt units found in {root}.")
    if root_terraform and not (root / "terragrunt.hcl").is_file():
        visit(root, "", {}, {}, (), [], True)
        if units:
            warnings.append("Root Terraform configuration and nested Terragrunt units are reported separately.")
    if units:
        for unit in units:
            prefix = "" if unit.parent == root else f"{unit.parent.relative_to(root)}::"
            from_cache = False
            try:
                document = _read_hcl(unit)
                if _scalar(document.get("skip")) is True:
                    # skip is not inherited by including units; only this file is excluded.
                    continue
                document = _evaluate_locals(document, unit.parent, unit.parent, root)
                inputs, generated, resolved_terraform, unknown_inputs = _terragrunt_document(
                    unit, set(), unit.parent, root,
                )
                tf_block = resolved_terraform[0] if resolved_terraform is not None else None
                if tf_block is None or "source" not in tf_block:
                    target = unit.parent.resolve()
                else:
                    _, tf_dir, tf_locals = resolved_terraform
                    source = _unquote(_resolve(tf_block.get("source"), {}, tf_locals))
                    if isinstance(source, str) and "${" in source:
                        try:
                            source = _evaluate_terragrunt_string(source, tf_dir, unit.parent, root)
                        except _Unresolved:
                            pass
                    if isinstance(source, str) and source.startswith("${get_terragrunt_dir()}/"):
                        # get_terragrunt_dir() is the directory of this unit's terragrunt.hcl.
                        source = "./" + source[len("${get_terragrunt_dir()}/"):]
                    if isinstance(source, str) and Path(source).is_absolute() and "${" not in source:
                        candidate = Path(source.replace("//", "/")).resolve()
                        target = candidate if candidate.is_relative_to(root) else None
                    else:
                        target = source_directory(tf_dir, source)
                    if target is None and isinstance(source, str) and _local_source(tf_dir, source) is None:
                        target, cache_reason = _terragrunt_cached_source(unit.parent.resolve(), source)
                        if cache_reason is not None:
                            raise ValueError(f"{cache_reason} {unit}.")
                        if target is not None:
                            from_cache = True
                            warning = (
                                "Remote Terragrunt sources were read from .terragrunt-cache as downloaded by "
                                "terragrunt init; the cache may be older than the current configuration."
                            )
                            if warning not in warnings:
                                warnings.append(warning)
                    if target is None or not target.is_dir():
                        raise ValueError(
                            f"Terragrunt source is not available locally; run terragrunt init or map it with "
                            f"--module-source-map: {unit}."
                        )
                if target != unit.parent.resolve() and any(
                    list(unit.parent.glob(pattern))
                    for pattern in ("*.tf", "*.tf.json", "terraform.tfvars", "terraform.tfvars.json",
                                    "*.auto.tfvars", "*.auto.tfvars.json")
                ):
                    raise ValueError(f"Terragrunt unit-local Terraform files are not statically merged: {unit}.")
                if tf_block is not None and any(key in tf_block for key in ("include_in_copy", "exclude_from_copy")):
                    raise ValueError(f"Terragrunt source copy options are not statically resolved: {unit}.")
            except ValueError as exc:
                unknown(prefix or ".", str(exc))
                continue
            overlays.clear()
            if tf_block is not None:
                copies = _hook_copies(tf_block, unit.parent.resolve(), root)
                if copies is None:
                    unknown(prefix or ".", f"Terragrunt before_hook cannot be statically resolved: {unit}.")
                    continue
                overlays.update({target / origin.name: origin for origin in copies})
            # A cached working directory already contains the files Terragrunt generated.
            visit(
                target, prefix, inputs, {}, (), [] if from_cache else generated, True,
                unknown_defaults=unknown_inputs,
            )
    return modules, unresolved, warnings
