"""User-defined, conservative catalog component scenarios."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from optimizemycosts.pricing.usage import PriceCatalog, _rounded, _tiered_price
from optimizemycosts.pricing.offer_catalog import OfferCatalogError
from optimizemycosts.scanner.terraform import _scalar


_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}")
_SERVICE = re.compile(r"[A-Za-z0-9]{1,128}")
_RESOURCE = re.compile(r"aws_[a-z0-9_]+")
_CATEGORIES = {"provisioned", "usage_based"}


class _UniqueLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader: _UniqueLoader, node: yaml.MappingNode) -> dict:
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result:
            raise ValueError(f"Invalid or duplicate spec key: {key!r}.")
        result[key] = loader.construct_object(value_node)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


@dataclass(frozen=True)
class ComponentSpec:
    name: str
    service_code: str
    product_family: str | dict
    filters: dict[str, str | dict[str, Any]]
    usage_type_suffix: str | dict
    unit: str
    quantity: dict[str, int | str]


@dataclass(frozen=True)
class OptimizationSpec:
    id: str
    when_attribute: str
    when_equals: str | None
    when_prefix_in: tuple[str, ...]
    mutate: dict[str, str]
    mutate_prefix_attribute: str | None
    mutate_prefix_map: dict[str, str]
    message: str
    limitations: str | None = None


@dataclass(frozen=True)
class ResourceSpec:
    components: tuple[ComponentSpec, ...]
    category: str = "provisioned"
    optimizations: tuple[OptimizationSpec, ...] = ()
    guards: tuple[dict[str, Any], ...] = ()
    disabled_reason: str | None = None


@dataclass(frozen=True)
class ZeroCostCategories:
    prefixes: tuple[str, ...] = ()
    exact: frozenset[str] = frozenset()

    def matches(self, resource_type: str) -> bool:
        return resource_type in self.exact or any(
            resource_type.startswith(prefix) for prefix in self.prefixes
        )


def _resolve_mapped(attributes: dict, value: str | dict) -> str:
    """Resolve a filter/suffix value that may be literal, attribute-ref, or mapped."""
    if isinstance(value, str):
        return value
    resolved = _scalar(attributes.get(value["attribute"]))
    if resolved is None and "default" in value:
        resolved = value["default"]
    if "prefix" in value or "prefix_attribute" in value:
        if not isinstance(resolved, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", resolved):
            raise ValueError(f"Attribute {value['attribute']} is not a resolved catalog identifier.")
        if "prefix_attribute" in value:
            prefix_value = _scalar(attributes.get(value["prefix_attribute"]))
            prefix = value["prefix_map"].get(str(prefix_value))
            if prefix is None:
                raise ValueError(f"Attribute {value['prefix_attribute']} has no catalog mapping.")
        else:
            prefix = value["prefix"]
        return prefix + resolved
    mapping = value.get("map")
    if mapping is None:
        if not isinstance(resolved, str) or "${" in resolved:
            raise ValueError(f"Attribute {value['attribute']} is not a resolved string.")
        return resolved
    for candidate in (resolved, str(resolved)):
        if candidate in mapping:
            return mapping[candidate]
    raise ValueError(
        f"Attribute {value['attribute']} value {resolved!r} has no catalog mapping; "
        f"expected one of {', '.join(repr(k) for k in mapping)}."
    )


def _validate_mappable(component: dict, resource: str, field: str) -> str | dict:
    """Validate a field that is a literal string or an attribute mapping."""
    value = component[field]
    if isinstance(value, str):
        if not value.strip() or len(value) > 512:
            raise ValueError(f"{resource}: invalid {field}.")
        return value
    if isinstance(value, dict) and set(value) == {"attribute", "prefix"}:
        if (
            field != "usage_type_suffix"
            or not isinstance(value["attribute"], str)
            or not _NAME.fullmatch(value["attribute"])
            or not isinstance(value["prefix"], str)
            or not value["prefix"]
            or len(value["prefix"]) > 256
        ):
            raise ValueError(f"{resource}: invalid {field} attribute prefix.")
        return value
    if isinstance(value, dict) and set(value) == {"attribute", "prefix_attribute", "prefix_map"}:
        if (
            field != "usage_type_suffix"
            or any(not isinstance(value[k], str) or not _NAME.fullmatch(value[k])
                   for k in ("attribute", "prefix_attribute"))
            or not isinstance(value["prefix_map"], dict) or not value["prefix_map"]
            or any(not isinstance(k, str) or not isinstance(v, str) or not v or len(v) > 256
                   for k, v in value["prefix_map"].items())
        ):
            raise ValueError(f"{resource}: invalid {field} mapped prefix.")
        return value
    allowed_keys = {"attribute", "map", "default"}
    if (
        not isinstance(value, dict)
        or "attribute" not in value
        or "map" not in value
        or (set(value) - allowed_keys)
        or not isinstance(value["attribute"], str)
        or not _NAME.fullmatch(value["attribute"])
        or not isinstance(value["map"], dict) or not value["map"]
    ):
        raise ValueError(
            f"{resource}: {field} must be a string or {{attribute, map}} with a non-empty map."
        )
    for key, mapped in value["map"].items():
        if not isinstance(key, (bool, int, str)) or isinstance(key, bool) and field == "product_family":
            raise ValueError(f"{resource}: invalid {field} mapping key {key!r}.")
        if not isinstance(mapped, str) or not mapped.strip() or len(mapped) > 512:
            raise ValueError(f"{resource}: invalid {field} mapping target {mapped!r}.")
    return value



def _parse_optimization(opt: dict, resource: str) -> OptimizationSpec:
    required = {"id", "when", "message"}
    allowed = required | {"mutate", "mutate_prefix", "limitations"}
    if (
        not isinstance(opt, dict)
        or not required.issubset(opt)
        or (set(opt) - allowed)
        or ("mutate" in opt) == ("mutate_prefix" in opt)
    ):
        raise ValueError(f"{resource}: optimization requires id, when, message and one of mutate or mutate_prefix.")
    opt_id = opt["id"]
    if not isinstance(opt_id, str) or not _NAME.fullmatch(opt_id):
        raise ValueError(f"{resource}: invalid optimization id {opt_id!r}.")
    when = opt["when"]
    if (
        not isinstance(when, dict) or "attribute" not in when
        or not isinstance(when["attribute"], str) or not _NAME.fullmatch(when["attribute"])
    ):
        raise ValueError(f"{resource}: optimization {opt_id} requires when.attribute.")
    when_equals = when.get("equals")
    when_prefix_in = when.get("prefix_in", ())
    if (when_equals is None) == (not when_prefix_in) or (set(when) - {"attribute", "equals", "prefix_in"}):
        raise ValueError(f"{resource}: optimization {opt_id} when requires exactly one of equals or prefix_in.")
    if when_equals is not None and not isinstance(when_equals, str):
        raise ValueError(f"{resource}: optimization {opt_id} when.equals must be a string.")
    if when_prefix_in:
        if not isinstance(when_prefix_in, list) or any(not isinstance(p, str) or not p for p in when_prefix_in):
            raise ValueError(f"{resource}: optimization {opt_id} when.prefix_in must be a list of non-empty strings.")
        when_prefix_in = tuple(when_prefix_in)
    mutate: dict[str, str] = {}
    mutate_prefix_attr: str | None = None
    mutate_prefix_map: dict[str, str] = {}
    if "mutate" in opt:
        raw_mutate = opt["mutate"]
        if not isinstance(raw_mutate, dict) or not raw_mutate or any(
            not isinstance(k, str) or not _NAME.fullmatch(k) or not isinstance(v, str) or not v
            for k, v in raw_mutate.items()
        ):
            raise ValueError(f"{resource}: optimization {opt_id} mutate must map attribute names to non-empty strings.")
        mutate = dict(raw_mutate)
    else:
        raw_mp = opt["mutate_prefix"]
        if (
            not isinstance(raw_mp, dict)
            or set(raw_mp) != {"attribute", "map"}
            or not isinstance(raw_mp["attribute"], str)
            or not _NAME.fullmatch(raw_mp["attribute"])
            or not isinstance(raw_mp["map"], dict)
            or not raw_mp["map"]
            or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v for k, v in raw_mp["map"].items())
        ):
            raise ValueError(f"{resource}: optimization {opt_id} mutate_prefix requires attribute and non-empty map.")
        mutate_prefix_attr = raw_mp["attribute"]
        mutate_prefix_map = dict(raw_mp["map"])
    message = opt["message"]
    limitations = opt.get("limitations")
    if not isinstance(message, str) or not message.strip():
        raise ValueError(f"{resource}: optimization {opt_id} requires a non-empty message.")
    if limitations is not None and (not isinstance(limitations, str) or not limitations.strip()):
        raise ValueError(f"{resource}: optimization {opt_id} limitations must be a non-empty string.")
    return OptimizationSpec(
        id=opt_id,
        when_attribute=when["attribute"],
        when_equals=when_equals,
        when_prefix_in=when_prefix_in,
        mutate=mutate,
        mutate_prefix_attribute=mutate_prefix_attr,
        mutate_prefix_map=mutate_prefix_map,
        message=message,
        limitations=limitations,
    )


def load_categories(path: Path) -> ZeroCostCategories:
    """Load zero-cost resource prefixes and exact resource types from YAML."""
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"Could not read categories spec: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Categories spec requires version: 1.")
    prefixes = data.get("zero_cost_prefixes", [])
    exact = data.get("zero_cost_exact", [])
    if not isinstance(prefixes, list) or any(not isinstance(p, str) or not p.startswith("aws_") for p in prefixes):
        raise ValueError("zero_cost_prefixes must be a list of aws_* prefixes.")
    if not isinstance(exact, list) or any(not isinstance(e, str) or not _RESOURCE.fullmatch(e) for e in exact):
        raise ValueError("zero_cost_exact must be a list of aws_* resource types.")
    return ZeroCostCategories(prefixes=tuple(prefixes), exact=frozenset(exact))


def load_resource_specs(path: Path) -> dict[str, ResourceSpec]:
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"Could not read pricing specs: {exc}") from exc
    if (
        not isinstance(data, dict) or set(data) != {"version", "resources"}
        or type(data["version"]) is not int or data["version"] != 1
    ):
        raise ValueError("Pricing specs require version: 1 and a resources mapping.")
    resources = data["resources"]
    if not isinstance(resources, dict) or not resources:
        raise ValueError("Pricing specs require at least one resource.")
    result: dict[str, ResourceSpec] = {}
    for resource, definition in resources.items():
        if (
            not _RESOURCE.fullmatch(resource)
            or not isinstance(definition, dict)
            or "components" not in definition
            or (set(definition) - {"components", "category", "optimizations", "guards", "disabled_reason"})
        ):
            raise ValueError(f"Invalid resource spec: {resource!r}.")
        category = definition.get("category", "provisioned")
        if category not in _CATEGORIES:
            raise ValueError(f"{resource}: category must be one of {sorted(_CATEGORIES)}.")
        disabled_reason = definition.get("disabled_reason")
        if disabled_reason is not None and (not isinstance(disabled_reason, str) or not disabled_reason.strip()):
            raise ValueError(f"{resource}: disabled_reason must be a non-empty string.")
        guards = definition.get("guards", [])
        if not isinstance(guards, list):
            raise ValueError(f"{resource}: guards must be a list.")
        for guard in guards:
            if (
                not isinstance(guard, dict) or set(guard) - {"attribute", "allowed", "default", "absent", "when"}
                or not isinstance(guard.get("attribute"), str) or not _NAME.fullmatch(guard["attribute"])
                or ("allowed" in guard) == ("absent" in guard)
            ):
                raise ValueError(f"{resource}: invalid configuration guard.")
            if "absent" in guard:
                if guard["absent"] is not True or "default" in guard:
                    raise ValueError(f"{resource}: absent guard cannot have a default.")
            else:
                allowed = guard["allowed"]
                if not isinstance(allowed, list) or not allowed or any(
                    type(value) not in (str, int, bool) for value in allowed
                ):
                    raise ValueError(f"{resource}: guard allowed values must be non-empty scalar values.")
                if "default" in guard and not any(
                    type(guard["default"]) is type(value) and guard["default"] == value for value in allowed
                ):
                    raise ValueError(f"{resource}: guard default must be an allowed value.")
            if "when" in guard:
                when = guard["when"]
                if (
                    not isinstance(when, dict) or set(when) - {"attribute", "equals", "default"}
                    or not {"attribute", "equals"} <= set(when)
                    or not isinstance(when["attribute"], str) or not _NAME.fullmatch(when["attribute"])
                    or type(when["equals"]) not in (str, int, bool)
                    or ("default" in when and type(when["default"]) not in (str, int, bool))
                ):
                    raise ValueError(f"{resource}: invalid guard condition.")
        raw_opts = definition.get("optimizations", [])
        if not isinstance(raw_opts, list):
            raise ValueError(f"{resource}: optimizations must be a list.")
        optimizations = tuple(_parse_optimization(opt, resource) for opt in raw_opts)
        components = definition["components"]
        if not isinstance(components, list) or not components:
            raise ValueError(f"{resource}: components must be a non-empty list.")
        parsed = []
        names = set()
        for component in components:
            required = {"name", "service_code", "product_family", "filters", "usage_type_suffix", "unit", "quantity"}
            if not isinstance(component, dict) or set(component) != required:
                raise ValueError(f"{resource}: component requires exactly {', '.join(sorted(required))}.")
            name, service = component["name"], component["service_code"]
            if not isinstance(name, str) or not _NAME.fullmatch(name) or name in names:
                raise ValueError(f"{resource}: component name must be unique and valid.")
            if not isinstance(service, str) or not _SERVICE.fullmatch(service):
                raise ValueError(f"{resource}: invalid service code.")
            product_family = _validate_mappable(component, resource, "product_family")
            usage_type_suffix = _validate_mappable(component, resource, "usage_type_suffix")
            if not isinstance(component["unit"], str) or not component["unit"].strip() or len(component["unit"]) > 512:
                raise ValueError(f"{resource}: invalid unit.")
            filters = component["filters"]
            if not isinstance(filters, dict) or not filters:
                raise ValueError(f"{resource}: at least one exact product filter is required.")
            for key, value in filters.items():
                if not _NAME.fullmatch(key) or key == "regionCode":
                    raise ValueError(f"{resource}: invalid product attribute {key!r}.")
                if isinstance(value, str):
                    continue
                # Accept {attribute: x}, {attribute: x, default: y}, {attribute: x, map: {...}}
                if (
                    not isinstance(value, dict)
                    or "attribute" not in value
                    or (set(value) - {"attribute", "map", "default"})
                    or not isinstance(value["attribute"], str)
                    or not _NAME.fullmatch(value["attribute"])
                ):
                    raise ValueError(f"{resource}: filter {key} must be a string or attribute reference.")
                if "default" in value and (not isinstance(value["default"], str) or not value["default"].strip()):
                    raise ValueError(f"{resource}: filter {key} default must be a non-empty string.")
                if "map" in value:
                    if not isinstance(value["map"], dict) or not value["map"]:
                        raise ValueError(f"{resource}: filter {key} map must be a non-empty dict.")
                    for mk, mv in value["map"].items():
                        if not isinstance(mv, str) or not mv.strip():
                            raise ValueError(f"{resource}: filter {key} map target must be a non-empty string.")
            quantity = component["quantity"]
            q_keys = set(quantity) if isinstance(quantity, dict) else set()
            if not isinstance(quantity, dict) or q_keys not in ({"fixed"}, {"attribute"}, {"baseline"}, {"attribute", "default"}):
                raise ValueError(f"{resource}: quantity requires fixed, baseline, or attribute.")
            for int_key in ("fixed", "baseline", "default"):
                if int_key in quantity:
                    if type(quantity[int_key]) is not int or not 0 <= quantity[int_key] <= 10**15:
                        raise ValueError(f"{resource}: {int_key} quantity must be an integer between 0 and 1e15.")
            if "attribute" in quantity and (not isinstance(quantity["attribute"], str) or not _NAME.fullmatch(quantity["attribute"])):
                raise ValueError(f"{resource}: invalid quantity attribute.")
            names.add(name)
            parsed.append(ComponentSpec(
                name, service, product_family, filters,
                usage_type_suffix, component["unit"], quantity,
            ))
        result[resource] = ResourceSpec(
            components=tuple(parsed), category=category, optimizations=optimizations,
            guards=tuple(guards), disabled_reason=disabled_reason,
        )
    return result


def validate_resource_configuration(spec: ResourceSpec, attributes: dict) -> None:
    if spec.disabled_reason:
        raise ValueError(spec.disabled_reason)
    for guard in spec.guards:
        condition = guard.get("when")
        if condition:
            value = _scalar(attributes.get(condition["attribute"], condition.get("default")))
            if isinstance(value, str) and "${" in value or value is None:
                raise ValueError(f"Guard condition {condition['attribute']} is unresolved.")
            if type(value) is not type(condition["equals"]) or value != condition["equals"]:
                continue
        value = _scalar(attributes.get(guard["attribute"], guard.get("default")))
        if guard.get("absent"):
            if value not in (None, [], {}):
                raise ValueError(f"Unsupported configuration: {guard['attribute']} must be absent.")
        elif not any(type(value) is type(allowed) and value == allowed for allowed in guard["allowed"]):
            raise ValueError(f"Unsupported or unresolved configuration: {guard['attribute']}.")


def load_specs(path: Path) -> dict[str, tuple[ComponentSpec, ...]]:
    return {resource: spec.components for resource, spec in load_resource_specs(path).items()}


def load_resource_specs_dir(directory: Path) -> dict[str, ResourceSpec]:
    """Load and merge all non-underscore *.yaml spec files from a directory."""
    if not directory.is_dir():
        raise ValueError(f"Specs directory not found: {directory}")
    merged: dict[str, ResourceSpec] = {}
    for path in sorted(directory.glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        file_specs = load_resource_specs(path)
        duplicate = set(merged) & set(file_specs)
        if duplicate:
            raise ValueError(
                f"{path.name}: resource type(s) already defined in another spec file: "
                + ", ".join(sorted(duplicate))
            )
        merged.update(file_specs)
    return merged


def load_specs_dir(directory: Path) -> dict[str, tuple[ComponentSpec, ...]]:
    """Load and merge all *.yaml spec files from a directory.

    Each file is validated independently by :func:`load_specs`.  If two files
    define a spec for the same ``aws_*`` resource type the second file raises a
    :exc:`ValueError` to prevent silent shadowing.

    Returns an empty dict when the directory contains no YAML files.
    """
    return {resource: spec.components for resource, spec in load_resource_specs_dir(directory).items()}


def estimate_components(
    catalog: PriceCatalog, region: str, attributes: dict, count: int,
    specs: tuple[ComponentSpec, ...],
) -> tuple[float, dict[str, Any], list[str]]:
    if any("baseline" in spec.quantity for spec in specs):
        raise ValueError("Usage is unknown; supply explicit quantities through --usage-file.")
    total = Decimal(0)
    components = {}
    warnings: list[str] = []
    publication_dates = set()
    for spec in specs:
        filters = {}
        for key, value in spec.filters.items():
            if isinstance(value, dict):
                raw = _scalar(attributes.get(value["attribute"]))
                if raw is None and "default" in value:
                    raw = value["default"]
                mapping = value.get("map")
                if mapping is not None:
                    # Try resolving the raw value through the mapping.
                    for candidate in (raw, str(raw)):
                        if candidate in mapping:
                            resolved = mapping[candidate]
                            break
                    else:
                        raise ValueError(
                            f"{spec.name}: filter {key} attribute {value['attribute']!r} value "
                            f"{raw!r} has no catalog mapping; "
                            f"expected one of {', '.join(repr(k) for k in mapping)}."
                        )
                else:
                    resolved = raw
            else:
                resolved = value
            if not isinstance(resolved, str) or "${" in resolved:
                raise ValueError(f"{spec.name}: filter {key} is not a resolved string.")
            filters[key] = resolved
        product_family = _resolve_mapped(attributes, spec.product_family)
        usage_type_suffix = _resolve_mapped(attributes, spec.usage_type_suffix)
        if "attribute" in spec.quantity:
            quantity = _scalar(attributes.get(spec.quantity["attribute"]))
            if quantity is None and "default" in spec.quantity:
                quantity = spec.quantity["default"]
        elif "baseline" in spec.quantity:
            quantity = spec.quantity["baseline"]
        else:
            quantity = spec.quantity["fixed"]
        if type(quantity) is not int or quantity < 0 or quantity * count > 10**15:
            raise ValueError(f"{spec.name}: quantity is not a resolved non-negative integer.")
        amount, quote, notes = _tiered_price(
            catalog, region, Decimal(quantity * count), service=spec.service_code,
            product_family=product_family, attributes=filters,
            usage_suffix=usage_type_suffix, units=(spec.unit,),
        )
        total += amount
        components[spec.name] = {**quote, "offer_code": spec.service_code, "unrounded_usd": str(amount)}
        publication_dates.add(quote["catalog_publication_date"])
        for note in notes:
            if note not in warnings:
                warnings.append(note)
    if len(publication_dates) > 1:
        warnings.append("Components use different catalog publication dates; see each component.")
    return _rounded(total), {
        "catalog_publication_date": next(iter(publication_dates)) if len(publication_dates) == 1 else None,
        "components": components,
    }, warnings


def evaluate_optimizations(
    catalog: PriceCatalog,
    region: str,
    attributes: dict,
    count: int,
    base_amount: float,
    resource_spec: ResourceSpec,
    warnings: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate declarative optimization rules against the catalog and return cheaper alternatives."""
    recommendations: list[dict[str, Any]] = []
    for opt in resource_spec.optimizations:
        current_val = _scalar(attributes.get(opt.when_attribute))
        if not isinstance(current_val, str):
            continue
        if opt.when_equals is not None and current_val != opt.when_equals:
            continue
        if opt.when_prefix_in and not any(current_val.startswith(p) for p in opt.when_prefix_in):
            continue

        mutated = dict(attributes)
        alternative_label = ""
        if opt.mutate:
            mutated.update(opt.mutate)
            alternative_label = ", ".join(f"{v}" for v in opt.mutate.values())
        elif opt.mutate_prefix_attribute is not None:
            target_val = _scalar(attributes.get(opt.mutate_prefix_attribute))
            if not isinstance(target_val, str):
                continue
            replaced = None
            for old_prefix, new_prefix in opt.mutate_prefix_map.items():
                if target_val.startswith(old_prefix):
                    replaced = new_prefix + target_val[len(old_prefix):]
                    break
            if replaced is None:
                continue
            mutated[opt.mutate_prefix_attribute] = replaced
            alternative_label = replaced

        try:
            alt_amount, alt_quote, _ = estimate_components(
                catalog, region, mutated, count, resource_spec.components
            )
        except (ValueError, OfferCatalogError) as exc:
            if warnings is None:
                raise
            warnings.append(f"Optimization {opt.id} unavailable: {exc}")
            continue

        if alt_amount < base_amount:
            savings = round(base_amount - alt_amount, 2)
            savings_pct = round((savings / base_amount) * 100, 1) if base_amount > 0 else 0.0
            rec: dict[str, Any] = {
                "id": opt.id,
                "message": opt.message,
                "alternative": alternative_label,
                "alternative_monthly_usd": alt_amount,
                "monthly_savings_usd": savings,
                "savings_pct": savings_pct,
                "catalog_pricing": alt_quote,
            }
            if opt.limitations:
                rec["limitations"] = opt.limitations
            recommendations.append(rec)
    return recommendations
