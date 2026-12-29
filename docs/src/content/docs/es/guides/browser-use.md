---
title: browser-use
description: Registrar cada llamada al modelo de un agente browser-use, y cada fragmento de código que ejecuta en el navegador, enviando sus spans OpenTelemetry a undenia-gateway.
---

[browser-use](https://github.com/browser-use/browser-use) permite que un modelo maneje un navegador web escribiendo Python. Se apoya en Pydantic AI, que describe cada llamada al modelo y cada llamada a una herramienta con spans OpenTelemetry. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada fragmento de código ejecutado en el navegador en un evento `mcp.call` y un evento `mcp.result`, encadenados y firmados por el gateway. Las tareas, el código, el texto de las páginas y las respuestas se reducen a hashes SHA-256 al llegar al gateway.

No hay ningún paquete de Undenia que instalar: bastan unas líneas de configuración. Probado en un navegador real con browser-use 1.0.0 y 1.0.12, y con la última versión cada semana. Las versiones 0.x no están cubiertas.

## Configuración

Cree un token del gateway para la aplicación (`undenia-gateway token --agent <id>`) y después:

```bash
pip install browser-use opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token del gateway>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export OTEL_SERVICE_NAME=invoice-browser   # da nombre a la aplicación
```

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent as PydanticAgent
from pydantic_ai.models.instrumented import InstrumentationSettings

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
PydanticAgent.instrument_all(
    InstrumentationSettings(tracer_provider=provider, include_binary_content=False)
)
```

Ejecute este código una vez, antes de su primer agente, y llame a `provider.shutdown()` antes de que termine el proceso: envía los spans que quedan en la cola. `include_binary_content=False` deja las capturas de pantalla fuera de los spans. Hay un ejemplo completo en [`examples/check_invoice.py`](https://github.com/undenia/undenia/blob/main/integrations/browser-use/examples/check_invoice.py).

## Qué se registra

| Acción de browser-use | Eventos de Undenia |
| --- | --- |
| una llamada al modelo | `llm.request` + `llm.response`: modelo, proveedor, número de tokens, hashes de la petición y de la respuesta |
| un fragmento de código ejecutado en el navegador | `mcp.call` + `mcp.result`, herramienta `python`: hashes del código y de su salida |
| una herramienta de su aplicación, o `finish` | lo mismo, con el nombre de la herramienta |
| el juez que relee cada ejecución | sus llamadas al modelo, como las demás |
| una llamada al modelo fallida | lo mismo, con el tipo de la excepción en `error`, nunca su mensaje en claro |

El gateway atribuye cada evento a su token. `declared_agent_id` es `agent` para el agente del navegador y `judge` para el juez, o el nombre de la aplicación cuando browser-use no lo indica. Dé a cada aplicación su propio nombre de servicio y su propio token.

## Interrupciones de Undenia

Los spans salen de un hilo en segundo plano. Un gateway lento, caído o que rechaza el token no ralentiza ni rompe el agente, pero los spans se pierden.

## Límites

- La aplicación declara sus propias llamadas y podría omitir alguna. Para registrar lo que realmente salió hacia el proveedor, haga pasar también las llamadas al modelo por el gateway (`ChatOpenAI(..., base_url="https://gateway.example.com/openai/v1")`) e [impida que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Los clics y las cargas de página no se registran uno a uno: la prueba es el hash del código que los produjo.
- Una herramienta que falla no se marca como fallida: browser-use entrega el error al modelo como un resultado normal.
- browser-use envía estadísticas de uso a sus autores. Defina `ANONYMIZED_TELEMETRY=false` para desactivarlas.
