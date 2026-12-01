"""Lifecycle, unknown-path and static tests for EC2, RDS, ElastiCache, Redshift and OpenSearch.

Expected prices are computed from the independent raw-offer reference tables
(price-evidence-tables.json.gz), never from the bundled catalog or the project's selectors.
Several tests run on plans produced by a real ``terraform plan`` (tests/fixtures/terraform/real),
because the plan shape of optional+computed arguments is exactly what the models must handle.
"""

import gzip
import json
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from optimizemycosts.cli import app
from optimizemycosts.enrich import enrich_findings
from optimizemycosts.models import Category
from optimizemycosts.pricing.aws import CatalogPrice, PublicCatalogPricing
from optimizemycosts.scanner.static_cost import estimate_root_module
from optimizemycosts.scanner.terraform import TerraformPlanScanner
from tests.test_network_storage_models import change, configuration

ROOT = Path(__file__).resolve().parents[1]
TABLES = json.loads(gzip.decompress((ROOT / "src/optimizemycosts/data/price-evidence-tables.json.gz").read_bytes()))
REAL = ROOT / "tests/fixtures/terraform/real"
REGION = "us-east-1"


def reference(table: str, key: str, region: str = REGION) -> tuple[str, Decimal]:
    for k, sku, usd in TABLES["tables"][region][table]["rows"]:
        if k == key:
            return sku, Decimal(usd)
    raise KeyError((table, key, region))


def monthly(table: str, key: str, nodes: int = 1, region: str = REGION) -> float:
    return round(float(reference(table, key, region)[1] * 730 * nodes), 2)


class ReferencePricing(PublicCatalogPricing):
    """Serves the independent reference rows through the normal pricing interface."""

    def _quote(self, table, key, region):
        sku, usd = reference(table, key, region or self.region)
        return CatalogPrice(float(usd), "USD", "Hrs", "2026-11-01T00:00:00Z", "reference", sku,
                            source="independent AWS offer file", catalog_publication_date="2026-12-01T00:00:00Z")

    def on_demand_hourly_quote(self, instance_type, region=None):
        try:
            return self._quote("ec2_linux_shared", instance_type, region)
        except KeyError:
            return None

    def rds_on_demand_hourly_quote(self, instance_type, region=None, multi_az=False, engine=None):
        names = {"mysql": "MySQL", "postgres": "PostgreSQL", "mariadb": "MariaDB"}
        if engine not in names:
            return None
        key = f"{instance_type}|{names[engine]}|{'Multi-AZ' if multi_az else 'Single-AZ'}"
        try:
            return self._quote("rds_open_source", key, region)
        except KeyError:
            return None

    def elasticache_on_demand_hourly_quote(self, node_type, engine, region=None):
        names = {"redis": "Redis", "valkey": "Valkey", "memcached": "Memcached"}
        if engine not in names:
            return None
        try:
            return self._quote("elasticache_node", f"{node_type}|{names[engine]}", region)
        except KeyError:
            return None

    def redshift_node_hourly_quote(self, node_type, region=None):
        try:
            return self._quote("redshift_node", node_type, region)
        except KeyError:
            return None

    def opensearch_node_hourly_quote(self, node_type, region=None):
        try:
            return self._quote("opensearch_data_node", node_type, region)
        except KeyError:
            return None


def pricing(region: str = REGION, assume_os: str | None = "default") -> ReferencePricing:
    result = ReferencePricing(region=region, offline=True)
    if assume_os != "default":
        result.assume_operating_system(assume_os)
    return result


def plan_prices(tmp_path, changes, config=None, region=REGION, assume_os="default"):
    payload = {"format_version": "1.2", "resource_changes": changes}
    if config is not None:
        payload["configuration"] = config
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(payload))
    return _scan(path, region, assume_os)


def _scan(path, region=REGION, assume_os="default"):
    findings = TerraformPlanScanner(region=region).scan([path])
    enrich_findings(findings, pricing(region, assume_os))
    prices = {
        f.resource_name: (f.current_monthly_cost, f.optimized_monthly_cost)
        for f in findings if f.category == Category.COST_CHANGE and f.meta.get("plan_change")
    }
    return prices, findings


def static_rows(tmp_path, source, region=REGION, assume_os="default"):
    (tmp_path / "main.tf").write_text(f'provider "aws" {{\n  region = "{region}"\n}}\n{source}')
    result = estimate_root_module(tmp_path, pricing(region, assume_os))
    return {row["address"]: row for row in result["resources"]}, result


