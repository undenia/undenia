---
title: Google ADK
description: Registrar cada llamada a un modelo y cada llamada a una herramienta de los agentes creados con el Agent Development Kit (ADK) de Google, con un solo plugin en la aplicación.
---

El conector Google ADK es un plugin para el [Agent Development Kit](https://github.com/google/adk-python) de Google (`google-adk-undenia`). Registrado una sola vez en su aplicación, ve cada llamada a un modelo y cada llamada a una herramienta de cada agente, subagente y herramienta. Cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta en un evento `mcp.call` y un evento `mcp.result`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de su aplicación hashes de los prompts, las respuestas, los argumentos y los resultados de las herramientas.

## Instalación

```bash
pip install google-adk-undenia      # Python 3.10+, google-adk 1.9+ (1.x y 2.x)
```

## Configuración

Añada el plugin a su aplicación, el primero de la lista:

```python
from google.adk.apps import App
from google_adk_undenia import UndeniaPlugin

app = App(name="support", root_agent=root_agent, plugins=[UndeniaPlugin()])
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token del gateway>
```

Con versiones de ADK anteriores a la 1.14, páselo al runner: `Runner(..., plugins=[UndeniaPlugin()])`. Con `adk web` o `adk api_server` no hace falta código:

```bash
adk web --extra_plugins google_adk_undenia.UndeniaPlugin
```

Coloque el plugin el primero: ADK se detiene en el primer plugin que responde a un callback, y este nunca responde (salvo para rechazar una llamada en modo estricto), así que los plugins siguientes siguen viendo todas las llamadas.

## Qué se registra

| En ADK | En Undenia |
| --- | --- |
| Una llamada a un modelo (Gemini, Vertex AI, modelos LiteLLM y Claude) | `llm.request` + `llm.response`: proveedor, modelo, número de tokens, motivo de finalización, hashes de la petición y de la respuesta final. Una respuesta en streaming se registra una sola vez, con su número de fragmentos |
| Una llamada a un modelo fallida | `llm.response` con `error`: la clase de la excepción, su código y su estado de API (`INVALID_ARGUMENT`…), nunca el mensaje |
| Una herramienta de función, un agente usado como herramienta, una herramienta OpenAPI | `mcp.call` + `mcp.result` en el servidor `google-adk:local`, con la clase de herramienta de ADK y los hashes de los argumentos y del resultado |
| Una herramienta MCP | lo mismo, en el servidor `mcp:<host>` o `mcp:stdio:<comando>` |
| Una llamada a una herramienta fallida o cancelada | `mcp.result` con `status` `error` o `cancelled` y la clase de la excepción |

Cada evento lleva también el nombre de la aplicación ADK, el nombre del agente, el identificador de invocación y el SHA-256 del identificador de sesión y del de usuario. Los identificadores en sí nunca salen: las aplicaciones suelen poner ahí una dirección de correo o un número de teléfono.

## Qué agente se registra

El gateway o el sensor atribuye cada evento al proceso de su aplicación o a su token de gateway. El conector registra el agente de ADK que hizo la llamada en `declared_agent_id`, con la forma `<nombre de la aplicación>/<nombre del agente>` (por ejemplo `support/root_agent`). Cambie el patrón con `UNDENIA_GOOGLE_ADK_AGENT_FORMAT` (variables `{app}` y `{agent}`) o fije un único identificador con `UNDENIA_GOOGLE_ADK_AGENT_ID`.

## Fallos de Undenia

Un fallo de Undenia nunca bloquea ni ralentiza sus agentes. Los eventos pasan por una cola acotada y se envían en segundo plano; el plugin nunca modifica una petición, una respuesta ni el resultado de una herramienta. Los eventos que no se han podido enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

## Modo estricto

Cuando una llamada no debe producirse sin evidencia, active el modo estricto:

```bash
export UNDENIA_GOOGLE_ADK_STRICT=all        # o tools, o models
export UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT=2  # segundos
```

Cada llamada a una herramienta (`tools`) o a un modelo (`models`) se declara entonces antes de ejecutarse. Si Undenia no acepta la declaración a tiempo, la llamada no se produce: el modelo recibe un error como resultado de la herramienta, o el turno del agente termina con el código de error `UNDENIA_NOT_RECORDED` y nada llega al proveedor. El modo por defecto nunca bloquea.

## La configuración más sólida

El conector convierte su aplicación en un testigo. Quien la controle podría omitir llamadas. Para que las llamadas a modelos se registren con independencia de la aplicación, haga pasar los modelos LiteLLM (`LiteLlm(model="openai/...")`, `"anthropic/..."`) por `undenia-gateway`: registra cada llamada que reenvía, firmada con su propia clave, y el conector añade qué agente y qué herramientas intervinieron. La prueba de extremo a extremo del repositorio ejecuta ADK con el plugin frente al gateway y comprueba la exportación con los dos verificadores.

## Límites

- `undenia-gateway` todavía no hace de proxy de la API de Gemini: las llamadas a Gemini solo las registra el plugin.
- Las herramientas que Gemini ejecuta en los servidores de Google (anclaje con Google Search, ejecución de código) nunca llegan al plugin: solo las cubre el hash de la respuesta del modelo.
- Las sesiones en vivo (`run_live`, streaming bidireccional) se registran, pero aún no están cubiertas por las pruebas.
- Un plugin colocado antes de este que responde a un callback (una caché, una barrera de protección) le oculta esa llamada.
