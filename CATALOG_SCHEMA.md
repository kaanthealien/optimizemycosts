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

The CLI rejects unsupported schema versions and missing required fields.
Unsupported regions and dimensions remain unavailable rather than being inferred
from another region.

Supported `kind` values include `public_ipv4`, which uses the regional AWS
Price List offer for in-use and idle public IPv4 addresses.
