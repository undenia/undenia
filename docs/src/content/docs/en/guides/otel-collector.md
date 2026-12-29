---
title: OpenTelemetry Collector
description: Send the GenAI spans of all your services to Undenia from the OpenTelemetry Collector you already run, with one more configuration file.
---

If your services already send their traces to an [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/), you can add Undenia as one more destination without touching application code. One configuration file adds a pipeline that keeps only the spans [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) reads (model calls, tool calls, agent spans) and sends them with the Collector's standard `otlphttp` exporter. The gateway turns each model call into an `llm.request` and an `llm.response` event and each tool call into an `mcp.call` and an `mcp.result` event, chained and signed with its own key, as described in the [OpenTelemetry guide](/en/guides/otel/). Prompts, answers, tool arguments and results are reduced to SHA-256 hashes as soon as they arrive.

Tested with the official `otelcol-contrib` 0.146.1 (oldest supported), 0.167.0 and the latest release, weekly, as a binary, as the official image and with the Helm chart.

## Install

You need a running `undenia-gateway` and a gateway token for the Collector (one token per Collector):

```bash
undenia-gateway token --config gateway.yaml --agent otel-collector-prod --ttl 2592000
```

Download [`undenia.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/undenia.yaml) and load it next to your own configuration. The Collector merges the files; this one only adds components and a `traces/undenia` pipeline fed by your `otlp` receiver:

```bash
export UNDENIA_ENDPOINT=https://undenia-gateway.internal:8787
export UNDENIA_TOKEN=<gateway token>
otelcol-contrib --config your-config.yaml --config undenia.yaml
```

That is all. Your applications keep exporting to the Collector as before, and your tracing backend keeps receiving every span.

No Collector yet? [`standalone.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/standalone.yaml) opens OTLP on 4317 (gRPC) and 4318 (HTTP): run `otelcol-contrib --config standalone.yaml --config undenia.yaml`, or the [Docker Compose example](https://github.com/undenia/undenia/tree/main/integrations/otel-collector/examples/compose), and point your applications at it with `OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318`.

## What the file contains

```yaml
processors:
  filter/undenia:            # drop spans the gateway does not read
    error_mode: ignore
    trace_conditions:
      - >-
        span.attributes["gen_ai.operation.name"] == nil and
        span.attributes["gen_ai.provider.name"] == nil and
        span.attributes["gen_ai.system"] == nil and
        span.attributes["llm.request.type"] == nil and
        span.attributes["gen_ai.agent.id"] == nil and
        span.attributes["gen_ai.agent.name"] == nil and
        span.attributes["gen_ai.tool.name"] == nil and
        span.attributes["traceloop.span.kind"] == nil and
        span.attributes["openinference.span.kind"] == nil and
        span.attributes["ai.operationId"] == nil
  batch/undenia:
    timeout: 5s
exporters:
  otlphttp/undenia:
    traces_endpoint: ${env:UNDENIA_ENDPOINT}/v1/otlp/traces
    headers:
      Authorization: Bearer ${env:UNDENIA_TOKEN}
    compression: gzip
    sending_queue: { enabled: true, queue_size: 1000 }
    retry_on_failure: { enabled: true, max_elapsed_time: 1h }
service:
  pipelines:
    traces/undenia:
      receivers: [otlp]
      processors: [filter/undenia, batch/undenia]
      exporters: [otlphttp/undenia]
```

The filter keeps the spans of the three conventions the gateway reads (OpenTelemetry GenAI and OpenLLMetry, OpenInference, Vercel AI SDK); HTTP, database and other spans never leave for the gateway. The 5-second batch puts an agent span and its calls in the same request more often, so the gateway can name the agent of each call.

Collectors older than 0.146 do not know `trace_conditions`: use the deprecated form `traces: { span: [<same condition>] }` instead.

## Kubernetes (Helm)

[`helm/values.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/helm/values.yaml) adds the same pipeline to the official chart, with the contrib image and the token read from a secret:

```bash
kubectl create secret generic undenia-collector --from-literal=token=<gateway token>
helm repo add open-telemetry https://open-telemetry.github.io/opentelemetry-helm-charts
helm upgrade --install otel-collector open-telemetry/opentelemetry-collector \
  -f your-values.yaml -f undenia-values.yaml
```

Set `UNDENIA_ENDPOINT` in the values to the gateway's in-cluster address. If your network policies only let pods reach DNS and the gateway, allow the Collector to reach the gateway's agent port.

## Sampling

Evidence that was sampled out is missing. The Undenia pipeline never samples, and it is a separate pipeline: sampling in your own `traces` pipeline does not affect it. Keep head sampling off (or `parentbased_always_on`) in the applications for traces that contain GenAI spans, since the Collector never sees spans the applications dropped.

If you tail-sample your own pipeline, add a policy that keeps every trace with a GenAI span, so your backend and Undenia show the same calls:

```yaml
- name: keep-every-trace-with-genai-spans
  type: ottl_condition
  ottl_condition:
    error_mode: ignore
    span:
      - span.attributes["gen_ai.operation.name"] != nil
      - span.attributes["gen_ai.provider.name"] != nil
      - span.attributes["gen_ai.system"] != nil
      - span.attributes["llm.request.type"] != nil
      - span.attributes["gen_ai.agent.id"] != nil
      - span.attributes["gen_ai.agent.name"] != nil
      - span.attributes["gen_ai.tool.name"] != nil
      - span.attributes["traceloop.span.kind"] != nil
      - span.attributes["openinference.span.kind"] != nil
      - span.attributes["ai.operationId"] != nil
```

## Whole traces

The gateway names the agent of a call from the nearest agent span above it in the same request. With the span filter, a span of your own between the agent and the call (a "plan" or "step" span without GenAI attributes) is dropped, so that call is named after `service.name`. To keep such spans, load the [`undenia-whole-traces.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/undenia-whole-traces.yaml) overlay after `undenia.yaml`:

```bash
otelcol-contrib --config your-config.yaml --config undenia.yaml --config undenia-whole-traces.yaml
```

It replaces the filter with a tail sampling processor that keeps every trace containing a GenAI span and holds each trace for 10 seconds. The cost is memory in the Collector and more spans sent to the gateway, which reads only those it maps.

## What is recorded

What the [OpenTelemetry guide](/en/guides/otel/#what-is-recorded) describes: model calls, tool calls and their outcome, tokens, models, hashes of the content, the agent named by the spans (`declared_agent_id`). `via` is the application's `service.name` and `service.version`, not the Collector's. Every event is attributed to the agent of the Collector's gateway token.

## What leaves the Collector

- Only the spans the filter keeps, to the gateway, over OTLP/HTTP (protobuf, gzip). Content captured by your instrumentations travels with them, as it would to your tracing backend; the gateway hashes it on arrival and never stores, logs or copies it. To keep all content inside your network, set `otlp.content: reject` on the gateway and keep content capture off, or delete the content attributes with a `transform` processor in the Undenia pipeline (events then carry `body_missing`).
- The token travels in the `Authorization` header, never in the URL. The Collector treats header values as secrets: they show as `[REDACTED]` in `print-config` and never appear in its logs. Use `https` for `UNDENIA_ENDPOINT` outside a trusted network.
- None of the provided files uses the `debug` exporter, which prints span content at `detailed` verbosity.

## Trust model, in plain words

The Collector forwards what your applications report. The gateway signs what it receives, with the time it received it, and attributes it to the Collector's token; it keeps the agent your spans name as a claim (`declared_agent_id`). Someone who controls an application or the Collector can leave spans out, but cannot change or remove events already chained. For evidence that does not depend on what applications report, also route their model calls through the gateway's LLM proxy.

## Prevent bypass

Spans describe calls; they do not stop calls that skip them. Keep provider keys off application hosts and block direct egress to providers, so that model calls go through the gateway's proxy too, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) section. Distribute the Collector configuration centrally (Helm values, configuration management) so that the Undenia pipeline cannot be removed on one host unnoticed: a Collector that stops sending shows as a gap in its token's events.

## Failure behaviour

Undenia adds nothing on the application side. In the Collector, the Undenia pipeline is separate: a gateway that is down, slow or refusing the token does not slow the receiver or your own pipelines. Spans wait in a bounded in-memory queue and are retried for up to an hour (`429` and `503` from the gateway carry `Retry-After`); when the queue is full, new Undenia batches are dropped and logged, never blocking. A refused token (`401`) is not retried: check the Collector's logs for `otlphttp/undenia` errors. To keep queued spans across Collector restarts, add a `file_storage` extension and set `sending_queue.storage` on `otlphttp/undenia`.

## Limits

- The gateway accepts OTLP over HTTP only: the Collector uses `otlphttp`, not the gRPC `otlp` exporter. Your applications can still send gRPC to the Collector.
- Spans are reported after the fact; the gateway records what the applications report and when it receives it.
- Content that instrumentations send as log events, not on spans, is not read.
- With the span filter, calls below a non-GenAI span are named after `service.name` (see Whole traces).
- A Collector restart loses the in-memory queue unless you configure persistent storage.
