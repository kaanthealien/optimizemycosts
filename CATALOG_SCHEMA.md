# Public AWS catalog schema

The public catalog is a gzip-compressed JSON document with schema version `1`.

Required fields:

- `schema_version`: integer, currently `1`
- `generated_at`: ISO-8601 generation or source publication time
- `source`: source description
- `source_publication_dates`: region-to-publication-date map
- `prices`: array of normalized catalog rows

Each price row contains:

- `kind`: resource adapter key
- `attributes`: normalized AWS price attributes
- `sku`: AWS price SKU
- `unit`: normalized unit
- `amount`: numeric USD amount
- `currency`: currently `USD`
- `effective_date`: source effective date when available
- `description`: source description
- `source_publication_date`: source offer's publication date when known

The CLI rejects unsupported schema versions and missing required fields.
Unsupported regions and dimensions remain unavailable rather than being inferred
from another region.

The opt-in regional cache uses the same normalized schema and adds
`offer_service` to identify its AWS offer code. Each file contains one service
and region, not a complete AWS catalog. Its rows are selected by existing
resource adapters; other dimensions and usage tiers are not modeled.

Supported `kind` values include `public_ipv4`, which uses the regional AWS
Price List offer for in-use and idle public IPv4 addresses, and `alb_hourly`
and `nlb_hourly`, which cover regional fixed-hour load balancer prices.
Capacity units and other load balancer charges are not included.
`eks_standard_cluster` covers regional EKS standard-support cluster hours;
extended-support, node, and usage-based charges are separate.
`redshift_node` covers flat regional provisioned compute-node hourly rates;
managed storage, snapshots, and concurrency scaling are separate.
`opensearch_node` covers flat regional standard instance hours, excluding
extended-support SKUs. The resource adapter prices only configured data nodes;
other node types, storage and extended support remain separate.

## Generic offer cache

