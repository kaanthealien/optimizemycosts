import pytest

from optimizemycosts.scanner.expressions import Unresolved, evaluate

VALUES = {
    "var.create": True,
    "var.off": False,
    "var.none": None,
    "var.azs": ["a", "b", "c"],
    "var.empty": [],
    "var.rules": {"http": {"port": 80, "enabled": False}, "https": {"port": 443}},
    "var.text": "true",
    "var.unknown": "${data.aws_availability_zones.x.names}",
    "local.n": 5,
    "each.value": {"service": "s3", "subnet_ids": ["a", "a", "b"]},
}


def lookup(path):
    if path in VALUES:
        return VALUES[path]
    return "${" + path + "}"


@pytest.mark.parametrize(("source", "expected"), [
    ("var.create && !var.off ? 1 : 0", 1),
    ("local.n > -1 ? 1 : 0", 1),
    ("max(length(var.azs), length(var.empty))", 3),
    ("min(2, local.n) * 2 + 1", 5),
    ("var.none != null ? 1 : 0", 0),
    ("length(keys(var.rules)) > 0", True),
    ("{for k, v in var.rules : k => v if try(v.enabled, true)}", {"https": {"port": 443}}),
    ("{for k, v in var.rules : k => v if var.off}", {}),
    ("var.off ? var.unknown : []", []),
    ("contains(var.azs, \"b\")", True),
    ("concat(var.azs, [\"d\"])", ["a", "b", "c", "d"]),
    ("var.rules[\"http\"].port", 80),
    ("tonumber(\"256\")", 256),
    # A missing attribute of a resolved object is an error, so try() falls back.
    ("try(each.value.service_type, \"Interface\")", "Interface"),
    ("lookup(each.value, \"missing\", [])", []),
    ("distinct(concat(var.empty, lookup(each.value, \"subnet_ids\", [])))", ["a", "b"]),
    ('toset(["dev", "staging", "dev"])', ["dev", "staging"]),
    ('[for v in var.azs : "az-${v}" if v != "b"]', ["az-a", "az-c"]),
    ('[for k, v in var.rules : k if try(v.enabled, true)]', ["https"]),
    ('cidrsubnet("10.0.0.0/16", 8, 1)', "10.0.1.0/24"),
])
def test_literal_expressions_follow_terraform_semantics(source, expected):
    assert evaluate(source, lookup) == expected


@pytest.mark.parametrize("source", [
    "var.unknown ? 1 : 0",                       # unresolved reference
    "var.create ? var.unknown : 0",              # selected branch is unresolved
    "length(var.unknown)",
    "var.text == true",                          # HCL does not convert "true" to true
    "var.missing && var.create",
    "[for k, v in var.azs : k]",                 # mismatched list/map iterator variables
    'cidrsubnet("10.0.0.0/16", 8, 256)',
    "try(var.unknown, 1)",                       # unresolved is not an error, so no fallback
    "local.n / 0",
])
def test_unsupported_or_unresolved_expressions_are_never_guessed(source):
    with pytest.raises(Unresolved):
        evaluate(source, lookup)


def test_coalesce_functions_skip_empty_values_and_never_guess():
    assert evaluate("coalesce(var.none, \"x\")", lookup) == "x"
    assert evaluate("coalesce(\"\", var.none, local.n)", lookup) == 5
    assert evaluate('coalescelist([], ["x"])', lookup) == ["x"]
    assert evaluate('try(coalescelist([], []), ["fallback"])', lookup) == ["fallback"]
    assert evaluate("try(coalesce(var.none, var.none), \"fallback\")", lookup) == "fallback"
    # An unresolved argument could be the one that is returned.
    with pytest.raises(Unresolved):
        evaluate("coalesce(var.none, var.unknown)", lookup)
    # No non-null argument is a Terraform error, not a value.
    with pytest.raises(Unresolved):
        evaluate("coalesce(var.none, \"\")", lookup)
    with pytest.raises(Unresolved):
        evaluate("coalescelist(var.unknown, [])", lookup)


