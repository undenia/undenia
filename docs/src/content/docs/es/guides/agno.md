---
title: Agno
description: Registrar cada llamada a un modelo y a una herramienta de los agentes Agno enviando sus spans OpenTelemetry a undenia-gateway.
---

La instrumentación OpenInference de [Agno](https://docs.agno.com) describe cada llamada a un modelo y a una herramienta de un agente con spans OpenTelemetry. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un `mcp.call` y un `mcp.result`, encadenados y firmados por el gateway. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a hashes SHA-256 al llegar al gateway.

No hay ningún paquete de Undenia que instalar: bastan unas líneas de configuración. Probado con Agno 2.7.2 y 3.3.6.

## Configuración

Cree un token de gateway para la aplicación (`undenia-gateway token --agent <id>`) y luego:

```bash
pip install agno openai openinference-instrumentation-agno \
  opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token del gateway>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export OTEL_SERVICE_NAME=invoice-agent   # nombra la aplicación
```

```python
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
AgnoInstrumentor().instrument(tracer_provider=provider)
```

Ejecute este código una vez, antes de crear sus agentes, y llame a `provider.shutdown()` antes de que termine el proceso: envía los spans que siguen en la cola. Hay un ejemplo completo en [`examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/agno/examples/invoice_agent.py).

## Qué se registra

| Span de Agno | Eventos de Undenia |
| --- | --- |
| llamada a un modelo, en streaming o no | `llm.request` + `llm.response`: modelo, proveedor, número de tokens, hashes de la petición y de la respuesta |
| llamada a una herramienta | `mcp.call` + `mcp.result` en el servidor `<nombre del servicio>:local`: herramienta, hashes de los argumentos y del resultado |
| llamada fallida a un modelo o a una herramienta | lo mismo, con el tipo de la excepción en `error`, nunca su mensaje en claro |
| ejecución de un agente, un equipo o un workflow | ninguno: contexto |

## Qué agente se registra

El gateway atribuye cada evento a su token. También guarda el nombre del agente (`Agent(name=...)`) en `declared_agent_id`. Sin nombre, es el del servicio.

## Contenido

Los spans llevan los prompts y las respuestas en claro, sobre TLS, hasta el gateway, que los reduce a hashes y descarta el texto. Use `https` y ponga el token en la cabecera, nunca en la URL. Si el contenido no debe salir del proceso, defina `OPENINFERENCE_HIDE_INPUTS=true` y `OPENINFERENCE_HIDE_OUTPUTS=true`: las llamadas se siguen registrando, pero sus hashes ya no cubren el contenido real.

## Interrupciones de Undenia

Los spans salen de un hilo en segundo plano. Un gateway lento, caído o que rechaza el token no ralentiza ni interrumpe al agente: se descartan spans cuando la cola está llena.

## Límites

- La aplicación declara sus propias llamadas y podría omitir algunas. Para registrar lo que realmente salió hacia el proveedor, haga pasar también las llamadas al modelo por el gateway (`base_url` = `https://gateway.example.com/openai/v1`) e [impida que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Las versiones de la instrumentación anteriores a 1.0.14 registran una llamada fallida a un modelo como si hubiera tenido éxito, sin respuesta. Use la versión 1.0.14 o una posterior.
- El identificador de llamada que da el modelo no está en el span de la herramienta: `call_id` es el identificador del span.
