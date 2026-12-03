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
])
def test_literal_expressions_follow_terraform_semantics(source, expected):
    assert evaluate(source, lookup) == expected


@pytest.mark.parametrize("source", [
    "var.unknown ? 1 : 0",                       # unresolved reference
    "var.create ? var.unknown : 0",              # selected branch is unresolved
    "length(var.unknown)",
    "var.text == true",                          # HCL does not convert "true" to true
    "var.missing && var.create",
    "[for k, v in var.azs : k]",                 # only identity map filters are supported
    "cidrsubnet(\"10.0.0.0/16\", 8, 1)",         # unsupported function
    "try(var.unknown, 1)",                       # unresolved is not an error, so no fallback
    "local.n / 0",
])
def test_unsupported_or_unresolved_expressions_are_never_guessed(source):
    with pytest.raises(Unresolved):
        evaluate(source, lookup)


def test_coalesce_skips_null_and_empty_strings_and_never_guesses():
    assert evaluate("coalesce(var.none, \"x\")", lookup) == "x"
    assert evaluate("coalesce(\"\", var.none, local.n)", lookup) == 5
    assert evaluate("try(coalesce(var.none, var.none), \"fallback\")", lookup) == "fallback"
    # An unresolved argument could be the one that is returned.
    with pytest.raises(Unresolved):
        evaluate("coalesce(var.none, var.unknown)", lookup)
    # No non-null argument is a Terraform error, not a value.
    with pytest.raises(Unresolved):
        evaluate("coalesce(var.none, \"\")", lookup)
