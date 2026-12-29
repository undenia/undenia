---
title: OpenTelemetry Collector
description: Enviar a Undenia los spans GenAI de todos sus servicios desde el OpenTelemetry Collector que ya usa, con un archivo de configuración más.
---

Si sus servicios ya envían sus trazas a un [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/), puede añadir Undenia como un destino más sin tocar el código de las aplicaciones. Un archivo de configuración añade un pipeline que solo conserva los spans que lee [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) (llamadas a modelos, llamadas a herramientas, spans de agente) y los envía con el exportador estándar `otlphttp` del Collector. La pasarela convierte cada llamada a un modelo en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un evento `mcp.call` y un evento `mcp.result`, encadenados y firmados con su propia clave, como describe la [guía de OpenTelemetry](/es/guides/otel/). Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a hashes SHA-256 en cuanto llegan.

Probado con el `otelcol-contrib` oficial 0.146.1 (la versión más antigua admitida), 0.167.0 y la última versión publicada, cada semana, como binario, con la imagen oficial y con el chart de Helm.

## Instalación

Necesita un `undenia-gateway` en marcha y un token de la pasarela para el Collector (un token por Collector):

```bash
undenia-gateway token --config gateway.yaml --agent otel-collector-prod --ttl 2592000
```

Descargue [`undenia.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/undenia.yaml) y cárguelo junto a su propia configuración. El Collector fusiona los archivos; este solo añade componentes y un pipeline `traces/undenia` alimentado por su receptor `otlp`:

```bash
export UNDENIA_ENDPOINT=https://undenia-gateway.internal:8787
export UNDENIA_TOKEN=<token de la pasarela>
otelcol-contrib --config su-config.yaml --config undenia.yaml
```

Eso es todo. Sus aplicaciones siguen exportando al Collector como antes, y su backend de trazas sigue recibiendo todos los spans.

¿Todavía no tiene un Collector? [`standalone.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/standalone.yaml) abre OTLP en los puertos 4317 (gRPC) y 4318 (HTTP): ejecute `otelcol-contrib --config standalone.yaml --config undenia.yaml`, o el [ejemplo de Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/otel-collector/examples/compose), y apunte sus aplicaciones a él con `OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318`.

## Qué contiene el archivo

```yaml
processors:
  filter/undenia:            # descarta los spans que la pasarela no lee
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

El filtro conserva los spans de las tres convenciones que lee la pasarela (OpenTelemetry GenAI y OpenLLMetry, OpenInference, Vercel AI SDK); los spans HTTP, de base de datos y los demás nunca salen hacia la pasarela. La agrupación de 5 segundos pone con más frecuencia un span de agente y sus llamadas en la misma petición, lo que permite a la pasarela nombrar el agente de cada llamada.

Los Collectors anteriores a 0.146 no conocen `trace_conditions`: use en su lugar la forma obsoleta `traces: { span: [<la misma condición>] }`.

## Kubernetes (Helm)

[`helm/values.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/helm/values.yaml) añade el mismo pipeline al chart oficial, con la imagen contrib y el token leído de un secreto:

```bash
kubectl create secret generic undenia-collector --from-literal=token=<token de la pasarela>
helm repo add open-telemetry https://open-telemetry.github.io/opentelemetry-helm-charts
helm upgrade --install otel-collector open-telemetry/opentelemetry-collector \
  -f sus-values.yaml -f undenia-values.yaml
```

Indique en los values la dirección de la pasarela dentro del clúster (`UNDENIA_ENDPOINT`). Si sus network policies solo dejan que los pods lleguen al DNS y a la pasarela, permita que el Collector llegue al puerto de agentes de la pasarela.

## Muestreo

Una prueba que se descartó por muestreo es una prueba que falta. El pipeline de Undenia nunca muestrea y es un pipeline aparte: el muestreo de su propio pipeline `traces` no le afecta. Mantenga desactivado el muestreo en origen (o use `parentbased_always_on`) en las aplicaciones para las trazas que contienen spans GenAI, porque el Collector nunca ve los spans que las aplicaciones descartaron.

Si hace tail sampling en su propio pipeline, añada una política que conserve toda traza con un span GenAI, para que su backend y Undenia muestren las mismas llamadas:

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

## Trazas completas

