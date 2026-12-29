---
title: Langflow
description: Registrar cada llamada a un modelo, cada llamada a una herramienta MCP y cada llamada a una herramienta integrada de sus flujos de Langflow, apuntando el proveedor, los servidores MCP y el trazador de Langflow a undenia-gateway.
---

[Langflow](https://www.langflow.org) permite construir agentes y flujos de forma visual. Apunte a `undenia-gateway` tres elementos que Langflow ya tiene, y cada ejecución queda registrada como una prueba a prueba de manipulaciones:

| En Langflow | Apunta a | Se registra como |
| --- | --- | --- |
| El proveedor OpenAI (Agent, Language Model y los demás componentes que eligen un modelo de la lista de proveedores) | el proxy LLM de la pasarela | `llm.request` + `llm.response`, **observados**: firmados por la pasarela, que vio la llamada |
| Los servidores MCP (componente MCP Tools, herramientas MCP de los agentes) | el proxy MCP de la pasarela | `mcp.call` + `mcp.result`, **observados**, con la política de herramientas de la pasarela (permitir, denegar, aprobación) |
| El trazador Arize Phoenix integrado | el [receptor OpenTelemetry](/es/guides/otel/) de la pasarela | eventos `llm.*` y `mcp.*`, **declarados**: las herramientas integradas de Langflow (calculadora, URL, petición API...), los componentes personalizados usados como herramientas, y cada llamada a un modelo tal como Langflow la vio |

Nada que instalar del lado de Undenia aparte de la pasarela: ningún paquete, unas pocas variables de entorno y un ajuste por servidor MCP.

Probado con Langflow 1.13.3 y 1.14.1 (versiones compatibles: 1.13.3 y posteriores, anteriores a 2), sin interfaz y a través de la API.

## Configuración

Emita un token de la pasarela para el despliegue de Langflow (`undenia-gateway token --agent langflow-contabilidad --ttl 86400 ...`) e inicie Langflow con este entorno (`langflow run --env-file langflow.env`, `env_file:` en Docker Compose, o un Secret de Kubernetes):

```bash
# Llamadas a modelos a través del proxy LLM.
OPENAI_API_KEY=<token de la pasarela>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS=gateway.example.com

# Trazador Phoenix de Langflow hacia el receptor.
PHOENIX_COLLECTOR_ENDPOINT=https://gateway.example.com/v1/otlp/traces#
PHOENIX_API_KEY=<token de la pasarela>
ARIZE_PHOENIX_BATCH=true
OTEL_SERVICE_NAME=langflow-contabilidad
```

- Langflow copia `OPENAI_API_KEY` en una variable global al arrancar; `OPENAI_BASE_URL` dirige el proveedor OpenAI a la pasarela. Langflow se niega a enviar una clave tomada de su propio entorno a un host distinto de `api.openai.com`, salvo que ese host figure en `LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS` (escriba `http://host` para un host al que se accede por HTTP sin cifrar).
- Si la pasarela tiene una dirección privada (RFC 1918, bucle local), añádala también a `LANGFLOW_SSRF_ALLOWED_HOSTS`: por defecto, Langflow bloquea las URL de proveedores y de servidores MCP en redes internas.
- El `#` final de `PHOENIX_COLLECTOR_ENDPOINT` es importante: el trazador añade `/v1/traces` a la dirección, y el `#` lo convierte en un fragmento de URL, que nunca se envía; así los spans llegan a `/v1/otlp/traces`.
- `ARIZE_PHOENIX_BATCH=true` es obligatorio. Sin él, el trazador envía cada span en el camino del flujo, una petición por span: una pasarela lenta ralentiza entonces cada ejecución, y un Langflow con mucha carga alcanza el límite de peticiones por token de la pasarela.
- `OTEL_SERVICE_NAME` da nombre al despliegue en los eventos (`via`, `server = <nombre>:local`).

Después registre cada servidor MCP con la URL de la pasarela, una sola vez, en **Settings → MCP Servers**: URL `https://gateway.example.com/mcp/<nombre>`, cabecera `Authorization: Bearer <token de la pasarela>`. El servidor debe estar declarado en `mcp.servers` de la pasarela. Lo mismo con un script, mediante la API de Langflow:

```bash
export LANGFLOW_API_KEY=...      # Settings → Langflow API Keys
export UNDENIA_TOKEN=...         # el token de la pasarela
python configure.py --langflow http://127.0.0.1:7860 --gateway https://gateway.example.com --mcp github
```

[`configure.py`](https://github.com/undenia/undenia/blob/main/integrations/langflow/examples/configure.py) (solo biblioteca estándar) también puede guardar la pasarela como proveedor OpenAI con `--openai`, en lugar del entorno. Langflow comprueba una clave de proveedor nueva con una pequeña llamada a un modelo (prompt `test`) a la dirección base del proveedor: el script guarda primero la dirección base, y la pasarela registra esa llamada como cualquier otra. El entorno de ejemplo es [`langflow.env`](https://github.com/undenia/undenia/blob/main/integrations/langflow/examples/langflow.env).

Los flujos no cambian. Los componentes que eligen un modelo de la lista de proveedores de Langflow pasan por la pasarela en cuanto el proveedor apunta a ella; el componente OpenAI tiene su propio campo «OpenAI API Base» para lo mismo.

## Qué se registra

| Origen | Eventos de Undenia | Notas |
| --- | --- | --- |
| llamada a un modelo, por el proxy LLM | `llm.request` + `llm.response` | observados: modelo, estado, tokens, `body_sha256` de los bytes enviados y recibidos, llamadas en streaming incluidas; una llamada fallida conserva el estado del proveedor (400, 429...) |
| llamada a una herramienta MCP, por el proxy MCP | `mcp.call` + `mcp.result` | observados: servidor, herramienta, `args_sha256`, `result_sha256`, `status` (`ok`, `tool_error`, `blocked`...) y la decisión de la política |
| span de llamada a un modelo (`ChatOpenAI`, `Language Model`) | `llm.request` + `llm.response` | declarados: `provider`, `model`, `tokens_in`, `tokens_out`, `finish_reasons`, hashes de los mensajes y de la respuesta |
| span de llamada a una herramienta (herramientas integradas, componentes personalizados, herramientas MCP) | `mcp.call` + `mcp.result` | declarados: `tool`, `server` = `<OTEL_SERVICE_NAME>:local`, `call_id` (el identificador del span), `args_sha256`, `result_sha256` |
| llamada a un modelo o a una herramienta fallida | `error` | el tipo de excepción (`ValueError`...) y `error_message_sha256`; el mensaje en sí no se registra |
| ejecuciones de componentes, span de la ejecución | ninguno | contexto |

Cada evento se atribuye al agente del token de la pasarela. Las llamadas a herramientas MCP aparecen dos veces, observadas por el proxy y declaradas por el trazador, lo que permite comparar lo que Langflow informó con lo que realmente ocurrió.

## Captura del contenido

Los proxies calculan el hash de lo que pasa por ellos, y solo guardan los cuerpos según los ajustes `recording` de la pasarela (cifrados, con datos sensibles ocultados). El trazador pone los prompts, las respuestas, los argumentos y los resultados de las herramientas en sus spans, en claro, enviados por TLS a la pasarela, que solo conserva los hashes SHA-256 y descarta el resto al recibirlos. Langflow enmascara los campos con nombres como `api_key` o `password` en las entradas de los componentes antes de que lleguen al trazador. Si el contenido nunca debe llegar al receptor de la pasarela, configure `otlp.content: reject` en la pasarela: los spans del trazador se rechazan entonces, y los eventos observados de los proxies se mantienen.

## Identidad del agente

El token de la pasarela es la identidad: un token por despliegue de Langflow, o por equipo. El nombre del flujo solo figura en el span de la ejecución, que el receptor no lee, así que los eventos declarados llevan el nombre del servicio como `declared_agent_id`. Para tener una identidad por flujo, dé a cada equipo o flujo su propio usuario de Langflow, con su propio token de la pasarela en sus variables globales y en sus ajustes de servidores MCP.

## Comportamiento ante fallos

- **Proxies**: la pasarela está en el camino de las llamadas. Si está caída, las llamadas a modelos y MCP fallan, igual que si el proveedor estuviera caído; si un evento no puede registrarse, la llamada se rechaza (fallo cerrado).
- **Trazador**: con `ARIZE_PHOENIX_BATCH=true`, los spans salen desde un hilo en segundo plano. Una pasarela lenta, que rechaza el token (401), limita (429), falla (500, 503) o es inalcanzable nunca rompe ni ralentiza una ejecución; las pruebas lo cronometran contra un Langflow real. Los spans aún en cola cuando Langflow se detiene (hasta 5 segundos) se pierden.

## Límites

- Cada ejecución de un componente Language Model aparece también como una llamada a un modelo declarada con `model = unknown` (el span propio de Langflow para el componente, junto a la llamada al modelo en sí). Reconocible e inofensivo; está prevista una corrección del receptor.
- Los eventos declarados llevan el nombre de `OTEL_SERVICE_NAME`, no el del flujo.
- La parte del trazador requiere Langflow 1.13.3 o posterior: las versiones anteriores mezclan los spans de flujos que se ejecutan a la vez. Los proxies funcionan con cualquier versión.
- La exportación OpenTelemetry propia de Langflow (`OTEL_EXPORTER_OTLP_*`) solo lleva telemetría de la aplicación (peticiones, tiempos de ejecución), nunca prompts ni llamadas a herramientas: no sustituye al trazador.
- El trazador de Traceloop, también integrado en Langflow, llega igualmente al receptor, pero Langflow envía sus spans sin agruparlos, en el camino del flujo: use el trazador Phoenix.
