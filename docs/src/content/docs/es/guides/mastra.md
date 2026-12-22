---
title: Mastra
description: Registrar cada llamada al modelo y cada llamada a herramientas de tus agentes y workflows de Mastra.
---

El paquete `@undenia/mastra` es un exportador de observabilidad para [Mastra](https://mastra.ai). Cada llamada al modelo de un agente se convierte en un evento `llm.request` y un evento `llm.response`; cada llamada a una herramienta (herramienta de Mastra, herramienta MCP, herramienta ejecutada por el proveedor) se convierte en un evento `mcp.call` y un evento `mcp.result`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo los hashes de los prompts, las respuestas, los argumentos y los resultados de las herramientas salen de tu proceso.

## Instalación

```bash
npm install @undenia/mastra @mastra/observability
```

Mastra 1.0 o posterior (`@mastra/core` y `@mastra/observability` 1.x), Node.js 22 o posterior.

```ts
import { Mastra } from "@mastra/core";
import { Observability } from "@mastra/observability";
import { UndeniaExporter } from "@undenia/mastra";

export const mastra = new Mastra({
  agents: { weatherAgent },
  workflows: { weatherWorkflow },
  observability: new Observability({
    configs: {
      undenia: { serviceName: "my-app", exporters: [new UndeniaExporter()] },
    },
  }),
});
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock (por defecto)
export UNDENIA_TOKEN=<token de la pasarela>
```

Puedes mantener tus otros exportadores (Mastra Studio, Langfuse, OpenTelemetry…) en la misma lista `exporters`. En un script de corta duración o en una función serverless, llama a `await mastra.shutdown()` (o `await exporter.flush()`) antes de que termine el proceso, como con cualquier exportador de Mastra.

## Qué se registra

| Mastra | Undenia |
| --- | --- |
| Cada llamada al proveedor del modelo (span `model_inference`; `model_step` en las versiones de Mastra que no lo tienen) | `llm.request` + `llm.response`: proveedor, modelo, número de tokens, motivo de fin, hashes del prompt y de la respuesta |
| Herramienta de Mastra (`createTool`) | `mcp.call` + `mcp.result` con `server: "mastra:local"` |
| Herramienta MCP (`@mastra/mcp`) | `mcp.call` + `mcp.result` con el nombre del servidor MCP |
| Herramienta ejecutada por el proveedor (búsqueda web, ejecución de código) | `mcp.call` + `mcp.result` con `server: "mastra:provider"` |
| Workflow y paso | `workflow` y `step` en los eventos de las llamadas hechas dentro de ellos |

Una llamada fallida se registra con `error` (la clase del error, por ejemplo `AI_APICallError`, nunca su mensaje). Una llamada cuyo contenido ocultaste con `tracingOptions: { hideInput: true, hideOutput: true }` se registra con `content_withheld: true`.

## Llamadas al modelo a través de la pasarela

El exportador registra lo que Mastra vio. Para registrar también lo que realmente salió hacia el proveedor, firmado por la pasarela con su propia clave, apunta el modelo a `undenia-gateway`, con el token de la pasarela como clave de API. Así la clave del proveedor nunca llega a la aplicación.

```ts
new Agent({
  id: "weather-agent",
  name: "Weather Agent",
  instructions: "…",
  model: { id: "openai/gpt-4o-mini", url: "https://gateway.example.com/openai/v1", apiKey: process.env.UNDENIA_TOKEN },
});
```

## Qué agente se registra

La pasarela o el sensor atribuye cada evento a tu proceso o a su token de pasarela. El exportador también registra el agente de Mastra que hizo la llamada (su `id`, y su `name` como nombre visible) en `declared_agent_id`. Una herramienta llamada directamente por un paso de workflow se registra con el id del workflow. Cambia el orden con `agentFrom: ["workflow", "agent"]`, y el valor por defecto con `defaultAgentId` (por defecto `mastra`).

## Fallos

Un fallo de Undenia nunca rompe ni ralentiza Mastra. Mastra no espera a sus exportadores, el exportador captura todos sus errores y los cuenta (`exporter.stats`, y `onError` si pasas uno), y los eventos esperan en una cola acotada. Los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

No hay modo estricto: un exportador recibe los spans durante o después de la llamada, así que no puede rechazar una llamada. Para asegurarte de que cada llamada al modelo queda registrada, haz pasar los modelos por `undenia-gateway` como se muestra arriba.

## Qué sale de tu proceso

El id y el nombre del agente, los ids del workflow y del paso, los nombres de la herramienta y del servidor MCP, los nombres del modelo y del proveedor, los ids de span y de traza, las marcas de tiempo, el número de tokens, el motivo de fin, la clase del error y los hashes SHA-256 del prompt, de la respuesta, de los argumentos y del resultado de la herramienta. Nunca las instrucciones, un prompt, una respuesta, un argumento, un resultado, un mensaje de error, los `metadata` de Mastra ni el contexto de la petición.

## OpenTelemetry en su lugar

El exportador OpenTelemetry de Mastra (`@mastra/otel-exporter`) también puede enviar al [receptor OTLP](/es/guides/otel/) de la pasarela, que reduce el contenido a hashes en cuanto lo recibe. Úsalo si no puedes añadir un paquete a la aplicación. Es preferible el exportador nativo: con OpenTelemetry, los prompts y las respuestas viajan en claro hasta la pasarela (y a través de cualquier collector en el camino), y se pierden el workflow, el paso y el servidor MCP.

## La configuración más sólida

El exportador convierte a Mastra en un testigo: alguien que controle la aplicación podría quitarlo. Haz pasar también las llamadas al modelo por `undenia-gateway`, y ejecuta el sensor local en la máquina, que observa los procesos y los archivos por su cuenta.

## Límites

- El hash del prompt es el del prompt tal como Mastra lo registra en el span (una lista de mensajes donde las llamadas a herramientas anteriores aparecen resumidas), no el del cuerpo HTTP: no coincidirá con el hash que la pasarela registra para la misma llamada.
- Las herramientas que se ejecutan en un cliente de navegador (spans `client_tool_call`) no se registran: su resultado no está en el span.
- Los hashes de un contenido corto o fácil de adivinar (una respuesta sí/no, un número pequeño) se pueden encontrar probando valores.
- Mastra 0.x no está soportado.