def cost_change(findings, name):
    return next(f for f in findings if f.resource_name == name and f.meta.get("plan_change"))


# ------------------------------------------------------------------------------------- real plans

def test_real_data_services_plan_prices_each_resource_from_the_reference():
    prices, _ = _scan(REAL / "data-services-plan.json")
    expected = {
        "aws_db_instance.plain": monthly("rds_open_source", "db.m6i.large|PostgreSQL|Single-AZ"),
        "aws_db_instance.multi": monthly("rds_open_source", "db.m6i.large|MySQL|Multi-AZ"),
        "aws_elasticache_replication_group.pair": monthly("elasticache_node", "cache.m5.large|Redis", 2),
        "aws_elasticache_replication_group.single_default": monthly("elasticache_node", "cache.t3.micro|Redis", 1),
        "aws_elasticache_replication_group.cluster": monthly("elasticache_node", "cache.m5.large|Redis", 9),
        "aws_elasticache_replication_group.valkey": monthly("elasticache_node", "cache.m5.large|Valkey", 2),
        "aws_redshift_cluster.multi_node": monthly("redshift_node", "ra3.xlplus", 3),
        "aws_redshift_cluster.single": monthly("redshift_node", "dc2.large", 1),
        "aws_opensearch_domain.data_only": monthly("opensearch_data_node", "m6g.large.search", 2),
        "aws_opensearch_domain.with_masters": monthly("opensearch_data_node", "m6g.large.search", 6),
    }
    for address, value in expected.items():
        assert prices[address] == (0.0, value), address
    # Oracle is another engine, a replica takes its engine from the source, and warm nodes are not modeled.
    for address in ("aws_db_instance.oracle", "aws_db_instance.replica", "aws_opensearch_domain.warm"):
        assert prices[address][1] is None, address


def test_real_ec2_plan_prices_shared_instances_and_leaves_other_billing_modes_unknown():
    prices, findings = _scan(REAL / "ec2-plan.json")
    assert prices["aws_instance.plain"][1] == monthly("ec2_linux_shared", "t3.medium")
    for index in range(3):
        assert prices[f"aws_instance.counted[{index}]"][1] == monthly("ec2_linux_shared", "c6i.large")
    for address in ("dedicated", "spot", "windows", "local_zone"):
        assert prices[f"aws_instance.{address}"][1] is None, address
    # The plan resolved var.type, so the value is a known instance type.
    assert prices["aws_instance.from_var"][1] == monthly("ec2_linux_shared", "m5.large")
    assert cost_change(findings, "aws_instance.plain").meta["applied_assumptions"][0]["value"] == "linux"


def test_real_plans_do_not_leak_sentinel_secrets_in_any_report_format():
    for name in ("data-services-plan.json", "ec2-plan.json"):
        for output_format in ("terminal", "json", "markdown", "csv", "sarif"):
            result = CliRunner().invoke(app, ["scan-plan", str(REAL / name), "--offline", "--format", output_format])
            assert result.exit_code == 0, result.output
            assert "do-not-report" not in result.output


# ---------------------------------------------------------------------------------------------- EC2

def instance(**values):
    return {"ami": "ami-0123456789abcdef0", "instance_type": "m5.large", **values}


def test_instance_lifecycle_and_operating_system_assumption(tmp_path):
    expected = monthly("ec2_linux_shared", "m5.large")
    assert expected == 70.08  # AWS EC2 price list: $0.096 per hour in us-east-1
    prices, findings = plan_prices(tmp_path, [
        change("aws_instance", "aws_instance.create", ["create"], None, instance()),
        change("aws_instance", "aws_instance.delete", ["delete"], instance(), None),
        change("aws_instance", "aws_instance.resize", ["update"], instance(), instance(instance_type="m5.xlarge")),
        change("aws_instance", "aws_instance.replace", ["delete", "create"], instance(),
               instance(instance_type="c6i.large")),
    ])
    assert prices["aws_instance.create"] == (0.0, expected)
    assert prices["aws_instance.delete"] == (expected, 0.0)
    assert prices["aws_instance.resize"] == (expected, monthly("ec2_linux_shared", "m5.xlarge"))
    assert prices["aws_instance.replace"] == (expected, monthly("ec2_linux_shared", "c6i.large"))
    assumption = cost_change(findings, "aws_instance.create").meta["applied_assumptions"][0]
    assert (assumption["id"], assumption["value"], assumption["source"]) == ("operating_system", "linux", "default")
    # --assume-os none leaves every instance unknown and records no assumption.
    prices, findings = plan_prices(
        tmp_path, [change("aws_instance", "aws_instance.create", ["create"], None, instance())], assume_os=None
    )
    assert prices["aws_instance.create"][1] is None
    assert "applied_assumptions" not in cost_change(findings, "aws_instance.create").meta


