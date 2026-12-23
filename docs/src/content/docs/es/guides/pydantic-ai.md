---
title: Pydantic AI
description: Registrar cada llamada a un modelo y cada llamada a una herramienta de sus agentes Pydantic AI a partir de los spans OpenTelemetry del propio framework.
---

[Pydantic AI](https://github.com/pydantic/pydantic-ai) ya describe cada llamada a un modelo y cada llamada a una herramienta con spans OpenTelemetry que siguen las convenciones GenAI. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta en un `mcp.call` y un `mcp.result`, encadenados y firmados por la pasarela. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a hashes SHA-256 en cuanto llegan a la pasarela.

No hay nada que instalar del lado de Undenia aparte de la pasarela. El paquete opcional `undenia-pydantic-ai` configura el exportador con una sola llamada y nombra al agente en cada span, algo que Pydantic AI 1.0 a 1.73 no hace.

Probado con Pydantic AI 1.0.0, 1.107.12 y 2.83.0 (versiones compatibles: 1.0 y posteriores, anteriores a 3) y OpenTelemetry Python 1.35 y posteriores.

## Opción 1: solo OpenTelemetry

Emita un token de pasarela para la aplicación (`undenia-gateway token --agent <id>`) y luego:

```bash
pip install "pydantic-ai-slim[openai]" opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token de pasarela>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_SERVICE_NAME=invoice-app
```

```python
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5)))
trace.set_tracer_provider(provider)
Agent.instrument_all()

agent = Agent("openai:gpt-5", name="invoice_agent")
```

Dé un `name` a cada agente: se convierte en `declared_agent_id`. Use OpenTelemetry 1.35 o posterior: los exportadores OTLP anteriores reintentan hasta 64 segundos sea cual sea el tiempo de espera configurado, lo que puede retener la aplicación al salir cuando la pasarela está caída.

## Opción 2: el paquete auxiliar

```bash
pip install undenia-pydantic-ai
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=<token de pasarela>
```

```python
import undenia_pydantic_ai

undenia_pydantic_ai.instrument(service_name="invoice-app", service_version="1.4.0")
```

`instrument()` crea su propio proveedor de trazas (muestreo siempre activo, sin registrarlo como proveedor global), exporta a `<UNDENIA_ENDPOINT>/v1/otlp/traces` con el token en la cabecera `Authorization`, en lotes comprimidos con gzip desde un hilo en segundo plano, con una cola acotada y un tiempo de espera acotado, y llama a `Agent.instrument_all()` con la captura de contenido activada. También copia el nombre del agente de cada ejecución en todos los spans que empiezan dentro de ella, de modo que las llamadas conservan su agente aunque se exporten antes que el span de la ejecución. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` y `UNDENIA_CLIENT_KEY` se leen como en el SDK de Python. Rechaza un token dentro de la URL y el `http` sin cifrar hacia cualquier dirección que no sea de bucle local (pase `allow_insecure_http=True` en una red privada). `instrument().stats()` devuelve el número de spans exportados y perdidos.

Para conservar su propia configuración de OpenTelemetry, añada solo el procesador de spans, antes de su exportador:

```python
from undenia_pydantic_ai import AgentNameProcessor

provider.add_span_processor(AgentNameProcessor())
```

## Con Logfire

[Logfire](https://logfire.pydantic.dev) configura OpenTelemetry para Pydantic AI. Con las variables del exportador de la opción 1 definidas, también exporta a la pasarela:

```python
import logfire
from undenia_pydantic_ai import AgentNameProcessor

logfire.configure(
    send_to_logfire=False,  # o True para enviar también a Logfire
    service_name="invoice-app",
    scrubbing=False,
    additional_span_processors=[AgentNameProcessor()],  # opcional, ver arriba
)
logfire.instrument_pydantic_ai()
```

Antes de exportar, Logfire oculta los valores que parecen sensibles (un resultado de herramienta que contiene `password` pasa a ser `[Scrubbed due to 'password']`), así que la pasarela calcula el hash del texto oculto y ese hash ya no demuestra el contenido original. Desactive el ocultamiento para los spans que envía a Undenia: la pasarela solo conserva el hash de todos modos. Logfire también asigna por defecto el commit Git actual a `service.version`, que pasa a ser la versión de `via`.

## Captura del contenido

A diferencia de la mayoría de las instrumentaciones OpenTelemetry, Pydantic AI pone por defecto en sus spans los prompts, las respuestas, los argumentos y los resultados de las herramientas (`include_content=True`). Manténgalo así: la pasarela calcula el hash del contenido y descarta el texto en claro al recibirlo, de modo que `body_sha256`, `args_sha256` y `result_sha256` permiten demostrar más tarde qué contenido exacto se intercambió. Con `include_content=False`, los eventos siguen registrando quién llamó a qué modelo o herramienta, cuándo, con cuántos tokens y con qué resultado, y llevan `body_missing` / `args_missing` / `result_missing`. Si el contenido no debe llegar nunca a la pasarela, configure `otlp.content: reject` en la pasarela e `include_content=False` en Pydantic AI.

El contenido viaja en claro hasta la pasarela, sobre TLS: use `https` y entregue el token de pasarela solo a esta aplicación. El hash cubre la serialización del contenido hecha por Pydantic AI (el JSON de `gen_ai.input.messages`, los argumentos de la herramienta tal como los escribió Pydantic AI), que cambia de una versión a otra. Para comprobar un hash, conserve el span (o reconstruya el atributo exactamente) y calcúlelo como [documenta el receptor](/es/guides/otel/#captura-del-contenido):

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

El paquete auxiliar deja fuera el contenido binario (imágenes, documentos) (`include_binary_content=False`) para que las peticiones sigan siendo pequeñas.

## Qué se registra

| Span de Pydantic AI | Eventos de Undenia | Notas |
| --- | --- | --- |
| `chat <modelo>` | `llm.request` + `llm.response` | `provider`, `model`, `tokens_in`, `tokens_out`, `response_id`, `finish_reasons`, `conversation_id` (de `gen_ai.conversation.id`); `body_sha256` de `gen_ai.input.messages`, `gen_ai.system_instructions` y `gen_ai.tool.definitions` (petición) y de `gen_ai.output.messages` (respuesta). Las llamadas en streaming se registran igual. |
| `execute_tool <herramienta>` (2.x, o `running tool` en 1.x) | `mcp.call` + `mcp.result` | `tool`, `call_id`, `server` = `<service.name>:local`; `args_sha256` de `gen_ai.tool.call.arguments` (o `tool_arguments`), `result_sha256` de `gen_ai.tool.call.result` (o `tool_response`) |
| `invoke_agent <agente>` / `agent run` | ninguno | nombra al agente de sus llamadas |
| llamada a modelo o herramienta fallida | `error` | el tipo de la excepción (`RuntimeError`, `pydantic_ai.exceptions.ModelHTTPError`...), y `error_message_sha256` cuando el span lleva un mensaje de estado. El mensaje en sí no se registra. |

El resultado final, todo el historial de mensajes de la ejecución (`pydantic_ai.all_messages`), los parámetros de las peticiones al modelo, las trazas de pila y todos los demás atributos se descartan.

## Qué agente se registra

Los eventos se atribuyen al token de pasarela, nunca a lo que digan los spans. El agente nombrado por Pydantic AI (`Agent(name=...)`, `gen_ai.agent.name`) se guarda en `declared_agent_id`. Desde la versión 1.74, Pydantic AI pone el nombre del agente en cada span. Antes, solo lo lleva el span de la ejecución, y las llamadas exportadas antes que ese span (ejecuciones más largas que un lote de exportación, 5 segundos por defecto) toman el nombre de `service.name`; Pydantic AI 1.0 solo nombra su span de ejecución con `agent_name`, que el receptor lee en los spans del scope `pydantic-ai`, para las llamadas exportadas junto con su span de ejecución. El `AgentNameProcessor` del paquete auxiliar corrige ambos casos sea cual sea el orden de exportación.

## Configuración más robusta

Los spans son lo que la aplicación declara. Para registrar también lo que realmente salió hacia el proveedor, firmado por la pasarela, haga pasar además las llamadas al modelo por el proxy LLM de la pasarela (`OPENAI_BASE_URL=https://gateway.example.com/openai/v1`, el token de pasarela como clave de API). Mantenga las claves de los proveedores fuera de la máquina de la aplicación y bloquee la salida directa hacia los proveedores, como explica la sección [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la pasarela: así, una aplicación que se salte el exportador, o que llame directamente a un proveedor, sigue siendo visible.

## Comportamiento ante fallos

Los spans salen desde un hilo en segundo plano. Una pasarela caída, lenta o que rechaza el token nunca rompe ni bloquea al agente: el procesador por lotes descarta spans cuando su cola está llena y el exportador se rinde tras su tiempo de espera. La prueba de extremo a extremo ejecuta el agente con la pasarela caída y con un token rechazado, y comprueba que termina sin retraso.

## Límites

- Los spans llegan cuando terminan; la aplicación puede omitir algunos. El muestreo da una evidencia incompleta: mantenga el muestreador por defecto, siempre activo.
- **`FallbackModel` en Pydantic AI 2.x**: cada intento fallido es un span hijo `model request attempt` del span `chat` que respondió. El receptor lo registra como una llamada al modelo fallida propia (se facturó), y registra también la llamada que respondió. Pydantic AI 1.x solo registra la llamada que respondió.
- En Pydantic AI, una llamada a modelo fallida no lleva los mensajes de entrada: su `llm.request` tiene `body_missing: true`.
- El formato de datos antiguo de Pydantic AI (`InstrumentationSettings(version=1)`, solo 1.x) pone los mensajes en un atributo `events`, y `event_mode="logs"` en registros de log: el receptor no lee ninguno de los dos, así que los mensajes no quedan cubiertos por `body_sha256` (los argumentos y resultados de las herramientas sí). Mantenga el formato por defecto.
- `instrument()` crea su propio proveedor de trazas: los spans de otras instrumentaciones (clientes HTTP, bases de datos) no van a la pasarela salvo que pase `tracer_provider=`.