The separate `offer-catalog-v2` cache stores each AWS offer/location as a
SQLite database. Metadata records the schema version, offer code, location and
AWS publication date. Products and per-SKU, per-term-type pricing terms are
stored as compressed JSON, preserving raw price tiers and currency strings.
These records are not normalized estimates or validated resource mappings.
Supported regional cost adapters can derive their existing normalized
components from this cache; they do not model every stored product or term.
Static `estimate` usage scenarios also read selected raw On-Demand tiers from
the generic or distributed cache for S3, Lambda, CloudWatch Logs, ECR, API
Gateway HTTP, SQS, DynamoDB, SNS, Athena SQL and Spark, provisioned Kinesis,
Secrets Manager and KMS;
their explicit input fields and exclusions are documented in the
README. These standalone scenarios do not resolve account-wide tiers; catalog
tiers can include free allowances, but other allowances are not resolved.
KMS standard request quantities must already exclude the shared free allowance.
For explicitly selected SKUs, `catalog estimate` and an opt-in
`catalog_scenario` or `catalog_scenarios` usage entry can calculate one or
more regional raw On-Demand components. They require a supplied tier start
and quantity for each component, reject ambiguous terms and do not establish
Terraform applicability, non-overlap or complete cost coverage.
Explicit `catalog_selector` and `catalog_selectors` usage entries can select
unique regional products by offer, product family, exact attributes and usage
type instead of a region-specific SKU. `catalog batch-estimate` applies the same
selectors to multiple services and catalog locations. Both remain manual
scenarios: resource applicability, usage, shared tiers and complete charges
are not inferred. Batch lookup is offline unless `--fetch` is specified; `"all"`
selects only locations listed by the chosen catalog.
`catalog audit-models` checks the same usage-component filters and tier parser
against cached offer/location data, entirely offline. Its compatibility results
do not establish Terraform applicability, complete costs or recommendation
correctness. `catalog resource-coverage` separately inventories every resource
in a local provider schema and describes static and plan support without
claiming full model validation or checking catalog data; its provider version
is supplied by the caller. `catalog schema-candidates` reads Terraform provider schema JSON
and the cached offer index to discover unverified offer candidates; it never
promotes candidates to price models. It also joins resource coverage into
`review_groups`, sorted by the number of unknown classifications. Unambiguous
offer candidates are grouped by offer; ambiguous matches remain separate and
unmatched resources are grouped by resource-name prefix. Each group lists its
resource types, classification counts and model-support counts. Prefix and
offer matches are discovery hints, not verified resource-to-service mappings
or evidence that any individual resource is charged or free. This works offline
with a cached index and reports stale-index warnings.
Each coverage row includes `cost_classification`, `classification_evidence`, `classification_reason`,
`price_components`, `priority` and `model_evidence`. The initial priority set
covers the sample's EC2, EBS, NAT, ECS, ElastiCache, EIP and CloudWatch
resources. Its linked AWS pages establish possible service charges only: they
do not verify the Terraform model or every configuration. A component's coverage
describes current support, not completeness; component `inputs` are relevant
configuration or scenario inputs, not an exhaustive list of requirements.
A resource can be `verified` (`model_evidence: verified`) only while every gate in
its `validation` block passes: `documents`, `attribute_review` (every provider
schema attribute and block is classified as priced, guard or neutral; a new one
fails the gate), `provider_version` and `price_evidence` (the bundled catalog's SKU
and USD rate equal the independent reference in `data/price-evidence.json`; for EC2, RDS, ElastiCache,
Redshift and OpenSearch every row is compared with the table in `data/price-evidence-tables.json.gz`, whose
SHA-256 digest is recorded in the evidence file, and the price the product selects for each key is checked
too). The
block also lists `excluded_components`, `limitations` and the test names. The
reference is produced by `python -m scripts.verify_price_evidence`, which streams
the raw AWS offer files with its own selectors; re-run it, review the diff and
re-run the tests after a price change. `nat_gateway` catalog rows carry
`usagetype` and only zonal `NatGateway-Hours` products are kept; Regional NAT,
Transit Gateway and Cloud WAN variants are different products. Rows from an older
catalog without `usagetype` leave the NAT price unknown. Public IPv4 requires the
in-use and idle rates to be equal and reports the in-use SKU.
`cost_completeness.assumptions` lists each applied assumption (`id`, `value`, `source` of `default` or
`--assume-os`, `effect`, `applies_to_resources`). The operating system is the only assumption today.
Catalog rows: `rds_instance` holds Single-AZ and Multi-AZ rows (`UnusedBox`, readable-standby and Aurora
usage types are excluded), `aurora_instance` and `aurora_instance_io_optimized` hold the Aurora MySQL and
Aurora PostgreSQL `InstanceUsage` and `InstanceUsageIOOptimized` Single-AZ rows (`UnusedBox` is excluded), `elasticache_instance` only plain `NodeUsage` (Outposts, Extended Support and
SyncDurability products are different), and `ec2_instance` only AWS Region rows.
`model_evidence` distinguishes `service_pricing_reviewed` from `unassessed`;
neither indicates that the model, a catalog SKU, or all lifecycle cases were
independently verified. The VPC classification applies to the VPC itself,
not associated services or traffic. Resources without independent
classification evidence remain `unknown`, including legacy
`no_direct_charge_unverified` entries; empty evidence does not establish that
the resource is free. `cost_classification_counts` summarizes these labels
separately from existing model-support counts. The additional reviewed resource
classifications cite both AWS pricing and the Terraform provider 6.73.0 resource
description; the cited provider version is not automatically checked against
the schema supplied by the caller. Classification does not add a pricing model.
Version 1 audit snapshots include exact price tiers, rule-filter fingerprints
and catalog warnings. New snapshots also record rule filters and the matching
product family, attributes and usage type for compatible products.
Unsuccessful checks can include `reason_code`: `usage_type_no_match`,
`product_filters_no_match`, `ambiguous_product`, `invalid_product_or_terms`, or
`catalog_unavailable`. The first two distinguish whether the same suffix query
found products without additional filters; neither proves service availability
or the underlying cause. Warnings, including stale cache warnings, apply to the
snapshot and must be considered when interpreting results.
Incompatible rows from an absent usage type also include `diagnostics`
(catalog version and publication date, `location_kind`, product families,
usage-type samples and same-suffix alternatives; first page only) and a
`root_cause`. A root cause is assigned only when its cited evidence covers the
row, for example `feature_not_offered_in_region`,
`storage_class_not_published_in_local_zone`, `non_provider_region_location` or
`catalog_data_gap_service_available`; otherwise it is `unclassified`.
`root_cause_counts` summarizes them. A root cause explains a mismatch; it never
makes a resource priced, and a catalog data gap is never filled with another
region's price.
`catalog compare-model-audits` detects usage type drift when both snapshots
include it, as well as rule and price
drift, additions, removals and unresolved results; it does not authenticate
snapshots or verify Terraform guards or recommendation logic.
`catalog preload` refreshes public indexes and uses their validated
service/location versioned paths to reuse unchanged files or atomically replace
changed ones. Interrupted and failed entries can be retried on a later run.
This cache covers the regional offer files, not separate Savings Plans lists or
account-specific pricing.

## NAT Gateway evidence and limits