@pytest.mark.parametrize("overrides, flags", [
    ({"tenancy": "dedicated"}, {}),
    ({"tenancy": "host", "host_id": "h-0123456789abcdef0"}, {}),
    ({"instance_market_options": [{"market_type": "spot"}]}, {}),
    ({"instance_market_options": [{}]}, {}),
    ({"launch_template": [{"id": "lt-0123456789abcdef0"}]}, {}),
    ({"get_password_data": True}, {}),
    ({"availability_zone": "us-west-2-lax-1a"}, {}),
    ({"capacity_reservation_specification": [{"capacity_reservation_preference": "open"}]}, {}),
    ({"tenancy": None}, {"after_unknown": {"tenancy": True}}),
    ({"instance_market_options": []}, {"after_unknown": {"instance_market_options": True}}),
])
def test_instance_unmodeled_price_drivers_are_unknown(tmp_path, overrides, flags):
    names = {"tenancy", "instance_market_options", "launch_template", "get_password_data",
             "capacity_reservation_specification", "availability_zone", "host_id"}
    config = configuration(("aws_instance.x", {name: {"references": [f"var.{name}"]} for name in names}))
    prices, _ = plan_prices(
        tmp_path, [change("aws_instance", "aws_instance.x", ["create"], None, instance(**overrides), **flags)], config
    )
    assert prices["aws_instance.x"][1] is None


def test_instance_computed_unknowns_do_not_block_pricing_when_the_argument_is_not_configured(tmp_path):
    flags = {"after_unknown": {"tenancy": True, "host_id": True, "availability_zone": True,
                               "instance_market_options": True, "capacity_reservation_specification": True}}
    config = configuration(("aws_instance.x", {"instance_type": {"constant_value": "m5.large"}}))
    values = instance(tenancy=None, host_id=None, availability_zone=None)
    prices, _ = plan_prices(tmp_path, [change("aws_instance", "aws_instance.x", ["create"], None, values, **flags)], config)
    assert prices["aws_instance.x"][1] == monthly("ec2_linux_shared", "m5.large")


def test_instance_static_estimate(tmp_path):
    rows, result = static_rows(tmp_path, '''
resource "aws_instance" "web" {
  ami           = "ami-0123456789abcdef0"
  instance_type = "m5.large"
  count         = 2
}
resource "aws_instance" "dedicated" {
  instance_type = "m5.large"
  tenancy       = "dedicated"
}
resource "aws_instance" "spot" {
  instance_type = "m5.large"
  instance_market_options {
    market_type = "spot"
  }
}
resource "aws_instance" "windows" {
  instance_type     = "m5.large"
  get_password_data = true
}
resource "aws_instance" "template" {
  instance_type = "m5.large"
  launch_template {
    id = "lt-0123456789abcdef0"
  }
}
resource "aws_instance" "variable" { instance_type = var.type }
resource "aws_instance" "ebs_zone" {
  instance_type     = "m5.large"
  availability_zone = "eu-central-1a"
}
resource "aws_instance" "local_zone" {
  instance_type     = "m5.large"
  availability_zone = "us-west-2-lax-1a"
}
''', region="eu-central-1")
    assert rows["aws_instance.web"]["monthly_usd"] == monthly("ec2_linux_shared", "m5.large", 2, "eu-central-1")
    assert rows["aws_instance.web"]["catalog_pricing"]["sku"] == reference("ec2_linux_shared", "m5.large", "eu-central-1")[0]
    assert rows["aws_instance.ebs_zone"]["monthly_usd"] == monthly("ec2_linux_shared", "m5.large", 1, "eu-central-1")
    for name in ("dedicated", "spot", "windows", "template", "variable", "local_zone"):
        assert rows[f"aws_instance.{name}"]["monthly_usd"] is None, name
        assert rows[f"aws_instance.{name}"]["status"] == "unknown"
    assumptions = result["cost_completeness"]["assumptions"]
    assert [(a["id"], a["value"], a["source"], a["applies_to_resources"]) for a in assumptions] == [
        ("operating_system", "linux", "default", 2)
    ]
    rows, result = static_rows(tmp_path, 'resource "aws_instance" "web" { instance_type = "m5.large" }',
                               assume_os=None)
    assert rows["aws_instance.web"]["monthly_usd"] is None and result["cost_completeness"]["assumptions"] == []