La pasarela nombra el agente de una llamada a partir del span de agente más cercano por encima de ella en la misma petición. Con el filtro por span, un span propio situado entre el agente y la llamada (un paso «plan» o «step» sin atributos GenAI) se descarta, y esa llamada se nombra entonces según `service.name`. Para conservar esos spans, cargue la capa [`undenia-whole-traces.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/undenia-whole-traces.yaml) después de `undenia.yaml`:

```bash
otelcol-contrib --config su-config.yaml --config undenia.yaml --config undenia-whole-traces.yaml
```

Sustituye el filtro por un procesador de tail sampling que conserva toda traza que contenga un span GenAI y retiene cada traza 10 segundos. El coste: memoria en el Collector y más spans enviados a la pasarela, que solo lee los que sabe traducir.

## Qué se registra

Lo que describe la [guía de OpenTelemetry](/es/guides/otel/): las llamadas a modelos, las llamadas a herramientas y su resultado, los tokens, los modelos, los hashes del contenido, el agente nombrado por los spans (`declared_agent_id`). `via` lleva el `service.name` y el `service.version` de la aplicación, no los del Collector. Cada evento se atribuye al agente del token de la pasarela del Collector.

## Qué sale del Collector

- Solo los spans que conserva el filtro, hacia la pasarela, por OTLP/HTTP (protobuf, gzip). El contenido que capturan sus instrumentaciones viaja con ellos, igual que viajaría hacia su backend de trazas; la pasarela lo convierte en hash al llegar y nunca lo almacena, lo registra ni lo copia. Para mantener todo el contenido dentro de su red, configure `otlp.content: reject` en la pasarela y deje desactivada la captura de contenido, o elimine los atributos de contenido con un procesador `transform` en el pipeline de Undenia (los eventos llevan entonces `body_missing`).
- El token viaja en la cabecera `Authorization`, nunca en la URL. El Collector trata los valores de las cabeceras como secretos: aparecen como `[REDACTED]` en `print-config` y nunca en sus registros. Use `https` para `UNDENIA_ENDPOINT` fuera de una red de confianza.
- Ninguno de los archivos proporcionados usa el exportador `debug`, que muestra el contenido de los spans con la verbosidad `detailed`.

## El modelo de confianza, en palabras sencillas

El Collector transmite lo que declaran sus aplicaciones. La pasarela firma lo que recibe, con la hora de recepción, y lo atribuye al token del Collector; conserva el agente que nombran sus spans como una declaración (`declared_agent_id`). Quien controla una aplicación o el Collector puede omitir spans, pero no puede modificar ni borrar los eventos ya encadenados. Para tener pruebas que no dependan de lo que declaran las aplicaciones, haga pasar también sus llamadas a modelos por el proxy LLM de la pasarela.

## Evitar que se eluda

Los spans describen llamadas; no impiden las llamadas que prescinden de ellos. Mantenga las claves de los proveedores fuera de las máquinas de las aplicaciones y bloquee la salida directa hacia los proveedores, para que las llamadas a modelos pasen también por el proxy de la pasarela, como describe la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela. Distribuya la configuración del Collector de forma centralizada (values de Helm, gestión de configuración) para que el pipeline de Undenia no pueda retirarse en una máquina sin que se note: un Collector que deja de enviar aparece como un hueco en los eventos de su token.

## Comportamiento ante fallos

Undenia no añade nada en el lado de la aplicación. En el Collector, el pipeline de Undenia es aparte: una pasarela caída, lenta o que rechaza el token no ralentiza ni el receptor ni sus propios pipelines. Los spans esperan en una cola en memoria acotada y se reintentan durante una hora como máximo (las respuestas `429` y `503` de la pasarela llevan `Retry-After`); cuando la cola está llena, los nuevos lotes de Undenia se descartan y se registran, sin bloquear nunca. Un token rechazado (`401`) no se reintenta: busque los errores de `otlphttp/undenia` en los registros del Collector. Para conservar la cola entre reinicios del Collector, añada una extensión `file_storage` y configure `sending_queue.storage` en `otlphttp/undenia`.

## Límites

- La pasarela solo acepta OTLP por HTTP: el Collector usa `otlphttp`, no el exportador gRPC `otlp`. Sus aplicaciones pueden seguir enviando gRPC al Collector.
- Los spans se notifican a posteriori; la pasarela registra lo que declaran las aplicaciones, en el momento en que lo recibe.
- No se lee el contenido que las instrumentaciones envían como eventos de log y no en los spans.
- Con el filtro por span, las llamadas situadas bajo un span que no es GenAI se nombran según `service.name` (véase Trazas completas).
- Un reinicio del Collector pierde la cola en memoria, salvo que configure un almacenamiento persistente.
