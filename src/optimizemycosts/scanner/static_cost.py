"""Conservative estimates for literal resources in a Terraform root module."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import hcl2

from optimizemycosts.enrich import _monthly_plan_price
from optimizemycosts.pricing.aws import PublicCatalogPricing
from optimizemycosts.pricing.usage import PriceCatalog, estimate_usage
from optimizemycosts.scanner.terraform import _iter_resources, _scalar


_INSTANCE_TYPE = re.compile(r"^[a-z0-9]+\.[a-z0-9]+$")


def estimate_root_module(
    root: Path, pricing: PublicCatalogPricing, *,
    usage: dict[str, dict[str, Decimal]] | None = None, usage_catalog: PriceCatalog | None = None,
) -> dict:
    """Estimate selected components without evaluating expressions or modules."""
    resources = []
    warnings = []
    used_usage: set[str] = set()
    paths = sorted(root.glob("*.tf"))
    if not paths:
        raise ValueError(f"No Terraform files found in {root}.")
    for path in paths:
        try:
            with path.open() as stream:
                document = hcl2.load(stream)
        except Exception as exc:
            raise ValueError(f"Could not parse {path.name}: {exc}") from exc

        if document.get("module"):
            warnings.append(f"{path.name}: module calls are not evaluated.")

        for resource_type, name, attributes in _iter_resources(document):
            if not resource_type.startswith("aws_"):
                continue
            row = {
                "address": f"{resource_type}.{name}",
                "file": path.name,
                "region": pricing.region,
                "status": "unknown",
                "monthly_usd": None,
                "reason": "Resource type is not supported by static estimation.",
                "catalog_pricing": None,
            }
            count = _scalar(attributes.get("count", 1))
            address = row["address"]
            if usage is not None and address in usage:
                if address in used_usage:
                    raise ValueError(f"Duplicate Terraform resource address: {address}.")
                used_usage.add(address)
                if (
                    type(count) is not int or count != 1 or "for_each" in attributes
                    or "provider" in attributes or "region" in attributes
                ):
                    raise ValueError(f"{address}: usage requires one resource without an explicit provider or region.")
                if usage_catalog is None:
                    raise ValueError("Usage scenarios require a regional or distributed catalog.")
                architecture = None
                if resource_type == "aws_lambda_function":
                    architecture = _scalar(attributes.get("architectures"))
                    if architecture not in ("x86_64", "arm64"):
                        raise ValueError(f"{address}: a literal x86_64 or arm64 architecture is required.")
                elif resource_type == "aws_cloudwatch_log_group":
                    if _scalar(attributes.get("log_group_class")) != "STANDARD":
                        raise ValueError(f"{address}: explicit STANDARD log_group_class is required.")
                elif resource_type == "aws_apigatewayv2_api":
                    if _scalar(attributes.get("protocol_type")) != "HTTP":
                        raise ValueError(f"{address}: explicit HTTP protocol_type is required.")
                amount, quote, catalog_warnings = estimate_usage(
                    usage_catalog, pricing.region, resource_type, usage[address], architecture=architecture
                )
                row["status"] = "scenario"
                row["monthly_usd"] = amount
                row["reason"] = (
                    "Standalone usage scenario for the supplied components only; shared account tiers, "
                    "free tier, discounts and all other charges are excluded."
                )
                row["catalog_pricing"] = quote
                for warning in catalog_warnings:
                    if warning not in warnings:
                        warnings.append(warning)
                resources.append(row)
                continue
            if "for_each" in attributes or type(count) is not int or count < 0:
                row["reason"] = "Resource count or for_each cannot be resolved."
            elif "provider" in attributes:
                row["reason"] = "Explicit provider configuration cannot be resolved."
            elif count == 0:
                row["status"] = "not-created"
                row["monthly_usd"] = 0.0
                row["reason"] = "Literal count is zero."
            elif resource_type == "aws_instance":
                instance_type = _scalar(attributes.get("instance_type"))
                tenancy = _scalar(attributes.get("tenancy", "default"))
                if tenancy not in ("default",):
                    row["reason"] = "Instance tenancy is not known to be shared."
                elif "instance_market_options" in attributes:
                    row["reason"] = "Instance market options are not supported."
                elif isinstance(instance_type, str) and _INSTANCE_TYPE.fullmatch(instance_type):
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type, {"instance_type": instance_type}, pricing.region
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Linux shared-tenancy On-Demand compute only; storage, "
                            "networking and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching instance price is available."
                else:
                    row["reason"] = "Instance type cannot be resolved to a literal."
            elif resource_type == "aws_nat_gateway":
                price, quote, quantity = _monthly_plan_price(
                    pricing, resource_type, {}, pricing.region
                )
                if price is not None and quote is not None and quantity is not None:
                    row["status"] = "partial"
                    row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                    row["reason"] = "Fixed hourly charge only; data processing is excluded."
                    row["catalog_pricing"] = {
                        "sku": quote.sku,
                        "unit": quote.unit,
                        "unit_price": quote.amount,
                        "effective_date": quote.effective_date,
                        "catalog_publication_date": quote.catalog_publication_date,
                        "quantity": quantity * count,
                    }
                else:
                    row["reason"] = "No matching NAT Gateway price is available."
            elif resource_type == "aws_db_instance":
                instance_class = _scalar(attributes.get("instance_class"))
                engine = _scalar(attributes.get("engine"))
                multi_az = _scalar(attributes.get("multi_az"))
                if (
                    not isinstance(instance_class, str)
                    or not re.fullmatch(r"db\.[a-z0-9]+\.[a-z0-9]+", instance_class)
                    or engine not in ("mysql", "postgres", "mariadb")
                    or not isinstance(multi_az, bool)
                ):
                    row["reason"] = (
                        "A literal supported engine, instance class, and multi_az are required."
                    )
                else:
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type,
                        {"instance_class": instance_class, "engine": engine, "multi_az": multi_az},
                        pricing.region,
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "On-Demand instance charge only; storage, backups, "
                            "extended support, and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching RDS instance price is available."
            elif resource_type == "aws_redshift_cluster":
                node_type = _scalar(attributes.get("node_type"))
                values = {
                    "node_type": node_type,
                    "cluster_type": _scalar(attributes.get("cluster_type")),
                    "number_of_nodes": _scalar(attributes.get("number_of_nodes")),
                    "multi_az": _scalar(attributes.get("multi_az")),
                }
                if (
                    not isinstance(node_type, str)
                    or not _INSTANCE_TYPE.fullmatch(node_type)
                    or "region" in attributes
                    or "snapshot_identifier" in attributes
                    or "snapshot_arn" in attributes
                ):
                    row["reason"] = "Node type must be literal; explicit region and snapshot restore are not supported."
                else:
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type, values, pricing.region
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Running single-AZ provisioned compute nodes only; managed storage, "
                            "snapshots, concurrency scaling and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = (
                            "A known single-AZ cluster type, node count and matching price are required."
                        )
            elif resource_type == "aws_opensearch_domain":
                if "region" in attributes or "dynamic" in attributes:
                    row["reason"] = "Explicit region and dynamic blocks are not supported."
                else:
                    price, quote, quantity = _monthly_plan_price(pricing, resource_type, attributes, pricing.region)
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "On-Demand data-node hours only; dedicated main, warm and coordinator nodes, "
                            "storage, extended support and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "Literal data-node type and count and a matching price are required."
            elif resource_type == "aws_ebs_volume":
                volume_type = _scalar(attributes.get("type"))
                size = _scalar(attributes.get("size"))
                iops = _scalar(attributes.get("iops"))
                throughput = _scalar(attributes.get("throughput"))
                if (
                    volume_type not in ("gp2", "gp3")
                    or type(size) is not int
                    or size <= 0
                    or (volume_type == "gp3" and (
                        type(iops) is not int or type(throughput) is not int
                        or iops != 3000 or throughput != 125
                    ))
                ):
                    row["reason"] = (
                        "A literal gp2/gp3 size and known gp3 baseline IOPS and throughput are required."
                    )
                else:
                    price, quote, quantity = _monthly_plan_price(
                        pricing, resource_type,
                        {"type": volume_type, "size": size, "iops": iops, "throughput": throughput},
                        pricing.region,
                    )
                    if price is not None and quote is not None and quantity is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * quantity * count, 2)
                        row["reason"] = (
                            "Storage charge only; snapshots, additional performance, "
                            "and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": quantity * count,
                        }
                    else:
                        row["reason"] = "No matching EBS storage price is available."
            elif resource_type == "aws_eks_cluster":
                if "outpost_config" in attributes:
                    row["reason"] = "Outposts cluster pricing is not supported."
                else:
                    quote = pricing.eks_standard_cluster_hourly_quote(pricing.region)
                    if quote is not None:
                        row["status"] = "scenario"
                        row["monthly_usd"] = round(quote.amount * 730 * count, 2)
                        row["reason"] = (
                            "Standard-support scenario only; Kubernetes version support status "
                            "is not determined. Extended support, nodes, and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": 730 * count,
                        }
                    else:
                        row["reason"] = "No matching EKS standard-support price is available."
            elif resource_type == "aws_lb":
                lb_type = _scalar(attributes.get("load_balancer_type"))
                if lb_type not in ("application", "network"):
                    row["reason"] = "Load balancer type must be a literal application or network."
                else:
                    quote = pricing.load_balancer_hourly_quote(lb_type, pricing.region)
                    if quote is not None:
                        row["status"] = "partial"
                        row["monthly_usd"] = round(quote.amount * 730 * count, 2)
                        row["reason"] = (
                            "Regional fixed hourly charge only; capacity units, "
                            "traffic, and other charges are excluded."
                        )
                        row["catalog_pricing"] = {
                            "sku": quote.sku,
                            "unit": quote.unit,
                            "unit_price": quote.amount,
                            "effective_date": quote.effective_date,
                            "catalog_publication_date": quote.catalog_publication_date,
                            "quantity": 730 * count,
                        }
                    else:
                        row["reason"] = "No matching load balancer price is available."
            resources.append(row)

    unmatched = set(usage or {}) - used_usage
    if unmatched:
        raise ValueError(f"Usage addresses not found in the root module: {', '.join(sorted(unmatched))}.")

    publication_dates = {
        row["catalog_pricing"]["catalog_publication_date"]
        for row in resources
        if row["catalog_pricing"] and row["catalog_pricing"]["catalog_publication_date"]
    }
    if len(publication_dates) > 1:
        warnings.append("Prices use different catalog publication dates; see each resource.")
    return {
        "region_assumption": pricing.region,
        "catalog_publication_date": (
            next(iter(publication_dates)) if len(publication_dates) == 1
            else pricing.catalog_published_at if not publication_dates else None
        ),
        "pricing_source": pricing.source_name,
        "assumptions": [
            "The selected region is assumed for all resources; provider regions are not resolved.",
            "Only root-module Terraform files are scanned; expressions and modules are not evaluated.",
            "Hourly charges assume 730 hours per month. Estimates are not actual spend.",
        ],
        "warnings": warnings,
        "resources": resources,
    }
