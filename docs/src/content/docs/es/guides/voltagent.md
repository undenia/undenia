---
title: VoltAgent
description: Registrar cada llamada a un modelo y a una herramienta de los agentes VoltAgent enviando sus spans OpenTelemetry a undenia-gateway.
---

[VoltAgent](https://voltagent.dev) llama a sus modelos con el AI SDK, cuya telemetría describe cada llamada a un modelo y a una herramienta con spans OpenTelemetry. Envíe esos spans al [receptor OpenTelemetry](/es/guides/otel/) de `undenia-gateway`: cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un `mcp.call` y un `mcp.result`, encadenados y firmados por el gateway. Los prompts, las respuestas, los argumentos y los resultados de las herramientas se reducen a hashes SHA-256 al llegar al gateway.

No hay ningún paquete de Undenia que instalar: basta con copiar un archivo. Probado con `@voltagent/core` 2.0.0 y 2.11.1.

## Configuración

Cree un token de gateway para la aplicación (`undenia-gateway token --agent <id>`) y luego:

```bash
npm install @opentelemetry/exporter-trace-otlp-proto @opentelemetry/resources @opentelemetry/sdk-trace-base
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<token del gateway>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_SERVICE_NAME=invoice-app   # nombra la aplicación
```

Copie [`undenia.ts`](https://github.com/undenia/undenia/blob/main/integrations/voltagent/typescript/examples/undenia.ts) en su proyecto y cree sus agentes con `RecordedAgent` en lugar de `Agent`. Las opciones son las mismas:

```ts
import { flush, RecordedAgent } from './undenia.ts'

const agent = new RecordedAgent({
  name: 'invoice_agent',
  instructions: 'Answer tersely.',
  model: openai('gpt-4.1-mini'),
  tools: [lookupInvoice],
})
```

Haga lo mismo con los subagentes. En un script, llame a `await flush()` antes de que termine el proceso: envía los spans que siguen en la cola. Hay un ejemplo completo en [`invoice-agent.ts`](https://github.com/undenia/undenia/blob/main/integrations/voltagent/typescript/examples/invoice-agent.ts).

La observabilidad propia de VoltAgent (consola, VoltOps) no cambia.

## Qué se registra

| Span del AI SDK | Eventos de Undenia |
| --- | --- |
| llamada a un modelo, en streaming o no | `llm.request` + `llm.response`: modelo, proveedor, número de tokens, hashes de la petición y de la respuesta |
| llamada a una herramienta | `mcp.call` + `mcp.result` en el servidor `<nombre del servicio>:local`: herramienta, identificador de la llamada, hashes de los argumentos y del resultado |
| llamada fallida a un modelo o a una herramienta | lo mismo, con `error`, nunca el mensaje en claro |
| ejecución de un agente | ninguno: contexto |

Cuando un supervisor delega en un subagente, la llamada a la herramienta se llama `delegate_task`, y las llamadas del subagente se registran con su nombre.

## Qué agente se registra

El gateway atribuye cada evento a su token. El `name` del agente se conserva en `declared_agent_id`.

## Contenido

Los spans llevan los prompts y las respuestas en claro, sobre TLS, hasta el gateway, que los reduce a hashes y descarta el texto. Use `https` y ponga el token en la cabecera, nunca en la URL. Si el contenido no debe salir del proceso, añada `recordInputs: false` y `recordOutputs: false` junto a `isEnabled` en `undenia.ts`: las llamadas se siguen registrando, pero sin hash de su contenido.

## Interrupciones de Undenia

Los spans salen en segundo plano. Un gateway lento, caído o que rechaza el token no ralentiza ni interrumpe a los agentes: se descartan spans cuando la cola está llena.

## Límites

- Un agente creado con `Agent` no se registra, y nada le avisa.
- La aplicación declara sus propias llamadas y podría omitir algunas. Para registrar lo que realmente salió hacia el proveedor, haga pasar también las llamadas al modelo por el gateway (`baseURL` = `https://gateway.example.com/openai/v1`) e [impida que se eluda](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- El AI SDK califica esta telemetría de experimental. Una prueba semanal comprueba la última versión de VoltAgent.
- Una llamada fallida a una herramienta no lleva el tipo de la excepción.
