---
title: Strands Agents
description: Registrar cada llamada al modelo y cada llamada a herramientas de sus agentes Strands Agents (AWS), en Python o en TypeScript, a partir de los spans OpenTelemetry del propio framework.
---

[Strands Agents](https://strandsagents.com) (AWS) ya describe cada llamada al modelo y cada llamada a herramientas con spans OpenTelemetry que siguen las convenciones GenAI, tanto en Python como en TypeScript. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta en un `mcp.call` y un `mcp.result`, encadenados y firmados por la pasarela. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a huellas SHA-256 en cuanto llegan a la pasarela.

No hay nada que instalar del lado de Undenia aparte de la pasarela: ningún paquete, unas pocas líneas de configuración.

Probado con Strands Agents para Python 1.36.0 y 1.70.0 (versiones admitidas: 1.36 y posteriores, anteriores a 2) y para TypeScript 1.20.0 y 1.29.0 (1.20 y posteriores, anteriores a 2), OpenTelemetry Python 1.46 y OpenTelemetry JS 2.x.

## Python

Emita un token de pasarela para la aplicación (`undenia-gateway token --agent <id>`) y luego:

```bash
pip install "strands-agents[openai,otel]"
export OTEL_SERVICE_NAME=invoice-app
```

```python
import os

from opentelemetry.exporter.otlp.proto.http import Compression
from strands import Agent
from strands.telemetry import StrandsTelemetry

telemetry = StrandsTelemetry().setup_otlp_exporter(
    endpoint="https://gateway.example.com/v1/otlp/traces",
    headers={"Authorization": f"Bearer {os.environ['UNDENIA_TOKEN']}"},
    compression=Compression.Gzip,
    timeout=5,
)

agent = Agent(
    model=...,
    name="invoice_agent",
    tools=[...],
    trace_attributes={
        "gen_ai.agent.id": "invoice-agent-1",
        "gen_ai.agent.name": "invoice_agent",
    },
)
```

Llame a `telemetry.tracer_provider.shutdown()` antes de que termine el proceso para enviar los spans que sigan en cola. En lugar de pasar argumentos, puede llamar a `setup_otlp_exporter()` sin argumentos y definir las variables estándar:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token de pasarela>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5   # en segundos para OpenTelemetry Python
```

Encontrará un ejemplo completo en [`integrations/strands/examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/strands/examples/invoice_agent.py).

## TypeScript

```bash
npm install @strands-agents/sdk openai zod @opentelemetry/api @opentelemetry/resources \
  @opentelemetry/sdk-trace-base @opentelemetry/sdk-trace-node @opentelemetry/sdk-metrics \
  @opentelemetry/exporter-trace-otlp-http @opentelemetry/exporter-metrics-otlp-http
export OTEL_SERVICE_NAME=invoice-app
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token de pasarela>"
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5000   # en milisegundos para OpenTelemetry JS
```

```typescript
import { Agent } from '@strands-agents/sdk'
import { setupTracer } from '@strands-agents/sdk/telemetry'

const provider = setupTracer({ exporters: { otlp: true } })

const agent = new Agent({
  model: ...,
  name: 'invoice_agent',
  id: 'invoice-agent-1',
  tools: [...],
  traceAttributes: { 'gen_ai.agent.id': 'invoice-agent-1', 'gen_ai.agent.name': 'invoice_agent' },
})

// antes de salir: enviar los spans en cola, sin fallar si la pasarela no responde
await provider.shutdown().catch(() => undefined)
```