# ---------------------------------------------------------------------------------------------- RDS

def db(**values):
    return {"engine": "postgres", "instance_class": "db.m6i.large", "multi_az": False, **values}


def test_db_instance_lifecycle_prices_single_and_multi_az(tmp_path):
    single = monthly("rds_open_source", "db.m6i.large|PostgreSQL|Single-AZ")
    multi = monthly("rds_open_source", "db.m6i.large|PostgreSQL|Multi-AZ")
    assert multi > single * 1.9  # Multi-AZ bills a standby: about twice the single-AZ rate
    prices, findings = plan_prices(tmp_path, [
        change("aws_db_instance", "aws_db_instance.create", ["create"], None, db()),
        change("aws_db_instance", "aws_db_instance.delete", ["delete"], db(), None),
        change("aws_db_instance", "aws_db_instance.to_multi", ["update"], db(), db(multi_az=True)),
        change("aws_db_instance", "aws_db_instance.mariadb", ["create"], None, db(engine="mariadb")),
    ])
    assert prices["aws_db_instance.create"] == (0.0, single)
    assert prices["aws_db_instance.delete"] == (single, 0.0)
    assert prices["aws_db_instance.to_multi"] == (single, multi)
    assert prices["aws_db_instance.mariadb"][1] == monthly("rds_open_source", "db.m6i.large|MariaDB|Single-AZ")
    excluded = {i["name"] for i in cost_change(findings, "aws_db_instance.create").meta["excluded_components"]}
    assert {"database_storage_and_iops", "extended_support", "backup_storage"} <= excluded


def test_db_instance_unmodeled_engines_and_values_are_unknown(tmp_path):
    config = configuration(("aws_db_instance.x", {"multi_az": {"references": ["var.multi_az"]},
                                                  "engine": {"references": ["var.engine"]}}))
    cases = {
        "oracle-ee": db(engine="oracle-ee"),
        "sqlserver-se": db(engine="sqlserver-se"),
        "aurora": db(engine="aurora-postgresql"),
        "custom": db(engine="custom-oracle-ee"),
        "mysql uppercase": db(engine="MySQL"),
        "unknown multi_az": db(multi_az=None),
        "unresolved multi_az": db(multi_az="${var.multi_az}"),
        "outposts": db(backup_target="outposts"),
        "outposts ip": db(customer_owned_ip_enabled=True),
        "local zone": db(availability_zone="us-west-2-lax-1a"),
    }
    for label, values in cases.items():
        flags = {"after_unknown": {"multi_az": True}} if label == "unknown multi_az" else {}
        prices, _ = plan_prices(
            tmp_path, [change("aws_db_instance", "aws_db_instance.x", ["create"], None, values, **flags)], config
        )
        assert prices["aws_db_instance.x"][1] is None, label
    # A configuration that omits multi_az means the documented default (not Multi-AZ).
    omitted = configuration(("aws_db_instance.y", {"engine": {"constant_value": "postgres"}}))
    prices, _ = plan_prices(tmp_path, [change(
        "aws_db_instance", "aws_db_instance.y", ["create"], None, db(multi_az=None),
        after_unknown={"multi_az": True},
    )], omitted)
    assert prices["aws_db_instance.y"][1] == monthly("rds_open_source", "db.m6i.large|PostgreSQL|Single-AZ")
    # No configuration record: omission cannot be proven.
    prices, _ = plan_prices(tmp_path, [change(
        "aws_db_instance", "aws_db_instance.y", ["create"], None, db(multi_az=None), after_unknown={"multi_az": True},
    )])
    assert prices["aws_db_instance.y"][1] is None