The public zonal hourly component assumes 730 hours per month. AWS's
[VPC pricing page](https://aws.amazon.com/vpc/pricing/) describes regional NAT
Gateway hourly charges per availability zone; the
[AWS provider 6.73.0 resource documentation](https://github.com/hashicorp/terraform-provider-aws/blob/v6.73.0/website/docs/r/nat_gateway.html.markdown)
documents the zonal and public defaults. The provider's
[implementation](https://github.com/hashicorp/terraform-provider-aws/blob/v6.73.0/internal/service/ec2/vpc_nat_gateway.go)
marks availability mode as replacement-triggering. Sources checked 2026-11-30.
Regional AZ counts and private gateways are not modeled; unknown or sensitive
plan values must not be replaced by defaults. Processing, transfer and public IP
charges are excluded. This evidence does not make the complete model verified.

## Distributed SQLite prototype

`catalog export` publishes cached offer/location SQLite databases as immutable
`objects/<sha256>.sqlite3` files and atomically replaces `manifest.json`.
Manifest schema version `1` maps offer and location to SHA-256, byte size,
AWS version, publication date, and the time the source cache was checked.
Only successfully exported cached entries appear; the manifest makes no
coverage claim. The client fetches the manifest and requested shards, verifies
size, digest and SQLite metadata, and caches by catalog URL. Old objects are
retained on export so clients holding an older manifest can still read them.
Checksums do not authenticate an unsigned manifest or its publisher.

## Local OCI catalog layout

`catalog export-oci` packages an existing distributed export as an OCI image
layout. Its `latest` descriptor references an OCI index with one image
manifest per offer code. Each service artifact uses an OCI empty config and
has one `application/vnd.optimizemycosts.catalog.sqlite.v1` layer per location.
The service descriptor carries the `io.optimizemycosts.catalog.service`
annotation; layer annotations use that prefix with `region`, `version`,
`publication_date`, and `checked_at`. SHA-256 layer digests and sizes refer
to the unmodified SQLite files. An OCI index annotation identifies the layout
as an OptimizeMyCosts catalog for safe updates.

The tool checks source hashes, SQLite integrity and metadata, preserves old
blobs and replaces the local index only after successful validation. The layout
is not signed.

The distributed client accepts `oci+https://ghcr.io/owner/repository:tag`
for anonymous public GHCR reads, or `oci+http://localhost:port/repository:tag`
for local registry tests. It fetches the catalog index, only the requested
service manifest and the selected location's layer. Service manifest and layer
digests and sizes are verified; index, manifests and shards are cached for
offline use. GHCR redirects are accepted only to the GitHub container blob
host, without forwarding the registry token.
Private GHCR reads can authenticate to the GHCR token endpoint with the
`OPTIMIZEMYCOSTS_GHCR_USERNAME` and `OPTIMIZEMYCOSTS_GHCR_TOKEN` environment
variables. Both are required when either is supplied; neither is sent to blob
redirects. Public reads do not need credentials.

`catalog prepare-oci` refreshes the selected AWS indexes and offers, then
exports only the successfully checked service/location versions. An empty
regional index is reported separately; any download error or explicitly
unlisted location blocks replacing the OCI index. Retrying reuses unchanged
cached offers. A temporary validated export is consumed into OCI blobs one
shard at a time; the producer cache remains separate. Cross-filesystem moves
fall back to verified copies. `--workers` optionally processes up to eight
locations of the same service concurrently; default is one. Multiple producers
must not share a cache or output concurrently. The optional GitHub publishing
workflow uses four workers, attempts to save partial cache progress on
preparation failure, uploads a candidate, verifies its root digest and updates
`latest` only after successful preparation and upload. Its schedule is disabled
by default and production publication has not
been run on GitHub. Manual `prepare_only` builds the complete layout without
GHCR authentication or publication, reports counts, preparation time and disk
usage after preparation, and attempts to save the producer cache; it still
consumes AWS bandwidth and runner resources. A full preparation completed on
GitHub. Manual `verify_full` uploads a
run-tagged full catalog to a separate candidate package, verifies its root
digest, and checks selective OpenSearch pricing and an offline CLI estimate
without downloading every shard again. A full candidate upload and these checks
passed on GitHub; they do not validate every service's cost model. It can create
that package and does not change its visibility. A separate manual `verify` mode publishes a two-region
smoke catalog to a different package and checks both an ORAS round trip and
selective private reads by the application, using workflow credentials. It also
checks that an unlisted location causes a partial preparation to fail, saves
and restores the isolated cache, then checks version-aware reuse on retry.
Successful-preparation and failure-and-resume cache checks passed on GitHub;
the failure scenario does not simulate a download interruption or runner
termination. Neither `prepare_only`, `verify_full` nor `verify` promotes
`latest`, and only one manual mode can be selected. The earlier single-region
ORAS round trip and two-region application-client verification succeeded on GHCR.
