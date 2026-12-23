---
title: OpenLLMetry (Traceloop)
description: Registrar las llamadas a modelos y a herramientas que OpenLLMetry ya traza (OpenAI, Anthropic, LangChain, MCP y otras) enviando sus spans a undenia-gateway.
---

[OpenLLMetry](https://github.com/traceloop/openllmetry) (el SDK de Traceloop y sus instrumentaciones) ya describe las llamadas a modelos de decenas de bibliotecas con spans de OpenTelemetry. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta en un `mcp.call` y un `mcp.result`, encadenados y firmados por la pasarela. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a huellas SHA-256 en cuanto llegan a la pasarela.

No hay nada que instalar del lado de Undenia aparte de la pasarela: ningún paquete, unas pocas líneas de configuración.

Probado con el SDK de Traceloop 0.56.1 y 0.64.2 (versiones compatibles: 0.56.1 y posteriores, antes de 1) y OpenTelemetry Python 1.45 y 1.46. Las instrumentaciones de OpenAI, Anthropic, LangChain / LangGraph y MCP se capturan en ejecuciones reales y se reproducen en las pruebas del receptor.

## Configuración

Emita un token de pasarela para la aplicación (`undenia-gateway token --agent <id>`) y después:

```bash
pip install traceloop-sdk
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token de pasarela>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5   # segundos
```

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from traceloop.sdk import Traceloop
from traceloop.sdk.decorators import agent, tool

Traceloop.init(
    app_name="invoice-service",       # pasa a ser service.name
    exporter=OTLPSpanExporter(),      # dirección y token leídos de las variables anteriores
)

@tool(name="lookup_invoice")
def lookup_invoice(customer: str) -> str:
    ...

@agent(name="invoice_agent")
def answer(question: str) -> str:
    ...  # llamadas a OpenAI, Anthropic, LangChain..., trazadas por OpenLLMetry
```

Pase `exporter=` en lugar de `api_endpoint=`. Traceloop añade `/v1/traces` a `api_endpoint`, que no es la ruta del receptor (`/v1/otlp/traces`), y con un exportador explícito Traceloop deja apagados sus exportadores de métricas y de registros: el receptor solo acepta trazas. `Traceloop.init()` exporta desde un procesador por lotes en segundo plano (mantenga `disable_batch=False`, el valor por defecto) y envía lo que quede en cola al terminar el proceso.

Hay un ejemplo completo en [`integrations/openllmetry/examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/openllmetry/examples/invoice_agent.py).

### Anthropic

La biblioteca Python de Anthropic, desde la versión 1.14, traza sus propias llamadas en cuanto OpenTelemetry está configurado, sin contenido, junto a los spans de OpenLLMetry: cada llamada se registraría dos veces. Desactive los spans de la biblioteca:

```bash
export ANTHROPIC_OPEN_TELEMETRY=false
```

o `anthropic.Anthropic(open_telemetry=False)`.

## Nombrar al agente

`@agent(name="invoice_agent")` copia `gen_ai.agent.name` en cada span creado dentro de la función decorada, incluidas las llamadas al modelo y a herramientas. El receptor lo conserva como `declared_agent_id` y `declared_agent_name`. Sin él, las llamadas llevan el nombre de `service.name` (`app_name`).

La instrumentación de LangChain de OpenLLMetry nombra a los agentes de LangGraph (el `name` del grafo), pero el `gen_ai.agent.id` que escribe es el identificador de la ejecución, distinto cada vez: `declared_agent_name` es estable, `declared_agent_id` no. En cualquier caso, los eventos se atribuyen al token de pasarela.

## Captura del contenido

Por defecto, OpenLLMetry pone los prompts, las respuestas, los argumentos y los resultados de las herramientas en sus spans. La pasarela calcula la huella del contenido y descarta el texto en claro al recibirlo, de modo que `body_sha256`, `args_sha256` y `result_sha256` permiten demostrar más tarde qué contenido exacto se intercambió.

Si el contenido no debe salir del proceso, ni siquiera cifrado con TLS, configure `TRACELOOP_TRACE_CONTENT=false` (o `Traceloop.init(trace_content=False)`): las llamadas se siguen registrando, con `body_missing` / `args_missing` en lugar de huellas. Use el proxy LLM de la pasarela (más abajo) para registrar lo que realmente salió hacia el proveedor.

Mantenga `use_attributes=True`, el valor por defecto. Con `use_attributes=False`, OpenLLMetry envía el contenido como eventos de registro de OpenTelemetry a través de un registrador de eventos que `Traceloop.init()` no configura: no se calcularía ninguna huella.

