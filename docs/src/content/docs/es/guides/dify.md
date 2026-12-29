---
title: Dify
description: Registrar cada llamada a un modelo y cada llamada a una herramienta MCP de sus aplicaciones Dify haciendo pasar el proveedor de modelos y los servidores MCP de Dify por undenia-gateway, con trazas de las aplicaciones como opción.
---

[Dify](https://github.com/langgenius/dify) llama a endpoints de modelos compatibles con OpenAI y a servidores MCP. Haga pasar ambos por [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada a un modelo de sus agentes, chatflows y workflows se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`, observados y firmados por la pasarela. Como opción, el proveedor de trazas OpenTelemetry integrado en Dify también envía las trazas de cada aplicación a la pasarela, como eventos declarados que nombran la aplicación. No se instala nada en Dify, y solo se encadenan los hashes de los prompts, las respuestas, los argumentos y los resultados de las herramientas.

Probado con Dify 1.10.0 (versión mínima compatible), 1.21.0 y la última versión cada semana. Las trazas de las aplicaciones requieren Dify 1.20.0 o posterior.

## Instalación

La configuración está en [`integrations/dify`](https://github.com/undenia/undenia/tree/main/integrations/dify). Con el despliegue Docker Compose que ofrece Dify, genere las claves de la pasarela y un token para el espacio de trabajo de Dify (solo la pasarela ve su clave del proveedor):

```bash
cd integrations/dify/examples/compose
export OPENAI_API_KEY=...
./setup.sh            # escribe undenia.env y dify-token.env: no los suba nunca al repositorio
```

Declare sus servidores MCP en `mcp.servers` de `gateway.yaml`. Después añada la pasarela al despliegue de Dify, en el archivo `docker/.env` de Dify:

```bash
UNDENIA_DIR=/ruta/a/undenia/integrations/dify/examples/compose
COMPOSE_FILE=docker-compose.yaml:/ruta/a/undenia/integrations/dify/examples/compose/docker-compose.undenia.yaml
```

y arranque Dify como siempre con `docker compose up -d`. El archivo adicional añade el servicio `undenia-gateway` a la red de Dify y permite que el proxy SSRF de Dify lo alcance.

Por último, conecte el espacio de trabajo a la pasarela con `configure_dify.py` (solo la biblioteca estándar de Python):

```bash
set -a; . ./dify-token.env; set +a          # UNDENIA_TOKEN
export DIFY_URL=http://localhost DIFY_EMAIL=admin@example.com
read -rs DIFY_PASSWORD && export DIFY_PASSWORD
python3 ../../configure_dify.py model --model gpt-4o-mini --set-default
python3 ../../configure_dify.py mcp --server notes
python3 ../../configure_dify.py check
```

`model` instala el proveedor de modelos OpenAI-API-compatible desde el Marketplace de Dify si falta y añade el modelo con la pasarela como endpoint y el token de la pasarela como clave de API. `mcp` añade un servidor MCP a través del proxy `/mcp/<nombre>` de la pasarela, con el token en sus cabeceras. `check` termina con el código 1 y lista los modelos y servidores MCP que llaman a algo distinto de la pasarela. Volver a ejecutar un comando actualiza lo que escribió: así también se renueva el token (un token dura como máximo 30 días).

## Configuración manual

| Ajuste de Dify | Valor |
| --- | --- |
| Configuración → Proveedor de modelos → OpenAI-API-compatible → Añadir modelo | Clave de API: el token de la pasarela; URL del endpoint: `http://undenia-gateway:8787/openai/v1`; Llamada a funciones: Tool Call; Llamada a funciones en streaming: compatible |
| Herramientas → MCP → Añadir servidor MCP (HTTP) | URL del servidor: `http://undenia-gateway:8787/mcp/<nombre>`; cabeceras: `Authorization` = `Bearer <token de la pasarela>` |
| Una aplicación → Monitorización → Trazas → OpenTelemetry (opcional) | Endpoint: `http://undenia-gateway:8787/v1/otlp/traces`; cabeceras: `{"Authorization": "Bearer <token>"}`; nombre del servicio: el nombre de la aplicación en las evidencias |

Fuera de Docker Compose, ejecute la pasarela donde la API, el worker y el daemon de plugins de Dify puedan alcanzarla, use su dirección en lugar de `http://undenia-gateway:8787` y permita su host en el proxy SSRF de Dify (`SSRF_PROXY_ALLOW_PRIVATE_DOMAINS`, Dify 1.15 o posterior).

## Trazas de las aplicaciones

```bash
./token.sh dify-app-support "Dify: agente de soporte" > app-token.env
set -a; . ./app-token.env; set +a
python3 ../../configure_dify.py trace --app <id de la aplicación> --service-name agente-soporte
```

Las llamadas a modelos y herramientas de la aplicación, tal como Dify las vio, se convierten en eventos `llm.*` y `mcp.*` con `data.source = "declared"`, atribuidos al token y con la aplicación en `declared_agent_id`. También cubren lo que nunca pasa por la pasarela: las herramientas integradas y de plugins de Dify. `trace` activa la opción de contenido de Dify para que la pasarela pueda calcular el hash de los prompts y las salidas; `--no-content` deja el contenido en Dify.

## Qué se registra

| Dify hace | Evento |
| --- | --- |
| una llamada a un modelo, en streaming o no | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens), observados |
| una llamada a un modelo rechazada por el proveedor | `llm.response` con su código HTTP |
| una llamada a una herramienta MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`), observados |
| una llamada denegada por la política de la pasarela | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| con trazas: un span LLM | `llm.request`, `llm.response`, declarados, `declared_agent_id` = la aplicación |
| con trazas: un span de herramienta (MCP, integrada, plugin, nodo de herramienta) | `mcp.call`, `mcp.result` (`server: <aplicación>:local`), declarados |

Los eventos observados se atribuyen al token del espacio de trabajo: Dify guarda las credenciales de modelos y los servidores MCP por espacio de trabajo. Las trazas distinguen las aplicaciones.

## El modelo de confianza, en pocas palabras

Las llamadas a modelos y MCP se registran porque pasan por la pasarela, que firma lo que vio: Dify no puede alterarlas ni omitirlas mientras use la pasarela. Las trazas son lo que Dify dice que hizo: la pasarela las firma y las encadena bajo el token de la aplicación, pero Dify podría omitir algunas. Si la pasarela está caída, las llamadas a modelos y MCP fallan en Dify en lugar de hacerse sin registro; las trazas se envían después de cada ejecución, desde el worker de Dify, y nunca ralentizan ni rompen una aplicación.

## Evitar que se eluda la pasarela

Un administrador de Dify puede añadir un proveedor de modelos o un servidor MCP que no use la pasarela. `configure_dify.py check` los lista, incluidos los proveedores que usan las credenciales alojadas por Dify. Mantenga las claves de los proveedores fuera de Dify y bloquee el acceso directo a los proveedores, como se describe en la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela.

## Limitaciones

- Los eventos observados no distinguen las aplicaciones de un mismo espacio de trabajo: active las trazas o use un espacio de trabajo por equipo.
- Las llamadas a herramientas declaradas nombran la herramienta, pero no su servidor MCP.
- Las herramientas integradas y de plugins de Dify, los nodos de código y de petición HTTP y la búsqueda en bases de conocimiento no pasan por la pasarela: solo las trazas los registran.
- Dify 1.10 a 1.19 no tienen proveedor de trazas OpenTelemetry.
- Dify guarda los prompts y las respuestas en claro en sus propios registros y en su base de datos.