def test_db_instance_static_estimate(tmp_path):
    rows, _ = static_rows(tmp_path, '''
resource "aws_db_instance" "default_az" {
  engine         = "postgres"
  instance_class = "db.m6i.large"
}
resource "aws_db_instance" "multi" {
  engine         = "mysql"
  instance_class = "db.m6i.large"
  multi_az       = true
  count          = 2
}
resource "aws_db_instance" "maria" {
  engine         = "mariadb"
  instance_class = "db.t3.medium"
  multi_az       = false
}
resource "aws_db_instance" "oracle" {
  engine         = "oracle-ee"
  instance_class = "db.m6i.large"
}
resource "aws_db_instance" "variable_az" {
  engine         = "postgres"
  instance_class = "db.m6i.large"
  multi_az       = var.multi_az
}
resource "aws_db_instance" "outposts" {
  engine         = "postgres"
  instance_class = "db.m6i.large"
  backup_target  = "outposts"
}
''', region="ap-northeast-1")
    r = "ap-northeast-1"
    assert rows["aws_db_instance.default_az"]["monthly_usd"] == monthly("rds_open_source", "db.m6i.large|PostgreSQL|Single-AZ", 1, r)
    assert rows["aws_db_instance.multi"]["monthly_usd"] == monthly("rds_open_source", "db.m6i.large|MySQL|Multi-AZ", 2, r)
    assert rows["aws_db_instance.multi"]["catalog_pricing"]["sku"] == reference("rds_open_source", "db.m6i.large|MySQL|Multi-AZ", r)[0]
    assert rows["aws_db_instance.maria"]["monthly_usd"] == monthly("rds_open_source", "db.t3.medium|MariaDB|Single-AZ", 1, r)
    for name in ("oracle", "variable_az", "outposts"):
        assert rows[f"aws_db_instance.{name}"]["monthly_usd"] is None, name


# ------------------------------------------------------------------------------------- ElastiCache

def cache(**values):
    return {"engine": "redis", "node_type": "cache.m5.large", "num_cache_clusters": 2, **values}


def test_elasticache_lifecycle_counts_nodes_and_applies_documented_defaults(tmp_path):
    two = monthly("elasticache_node", "cache.m5.large|Redis", 2)
    prices, _ = plan_prices(tmp_path, [
        change("aws_elasticache_replication_group", "aws_elasticache_replication_group.create", ["create"], None, cache()),
        change("aws_elasticache_replication_group", "aws_elasticache_replication_group.delete", ["delete"], cache(), None),
        change("aws_elasticache_replication_group", "aws_elasticache_replication_group.grow", ["update"], cache(),
               cache(num_cache_clusters=3)),
        change("aws_elasticache_replication_group", "aws_elasticache_replication_group.shards", ["create"], None,
               {"engine": "valkey", "node_type": "cache.m5.large", "num_node_groups": 2,
                "replicas_per_node_group": 1, "num_cache_clusters": None}),
    ])
    assert prices["aws_elasticache_replication_group.create"] == (0.0, two)
    assert prices["aws_elasticache_replication_group.delete"] == (two, 0.0)
    assert prices["aws_elasticache_replication_group.grow"] == (two, monthly("elasticache_node", "cache.m5.large|Redis", 3))
    # Cluster mode: two shards of one primary and one replica are four Valkey nodes.
    assert prices["aws_elasticache_replication_group.shards"][1] == monthly("elasticache_node", "cache.m5.large|Valkey", 4)
    # Engine and node count omitted: the provider defaults are redis and one cluster.
    omitted = configuration(("aws_elasticache_replication_group.d", {"node_type": {"constant_value": "cache.t3.micro"}}))
    prices, _ = plan_prices(tmp_path, [change(
        "aws_elasticache_replication_group", "aws_elasticache_replication_group.d", ["create"], None,
        {"node_type": "cache.t3.micro", "engine": None, "num_cache_clusters": None},
        after_unknown={"engine": True, "num_cache_clusters": True},
    )], omitted)
    assert prices["aws_elasticache_replication_group.d"][1] == monthly("elasticache_node", "cache.t3.micro|Redis", 1)


