---
title: SDK
description: Declarar lo que hace tu agente y verificar registros de evidencia desde Python o TypeScript.
sidebar:
  order: 2
---

Los SDK de Python y TypeScript sirven para dos cosas.

## Declarar lo que hace el agente

El sensor ve procesos, archivos y conexiones de red. Los SDK permiten que el propio código del agente añada lo que solo él sabe: qué modelo llamó, qué herramienta MCP usó, qué persona aprobó una acción. Estos eventos *declarados* se envían al sensor local (socket Unix o named pipe) o a la pasarela (HTTPS), que los encadenan y los firman. Siempre se contrastan con lo que observó el sensor; nunca se dan por buenos por sí solos.

Los prompts, los cuerpos de petición y de respuesta, los argumentos y los resultados de herramientas nunca salen del proceso: solo se envía su SHA-256, como exige el formato de evidencia.

```python
from undenia import Client, trace_tool

client = Client(agent_id="support-bot")

@trace_tool(client, server="filesystem")
def read_file(path: str) -> str:
    ...
```

```ts
import { createClient, traceTool } from "@undenia/sdk/node";

const client = createClient({ agentId: "support-bot" });
const readFile = traceTool(client, { server: "filesystem" }, (args: { path: string }) => fs.readFileSync(args.path, "utf8"));
```

## Modos estrictos: esperar la evidencia

`emit()` (Python y TypeScript) nunca espera: los eventos se encolan y se envían en segundo plano, así que el agente nunca se ralentiza. Algunos conectores ofrecen en su lugar un modo estricto, en el que una llamada a una herramienta (o a un modelo) solo se ejecuta cuando su evidencia ha sido aceptada. Usan `send_now()` en Python y `sendNow()` en TypeScript, que siguen el mismo contrato:

- el mismo sobre y el mismo hash que `emit()`, enviados de inmediato, fuera de la cola;
- un solo intento, sin reintentos silenciosos;
- éxito solo si el sensor aceptó el evento en su socket o pipe, o si la pasarela respondió 2xx;
- si no, un fallo dentro del plazo (2 segundos por defecto en TypeScript; el plazo del transporte en Python), y quien llama no ejecuta la acción.

```python
if not client.send_now("mcp.call", {"server": "billing:local", "tool": "refund", "call_id": call_id, "args": args}):
    raise RuntimeError("bloqueado: no se pudo registrar la evidencia")
```

```ts
// Rechaza con un TransportError si el evento no se acepta en 2 s.
await client.sendNow("mcp.call", { server: "billing:local", tool: "refund", call_id: callId, args }, { timeoutMs: 2000 });
```

Python devuelve `False` si falla; TypeScript rechaza la promesa. El modo estricto convierte a Undenia en una dependencia de las acciones del agente, por eso está desactivado por defecto en todos los conectores.

## Verificar una exportación sin nuestro verificador

Ambos SDK incluyen un verificador completo, escrito de forma independiente del de Rust, que da la misma respuesta sobre la misma exportación: `intact` (código de salida 0), `incomplete` (1), `tampered` (2) o error de entrada (3). Así, un auditor puede contrastar una implementación con otra.

```bash
pip install undenia
undenia-verify-py export.jsonl --keys keys.json

npx @undenia/sdk export.jsonl --keys keys.json   # undenia-verify-js
```

El verificador de TypeScript también funciona en el navegador: la exportación se comprueba localmente y nunca se sube.

Consulta los README del [SDK de Python](https://github.com/undenia/undenia/tree/main/sdks/python) y del [SDK de TypeScript](https://github.com/undenia/undenia/tree/main/sdks/typescript) para ver la API completa.
