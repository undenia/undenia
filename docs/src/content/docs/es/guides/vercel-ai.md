---
title: Vercel AI SDK
description: Registrar cada llamada al modelo y cada ejecución de herramienta de una aplicación Vercel AI SDK, con un middleware o con la telemetría OpenTelemetry del AI SDK.
---

El conector `@undenia/ai-sdk` se conecta al [Vercel AI SDK](https://github.com/vercel/ai) (`ai`). Su middleware de modelo de lenguaje convierte cada llamada al modelo en un evento `llm.request` y un evento `llm.response`, y su envoltorio de herramientas convierte cada ejecución de herramienta en un evento `mcp.call` y un evento `mcp.result`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de tu aplicación hashes de los prompts, de las respuestas y de las entradas y salidas de las herramientas.

## Instalación

```bash
npm install @undenia/ai-sdk
```

AI SDK 5, 6 o 7 (probados: 5.0.0, 6.0.352, 7.1.18, más la última versión cada semana). Node.js 22 o posterior, o un runtime edge (ver más abajo).

## Llamadas al modelo y herramientas

```ts
import { openai } from "@ai-sdk/openai";
import { generateText, stepCountIs, wrapLanguageModel } from "ai";
import { undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";

const model = wrapLanguageModel({
  model: openai("gpt-4o"),
  middleware: undeniaMiddleware({ agentId: "support-bot" }),
});

const { text } = await generateText({
  model,
  tools: withUndenia({ lookupInvoice }, { agentId: "support-bot" }),
  stopWhen: stepCountIs(5),
  prompt,
});
```

`streamText`, `generateObject`, `streamObject` y `ToolLoopAgent` funcionan igual: todos llaman al modelo envuelto. Una respuesta en streaming se registra cuando termina el flujo, con el hash de la respuesta reconstruida, que es el mismo que el de esa misma respuesta generada sin streaming. Para envolver todos los modelos de un proveedor, usa `wrapProvider({ provider, languageModelMiddleware: undeniaMiddleware() })`.

Por defecto, los eventos van al sensor local. Para enviarlos a la pasarela:

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=$(undenia-gateway token --config gateway.yaml --agent web-app-1 --name "Invoice web app" --ttl 28800)
```

`UNDENIA_CA_FILE` indica una autoridad de certificación privada. Para tus propios ajustes, crea un registrador: `const undenia = createUndenia({ endpoint, token, defaultAgentId, onError })`, y después `undenia.middleware()` y `undenia.tools(...)`.

| Evento de Undenia | Cuándo | Qué se registra |
| --- | --- | --- |
| `llm.request` | antes de llamar al modelo | `provider` (`openai.chat`), `model`, `request_id`, `stream`, `body_sha256` de las opciones de la llamada (prompt, herramientas, ajustes) |
| `llm.response` | cuando termina la llamada | `tokens_in`, `tokens_out`, `finish_reason`, `response_id`, `response_model`, `tool_call_ids`, `duration_ms`, `body_sha256` de la respuesta; `error`, `status_code` si falló |
| `mcp.call` | antes de ejecutar una herramienta | `server` (`ai-sdk:local`), `tool`, `call_id` (el identificador de la llamada a la herramienta del AI SDK), `args_sha256` |
| `mcp.result` | cuando la herramienta devuelve un resultado o lanza un error | `result_sha256`, `duration_ms`; `error` si falló |

Los `tool_call_ids` de `llm.response` son los `call_id` de los eventos `mcp.call` que siguen: enlazan la decisión del modelo con la ejecución de la herramienta. Para las herramientas de un cliente MCP, indica el nombre del servidor: `withUndenia(await mcpClient.tools(), { server: "billing-mcp" })`. Las herramientas que ejecuta el propio proveedor (búsqueda web del proveedor) no tienen `execute`: se dejan como están, y sus resultados forman parte del hash de la respuesta.

## Serverless y runtimes edge

En Vercel Edge Functions, en las rutas edge de Next.js y en Cloudflare Workers, el paquete elige por sí solo su versión edge (condiciones de exportación `edge-light` y `workerd`; `@undenia/ai-sdk/edge` de forma explícita). Envía a la pasarela por HTTPS con `fetch`: allí no hay sensor local. Define `UNDENIA_ENDPOINT` y `UNDENIA_TOKEN`, o pasa `endpoint` y `token` a `createUndenia`.

Las plataformas serverless pueden congelar la función en cuanto se envía la respuesta. Vacía la cola antes de responder, o deja que lo haga la plataforma:

```ts
import { after } from "next/server";
import { flushUndenia } from "@undenia/ai-sdk";

after(() => flushUndenia());       // Next.js
ctx.waitUntil(undenia.flush());    // Cloudflare Workers
```

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de la aplicación o a su token de pasarela. El conector registra además el agente que declara, en `declared_agent_id`: primero `providerOptions: { undenia: { agentId } }` de una llamada, después la opción `agentId` de `undeniaMiddleware` / `withUndenia` y, si no, `ai-sdk`.

## OpenTelemetry en lugar del middleware

El AI SDK puede exportar sus propios spans, y `undenia-gateway` los convierte en esos mismos eventos sin ningún paquete de Undenia (ver [OpenTelemetry](/es/guides/otel/)). Con el AI SDK 7:

```ts
import { LegacyOpenTelemetry } from "@ai-sdk/otel";

await generateText({ model, tools, prompt, telemetry: { functionId: "support-bot", integrations: [new LegacyOpenTelemetry({ tracer })] } });
```

con un exportador OTLP/HTTP que apunte a la pasarela:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20$UNDENIA_TOKEN"
```

Con el AI SDK 5 o 6, usa `experimental_telemetry: { isEnabled: true, functionId: "support-bot" }` y un proveedor de trazas registrado. `functionId` pasa a ser el `declared_agent_id`. La diferencia: en este camino el AI SDK pone por defecto los prompts y las respuestas en los spans, así que viajan hasta la pasarela, que los reduce a hash al recibirlos y nunca los guarda. Configura `recordInputs: false` y `recordOutputs: false` para que no salgan de tu proceso (los hashes son entonces de un contenido vacío). El middleware calcula los hashes en tu proceso, funciona con el sensor local y en runtimes edge, y enlaza las llamadas a herramientas con las llamadas al modelo por su identificador.

## Qué sale de tu aplicación

Los nombres del proveedor y del modelo, el identificador de la petición, los recuentos de tokens, el motivo de finalización, el identificador de la respuesta, los nombres de las herramientas y los identificadores de sus llamadas, las duraciones, los nombres de las clases de error y los códigos HTTP, y hashes SHA-256 de las opciones de la llamada, de la respuesta, de las entradas y salidas de las herramientas y de los mensajes de error. Nunca un prompt, un prompt de sistema, una definición de herramienta, una respuesta, una entrada o salida de herramienta, un mensaje de error ni las cabeceras HTTP de la llamada.

## Fallos y modo estricto

Un fallo de Undenia nunca rompe ni ralentiza tu aplicación: los eventos pasan por una cola acotada, los errores se cuentan (`undenia.stats`) y se pasan a `onError`, y los errores del modelo y de las herramientas llegan a tu código sin cambios. Los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`). Está previsto un modo estricto que rechace una llamada que Undenia no haya podido registrar.

## Configuración más sólida

El conector convierte la aplicación en un testigo: alguien que la controle podría quitar el middleware. Para registrar también lo que realmente salió hacia el proveedor del modelo, firmado por construcción, haz que la `baseURL` del proveedor apunte a `undenia-gateway`, con el token de pasarela del agente como clave de API (`createOpenAI({ baseURL: "https://gateway.example.com/openai/v1", apiKey: process.env.UNDENIA_TOKEN })`), y ejecuta el sensor local donde puedas.

## Límites

- El middleware no registra los modelos de imagen, de embeddings, de voz ni de transcripción (solo los modelos de lenguaje).
- No se ve una herramienta ejecutada fuera del AI SDK, ni un modelo llamado sin pasar por el modelo envuelto.
- Con el AI SDK 5 y 6, `streamText` ejecuta las herramientas mientras el flujo del paso sigue abierto: `mcp.call` puede llegar antes que el `llm.response` de ese paso. Enlázalos por `tool_call_ids`, no por el orden.
- Una respuesta en streaming de más de 32 MiB (`maxStreamBytes`) se registra con `response_too_large` en lugar de su hash.
