---
title: OpenTelemetry (GenAI)
description: Registre las llamadas a modelos y herramientas que describen sus spans GenAI de OpenTelemetry, sin cambiar su código.
---

Si sus agentes o frameworks ya emiten trazas de OpenTelemetry, `undenia-gateway` puede convertirlas en evidencia. Basta con dirigir su exportador de trazas OTLP (HTTP o gRPC) a la pasarela: cada span que describe una llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada span que describe una llamada a una herramienta se convierte en un evento `mcp.call` y un evento `mcp.result`. La pasarela los encadena y los firma con su propia clave. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a su hash SHA-256 en cuanto llegan: nunca se almacenan, no se escriben en los registros ni se copian en un evento.

El receptor lee tres convenciones de spans:

- las [convenciones semánticas GenAI de OpenTelemetry](https://github.com/open-telemetry/semantic-conventions-genai) (`gen_ai.*`), desde semconv 1.26 hasta las versiones publicadas por separado, además de los atributos aplanados de OpenLLMetry;
- [OpenInference](https://github.com/Arize-ai/openinference) (`openinference.span.kind`, `llm.*`, `tool.*`, `input.value`, `output.value`), que usan las instrumentaciones de Arize, smolagents y Agno;
- la telemetría `ai.*` del Vercel AI SDK (`LegacyOpenTelemetry`). Su nueva integración `OpenTelemetry` emite las convenciones GenAI.

## Activación

El receptor viene con `undenia-gateway` y está activo por defecto en `POST /v1/otlp/traces` (y `POST /v1/otlp/logs`, véase [Contenido enviado como eventos de logs](#contenido-enviado-como-eventos-de-logs)), en el puerto de escucha de los agentes. Acepta OTLP/HTTP con cuerpo protobuf o JSON, comprimido con gzip o sin comprimir, y OTLP/gRPC en un puerto propio cuando se define `otlp.grpc_listen`. Emita un token de pasarela para la aplicación (`undenia-gateway token --agent <id>`) y configure las variables estándar del exportador:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token de pasarela>"
export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_TRACES_SAMPLER=parentbased_always_on
```

El espacio después de `Bearer` se escribe `%20`, como exige la especificación de OpenTelemetry para los valores de cabecera.

### Por gRPC

Muchos SDK y collectors usan por defecto OTLP/gRPC en el puerto 4317. Configure `otlp.grpc_listen` (desactivado por defecto) y la pasarela servirá allí los métodos de exportación de `TraceService` y `LogsService`, con el mismo código que las rutas HTTP: el mismo token de pasarela (metadato `authorization: Bearer <token>`), los mismos límites de frecuencia y de tamaño, la misma evidencia. Se aceptan peticiones comprimidas con gzip.

```yaml
otlp:
  grpc_listen: 0.0.0.0:4317
```

```bash
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_EXPORTER_OTLP_ENDPOINT=https://gateway.example.com:4317
export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20<token de pasarela>"
```

Como el receptor HTTP, el receptor gRPC habla en claro (HTTP/2 sin TLS): ponga TLS delante (un balanceador o un proxy que reenvíe gRPC) o manténgalo en una red privada. Los exportadores reciben `UNAUTHENTICATED` sin un token válido, `INVALID_ARGUMENT` ante una petición mal formada o demasiado grande (sin reintento) y `UNAVAILABLE` cuando el presupuesto de spans o el registrador la rechazan (con reintento).

Un exportador que solo recibe una dirección base (`OTEL_EXPORTER_OTLP_ENDPOINT`, o una herramienta como Gemini CLI que añade ella misma `/v1/traces`, `/v1/logs` y `/v1/metrics`) puede usar `https://gateway.example.com/v1/otlp`: el receptor también sirve `/v1/otlp/v1/traces` y `/v1/otlp/v1/logs`. Las métricas se aceptan y se descartan, por HTTP y por gRPC, para que un exportador de todas las señales no muestre ningún error.

Si sus spans ya pasan por un OpenTelemetry Collector, añada la pasarela como un exportador más (también para los logs, cuando sus instrumentaciones envían el contenido como eventos de logs):

```yaml
exporters:
  otlphttp/undenia:
    traces_endpoint: https://gateway.example.com/v1/otlp/traces
    logs_endpoint: https://gateway.example.com/v1/otlp/logs
    headers:
      Authorization: "Bearer ${env:UNDENIA_TOKEN}"
  # o por gRPC, hacia otlp.grpc_listen (TLS terminado delante de la pasarela)
  otlp/undenia:
    endpoint: gateway.example.com:4317
    headers:
      authorization: "Bearer ${env:UNDENIA_TOKEN}"
service:
  pipelines:
    traces:
      exporters: [otlphttp/undenia]
    logs:
      exporters: [otlphttp/undenia]
```

En ese caso los eventos se atribuyen al token del collector: dé a cada collector su propio token.

Ajustes opcionales, en la configuración de la pasarela:

```yaml
otlp:
  enabled: true                   # sirve POST /v1/otlp/traces
  max_body_bytes: 4194304         # cuerpo de la petición tal como llega
  max_decompressed_bytes: 16777216
  max_spans_per_request: 10000
  spans_per_minute: 60000         # por token (spans y registros de logs); por encima, 429 y reintento
  content: hash                   # o reject
  grpc_listen: 0.0.0.0:4317       # receptor OTLP/gRPC, desactivado si no se define
  logs_buffer: 100000             # hashes de registros de logs que esperan su span
  logs_ttl_secs: 60               # cuánto espera un hash a su span
  logs_wait_ms: 2000              # cuánto espera un span sin contenido a sus logs
  max_held_spans: 10000           # spans en espera a la vez; por encima, se registra el más antiguo
```

## Captura del contenido

La mayoría de las instrumentaciones solo ponen los prompts y las respuestas en los spans si se activa la captura del contenido (por ejemplo `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`). Con la captura activada, la pasarela calcula el hash del contenido y descarta el texto en claro al recibirlo: así, `body_sha256`, `args_sha256` y `result_sha256` permiten demostrar más tarde qué contenido exacto se intercambió. Con la captura desactivada, los eventos registran igualmente quién llamó a qué modelo o herramienta, cuándo, con cuántos tokens y con qué resultado, y llevan `body_missing: true` (o `args_missing`, `result_missing`).

Si el contenido no debe llegar nunca a la pasarela, configure `otlp.content: reject`: los spans que llevan contenido se rechazan (se cuentan en `rejected_spans` de la respuesta OTLP). Mantenga entonces la captura desactivada en sus instrumentaciones.

Para comprobar un hash, calcúlelo como lo hace la pasarela: el JSON canónico RFC 8785 de `{"attributes": {<nombre>: <valor>}, "events": [...]}` con los atributos de contenido del span y, después, SHA-256 en base64url. Con el SDK de Python:

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

Los enteros fuera de ±(2^53−1) y los números decimales se escriben como cadenas, y los bytes en base64. El contenido que aparece en eventos del span figura en `events`, con la forma `{"name": ..., "attributes": {...}}`.

## Contenido enviado como eventos de logs

Algunas instrumentaciones envían los prompts y las respuestas como **eventos de logs** OTLP vinculados al span, y no en el span: la instrumentación de OpenAI de OpenTelemetry Python con sus convenciones por defecto (`gen_ai.user.message`, `gen_ai.choice`...) y otras con eventos `gen_ai.client.inference.operation.details`. Exporte también sus logs a la pasarela (`OTEL_LOGS_EXPORTER=otlp`, endpoint `/v1/otlp/logs`, o el receptor gRPC) y ese contenido se incorporará, como hash, a los eventos de su span:

- cada registro de log GenAI se reduce a un hash SHA-256 en cuanto llega, y solo se conserva ese hash, con los identificadores de traza y de span, a la espera del span (con el límite de `otlp.logs_buffer` y durante `otlp.logs_ttl_secs` como máximo). Los cuerpos nunca se almacenan, no se escriben en los registros ni se copian;
- cuando llega el span, los hashes de sus registros de entrada (mensajes, instrucciones, argumentos de herramienta) se combinan en `body_sha256` de `llm.request` (o `args_sha256` de `mcp.call`), y los de sus registros de salida (elecciones, resultados de herramienta) en `body_sha256` de `llm.response` (o `result_sha256`). `body_log_records` (`args_log_records`, `result_log_records`) indica cuántos registros se combinaron, y `body_missing` desaparece;
- los logs y las trazas salen de la aplicación con ritmos distintos (por defecto, cada segundo los logs y cada cinco segundos los spans), así que un span de llamada a un modelo o a una herramienta sin contenido, de un token que envía logs, espera hasta `otlp.logs_wait_ms` a sus registros antes de registrarse. Los registros que llegan más tarde se descartan.

Los registros de logs de un token solo se asocian con spans del mismo token. Los demás registros se cuentan y se ignoran. Con `otlp.content: reject`, los registros de logs GenAI se rechazan (`rejected_log_records`).

Para comprobar uno de estos hashes: el hash de un registro es `content_sha256({"name": <nombre del evento>, "attributes": {...}, "body": <cuerpo>})`, con todos los atributos del registro salvo `event.name` (para `gen_ai.client.inference.operation.details`, solo sus atributos de contenido y `"body": null`); el hash combinado es `content_sha256({"span": <el hash del contenido del propio span, o None>, "logs": [<hashes en orden cronológico>]})`.

## Qué se registra

| Span | Eventos | Datos registrados |
| --- | --- | --- |
| `gen_ai.operation.name` = `chat`, `text_completion`, `generate_content`, `embeddings`; OpenInference `LLM`, `EMBEDDING`; Vercel `ai.*.doGenerate`, `doStream`, `doEmbed` | `llm.request` + `llm.response` | `provider`, `model`, `request_model`, `request_id` (el identificador del span), `response_id`, `tokens_in`, `tokens_out`, `finish_reasons`, `body_sha256` de la entrada y de la salida, `error` y `error_message_sha256` cuando el estado del span es un error |
| `execute_tool` (también los spans de cliente MCP); OpenInference `TOOL`; Vercel `ai.toolCall` | `mcp.call` + `mcp.result` | `server` (`<service.name>:local`, o la dirección del servidor MCP), `tool`, `call_id`, `tool_type`, `args_sha256`, `result_sha256`, `error` |
| `invoke_agent`, `create_agent`, workflows, pasos; OpenInference `AGENT`, `CHAIN`; Vercel `ai.generateText` | ninguno | da nombre al agente de los spans que cuelgan de él |

Cada evento lleva además `via` (`service.name` y `service.version` del recurso), `convention`, `operation`, `trace_id`, `span_id`, `parent_span_id`, `started_at`, `ended_at`, `otel_scope` (nombre y versión de la instrumentación), `semconv` (a partir de la URL del esquema) y `conversation_id` si existe. No se copia nada más: los demás atributos, los nombres de los spans, los identificadores de usuario, las URL y los mensajes de excepción se descartan.

Cuando un span de llamada a un modelo contiene otro (una función del SDK alrededor de la petición al proveedor, un span `execute_tool` alrededor de un span de cliente MCP), solo se registra el más interno. Un span que un exportador envía dos veces al reintentar se registra una sola vez.

## Qué agente se registra

Cada evento se atribuye al agente del token de pasarela, como todo lo que registra la pasarela. El agente que nombran los spans se conserva en `declared_agent_id` y `declared_agent_name`: el `gen_ai.agent.id` o el `gen_ai.agent.name` del propio span (`agent.name` en OpenInference, o `graph.node.id` en un span `AGENT`; `ai.telemetry.functionId` en Vercel); si no, el de su ancestro más cercano en la misma exportación; y si no, el `service.name` del recurso.

## Compatibilidad

Probado con peticiones OTLP capturadas de cada instrumentación (`gateway/tests/fixtures/otlp/`) y, para OpenTelemetry Python, con una prueba de extremo a extremo.

| Origen | Qué envía | Qué registra Undenia |
| --- | --- | --- |
| OpenTelemetry Python, `opentelemetry-instrumentation-openai-v2` 2.4b0 con `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental` y captura `span_only` | spans `chat` y `embeddings` (semconv 1.37), mensajes en los spans | llamadas a modelos con el hash de los mensajes; embeddings sin contenido (`body_missing`) |
| La misma instrumentación, con la configuración por defecto (semconv 1.30) | spans sin contenido; los mensajes van a eventos de logs | llamadas a modelos sin contenido (`body_missing`); si los logs también se exportan a la pasarela, llamadas a modelos con el hash de los eventos de logs (`body_log_records`) |
| Pydantic AI 1.107 (`Agent.instrument_all()`) | `chat`, `execute_tool` (`tool_arguments`, `tool_response`), `invoke_agent` | llamadas a modelos y herramientas con hashes; agente tomado de `gen_ai.agent.name` |
| OpenInference, `openinference-instrumentation-openai` 0.1.81 | spans `LLM`, `EMBEDDING`, `TOOL`, `AGENT`, mensajes aplanados | llamadas a modelos y herramientas con hashes |
| Vercel AI SDK 7.1, `LegacyOpenTelemetry` | `ai.generateText.doGenerate`, `ai.toolCall`, `ai.generateText` | llamadas a modelos y herramientas con hashes; agente tomado de `functionId` |
| Vercel AI SDK 7.1, `OpenTelemetry` | `chat`, `execute_tool`, `invoke_agent`, `step` | llamadas a modelos y herramientas con hashes |
| OpenLLMetry 0.64 (SDK de Traceloop; instrumentaciones de OpenAI, Anthropic, LangChain, MCP), `Traceloop.init(exporter=OTLPSpanExporter())` | spans de llamada al modelo con `gen_ai.input.messages` / `gen_ai.output.messages`, spans de herramienta `@tool` y de LangChain, spans `@agent` / workflow; antes de 0.55, atributos aplanados `gen_ai.prompt.N.*` y `llm.request.type` | llamadas a modelos con hashes (también 0.53 y 0.56, `gateway/tests/otlp_openllmetry.rs`); llamadas a herramientas sin hash de los argumentos y resultados de `@tool` (`traceloop.entity.*` no se lee); spans de herramienta MCP no reconocidos; vea la [guía de OpenLLMetry](/es/guides/openllmetry/) |

### Frameworks de agentes

Cada framework de la tabla ejecutó un agente con una herramienta frente a un proveedor de modelos falso; su exportación OTLP se capturó, se limpió de todo contenido y se reprodujo a través de la pasarela (`gateway/tests/otlp_frameworks.rs`). Una tarea semanal repite la captura con las últimas versiones e informa de cualquier cambio en los atributos que envían.

| Framework (versión probada) | Cómo exportar | Spans | Qué registra Undenia | Carencias conocidas |
| --- | --- | --- | --- | --- |
| LangGraph 1.3 | `openinference-instrumentation-langchain` 0.1.94 (`LangChainInstrumentor().instrument()`) | OpenInference `LLM`, `TOOL`, `CHAIN`, `AGENT` | llamadas a modelos y herramientas con hashes | ningún nombre de agente en los spans (el agente es `service.name`); sin identificador de llamada a herramienta (`call_id` es el identificador del span) |
| CrewAI 1.15 | `openinference-instrumentation-crewai` 1.1.34, más `openinference-instrumentation-openai` para las llamadas a modelos | OpenInference `LLM`, `TOOL`, `AGENT`, `CHAIN` | llamadas a modelos y herramientas con hashes; agente tomado de `graph.node.id` (el rol del agente) | sin identificador de llamada a herramienta; la telemetría propia de CrewAI va a CrewAI, no a OpenTelemetry |
| OpenAI Agents SDK 0.29 | `openinference-instrumentation-openai-agents` 2.9.4 (el procesador de trazas del SDK conectado a OpenTelemetry) | OpenInference `LLM` (API Responses), `TOOL`, `AGENT`, `CHAIN` | llamadas a modelos y herramientas con hashes; agente tomado de `agent.name` | sin identificador de llamada a herramienta |
| Strands Agents 1.70 | nativo: `StrandsTelemetry().setup_otlp_exporter()` | GenAI `invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool`; contenido en eventos de los spans (por defecto) o en los spans (`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`) | llamadas a modelos y herramientas con hashes, identificadores de llamadas a herramientas, agente tomado de `gen_ai.agent.name` | `provider` es `strands-agents`, no el proveedor del modelo; sin identificador ni modelo de respuesta; el `agent_id` que se pasa a `Agent` no se exporta |
| Microsoft Agent Framework 1.29 | nativo: `configure_otel_providers(enable_sensitive_data=True)` | GenAI `invoke_agent`, `chat`, `execute_tool` (semconv 1.37+) | llamadas a modelos y herramientas con hashes, identificadores de llamadas a herramientas y de respuestas, agente tomado de `gen_ai.agent.id` y `gen_ai.agent.name` | ninguna detectada |

Codex CLI no sigue ninguna de estas convenciones: el receptor tiene una tabla propia para las llamadas a herramientas de Codex, leídas en sus trazas y sus eventos de log (capturados con Codex 0.170.0 y 0.179.0, `gateway/tests/otlp_codex.rs`); vea la [guía de Codex CLI](/es/guides/codex/#opentelemetry). Gemini CLI también tiene una tabla propia, para sus spans `llm_call` y `tool_call` de herramientas integradas; vea la [guía de Gemini CLI](/es/guides/gemini-cli/#opentelemetry). Bifrost sigue las convenciones GenAI y añade sus claves virtuales y el nombre de sus servidores MCP, que el receptor lee; vea la [guía de Bifrost](/es/guides/bifrost/).

`opentelemetry-instrumentation-openai-v2` 2.4b0 necesita `opentelemetry-util-genai` en una versión anterior a la 1.0: las versiones posteriores eliminaron un módulo que importa.

## Comportamiento ante fallos

El exportador funciona en segundo plano dentro de su aplicación: una pasarela caída, lenta o que rechaza el token nunca rompe ni bloquea sus llamadas. El SDK de OpenTelemetry descarta el lote al agotarse su plazo (`OTEL_EXPORTER_OTLP_TRACES_TIMEOUT`, 10 segundos por defecto). La pasarela responde `429` con `Retry-After` cuando se supera el presupuesto de spans y `503` cuando no puede registrar, para que los exportadores reintenten; responde `400` a una petición mal formada, `413` a una demasiado grande y `415` a otra codificación o compresión. Los spans con un identificador de traza o de span no válido se cuentan en `rejected_spans` y el resto de la petición se registra. Por gRPC, los mismos casos dan `UNAUTHENTICATED`, `INVALID_ARGUMENT` y `UNAVAILABLE`.

## Límites

- Los spans se notifican a posteriori, cuando terminan. La pasarela registra lo que la aplicación notifica, firmado a su llegada: la aplicación puede omitir spans. Para registrar también lo que salió realmente hacia el proveedor, haga pasar las llamadas a modelos por el proxy LLM de la pasarela, como hace la prueba de extremo a extremo.
- **El muestreo da una evidencia incompleta.** Un span descartado por el muestreo nunca se exporta. Use `parentbased_always_on` (o ningún muestreo) en las trazas que contienen spans GenAI, y evite el muestreo de cola (tail sampling) delante de la pasarela.
- Los exportadores envían los hijos antes que sus padres. Cuando un span `invoke_agent` llega en una exportación posterior a la de sus hijos, estos se nombran según `service.name`. Procure que cada ejecución de un agente quepa en una sola exportación (el intervalo por defecto entre lotes es de 5 segundos) o ponga `gen_ai.agent.name` en los spans hijos.
- El contenido enviado como eventos de logs solo se asocia a spans del mismo token, y solo si los registros llegan antes del span o menos de `otlp.logs_wait_ms` después. Los spans de un token empiezan a esperar cuando ese token ya ha enviado logs GenAI: exporte los logs al menos con la misma frecuencia que las trazas (así lo hacen los valores por defecto de los SDK). Un span en espera ya ha recibido su respuesta: si después falla el registro, el exportador no puede reintentarlo (el fallo se cuenta y se registra en el log).
- El contenido almacenado en otro lugar y referenciado por una URI (atributos `*_ref`) no se descarga ni se hashea.
