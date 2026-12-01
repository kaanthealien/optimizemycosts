"""Resolve a conservative, local-only subset of Terraform and Terragrunt."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import hcl2
import yaml
from lark.exceptions import LarkError

from optimizemycosts.scanner.terraform import _scalar, _unquote

_REGION = re.compile(r"^[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+$")
_PROVIDER_REFERENCE = re.compile(r"^(?:\$\{(aws(?:\.[A-Za-z_][A-Za-z0-9_-]*)?)\}|(aws(?:\.[A-Za-z_][A-Za-z0-9_-]*)?))$")
_REFERENCE = re.compile(r"^\$\{(var|local|each|count)\.([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\}$")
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
    attributes: dict, providers: ProviderRegions, assumed_region: str,
) -> tuple[str | None, str | None, str | None]:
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
    if "region" in attributes:
        region = _literal_region(attributes["region"])
        if region is None:
            return None, None, "Explicit resource region cannot be resolved to a literal."
        return region, "resource", None
    if reference in providers:
        region, specified, _ = providers[reference]
        if region is not None:
            return region, "provider", None
        if specified or reference != "aws":
            return None, None, "Provider region cannot be resolved to a literal."
    return assumed_region, "assumed", None


@dataclass
class StaticModule:
    prefix: str
    documents: list[tuple[Path, dict]]
    providers: ProviderRegions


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
    except (OSError, UnicodeError, ValueError, LarkError) as exc:
        raise ValueError(f"Could not parse {path}: {exc}") from exc
    if not isinstance(result, dict):
        raise ValueError(f"Invalid HCL document: {path}.")
    return result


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


_EXPRESSION_TOKEN = re.compile(
    r'\s*(?:(?P<number>\d+(?:\.\d+)?)|"(?P<string>(?:[^"\\$%]|\\.)*)"'
    r"|length\(\s*(?P<length>(?:var|local|each)(?:\.[A-Za-z_][A-Za-z0-9_-]*)+)\s*\)"
    r"|(?P<ref>(?:var|local|each|count)(?:\.[A-Za-z_][A-Za-z0-9_-]*)+)"
    r"|(?P<keyword>true|false|null)\b|(?P<empty_map>\{\s*\})|(?P<empty_list>\[\s*\])"
    r"|(?P<op>==|!=|<=|>=|&&|\|\||[!<>?:()]))"
)


def _evaluate_condition(source: str, lookup) -> Any:
    """Evaluate a literal-only HCL condition: references, literals, ! == != < > <= >= && || ?: and ().

    Any unresolved reference, unsupported syntax or mixed-type comparison raises _Unresolved;
    HCL does not convert "1" == 1 and string-to-bool conversion depends on variable types.
    """
    tokens: list[tuple[str, Any]] = []
    position = 0
    while source[position:].strip():
        match = _EXPRESSION_TOKEN.match(source, position)
        if match is None:
            raise _Unresolved
        kind = match.lastgroup
        raw = match.group(kind)
        if kind == "number":
            tokens.append(("value", float(raw) if "." in raw else int(raw)))
        elif kind == "string":
            tokens.append(("value", json.loads(f'"{raw}"')))
        elif kind == "length":
            # length() of a collection is known even when its elements are not resolved.
            resolved = lookup(raw)
            if not isinstance(resolved, (list, dict)):
                raise _Unresolved
            tokens.append(("value", len(resolved)))
        elif kind == "empty_map":
            tokens.append(("value", {}))
        elif kind == "empty_list":
            tokens.append(("value", []))
        elif kind == "keyword":
            tokens.append(("value", {"true": True, "false": False, "null": None}[raw]))
        elif kind == "ref":
            resolved = lookup(raw)
            if isinstance(resolved, str) and "${" in resolved:
                raise _Unresolved
            tokens.append(("value", _unquote(resolved) if isinstance(resolved, str) else resolved))
        else:
            tokens.append(("op", raw))
        position = match.end()
    index = 0

    def peek() -> tuple[str, Any] | None:
        return tokens[index] if index < len(tokens) else None

    def expect(op: str) -> None:
        nonlocal index
        if peek() != ("op", op):
            raise _Unresolved
        index += 1

    def boolean(value: Any) -> bool:
        if not isinstance(value, bool):
            raise _Unresolved
        return value

    def scalar(value: Any) -> Any:
        if isinstance(value, (dict, list)):
            raise _Unresolved
        return value

    def primary() -> Any:
        nonlocal index
        token = peek()
        if token is None:
            raise _Unresolved
        index += 1
        if token == ("op", "("):
            value = conditional()
            expect(")")
            return value
        if token == ("op", "!"):
            return not boolean(primary())
        if token[0] == "value":
            return token[1]
        raise _Unresolved

    def comparison() -> Any:
        nonlocal index
        left = primary()
        token = peek()
        if token in {("op", "=="), ("op", "!=")}:
            index += 1
            right = primary()
            if left is not None and right is not None:
                numeric = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (left, right))
                if not numeric and type(scalar(left)) is not type(scalar(right)):
                    raise _Unresolved
            return (left == right) if token[1] == "==" else (left != right)
        if token in {("op", "<"), ("op", ">"), ("op", "<="), ("op", ">=")}:
            index += 1
            right = primary()
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (left, right)):
                raise _Unresolved
            return {"<": left < right, ">": left > right, "<=": left <= right, ">=": left >= right}[token[1]]
        return left

    def conjunction() -> Any:
        nonlocal index
        left = comparison()
        while peek() == ("op", "&&"):
            index += 1
            right = comparison()
            left = boolean(left) and boolean(right)
        return left

    def disjunction() -> Any:
        nonlocal index
        left = conjunction()
        while peek() == ("op", "||"):
            index += 1
            right = conjunction()
            left = boolean(left) or boolean(right)
        return left

    def conditional() -> Any:
        nonlocal index
        condition = disjunction()
        if peek() != ("op", "?"):
            return condition
        index += 1
        when_true = conditional()
        expect(":")
        when_false = conditional()
        return when_true if boolean(condition) else when_false

    result = conditional()
    if index != len(tokens):
        raise _Unresolved
    return result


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
        if isinstance(text, str) and text.startswith("${") and text.endswith("}") and any(
            operator in text for operator in ("?", "==", "!=", "&&", "||", "!", "<", ">", "length(")
        ):
            try:
                return _evaluate_condition(
                    text[2:-1], lambda ref: _resolve("${" + ref + "}", variables, locals_, context),
                )
            except _Unresolved:
                return value
        return value
    if isinstance(value, list):
        return [_resolve(item, variables, locals_, context) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, variables, locals_, context) for key, item in value.items()}
    return value


def _locals(documents: list[tuple[Path, dict]], variables: dict) -> dict:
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
        next_values = {name: _resolve(value, variables, resolved) for name, value in raw.items()}
        if next_values == resolved:
            break
        resolved = next_values
    return resolved


def _module_variables(documents: list[tuple[Path, dict]], supplied: dict) -> dict:
    variables = {}
    for _, document in documents:
        for name, config in _blocks(document, "variable"):
            if name in variables:
                raise ValueError(f"Duplicate variable definition: {name}.")
            variables[name] = config.get("default", f"${{var.{name}}}")
    variables.update(supplied)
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


def _evaluate_terragrunt_expression(text: str, file_dir: Path, unit_dir: Path, root: Path) -> Any:
    """Evaluate a small, side-effect-free subset of Terragrunt functions.

    Supported: merge(), yamldecode(), jsondecode(), file(), find_in_parent_folders(),
    get_terragrunt_dir() and string literals. file() only reads YAML/JSON inside the scanned root;
    anything else raises _Unresolved so the caller keeps the value unresolved.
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
            if "${" in match.group(1) or "%{" in match.group(1):
                raise _Unresolved
            tokens.append(("str", json.loads(f'"{match.group(1)}"')))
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
        if value == "get_terragrunt_dir" and not arguments:
            return str(unit_dir)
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