@pytest.mark.parametrize("label, values, flags", [
    ("disagreeing counts", {"num_node_groups": 3, "replicas_per_node_group": 2, "num_cache_clusters": 4}, {}),
    ("groups without replicas", {"num_node_groups": 3, "replicas_per_node_group": None, "num_cache_clusters": None}, {}),
    ("per-shard blocks", {"num_node_groups": 2, "num_cache_clusters": None,
                          "node_group_configuration": [{"replica_count": 1}]}, {}),
    ("sync durability", {"engine": "valkey", "durability": "sync"}, {}),
    ("secondary global group", {"global_replication_group_id": "gr-1", "node_type": None}, {}),
    ("memcached is not a replication group", {"engine": "memcached"}, {}),
    ("fractional count", {"num_cache_clusters": 2.5}, {}),
    ("unknown node type", {"node_type": None}, {"after_unknown": {"node_type": True}}),
    ("unknown count", {"num_cache_clusters": None}, {"after_unknown": {"num_cache_clusters": True}}),
])
def test_elasticache_inconsistent_or_unmodeled_configuration_is_unknown(tmp_path, label, values, flags):
    config = configuration(("aws_elasticache_replication_group.x", {
        name: {"references": [f"var.{name}"]}
        for name in ("num_cache_clusters", "num_node_groups", "node_type", "engine", "durability")
    }))
    prices, _ = plan_prices(tmp_path, [change(
        "aws_elasticache_replication_group", "aws_elasticache_replication_group.x", ["create"], None,
        cache(**values), **flags,
    )], config)
    assert prices["aws_elasticache_replication_group.x"][1] is None, label


def test_elasticache_static_estimate(tmp_path):
    rows, _ = static_rows(tmp_path, '''
resource "aws_elasticache_replication_group" "pair" {
  replication_group_id = "pair"
  description          = "d"
  node_type            = "cache.m5.large"
  num_cache_clusters   = 2
}
resource "aws_elasticache_replication_group" "default_one" {
  replication_group_id = "one"
  description          = "d"
  node_type            = "cache.t3.micro"
}
resource "aws_elasticache_replication_group" "sharded" {
  replication_group_id    = "sharded"
  description             = "d"
  engine                  = "valkey"
  node_type               = "cache.m5.large"
  num_node_groups         = 3
  replicas_per_node_group = 2
}
resource "aws_elasticache_replication_group" "variable" {
  replication_group_id = "v"
  description          = "d"
  node_type            = var.node_type
  num_cache_clusters   = 2
}
resource "aws_elasticache_replication_group" "conflict" {
  replication_group_id    = "c"
  description             = "d"
  node_type               = "cache.m5.large"
  num_cache_clusters      = 2
  num_node_groups         = 3
  replicas_per_node_group = 2
}
resource "aws_elasticache_replication_group" "memcached" {
  replication_group_id = "m"
  description          = "d"
  engine               = "memcached"
  node_type            = "cache.m5.large"
}
''', region="eu-west-1")
    r = "eu-west-1"
    assert rows["aws_elasticache_replication_group.pair"]["monthly_usd"] == monthly("elasticache_node", "cache.m5.large|Redis", 2, r)
    assert rows["aws_elasticache_replication_group.default_one"]["monthly_usd"] == monthly("elasticache_node", "cache.t3.micro|Redis", 1, r)
    assert rows["aws_elasticache_replication_group.sharded"]["monthly_usd"] == monthly("elasticache_node", "cache.m5.large|Valkey", 9, r)
    assert rows["aws_elasticache_replication_group.pair"]["catalog_pricing"]["sku"] == reference("elasticache_node", "cache.m5.large|Redis", r)[0]
    for name in ("variable", "conflict", "memcached"):
        assert rows[f"aws_elasticache_replication_group.{name}"]["monthly_usd"] is None, name


# ------------------------------------------------------------------------------------------ Redshift

def redshift(**values):
    return {"node_type": "ra3.xlplus", "number_of_nodes": 2, "multi_az": False, "cluster_type": "multi-node", **values}


def test_redshift_lifecycle_uses_the_node_count_not_cluster_type(tmp_path):
    prices, _ = plan_prices(tmp_path, [
        change("aws_redshift_cluster", "aws_redshift_cluster.create", ["create"], None, redshift()),
        change("aws_redshift_cluster", "aws_redshift_cluster.delete", ["delete"], redshift(), None),
        change("aws_redshift_cluster", "aws_redshift_cluster.scale", ["update"], redshift(), redshift(number_of_nodes=4)),
        # cluster_type is derived by the provider from number_of_nodes, so the count alone decides.
        change("aws_redshift_cluster", "aws_redshift_cluster.derived", ["create"], None,
               redshift(cluster_type=None, number_of_nodes=3), after_unknown={"cluster_type": True}),
    ])
    node = lambda n: monthly("redshift_node", "ra3.xlplus", n)  # noqa: E731
    assert prices["aws_redshift_cluster.create"] == (0.0, node(2))
    assert prices["aws_redshift_cluster.delete"] == (node(2), 0.0)
    assert prices["aws_redshift_cluster.scale"] == (node(2), node(4))
    assert prices["aws_redshift_cluster.derived"][1] == node(3)
    # number_of_nodes omitted means one node (provider default).
    omitted = configuration(("aws_redshift_cluster.one", {"node_type": {"constant_value": "dc2.large"}}))
    prices, _ = plan_prices(tmp_path, [change(
        "aws_redshift_cluster", "aws_redshift_cluster.one", ["create"], None,
        {"node_type": "dc2.large", "number_of_nodes": None, "cluster_type": None, "multi_az": None},
        after_unknown={"number_of_nodes": True, "cluster_type": True},
    )], omitted)
    assert prices["aws_redshift_cluster.one"][1] == monthly("redshift_node", "dc2.large", 1)


