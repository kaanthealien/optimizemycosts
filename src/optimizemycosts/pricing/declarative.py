"""User-defined, conservative catalog component scenarios."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from optimizemycosts.pricing.usage import PriceCatalog, _rounded, _tiered_price
from optimizemycosts.scanner.terraform import _scalar


_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}")
_SERVICE = re.compile(r"[A-Za-z0-9]{1,128}")
_RESOURCE = re.compile(r"aws_[a-z0-9_]+")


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
    product_family: str
    filters: dict[str, str | dict[str, str]]
    usage_type_suffix: str
    unit: str
    quantity: dict[str, int | str]


def load_specs(path: Path) -> dict[str, tuple[ComponentSpec, ...]]:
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
    result = {}
    for resource, definition in resources.items():
        if not _RESOURCE.fullmatch(resource) or not isinstance(definition, dict) or set(definition) != {"components"}:
            raise ValueError(f"Invalid resource spec: {resource!r}.")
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
            for key in ("product_family", "usage_type_suffix", "unit"):
                if not isinstance(component[key], str) or not component[key].strip() or len(component[key]) > 512:
                    raise ValueError(f"{resource}: invalid {key}.")
            filters = component["filters"]
            if not isinstance(filters, dict) or not filters:
                raise ValueError(f"{resource}: at least one exact product filter is required.")
            for key, value in filters.items():
                if not _NAME.fullmatch(key) or key == "regionCode":
                    raise ValueError(f"{resource}: invalid product attribute {key!r}.")
                if isinstance(value, str):
                    continue
                if (
                    not isinstance(value, dict) or set(value) != {"attribute"}
                    or not isinstance(value["attribute"], str) or not _NAME.fullmatch(value["attribute"])
                ):
                    raise ValueError(f"{resource}: filter {key} must be a string or attribute reference.")
            quantity = component["quantity"]
            if not isinstance(quantity, dict) or set(quantity) not in ({"fixed"}, {"attribute"}):
                raise ValueError(f"{resource}: quantity requires fixed or attribute.")
            if "fixed" in quantity:
                if type(quantity["fixed"]) is not int or not 0 <= quantity["fixed"] <= 10**15:
                    raise ValueError(f"{resource}: fixed quantity must be an integer between 0 and 1e15.")
            elif not isinstance(quantity["attribute"], str) or not _NAME.fullmatch(quantity["attribute"]):
                raise ValueError(f"{resource}: invalid quantity attribute.")
            names.add(name)
            parsed.append(ComponentSpec(
                name, service, component["product_family"], filters,
                component["usage_type_suffix"], component["unit"], quantity,
            ))
        result[resource] = tuple(parsed)
    return result


def estimate_components(
    catalog: PriceCatalog, region: str, attributes: dict, count: int,
    specs: tuple[ComponentSpec, ...],
) -> tuple[float, dict[str, Any], list[str]]:
    total = Decimal(0)
    components = {}
    warnings: list[str] = []
    publication_dates = set()
    for spec in specs:
        filters = {}
        for key, value in spec.filters.items():
            resolved = _scalar(attributes.get(value["attribute"])) if isinstance(value, dict) else value
            if not isinstance(resolved, str) or "${" in resolved:
                raise ValueError(f"{spec.name}: filter {key} is not a resolved string.")
            filters[key] = resolved
        quantity = (
            _scalar(attributes.get(spec.quantity["attribute"]))
            if "attribute" in spec.quantity else spec.quantity["fixed"]
        )
        if type(quantity) is not int or quantity < 0 or quantity * count > 10**15:
            raise ValueError(f"{spec.name}: quantity is not a resolved non-negative integer.")
        amount, quote, notes = _tiered_price(
            catalog, region, Decimal(quantity * count), service=spec.service_code,
            product_family=spec.product_family, attributes=filters,
            usage_suffix=spec.usage_type_suffix, units=(spec.unit,),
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
