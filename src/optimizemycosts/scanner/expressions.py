"""A small, side-effect-free evaluator for literal HCL expressions.

Only what is needed to resolve counts, conditions and identity filters statically:
literals, references, ``! - * / % + == != < > <= >= && || ?:``, parentheses, list literals,
empty maps, ``{for k, v in X : k => v if COND}`` identity filters and the pure functions
``length keys values max min contains concat lookup distinct try tostring tonumber``.

Anything else raises :class:`Unresolved`, so the caller keeps the original text. A reference
that cannot be resolved also raises ``Unresolved``; only the selected branch of ``?:`` is
evaluated, matching Terraform.
"""
from __future__ import annotations

import json
import ipaddress
import re
from itertools import islice
from typing import Any, Callable

__all__ = ["Unresolved", "evaluate"]


class Unresolved(Exception):
    """The expression depends on something that is not statically known."""


class _EvaluationError(Exception):
    """The expression is known to fail in Terraform (for example a missing object attribute)."""


_TOKEN = re.compile(
    r"\s*(?:(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_-]*)"
    r"|(?P<op>==|!=|<=|>=|&&|\|\||=>|\.\.\.|[!<>?:()\[\]{},.+\-*/%=]))"
)
_KEYWORDS = {"true": True, "false": False, "null": None}
_ROOTS = {"var", "local", "each", "count", "module"}

Node = tuple


def _scan_string(source: str, start: int) -> tuple[int, list[tuple[bool, str]]]:
    """End of the string literal opened at ``start`` and its (is_interpolation, text) segments.

    Interpolations may contain nested braces and nested string literals.
    """
    segments: list[tuple[bool, str]] = []
    position = start + 1
    text_start = position
    while position < len(source):
        char = source[position]
        if char == "\\":
            position += 2
        elif char == '"':
            if position > text_start:
                segments.append((False, source[text_start:position]))
            return position + 1, segments
        elif source.startswith("${", position):
            if position > text_start:
                segments.append((False, source[text_start:position]))
            depth, cursor = 1, position + 2
            while cursor < len(source) and depth:
                if source[cursor] == '"':
                    cursor, _ = _scan_string(source, cursor)
                    continue
                depth += {"{": 1, "}": -1}.get(source[cursor], 0)
                cursor += 1
            if depth:
                raise Unresolved
            segments.append((True, source[position:cursor]))
            position = text_start = cursor
        else:
            position += 1
    raise Unresolved