El exportador de TypeScript envía OTLP/JSON, que el receptor acepta. `provider.shutdown()` se rechaza cuando falla la última exportación: captúrela, o su aplicación terminará con un error cuando la pasarela esté caída. Encontrará un ejemplo completo en [`integrations/strands/typescript/examples/invoice-agent.ts`](https://github.com/undenia/undenia/blob/main/integrations/strands/typescript/examples/invoice-agent.ts).

## Nombrar al agente en cada span

Strands solo nombra al agente en el span de ejecución (`invoke_agent`), que termina el último. Las llamadas exportadas antes que él (cualquier ejecución más larga que un lote de exportación, 5 segundos por defecto) no llevarían agente, y el receptor las nombraría según `service.name`. Strands copia `trace_attributes` (Python) y `traceAttributes` (TypeScript) en cada span del agente, incluidas las llamadas al modelo y a herramientas: ponga ahí `gen_ai.agent.id` y `gen_ai.agent.name`, como arriba. Se convierten en `declared_agent_id` y `declared_agent_name`.

Strands se indica a sí mismo (Python: `strands-agents`) o indica su servicio (TypeScript) como proveedor de cada llamada al modelo. Para registrar el proveedor real del modelo en los eventos declarados, añádalo a los mismos atributos: `"gen_ai.provider.name": "openai"`.

## Captura del contenido

Strands siempre pone los prompts, las respuestas, los argumentos y los resultados de las herramientas en sus spans; no hay forma de desactivarlo. La pasarela calcula la huella del contenido y descarta el texto en claro al recibirlo, de modo que `body_sha256`, `args_sha256` y `result_sha256` permiten demostrar más tarde qué contenido exacto se intercambió. Si el contenido nunca debe llegar a la pasarela, configure `otlp.content: reject` en la pasarela: los spans con contenido se rechazan y el receptor no registra nada de Strands (pase entonces las llamadas al modelo por el proxy LLM de la pasarela).

No active la redacción de Strands (`gen_ai_unredacted_attributes=...` en `OTEL_SEMCONV_STABILITY_OPT_IN`, Python 1.47+) para los spans enviados a Undenia: sustituye el contenido por `[REDACTED]` antes de exportarlo, y la pasarela calcularía la huella de ese texto de sustitución.

El contenido viaja en claro hasta la pasarela, dentro de TLS: use `https` y entregue el token de pasarela solo a esta aplicación. La huella cubre la serialización del contenido que hace Strands (sus eventos o atributos de span), que puede cambiar entre versiones. Para comprobar una huella, conserve el span y calcúlela como [documenta el receptor](/es/guides/otel/#captura-del-contenido), por ejemplo para el resultado de una herramienta con las convenciones por defecto:

```python
from undenia.client import content_sha256

content_sha256({"attributes": {}, "events": [
    {"name": "gen_ai.choice", "attributes": {"message": message_json, "id": tool_call_id}},
]})
```

### Qué convenciones

Ambos modos funcionan. Las convenciones por defecto de Strands son la opción más sencilla. Con `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`, Strands para Python anterior a 1.51 solo envía los argumentos y el resultado de una herramienta como mensajes (`gen_ai.input.messages` / `gen_ai.output.messages` en los eventos `gen_ai.client.inference.operation.details` del span de la herramienta): el receptor los resume como `args_sha256` y `result_sha256` de la llamada (con el evento, como en la fórmula anterior). Python a partir de 1.51 y TypeScript los ponen en `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result`, que se resumen en su lugar.

## Qué se registra

| Span de Strands | Eventos de Undenia | Notas |
| --- | --- | --- |
| `chat` | `llm.request` + `llm.response` | `provider`, `model` (el modelo solicitado), `tokens_in`, `tokens_out`, `finish_reasons`; `body_sha256` de los mensajes de la petición y del prompt de sistema (petición) y de la respuesta (respuesta). Las llamadas en streaming se registran igual. |
| `execute_tool <herramienta>` | `mcp.call` + `mcp.result` | `tool`, `call_id` (el identificador de la llamada a la herramienta dado por el modelo), `server` = `<service.name>:local`; `args_sha256` de la entrada de la herramienta, `result_sha256` de su salida |
| `invoke_agent <agente>`, ciclos del bucle | ninguno | contexto; el span de ejecución nombra al agente de las llamadas exportadas con él |
| llamada al modelo o a una herramienta fallida | `error` | el tipo de excepción (`BadRequestError`, `RuntimeError`, `ModelError`, `Error`...), y `error_message_sha256` cuando el span tiene un mensaje de estado. El mensaje en sí no se registra. |

La respuesta final de la ejecución y sus totales, las descripciones y esquemas de las herramientas, las trazas de pila y todos los demás atributos se descartan.

## Configuración más sólida

Los spans son lo que declara la aplicación. Para registrar también lo que realmente salió hacia el proveedor, firmado por la pasarela, haga pasar además las llamadas al modelo por el proxy LLM de la pasarela (`base_url` / `baseURL` = `https://gateway.example.com/openai/v1`, el token de pasarela como clave de API). Mantenga las claves de los proveedores fuera de la máquina de la aplicación y bloquee el acceso directo a los proveedores, como se describe en la sección [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la pasarela: una aplicación que se salte el exportador, o que llame directamente a un proveedor, sigue siendo visible.

## Comportamiento ante fallos

Los spans salen de un procesador por lotes, en segundo plano. Una pasarela caída, lenta o que rechaza el token nunca rompe ni bloquea al agente: el procesador descarta spans cuando su cola está llena y el exportador desiste tras su tiempo de espera. Las pruebas cronometran ambos lenguajes frente a una pasarela lenta, con errores, que rechaza el token o inalcanzable, y comprueban que el agente no se ralentiza.

Strands para Python anterior a 1.36 vacía el exportador en el hilo del agente tras cada span: con esas versiones, una pasarela lenta ralentiza al agente. Actualice a la 1.36 o posterior.

## Límites

- Los spans llegan cuando terminan; la aplicación puede omitir algunos. El muestreo da pruebas incompletas: mantenga el muestreador por defecto, que lo conserva todo.
- Sin identificador de respuesta ni modelo de respuesta: `response_id` no aparece y `model` es el modelo solicitado.
- Una llamada a herramienta fallida, con las convenciones recientes, no tiene resultado (Strands registra el fallo en el estado del span): su `mcp.result` lleva `error` y `result_missing: true`. Una llamada al modelo fallida no tiene respuesta: `body_missing: true` en su `llm.response`.
- Sin `trace_attributes`, las llamadas exportadas antes que su span de ejecución se nombran según `service.name` (véase más arriba).