@pytest.mark.parametrize(("source", "expected"), [
    ('merge({a = 1}, {b = 2, a = 3})', {"a": 3, "b": 2}),
    ('flatten([[1, [2]], 3])', [1, 2, 3]),
    ('flatten([for k, v in var.rules : merge(v, {name = k})])', [{"port": 80, "enabled": False, "name": "http"}, {"port": 443, "name": "https"}]),
    ('replace("a_b", "_", "-")', "a-b"),
    ('join(",", ["a", "b"])', "a,b"),
    ('trimsuffix("example.com.", ".")', "example.com"),
])
def test_pure_collection_and_string_functions(source, expected):
    assert evaluate(source, lookup) == expected


@pytest.mark.parametrize("source", [
    'merge({a = 1}, var.unknown)', 'replace("ab", "/a/", "x")', 'replace(var.text, "t", var.unknown)',
    'join(",", [var.unknown])', '"prefix-${var.unknown}"',
])
def test_pure_functions_do_not_guess_unresolved_or_regex_input(source):
    with pytest.raises(Unresolved):
        evaluate(source, lookup)


@pytest.mark.parametrize(("source", "expected"), [
    ('{a = 1, "b" = var.create}', {"a": 1, "b": True}),
    ('{for k, v in var.rules : "${k}-x" => v.port if try(v.enabled, true)}', {"https-x": 443}),
    ('{for s in var.azs : s => upper_unsupported}', None),
    ('{for s in var.azs : s => 1}', {"a": 1, "b": 1, "c": 1}),
])
def test_object_literals_and_general_map_comprehensions(source, expected):
    if expected is None:
        with pytest.raises(Unresolved):
            evaluate(source, lookup)
    else:
        assert evaluate(source, lookup) == expected


def test_map_comprehension_with_duplicate_keys_is_unresolved():
    with pytest.raises(Unresolved):
        evaluate('{for s in var.azs : "x" => s}', lookup)


def test_nested_interpolation_with_quotes_in_a_conditional():
    source = 'var.create ? "${replace("a_b", "_", "-")}-x" : "n"'
    assert evaluate(source, lookup) == "a-b-x"


def test_identity_comprehension_over_a_list_keys_by_position():
    assert evaluate("{for k, v in var.azs : k => v if k != 1}", lookup) == {"0": "a", "2": "c"}


def test_variadic_expansion_and_trailing_commas():
    values = {"local.windows": {"fast": 1, "slow": 2}}
    lookup = lambda ref: values.get(ref, f"${{{ref}}}")
    assert evaluate(
        'merge([for k, v in local.windows : { for s in ["long", "short",] : "${k}-${s}" => v }]...)',
        lookup,
    ) == {"fast-long": 1, "fast-short": 1, "slow-long": 2, "slow-short": 2}
    assert evaluate('concat([["a"], ["b",],]...)', lookup) == ["a", "b"]
    assert evaluate('max([1, 5, 3,]...)', lookup) == 5


def test_variadic_argument_expansion_and_trailing_commas():
    lookup = lambda name: {"local.pairs": [{"a": 1}, {"b": 2, "c": 3}], "local.lists": [[1, 2], [3]]}[name]
    assert evaluate("merge(local.pairs...)", lookup) == {"a": 1, "b": 2, "c": 3}
    assert evaluate('merge({"x": 0}, local.pairs...)', lookup) == {"x": 0, "a": 1, "b": 2, "c": 3}
    assert evaluate("concat(local.lists...)", lookup) == [1, 2, 3]
    assert evaluate("max([1, 5, 3,]...)", lookup) == 5
    assert evaluate("concat([1], [2],)", lookup) == [1, 2]
    with pytest.raises(Unresolved):
        evaluate("merge(123...)", lookup)
