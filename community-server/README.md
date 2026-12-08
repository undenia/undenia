# Community server

A self-hosted ingestion service and dashboard for individuals and small teams: one binary or one container image.

## Layout

- Rust (Axum), SQLite, local file storage
- Hash chain verification and OpenTimestamps anchoring
- Local dashboard built from [`@undenia/ui`](../ui/): sessions, timeline, verification badge

## Notes

For multi-tenant, long retention and compliance features, see the hosted Undenia platform.

Status: not started. See the [roadmap](../ROADMAP.md).