def _evaluate_locals(document: dict, file_dir: Path, unit_dir: Path, root: Path) -> dict:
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
            if isinstance(value, str) and value.startswith("${") and "(" in value:
                try:
                    value = _evaluate_terragrunt_expression(value, file_dir, unit_dir, root)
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


def _terragrunt_document(
    path: Path, stack: set[Path], unit_dir: Path | None = None, root: Path | None = None,
) -> tuple[dict, list[tuple[Path, dict]], bool]:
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
    inherited_terraform = False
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
        else:
            parent = _local_source(path.parent, include_path)
        if parent is None or not parent.is_file():
            raise ValueError(f"Terragrunt include cannot be resolved: {path}.")
        parent_inputs, parent_generated, parent_terraform = _terragrunt_document(parent, stack | {path}, unit_dir, root)
        if generated and parent_generated:
            raise ValueError(f"Terragrunt inherited generate block merging is not supported: {path}.")
        inherited = _deep_merge(inherited, parent_inputs) if strategy == "deep" else {**inherited, **parent_inputs}
        generated.extend(parent_generated)
        inherited_terraform = inherited_terraform or parent_terraform
    local_values = _locals([(path, document)], {})
    inputs = document.get("inputs", {})
    if isinstance(inputs, str):
        inputs = _resolve(inputs, {}, local_values)
    if not isinstance(inputs, dict):
        raise ValueError(f"Terragrunt inputs cannot be resolved: {path}.")
    own = {str(_unquote(key)): _resolve(value, {}, local_values) for key, value in inputs.items()}
    inherited = _deep_merge(inherited, own) if deep else {**inherited, **own}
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
        try:
            parsed = hcl2.loads(match.group(2))
        except (ValueError, LarkError) as exc:
            raise ValueError(f"Terragrunt generated HCL cannot be parsed: {path}: {exc}") from exc
        generated.append((Path(target), _resolve(parsed, {}, local_values)))
    terraform = document.get("terraform", [])
    if isinstance(terraform, list) and any(
        isinstance(block, dict) and block.get("extra_arguments") for block in terraform
    ):
        raise ValueError(f"Terragrunt extra_arguments are not statically resolved: {path}.")
    return inherited, generated, inherited_terraform or bool(terraform)


