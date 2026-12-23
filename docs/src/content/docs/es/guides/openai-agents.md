---
title: OpenAI Agents SDK
description: Registrar cada llamada a un modelo, a una herramienta o a una herramienta MCP, cada traspaso y cada barrera de protección de los agentes creados con el OpenAI Agents SDK, en Python o en JavaScript.
---

El conector OpenAI Agents SDK es un procesador de trazas para el [OpenAI Agents SDK](https://github.com/openai/openai-agents-python), en Python (`openai-agents-undenia`) y en JavaScript/TypeScript (`@undenia/openai-agents`). Cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta o a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`. Los traspasos (handoffs) y las barreras de protección (guardrails) se anotan en los eventos siguientes, y una barrera que detiene una ejecución se registra como una aprobación denegada. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de su aplicación hashes de los prompts, las respuestas, los argumentos y los resultados de las herramientas.

## Instalación

```bash
pip install openai-agents-undenia       # Python 3.11+, openai-agents 0.17+
npm install @undenia/openai-agents      # Node.js 22+, @openai/agents 0.20+
```

## Python

```python
from agents import add_trace_processor
from openai_agents_undenia import UndeniaTracingProcessor

add_trace_processor(UndeniaTracingProcessor())
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token de la pasarela>
```

`openai_agents_undenia.install(exclusive=True)` hace lo mismo a partir de las variables de entorno y sustituye la exportación por defecto del SDK al panel de trazas de OpenAI.

## JavaScript y TypeScript

```ts
import { addTraceProcessor } from "@openai/agents";
import { UndeniaTracingProcessor } from "@undenia/openai-agents";

addTraceProcessor(new UndeniaTracingProcessor());
```

El SDK de JavaScript desactiva las trazas cuando `NODE_ENV` vale `test`. Llame a `setTracingDisabled(false)` si quiere evidencias de sus ejecuciones de prueba.

## Qué se registra

| En el Agents SDK | En Undenia |
| --- | --- |
| Una llamada a un modelo (API Responses, Chat Completions, modelos de LiteLLM, transcripción, síntesis de voz) | `llm.request` + `llm.response`: modelo, proveedor, número de tokens, hashes de la entrada y de la respuesta |
| Una herramienta de función | `mcp.call` + `mcp.result` en el servidor `openai-agents:local`, hashes de los argumentos y del resultado |
| Una herramienta MCP, la lista de herramientas de un servidor MCP | `mcp.call` + `mcp.result` con el nombre del servidor MCP |
| Un traspaso | `handoff_from` y `handoff_to` en la primera llamada del agente que toma el relevo |
| Una barrera de protección | su nombre en `guardrails` en los eventos siguientes; si se dispara, además un `approval.decided` con la decisión `denied` |
| Un fallo | `error` en el segundo evento: la etiqueta de error del SDK (`Error getting response`, `Error running tool`…) o simplemente `error`, nunca el mensaje |

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de su aplicación o a su token de pasarela. El conector registra el agente que originó la llamada en `declared_agent_id`: el nombre del agente que la contiene (`Agent(name=...)`), si no el nombre del flujo de trabajo (workflow), si no `openai-agents`.

## Datos sensibles desactivados

Con `trace_include_sensitive_data=False` (`traceIncludeSensitiveData: false` en JavaScript), el Agents SDK nunca entrega prompts, respuestas ni datos de herramientas a los procesadores. El conector registra igualmente cada llamada, su modelo, sus tokens y su resultado, con `content_withheld: true` y el hash de un contenido vacío, de modo que quien lea sabe que el contenido no se trazó a propósito.

## Fallos de Undenia

Por defecto, un fallo de Undenia nunca bloquea ni ralentiza sus agentes. Los eventos pasan por una cola acotada y se envían en segundo plano. Los que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

## Modo estricto

El modo estricto rechaza una llamada a un modelo o a una herramienta cuando Undenia no puede registrarla, en lugar de dejar que se ejecute sin pruebas. En Python, actívelo con `UNDENIA_OPENAI_AGENTS_STRICT=true` (o `install(strict=True)`) y pase los hooks del conector a cada ejecución:

```python
processor = openai_agents_undenia.install()  # estricto si UNDENIA_OPENAI_AGENTS_STRICT=true
result = await Runner.run(agent, "...", hooks=processor.run_hooks())
```

Antes de cada llamada a un modelo y de cada llamada a una herramienta, los hooks declaran la petición a Undenia y esperan a que la acepte, como máximo `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` segundos (2 por defecto). Si Undenia no la acepta, la ejecución se detiene con `UndeniaStrictModeError` y la llamada nunca se realiza. Cada llamada se sigue registrando una sola vez: la petición antes de la llamada y la respuesta cuando termina su span. Si tiene sus propios hooks, páselos así: `processor.run_hooks(mis_hooks)`. Sin modo estricto, los hooks solo dejan pasar las llamadas, así que puede pasarlos siempre. Los agentes usados como herramientas quedan cubiertos si pasa los hooks a `as_tool(..., hooks=...)`.

En JavaScript, actívelo de la misma forma (`UNDENIA_OPENAI_AGENTS_STRICT=true` o `strict: true`) y envuelva los modelos de sus agentes, ya que el SDK de JavaScript no espera a sus hooks de ejecución:

```ts
const processor = new UndeniaTracingProcessor(); // estricto si UNDENIA_OPENAI_AGENTS_STRICT=true
setTraceProcessors([processor]);
// Agentes cuyo modelo es un nombre:
const runner = new Runner({ modelProvider: processor.modelProvider(new OpenAIProvider()) });
// Agentes cuyo modelo es un objeto Model:
const agent = new Agent({ name: "Analyst", model: processor.wrapModel(myModel), tools: [lookup] });
```

El envoltorio declara cada petición al modelo antes de enviarla, y cada llamada a herramienta de la respuesta del modelo antes de que el runner la vea. Si Undenia no acepta una declaración en `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` segundos, la ejecución se detiene con `UndeniaStrictModeError`: la petición nunca se envía, o no se ejecuta ninguna de las llamadas a herramientas. Un modelo sin envolver no se controla: el procesador cuenta esas llamadas en `stats.strictUnmatched` e informa de la primera mediante `onError`. Los detalles están en el [README del paquete](https://github.com/undenia/undenia/tree/main/integrations/openai-agents/js#strict-mode).

## Configuración más sólida

El conector convierte su aplicación en un testigo. Alguien que la controle podría omitir llamadas. Para registrar también lo que realmente salió hacia el proveedor, firmado por construcción, haga pasar el cliente OpenAI de los agentes por `undenia-gateway`:

```python
from openai import AsyncOpenAI
from agents import set_default_openai_client

set_default_openai_client(AsyncOpenAI(base_url="https://gateway.example.com/openai/v1", api_key=gateway_token))
```

La pasarela registra cada llamada que reenvía, y el conector añade qué agente, qué herramienta, qué traspaso y qué barrera intervinieron. La prueba de extremo a extremo del repositorio ejecuta exactamente esta configuración y comprueba la exportación con los dos verificadores.

## Límites

- Las herramientas que ejecuta la propia OpenAI (búsqueda web, búsqueda en archivos, intérprete de código) no tienen span de herramienta: solo las cubre el hash de la respuesta del modelo.
- Con los datos sensibles desactivados, los eventos de la API Responses llevan `model: "unknown"`, y en JavaScript ningún número de tokens: el SDK solo los tiene en la respuesta que retiene.
- El conector solo conoce lo que traza el Agents SDK. Una llamada a un modelo hecha fuera del SDK, o con las trazas desactivadas, no se registra.
