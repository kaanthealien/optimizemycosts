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

## Generic offer cache

The separate `offer-catalog-v2` cache stores each AWS offer/location as a
SQLite database. Metadata records the schema version, offer code, location and
AWS publication date. Products and per-SKU, per-term-type pricing terms are
stored as compressed JSON, preserving raw price tiers and currency strings.
These records are not normalized estimates or validated resource mappings.
Supported regional cost adapters can derive their existing normalized
components from this cache; they do not model every stored product or term.
`catalog preload` refreshes public indexes and uses their validated
service/location versioned paths to reuse unchanged files or atomically replace
changed ones. Interrupted and failed entries can be retried on a later run.
This cache covers the regional offer files, not separate Savings Plans lists or
account-specific pricing.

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