El contenido viaja en claro hasta la pasarela, dentro de TLS: use `https`, ponga el token en la cabecera (nunca en la URL) y entregue el token de pasarela solo a esta aplicación. La huella cubre la serialización del contenido que hace OpenLLMetry (`gen_ai.input.messages`, `gen_ai.output.messages`...), que puede cambiar de una versión a otra. Para comprobar una huella, conserve el span y calcúlela como [documenta el receptor](/es/guides/otel/#content-capture).

## Qué se registra

| Span de OpenLLMetry | Eventos de Undenia | Notas |
| --- | --- | --- |
| llamada al modelo (`openai.chat`, `anthropic.chat`, `ChatOpenAI.chat`...) | `llm.request` + `llm.response` | `provider`, `model`, `response_id`, `tokens_in`, `tokens_out`, `finish_reasons`; `body_sha256` de los mensajes de la solicitud, el prompt de sistema y las definiciones de herramientas (solicitud) y de la respuesta (respuesta). Las llamadas en streaming se registran igual. También se leen las versiones anteriores a 0.55 (atributos aplanados `gen_ai.prompt.N.*`). |
| span `@tool` (`<nombre>.tool`) | `mcp.call` + `mcp.result` | `tool`, `call_id` (el identificador del span), `server` = `<service.name>:local`; vea los límites sobre las huellas |
| herramienta de LangChain / LangGraph (`execute_tool <herramienta>`) | `mcp.call` + `mcp.result` | como arriba, con `args_sha256` y `result_sha256` |
| `@agent`, `@workflow`, `@task`, nodos de LangGraph | ninguno | contexto; nombran al agente de las llamadas que contienen |
| llamada al modelo o a una herramienta fallida | `error` | el tipo de excepción (`BadRequestError`, `RuntimeError`...) y `error_message_sha256`. El mensaje en sí no se registra. |

Todos los demás atributos (direcciones de las solicitudes, metadatos de LangGraph, propiedades de asociación) se descartan.

## Configuración más sólida

Los spans son lo que declara la aplicación. Para registrar también lo que realmente salió hacia el proveedor, firmado por la pasarela, haga pasar además las llamadas al modelo por el proxy LLM de la pasarela (`base_url` = `https://gateway.example.com/openai/v1`, el token de pasarela como clave de API). Mantenga las claves de los proveedores fuera de la máquina de la aplicación y bloquee el acceso directo a los proveedores, como se describe en la sección [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la pasarela: una aplicación que se salte el exportador, o que llame directamente a un proveedor, sigue siendo visible.

## Comportamiento ante fallos

Los spans salen del procesador por lotes de Traceloop, en un hilo en segundo plano. Una pasarela caída, lenta o que rechaza el token nunca rompe ni bloquea la aplicación: el procesador descarta spans cuando su cola está llena y el exportador desiste tras su tiempo de espera. Las pruebas cronometran la aplicación frente a una pasarela lenta, con errores, que rechaza el token o inalcanzable, y con la cola llena, y comprueban que no se ralentiza.

## Límites

- **Los argumentos y los resultados de los spans `@tool` todavía no se convierten en huellas.** OpenLLMetry los guarda en `traceloop.entity.input` / `traceloop.entity.output`, que el receptor aún no lee: la llamada a la herramienta se registra (nombre, resultado, duración, agente) con `args_missing` y `result_missing`. Las llamadas a herramientas de LangChain sí tienen huella.
- **Las llamadas a herramientas MCP no se registran a partir de los spans de OpenLLMetry.** Su instrumentación de MCP no nombra la herramienta de una forma que el receptor reconozca, y con `mcp` 2.x no llega a arrancar. Las llamadas al modelo que las rodean sí se registran. Haga pasar los servidores MCP por el proxy MCP de la pasarela para registrar sus llamadas.
- Ningún span de herramienta lleva el identificador de llamada a herramienta del modelo: `call_id` es el identificador del span.
- Las versiones del SDK de Traceloop anteriores a 0.56.1 no nombran la herramienta en los spans `@tool` (esas llamadas no se registran), y las anteriores a 0.64.1 necesitan `opentelemetry-sdk` inferior a 1.46.
- La instrumentación de Anthropic de OpenLLMetry cuenta un token de salida de más en las llamadas en streaming.
- Los spans llegan cuando terminan; la aplicación puede omitir algunos. El muestreo da una prueba incompleta: mantenga el muestreador por defecto, que lo conserva todo.
- Una llamada al modelo fallida no tiene respuesta: `body_missing: true` en su `llm.response`.
- Probado en Python. OpenLLMetry para JavaScript (`@traceloop/node-server-sdk`) emite las mismas convenciones, pero estas pruebas todavía no lo cubren.
