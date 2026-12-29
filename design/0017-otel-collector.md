# 0017 — OpenTelemetry Collector setup

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #61 (connector roadmap, RFC #19); depends on the OTLP receiver (#51, [0002](0002-otel-receiver.md))

## Summary

Companies that already run an OpenTelemetry Collector add Undenia as one more destination, without touching application code: one more configuration file (`integrations/otel-collector/config/undenia.yaml`) loaded next to theirs adds a `traces/undenia` pipeline that keeps only the spans `undenia-gateway`'s OTLP receiver maps (`filter` processor), batches them and sends them with the standard `otlphttp` exporter and the gateway token to `POST /v1/otlp/traces`. The gateway turns them into declared events, chained and signed with its key, with content reduced to SHA-256 on arrival (0002). The deliverable is configuration: the Collector config, an overlay that forwards whole traces, Helm values for the official chart and a Docker Compose example, all tested with the official `otelcol-contrib` binary and image against a real gateway.

## Motivation

Teams with an OpenTelemetry pipeline do not want one exporter per destination in every service. The Collector is where they add, filter and route telemetry; Undenia should be one more pipeline there. The receiver story (#51) showed that the stock `otlphttp` exporter is enough, so no Undenia component is needed in the Collector.

## Design

### Settled questions (#61)

| Question | Decision |
| --- | --- |
| Does the Collector's OTLP exporter preserve everything the receiver needs (resource attributes, events)? | **Yes.** Checked on the request `otelcol-contrib` 0.167.0 forwarded (fixture `integrations/otel-collector/tests/fixtures/forwarded/`, refreshed by `e2e/run.py --fixtures`): resource attributes (`service.name`, `service.version` and the others), scope name, version and schema URL (so `data.semconv` is still read), span events (`exception`), status code and message, trace, span and parent ids, start and end times, and content attributes are forwarded unchanged. The `batch` processor regroups spans by resource and scope without changing them. The end-to-end check then finds every model and tool call in the gateway's export, with the documented hashes (`content_sha256`) and the agent named by the spans. |
| Versions | Latest release at the time of writing: **0.167.0** (locked: documentation, Compose example, Helm values tested with it). Oldest supported: **0.146.1**. The filter processor's `trace_conditions` setting (used because the older `traces.span` form is deprecated and logs a warning) is refused by 0.145.0 and accepted from 0.146; the image tagged 0.146.0 ships a binary that still reports 0.145.0, so 0.146.1 is pinned. Older Collectors can use the deprecated `traces: span:` form with the same condition (documented, not tested in CI). Pins (version + image digest): `e2e/otelcol-versions.txt`. |
| OTLP/HTTP or gRPC towards the gateway? | **OTLP/HTTP** (`otlphttp` exporter, protobuf, gzip): it is what the gateway serves today. Applications can still export to the Collector with gRPC (`standalone.yaml` opens 4317 and 4318). If the gateway gets an OTLP/gRPC receiver (#112), switching is a one-line change of exporter; nothing else in this setup depends on the transport. |
| Where the files live | `integrations/otel-collector/` (config, Helm values, Compose example, tests, end-to-end script), like the other configuration-only connectors (Goose), instead of `gateway/examples/` and an `.mdx` page as the story first proposed: one folder holds the files and the tests that keep them correct, and the guide follows the docs site's `guides/<key>.md` layout. |
| Filter rule | Drop a span when it has **none** of the attributes the receiver detects (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.system`, `llm.request.type`, `gen_ai.agent.id`, `gen_ai.agent.name`, `gen_ai.tool.name`, `traceloop.span.kind`, `openinference.span.kind`, `ai.operationId`). Agent spans are kept (they name the agent of their calls). A test parses `gateway/src/otlp/tables.rs` and fails when the receiver's list and the filter differ. A prefix rule (`gen_ai.*`) is not used: OTTL has no cheap "any attribute key starts with" for spans, and the receiver does not detect on a prefix either. |
| Tail sampling | The Undenia pipeline never samples: evidence that was sampled out is missing. It is a separate pipeline fed by the same receiver, so sampling in the team's own `traces` pipeline (tail or probabilistic processors there) does not affect it. For teams that want whole traces, `config/undenia-whole-traces.yaml` swaps the filter for a `tail_sampling` processor whose only policy keeps **every** trace that contains a GenAI span (`ottl_condition`), with a decision cache for late spans. The guide also gives the policy to add to the team's own tail sampling so that GenAI traces are always kept in their backend. |
| Helm | Values for the official `opentelemetry-collector` chart (`helm/values.yaml`): contrib image, token from a Kubernetes secret, the same processors, exporter and pipeline as `undenia.yaml` (a test checks they are identical; CI renders the chart and validates the result with `otelcol-contrib validate`). |

### Configuration

```
otlp receiver (the team's) ──▶ traces (the team's pipeline, unchanged) ──▶ their backend
                          └──▶ traces/undenia: filter/undenia → batch/undenia → otlphttp/undenia ──▶ undenia-gateway
```

- `undenia.yaml` defines only `filter/undenia`, `batch/undenia`, `otlphttp/undenia` and the `traces/undenia` pipeline with `receivers: [otlp]`. The Collector merges configuration files (maps merged, lists replaced): the file adds and never replaces the team's settings (no `receivers`, `extensions` or `service.telemetry` in it; tested).
- Two environment variables: `UNDENIA_ENDPOINT` (gateway base URL) and `UNDENIA_TOKEN` (gateway token). The token travels in the `Authorization: Bearer` header, never in the URL. Collector header values are opaque: `print-config` and the logs show `[REDACTED]` (checked: the end-to-end test scans the Collector's and gateway's logs for the token).
- Batching (5 s) groups an agent span and its calls in the same request more often, so the gateway can name the agent of each call.
- `standalone.yaml` is a minimal Collector (OTLP gRPC + HTTP, health check) for teams that do not run one yet; `examples/compose/compose.yaml` runs it with the official image.

### Mapping

As the receiver maps spans (0002): model calls → `llm.request` + `llm.response`, tool calls → `mcp.call` + `mcp.result`, agent spans → no event, they name `declared_agent_id`. The Collector changes nothing in this mapping; `via` is the application's `service.name` / `service.version`, not the Collector.

### Agent identity

One gateway token per Collector (`undenia-gateway token --agent otel-collector-<env>`): every event is attributed to that token's agent. The agent named by the spans is kept as `declared_agent_id`, resolved by the gateway inside one request. With the span filter, a non-GenAI span between an agent span and a call (a custom `plan` step) breaks that walk and the call is named after `service.name`; the whole-traces overlay keeps the intermediate spans and the end-to-end check shows the call is then attributed to the agent.

### Failure behaviour

- The application exports to the Collector as before: Undenia adds nothing on the application side.
- In the Collector, the Undenia pipeline is separate: a gateway that is down, slow or refusing the token does not slow the receiver nor the team's pipeline. The exporter keeps data in a bounded in-memory queue (1,000 batches) and retries (`429`/`503` with `Retry-After`, connection errors) for up to an hour; when the queue is full, new Undenia batches are dropped and logged, never blocking: the `batch` processor in front of the exporter keeps the error inside the Undenia pipeline, so the receiver still answers `200` and the team's pipeline gets everything (tested with a two-batch queue and an unreachable gateway). A `401` (bad or expired token) is not retried. Tested end to end: gateway down while the app runs (app not slowed, backend gets every span, spans delivered once the gateway is back), token refused (nothing recorded, app and backend unaffected), and in pytest: 30 requests to a Collector whose gateway is unreachable all answered `200` in under a second.
- Strict mode does not apply (spans are reported after the fact); the guide points to the gateway's LLM proxy for fail-closed recording.
- A persistent queue (`file_storage` extension + `sending_queue.storage`) is documented for teams that need spans to survive a Collector restart; not the default because it needs a writable volume and an `extensions` entry.

### Packaging

Documentation and configuration only: no package, no release workflow. `integrations/otel-collector/` holds the files, a locked Python environment for the tests and end-to-end script (not published), and `.github/workflows/integrations-otel-collector.yml` runs them on the lowest, locked and latest Collector, weekly.

## Security considerations

- Content in clear transits from the Collector to the gateway when the applications capture it, exactly as when they export directly; the gateway hashes it on arrival and stores nothing (property test: random content placed in every content attribute, events, status messages and unmapped attributes, sent through the real Collector and gateway, never appears in the export). `otlp.content: reject` on the gateway refuses such spans; teams can also delete content attributes in the Collector with a `transform` processor (then `body_missing`).
- The filter keeps unrelated telemetry (HTTP routes, user ids, SQL) away from the gateway: tested on the forwarded request.
- Use `https` for `UNDENIA_ENDPOINT` outside a trusted network: the token is a bearer secret. Keep it in a secret store (Kubernetes secret in the Helm values), give each Collector its own token, rotate with short TTLs.
- The Collector's own debug exporter at `detailed` verbosity would print span content in its logs: none of the provided files uses it (tested).
- Whoever controls the applications or the Collector can omit or invent spans: as for every declared event, attribution is the token and the claimed agent is only `declared_agent_id`. For evidence signed by construction, route model calls through the gateway's LLM proxy, and prevent bypass as the gateway's guide describes (network egress, no provider keys on agent hosts).

## Alternatives

- **A dedicated `undeniaexporter` in collector-contrib**: would need a sponsor and a Go component to maintain, for no gain today: the stock exporter carries everything the receiver reads. Reconsider if users ask for hashing inside the Collector (content never leaves their network) or for gRPC before the gateway serves it.
- **Adding the gateway as one more exporter of the team's `traces` pipeline** (what the receiver guide showed first): simpler, but sends every span (HTTP, database...) to the gateway, and puts the gateway's back-pressure in the team's pipeline. A separate pipeline with a filter avoids both.
- **`groupbytrace` processor** to keep traces together: the tail sampling overlay already groups by trace and also selects traces; one processor is enough.

## Open questions

- Should the gateway expose OTLP/gRPC (#112) so that Collectors already standardised on the `otlp` exporter can use it?
- Should Undenia offer a Collector processor that hashes content before it leaves the team's network, producing the receiver's documented hashes?
- Phase 4 (community): a discussion with Collector users before any contrib component.