@pytest.mark.parametrize("label, values", [
    ("multi-AZ", {"multi_az": True}),
    ("unknown multi-AZ", {"multi_az": None}),
    ("contradicting cluster type", {"cluster_type": "single-node", "number_of_nodes": 3}),
    ("fractional nodes", {"number_of_nodes": 2.5}),
    ("boolean nodes", {"number_of_nodes": True}),
    ("zero nodes", {"number_of_nodes": 0}),
    ("snapshot restore", {"snapshot_identifier": "snap-1"}),
    ("snapshot arn", {"snapshot_arn": "arn:aws:redshift:us-east-1:111111111111:snapshot:c/s"}),
    ("unsupported node type", {"node_type": "nonexistent.type"}),
])
def test_redshift_unmodeled_configuration_is_unknown(tmp_path, label, values):
    config = configuration(("aws_redshift_cluster.x", {
        name: {"references": [f"var.{name}"]} for name in ("multi_az", "number_of_nodes", "snapshot_identifier")
    }))
    prices, _ = plan_prices(
        tmp_path, [change("aws_redshift_cluster", "aws_redshift_cluster.x", ["create"], None, redshift(**values))], config
    )
    assert prices["aws_redshift_cluster.x"][1] is None, label


def test_redshift_static_estimate(tmp_path):
    rows, _ = static_rows(tmp_path, '''
resource "aws_redshift_cluster" "only_nodes" {
  node_type       = "ra3.xlplus"
  number_of_nodes = 3
}
resource "aws_redshift_cluster" "default_one" { node_type = "dc2.large" }
resource "aws_redshift_cluster" "declared" {
  node_type       = "ra3.xlplus"
  cluster_type    = "multi-node"
  number_of_nodes = 2
  multi_az        = false
  count           = 2
}
resource "aws_redshift_cluster" "multi_az" {
  node_type       = "ra3.xlplus"
  number_of_nodes = 2
  multi_az        = true
}
resource "aws_redshift_cluster" "restored" {
  node_type           = "ra3.xlplus"
  number_of_nodes     = 2
  snapshot_identifier = "snap-1"
}
resource "aws_redshift_cluster" "variable" {
  node_type       = "ra3.xlplus"
  number_of_nodes = var.nodes
}
''', region="us-west-2")
    r = "us-west-2"
    assert rows["aws_redshift_cluster.only_nodes"]["monthly_usd"] == monthly("redshift_node", "ra3.xlplus", 3, r)
    assert rows["aws_redshift_cluster.default_one"]["monthly_usd"] == monthly("redshift_node", "dc2.large", 1, r)
    assert rows["aws_redshift_cluster.declared"]["monthly_usd"] == monthly("redshift_node", "ra3.xlplus", 4, r)
    for name in ("multi_az", "restored", "variable"):
        assert rows[f"aws_redshift_cluster.{name}"]["monthly_usd"] is None, name


# ------------------------------------------------------------------------------------------ OpenSearch

def domain(**config):
    return {"cluster_config": [{"instance_type": "m6g.large.search", "instance_count": 2, **config}]}