def _tokenize(source: str) -> list[tuple[str, Any]]:
    tokens = []
    position = 0
    while source[position:].strip():
        while source[position].isspace():
            position += 1
        if source[position] == '"':
            end, segments = _scan_string(source, position)
            try:
                text = "".join(part if interpolation else json.loads(f'"{part}"') for interpolation, part in segments)
            except ValueError:
                raise Unresolved from None
            tokens.append(("value", text))
            position = end
            continue
        match = _TOKEN.match(source, position)
        if match is None:
            raise Unresolved
        kind = match.lastgroup
        raw = match.group(kind)
        if kind == "number":
            tokens.append(("value", float(raw) if "." in raw else int(raw)))
        else:
            tokens.append((kind, raw))
        position = match.end()
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, Any]]) -> None:
        self.tokens = tokens
        self.index = 0

    def peek(self, offset: int = 0) -> tuple[str, Any] | None:
        position = self.index + offset
        return self.tokens[position] if position < len(self.tokens) else None

    def take(self) -> tuple[str, Any]:
        token = self.peek()
        if token is None:
            raise Unresolved
        self.index += 1
        return token

    def expect(self, op: str) -> None:
        if self.take() != ("op", op):
            raise Unresolved

    def accept(self, op: str) -> bool:
        if self.peek() == ("op", op):
            self.index += 1
            return True
        return False

    def expression(self) -> Node:
        condition = self.binary(0)
        if self.accept("?"):
            when_true = self.expression()
            self.expect(":")
            when_false = self.expression()
            return ("if", condition, when_true, when_false)
        return condition

    _LEVELS = (("||",), ("&&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"), ("*", "/", "%"))

    def binary(self, level: int) -> Node:
        if level == len(self._LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while (token := self.peek()) is not None and token[0] == "op" and token[1] in self._LEVELS[level]:
            self.index += 1
            left = ("binary", token[1], left, self.binary(level + 1))
        return left

    def unary(self) -> Node:
        if self.accept("!"):
            return ("not", self.unary())
        if self.accept("-"):
            return ("negate", self.unary())
        return self.postfix(self.primary())

    def postfix(self, node: Node) -> Node:
        while True:
            if self.peek() == ("op", ".") and self.peek(1) is not None and self.peek(1)[0] == "name":
                self.index += 1
                node = ("attr", node, self.take()[1])
            elif self.accept("["):
                key = self.expression()
                self.expect("]")
                node = ("index", node, key)
            else:
                return node

    def primary(self) -> Node:
        kind, value = self.take()
        if kind == "value":
            return ("literal", value)
        if kind == "name":
            if value in _KEYWORDS:
                return ("literal", _KEYWORDS[value])
            if self.accept("("):
                arguments = []
                expand = False
                if not self.accept(")"):
                    while True:
                        arguments.append(self.expression())
                        if self.accept("..."):
                            expand = True
                            self.expect(")")
                            break
                        if self.accept(")"):
                            break
                        self.expect(",")
                        if self.accept(")"):
                            break
                return ("call", value, arguments, expand)
            return ("name", value)
        if (kind, value) == ("op", "("):
            node = self.expression()
            self.expect(")")
            return node
        if (kind, value) == ("op", "["):
            if self.peek() == ("name", "for"):
                self.index += 1
                key_name = self.take()
                value_name = None
                if self.accept(","):
                    value_name = self.take()
                if key_name[0] != "name":
                    raise Unresolved
                if value_name is not None and value_name[0] != "name":
                    raise Unresolved
                if self.take() != ("name", "in"):
                    raise Unresolved
                collection = self.expression()
                self.expect(":")
                result = self.expression()
                condition = None
                if self.peek() == ("name", "if"):
                    self.index += 1
                    condition = self.expression()
                self.expect("]")
                return ("list_for", key_name[1], value_name[1] if value_name is not None else None,
                        collection, result, condition)
            items = []
            if not self.accept("]"):
                while True:
                    items.append(self.expression())
                    if self.accept("]"):
                        break
                    self.expect(",")
                    if self.accept("]"):
                        break
            return ("list", items)
        if (kind, value) == ("op", "{"):
            if self.accept("}"):
                return ("literal", {})
            if self.peek() == ("name", "for"):
                return self.for_map()
            return self.object_literal()
        raise Unresolved

    def object_literal(self) -> Node:
        entries = []
        while True:
            key = self.take()
            if key[0] not in {"name", "value"} or not isinstance(key[1], str):
                raise Unresolved
            if not (self.accept("=") or self.accept(":")):
                raise Unresolved
            entries.append((key[1], self.expression()))
            if self.accept("}"):
                return ("object", entries)
            self.expect(",")
            if self.accept("}"):
                return ("object", entries)

    def for_map(self) -> Node:
        self.index += 1
        key_name = self.take()
        value_name = None
        if self.accept(","):
            value_name = self.take()
        if key_name[0] != "name" or (value_name is not None and value_name[0] != "name"):
            raise Unresolved
        if self.take() != ("name", "in"):
            raise Unresolved
        collection = self.expression()
        self.expect(":")
        key_node = self.expression()
        self.expect("=>")
        value_node = self.expression()
        condition = None
        if self.peek() == ("name", "if"):
            self.index += 1
            condition = self.expression()
        self.expect("}")
        if value_name is not None and key_node == ("name", key_name[1]) and value_node == ("name", value_name[1]):
            return ("for", key_name[1], value_name[1], collection, condition)
        return ("map_for", key_name[1], value_name[1] if value_name is not None else None,
                collection, key_node, value_node, condition)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _known(value: Any) -> Any:
    if isinstance(value, str) and "${" in value:
        raise Unresolved
    return value


def _boolean(value: Any) -> bool:
    if not isinstance(value, bool):
        raise Unresolved
    return value


def _number(value: Any) -> int | float:
    if not _is_number(value):
        raise Unresolved
    return value


def _evaluate(node: Node, lookup: Callable[[str], Any], scope: dict[str, Any]) -> Any:
    kind = node[0]
    if kind == "literal":
        value = node[1]
        if isinstance(value, str) and "${" in value:
            def replace(match: re.Match[str]) -> str:
                try:
                    replacement = _evaluate(_Parser(_tokenize(match.group(1))).expression(), lookup, scope)
                except (Unresolved, RecursionError):
                    raise Unresolved
                if isinstance(replacement, (dict, list)):
                    raise Unresolved
                return str(replacement).lower() if isinstance(replacement, bool) else str(replacement)
            try:
                return re.sub(r"\$\{([^{}]+)\}", replace, value)
            except re.error:
                raise Unresolved
        return value
    if kind == "name":
        name = node[1]
        if name in scope:
            return scope[name]
        raise Unresolved
    if kind == "attr":
        path = _reference_path(node)
        if path is not None and path.split(".", 1)[0] in _ROOTS:
            # Root references are resolved by the caller's scopes (var, local, each, count).
            value = lookup(path)
            if isinstance(value, str) and "${" in value and "." in path.split(".", 1)[1]:
                # A missing attribute of a resolved object is a Terraform error (try() falls back),
                # unlike an unresolved object, which stays unknown.
                parent = lookup(path.rsplit(".", 1)[0])
                if isinstance(parent, dict) and node[2] not in parent:
                    raise _EvaluationError
            return _known_tree(value)
        base = _evaluate(node[1], lookup, scope)
        if not isinstance(base, dict):
            raise Unresolved
        if node[2] not in base:
            raise _EvaluationError
        return base[node[2]]
    if kind == "index":
        base = _evaluate(node[1], lookup, scope)
        key = _known(_evaluate(node[2], lookup, scope))
        if isinstance(base, dict) and isinstance(key, str):
            if key not in base:
                raise _EvaluationError
            return base[key]
        if isinstance(base, list) and type(key) is int:
            if not 0 <= key < len(base):
                raise _EvaluationError
            return base[key]
        raise Unresolved
    if kind == "list":
        return [_evaluate(item, lookup, scope) for item in node[1]]
    if kind == "not":
        return not _boolean(_evaluate(node[1], lookup, scope))
    if kind == "negate":
        return -_number(_evaluate(node[1], lookup, scope))
    if kind == "if":
        condition = _boolean(_known(_evaluate(node[1], lookup, scope)))
        return _evaluate(node[2] if condition else node[3], lookup, scope)
    if kind == "binary":
        return _binary(node[1], node[2], node[3], lookup, scope)
    if kind == "call":
        return _call(node[1], node[2], node[3], lookup, scope)
    if kind == "for":
        _, key_name, value_name, collection_node, condition = node
        collection = _evaluate(collection_node, lookup, scope)
        if isinstance(collection, list):
            items = list(enumerate(collection))
        elif isinstance(collection, dict):
            items = list(collection.items())
        else:
            raise Unresolved
        result = {}
        for key, value in items:
            inner = {**scope, key_name: key, value_name: value}
            if condition is None or _boolean(_known(_evaluate(condition, lookup, inner))):
                # Object keys are strings, so a list is keyed by its stringified position.
                result[str(key)] = value
        return result
    if kind == "object":
        result = {}
        for key, value_node in node[1]:
            result[key] = _evaluate(value_node, lookup, scope)
        return result
    if kind == "map_for":
        _, key_name, value_name, collection_node, key_node, value_node, condition = node
        collection = _evaluate(collection_node, lookup, scope)
        if isinstance(collection, list):
            items = [(index, value) for index, value in enumerate(collection)]
        elif isinstance(collection, dict):
            items = list(collection.items())
        else:
            raise Unresolved
        result = {}
        for key, value in items:
            inner = {**scope, key_name: key}
            if value_name is not None:
                inner[value_name] = value
            else:
                inner[key_name] = value
            if condition is not None and not _boolean(_known(_evaluate(condition, lookup, inner))):
                continue
            result_key = _known(_evaluate(key_node, lookup, inner))
            if not isinstance(result_key, str) or result_key in result:
                raise Unresolved
            result[result_key] = _evaluate(value_node, lookup, inner)
        return result
    if kind == "list_for":
        _, key_name, value_name, collection_node, result_node, condition = node
        collection = _evaluate(collection_node, lookup, scope)
        if isinstance(collection, list):
            if value_name is not None:
                raise Unresolved
            result = []
            for index, value in enumerate(collection):
                inner = {**scope, key_name: value}
                if condition is None or _boolean(_known(_evaluate(condition, lookup, inner))):
                    result.append(_evaluate(result_node, lookup, inner))
            return result
        if isinstance(collection, dict):
            result = []
            for key, value in collection.items():
                inner = {**scope, key_name: key}
                if value_name is not None:
                    inner[value_name] = value
                if condition is None or _boolean(_known(_evaluate(condition, lookup, inner))):
                    result.append(_evaluate(result_node, lookup, inner))
            return result
        raise Unresolved
    raise Unresolved


def _reference_path(node: Node) -> str | None:
    parts = []
    while node[0] == "attr":
        parts.append(node[2])
        node = node[1]
    if node[0] != "name":
        return None
    return ".".join([node[1], *reversed(parts)])


def _known_tree(value: Any) -> Any:
    """A resolved reference; a top-level unresolved string stays unresolved."""
    if isinstance(value, str) and "${" in value:
        raise Unresolved
    return value


def _binary(op: str, left_node: Node, right_node: Node, lookup, scope) -> Any:
    if op in {"&&", "||"}:
        left = _boolean(_known(_evaluate(left_node, lookup, scope)))
        right = _boolean(_known(_evaluate(right_node, lookup, scope)))
        return (left and right) if op == "&&" else (left or right)
    left = _known(_evaluate(left_node, lookup, scope))
    right = _known(_evaluate(right_node, lookup, scope))
    if op in {"==", "!="}:
        if left is not None and right is not None and not (_is_number(left) and _is_number(right)):
            # HCL never converts "1" == 1 or "true" == true; the outcome would depend on types.
            if type(left) is not type(right) or isinstance(left, (dict, list)):
                raise Unresolved
        return (left == right) if op == "==" else (left != right)
    left, right = _number(left), _number(right)
    if op == "<":
        return left < right
    if op == ">":
        return left > right
    if op == "<=":
        return left <= right
    if op == ">=":
        return left >= right
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if right == 0:
        raise Unresolved
    return left / right if op == "/" else left % right


def _call(name: str, arguments: list[Node], expand: bool, lookup, scope) -> Any:
    if name == "try":
        if expand:
            raise Unresolved
        for argument in arguments:
            try:
                return _known(_evaluate(argument, lookup, scope))
            except _EvaluationError:
                continue
        raise Unresolved
    if expand:
        if not arguments:
            raise Unresolved
        values = [_evaluate(argument, lookup, scope) for argument in arguments[:-1]]
        tail = _evaluate(arguments[-1], lookup, scope)
        if not isinstance(tail, list):
            raise Unresolved
        values.extend(tail)
    else:
        values = [_evaluate(argument, lookup, scope) for argument in arguments]
    if name == "length" and len(values) == 1:
        value = _known(values[0])
        if isinstance(value, (list, dict, str)):
            return len(value)
    elif name in {"keys", "values"} and len(values) == 1 and isinstance(values[0], dict):
        items = sorted(values[0].items())
        return [key for key, _ in items] if name == "keys" else [value for _, value in items]
    elif name in {"max", "min"} and values and all(_is_number(_known(value)) for value in values):
        return max(values) if name == "max" else min(values)
    elif name == "contains" and len(values) == 2 and isinstance(values[0], list):
        needle = _known(values[1])
        if any(isinstance(item, str) and "${" in item for item in values[0]):
            raise Unresolved
        return needle in values[0]
    elif name == "concat" and all(isinstance(value, list) for value in values):
        return [item for value in values for item in value]
    elif name == "lookup" and len(values) in (2, 3) and isinstance(values[0], dict):
        key = _known(values[1])
        if isinstance(key, str):
            if key in values[0]:
                return values[0][key]
            if len(values) == 3:
                return values[2]
    elif name == "distinct" and len(values) == 1 and isinstance(values[0], list):
        items = values[0]
        if any(isinstance(item, (dict, list)) or (isinstance(item, str) and "${" in item) for item in items):
            raise Unresolved
        return list(dict.fromkeys(items))
    elif name == "toset" and len(values) == 1 and isinstance(values[0], list):
        items = values[0]
        if any(isinstance(item, (dict, list)) or (isinstance(item, str) and "${" in item) for item in items):
            raise Unresolved
        return list(dict.fromkeys(items))
    elif name == "merge" and values and all(isinstance(value, dict) for value in values):
        merged: dict = {}
        for value in values:
            merged.update(value)
        return merged
    elif name == "flatten" and len(values) == 1 and isinstance(values[0], list):
        flat: list = []

        def spread(items: list) -> None:
            for item in items:
                spread(item) if isinstance(item, list) else flat.append(item)

        spread(values[0])
        return flat
    elif name in {"tolist", "tomap"} and len(values) == 1 and isinstance(values[0], list if name == "tolist" else dict):
        return values[0]
    elif name == "replace" and len(values) == 3 and all(isinstance(value, str) for value in values):
        if any("${" in value for value in values) or (values[1].startswith("/") and values[1].endswith("/")):
            raise Unresolved
        return values[0].replace(values[1], values[2])
    elif name == "join" and len(values) == 2 and isinstance(values[0], str) and isinstance(values[1], list):
        if "${" in values[0] or not all(isinstance(item, str) and "${" not in item for item in values[1]):
            raise Unresolved
        return values[0].join(values[1])
    elif name == "trimsuffix" and len(values) == 2 and all(isinstance(value, str) for value in values):
        return values[0][:-len(values[1])] if values[1] and values[0].endswith(values[1]) else values[0]
    elif name == "coalesce" and values:
        # The first argument that is neither null nor an empty string; an unresolved argument stays unresolved
        # (above) because it could be the one that is returned. No such argument is a Terraform error.
        for value in values:
            known = _known(value)
            if known is not None and known != "":
                return value
        raise _EvaluationError
    elif name == "coalescelist" and values and all(isinstance(value, list) for value in values):
        for value in values:
            if value:
                return value
        raise _EvaluationError
    elif name == "tostring" and len(values) == 1:
        value = _known(values[0])
        if isinstance(value, str):
            return value
        if _is_number(value):
            return str(value)
        if isinstance(value, bool):
            return "true" if value else "false"
    elif name == "tonumber" and len(values) == 1:
        value = _known(values[0])
        if _is_number(value):
            return value
        if isinstance(value, str):
            try:
                number = float(value)
            except ValueError:
                raise Unresolved from None
            if number == number and number not in (float("inf"), float("-inf")):
                return int(number) if number.is_integer() else number
    elif name == "cidrsubnet" and len(values) == 3:
        prefix = _known(values[0])
        newbits = _known(values[1])
        netnum = _known(values[2])
        if not isinstance(prefix, str) or type(newbits) is not int or type(netnum) is not int:
            raise Unresolved
        if newbits < 0 or netnum < 0:
            raise Unresolved
        try:
            network = ipaddress.ip_network(prefix, strict=False)
            if netnum >= 1 << newbits:
                raise Unresolved
            subnet = next(islice(network.subnets(new_prefix=newbits + network.prefixlen), netnum, netnum + 1))
            return str(subnet)
        except (ValueError, StopIteration):
            raise Unresolved from None
    raise Unresolved


def evaluate(source: str, lookup: Callable[[str], Any]) -> Any:
    """Evaluate the text inside ``${...}``; ``lookup`` resolves var/local/each/count paths."""
    try:
        parser = _Parser(_tokenize(source))
        node = parser.expression()
        if parser.index != len(parser.tokens):
            raise Unresolved
        return _evaluate(node, lookup, {})
    except _EvaluationError:
        raise Unresolved from None
    except RecursionError:
        raise Unresolved from None