def _instances(block: dict) -> list[tuple[str, dict]] | None:
    if "for_each" in block:
        values = block["for_each"]
        if "count" in block or not isinstance(values, dict) or len(values) > 10000:
            return None
        result = []
        for key, value in values.items():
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
        value = _scalar(source)
        if versioned or not isinstance(value, str) or "${" in value or source_map is None:
            return None
        mapped = source_map.get(value)
        if mapped is not None:
            warning = (
                "A remote module source was mapped to a local directory by the user; "
                "source equivalence and revision are not verified."
            )
            if warning not in warnings:
                warnings.append(warning)
        return mapped

    def unknown(address: str, reason: str) -> None:
        unresolved.append({
            "address": address, "file": "", "region": None, "region_source": None,
            "status": "unknown", "monthly_usd": None, "reason": reason, "catalog_pricing": None,
        })

    def visit(directory: Path, prefix: str, supplied: dict, inherited: ProviderRegions,
              stack: tuple[Path, ...], generated: list[tuple[Path, dict]], root_module: bool) -> None:
        directory = directory.resolve()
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
        variables = _module_variables(documents, supplied)
        locals_ = _locals(documents, variables)
        resolved = [(path, _resolve(doc, variables, locals_)) for path, doc in documents]
        providers = {**inherited, **_provider_regions(resolved)}
        modules.append(StaticModule(prefix, resolved, providers))
        for _, document in resolved:
            for name, block in _blocks(document, "module"):
                address = f"{prefix}.module.{name}" if prefix and not prefix.endswith("::") else f"{prefix}module.{name}"
                instances = _instances(block)
                if instances is None:
                    unknown(address, "Module count or for_each cannot be resolved.")
                    continue
                for suffix, context in instances:
                    instance_block = _resolve(block, {}, {}, context)
                    instance_address = address + suffix
                    target = source_directory(
                        directory, instance_block.get("source"), versioned="version" in instance_block,
                    )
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
                    inputs = {
                        str(_unquote(key)): value for key, value in instance_block.items()
                        if key not in {"source", "providers", "count", "for_each", "depends_on", "__is_block__"}
                    }
                    visit(target, instance_address, inputs, child_providers, stack + (directory,), [], False)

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
            try:
                document = _read_hcl(unit)
                if _scalar(document.get("skip")) is True:
                    # skip is not inherited by including units; only this file is excluded.
                    continue
                document = _evaluate_locals(document, unit.parent, unit.parent, root)
                inputs, generated, has_terraform = _terragrunt_document(unit, set(), unit.parent, root)
                terraform = document.get("terraform")
                if terraform is None and not has_terraform:
                    target = unit.parent.resolve()
                else:
                    if not isinstance(terraform, list) or len(terraform) != 1 or not isinstance(terraform[0], dict):
                        raise ValueError(f"Terragrunt terraform source is not resolved: {unit}.")
                    local_values = _locals([(unit, document)], {})
                    source = _unquote(_resolve(terraform[0].get("source"), {}, local_values))
                    if isinstance(source, str) and source.startswith("${get_terragrunt_dir()}/"):
                        # get_terragrunt_dir() is the directory of this unit's terragrunt.hcl.
                        source = "./" + source[len("${get_terragrunt_dir()}/"):]
                    target = source_directory(unit.parent, source)
                    if target is None or not target.is_dir():
                        raise ValueError(f"Terragrunt source is not an available local directory: {unit}.")
                if target != unit.parent.resolve() and any(
                    list(unit.parent.glob(pattern))
                    for pattern in ("*.tf", "*.tf.json", "terraform.tfvars", "terraform.tfvars.json",
                                    "*.auto.tfvars", "*.auto.tfvars.json")
                ):
                    raise ValueError(f"Terragrunt unit-local Terraform files are not statically merged: {unit}.")
                if terraform is not None and any(key in terraform[0] for key in ("include_in_copy", "exclude_from_copy")):
                    raise ValueError(f"Terragrunt source copy options are not statically resolved: {unit}.")
            except ValueError as exc:
                unknown(prefix or ".", str(exc))
                continue
            overlays.clear()
            if terraform is not None:
                copies = _hook_copies(terraform[0], unit.parent.resolve(), root)
                if copies is None:
                    unknown(prefix or ".", f"Terragrunt before_hook cannot be statically resolved: {unit}.")
                    continue
                overlays.update({target / origin.name: origin for origin in copies})
            visit(target, prefix, inputs, {}, (), generated, True)
    return modules, unresolved, warnings