def test_opensearch_lifecycle_prices_data_and_dedicated_master_nodes(tmp_path):
    node = lambda n: monthly("opensearch_data_node", "m6g.large.search", n)  # noqa: E731
    masters = dict(dedicated_master_enabled=True, dedicated_master_type="m6g.large.search", dedicated_master_count=3)
    prices, _ = plan_prices(tmp_path, [
        change("aws_opensearch_domain", "aws_opensearch_domain.data", ["create"], None, domain()),
        change("aws_opensearch_domain", "aws_opensearch_domain.masters", ["create"], None, domain(**masters)),
        change("aws_opensearch_domain", "aws_opensearch_domain.delete", ["delete"], domain(**masters), None),
        change("aws_opensearch_domain", "aws_opensearch_domain.add_masters", ["update"], domain(), domain(**masters)),
        change("aws_opensearch_domain", "aws_opensearch_domain.disabled", ["create"], None,
               domain(dedicated_master_enabled=False, dedicated_master_type="m6g.large.search", dedicated_master_count=3)),
        change("aws_opensearch_domain", "aws_opensearch_domain.mixed", ["create"], None,
               domain(dedicated_master_enabled=True, dedicated_master_type="r6g.large.search", dedicated_master_count=3)),
    ])
    assert prices["aws_opensearch_domain.data"] == (0.0, node(2))
    assert prices["aws_opensearch_domain.masters"] == (0.0, node(5))
    assert prices["aws_opensearch_domain.delete"] == (node(5), 0.0)
    assert prices["aws_opensearch_domain.add_masters"] == (node(2), node(5))
    # Master settings are ignored while dedicated masters are disabled.
    assert prices["aws_opensearch_domain.disabled"][1] == node(2)
    # Different data and main node types are priced from the same table.
    assert prices["aws_opensearch_domain.mixed"][1] == round(
        node(2) + monthly("opensearch_data_node", "r6g.large.search", 3), 2
    )


@pytest.mark.parametrize("label, config, flags", [
    ("warm nodes", dict(warm_enabled=True, warm_type="ultrawarm1.medium.search", warm_count=2), {}),
    ("coordinator nodes", dict(node_options=[{"node_type": "coordinator", "node_config": [{"enabled": True}]}]), {}),
    ("masters without type", dict(dedicated_master_enabled=True), {}),
    ("masters without count", dict(dedicated_master_enabled=True, dedicated_master_type="m6g.large.search"), {}),
    ("unresolved master flag", dict(dedicated_master_enabled="${var.masters}"), {}),
    ("fractional data nodes", dict(instance_count=2.5), {}),
    ("unsupported type", dict(instance_type="m6g.large"), {}),
])
def test_opensearch_unmodeled_node_roles_are_unknown(tmp_path, label, config, flags):
    prices, _ = plan_prices(
        tmp_path, [change("aws_opensearch_domain", "aws_opensearch_domain.x", ["create"], None, domain(**config), **flags)]
    )
    assert prices["aws_opensearch_domain.x"][1] is None, label
    unknown = domain()
    prices, _ = plan_prices(tmp_path, [change(
        "aws_opensearch_domain", "aws_opensearch_domain.y", ["create"], None, unknown,
        after_unknown={"cluster_config": [{"dedicated_master_count": True}]},
    )])
    assert prices["aws_opensearch_domain.y"][1] is None


def test_opensearch_static_estimate(tmp_path):
    rows, _ = static_rows(tmp_path, '''
resource "aws_opensearch_domain" "data" {
  domain_name = "data-only"
  cluster_config {
    instance_type  = "m6g.large.search"
    instance_count = 2
  }
}
resource "aws_opensearch_domain" "masters" {
  domain_name = "with-masters"
  cluster_config {
    instance_type            = "m6g.large.search"
    instance_count           = 3
    dedicated_master_enabled = true
    dedicated_master_type    = "m6g.large.search"
    dedicated_master_count   = 3
  }
  count = 2
}
resource "aws_opensearch_domain" "warm" {
  domain_name = "warm"
  cluster_config {
    instance_type  = "r6g.large.search"
    instance_count = 2
    warm_enabled   = true
    warm_type      = "ultrawarm1.medium.search"
    warm_count     = 2
  }
}
resource "aws_opensearch_domain" "variable" {
  domain_name = "variable"
  cluster_config {
    instance_type  = "m6g.large.search"
    instance_count = var.nodes
  }
}
''', region="eu-central-1")
    r = "eu-central-1"
    assert rows["aws_opensearch_domain.data"]["monthly_usd"] == monthly("opensearch_data_node", "m6g.large.search", 2, r)
    assert rows["aws_opensearch_domain.masters"]["monthly_usd"] == monthly("opensearch_data_node", "m6g.large.search", 12, r)
    assert rows["aws_opensearch_domain.data"]["catalog_pricing"]["sku"] == reference("opensearch_data_node", "m6g.large.search", r)[0]
    for name in ("warm", "variable"):
        assert rows[f"aws_opensearch_domain.{name}"]["monthly_usd"] is None, name
