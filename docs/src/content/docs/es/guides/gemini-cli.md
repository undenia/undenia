---
title: Gemini CLI
description: Registrar cada llamada al modelo y cada llamada a herramientas MCP de Gemini CLI haciendo pasar sus llamadas a la API de Gemini y sus servidores MCP por undenia-gateway.
---

[Gemini CLI](https://github.com/google-gemini/gemini-cli) envía sus llamadas al modelo a la API de Gemini, en una dirección que lee de su entorno, y sus llamadas a herramientas a servidores MCP. Haga pasar ambas por [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta MCP en un `mcp.call` y un `mcp.result`, observados y firmados por la pasarela. No se instala nada en Gemini CLI, no hay ninguna clave de Google en el equipo del desarrollador y solo se encadenan los hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

Probado con Gemini CLI 0.70.0 (versión mínima admitida), 0.74.1 y la última versión cada semana.

## Instalación

Necesita un `undenia-gateway` en marcha, con un proveedor genérico para la API de Gemini. La pasarela guarda la clave real de la API de Google y la envía en la cabecera `x-goog-api-key`:

```yaml
upstreams:
  - name: gemini
    kind: generic
    provider: google
    base_url: https://generativelanguage.googleapis.com
    api_key: { env: GEMINI_API_KEY }   # la clave real, solo en la pasarela
    auth_header: x-goog-api-key
```

Emita un token por cada instalación de Gemini CLI:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent gemini-alice-laptop --name "Gemini CLI (alice, portátil)" --ttl 86400
```

Dé a Gemini CLI la dirección de la pasarela y el token a través de su entorno. Gemini CLI no tiene ningún ajuste para la dirección de la API, solo esta variable; envía `GEMINI_API_KEY` en la cabecera `x-goog-api-key`, que la pasarela acepta como token del agente:

```bash
export GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:8787/gemini
export GEMINI_API_KEY=<token de la pasarela>
export UNDENIA_GATEWAY_TOKEN=$GEMINI_API_KEY   # servidores MCP y telemetría
```

Después ejecute el script de configuración de [`integrations/gemini-cli`](https://github.com/undenia/undenia/tree/main/integrations/gemini-cli) (solo biblioteca estándar), con `undenia-gateway` en el `PATH`:

```bash
python3 setup_gemini.py install --gateway http://127.0.0.1:8787 --http github
python3 setup_gemini.py check --gateway http://127.0.0.1:8787
```

`install` modifica `~/.gemini/settings.json` (o el archivo indicado con `--settings`). Elige la autenticación con clave de la API de Gemini, envuelve cada servidor MCP stdio con `undenia-gateway mcp-stdio`, dirige los servidores remotos indicados con `--http` al proxy `/mcp/<nombre>` de la pasarela y les quita la credencial (las entradas vienen de `undenia-gateway mcp-config --client gemini`), activa el ocultamiento de variables de entorno de Gemini CLI para que los comandos que ejecuta no puedan leer el token, y desactiva las estadísticas de uso que Gemini CLI envía a Google y la exportación de prompts en claro. El archivo anterior se conserva y `restore` lo vuelve a poner. `check` lee los ajustes de usuario y de sistema y el entorno, termina con el código 1 y enumera lo que todavía evita la pasarela.

Los servidores MCP stdio solo se inician en una carpeta en la que Gemini CLI confía.

## Configuración a mano

En `~/.gemini/settings.json`:

```json
{
  "security": {
    "auth": { "selectedType": "gemini-api-key" },
    "environmentVariableRedaction": { "enabled": true, "allowed": ["UNDENIA_GATEWAY_TOKEN"] }
  },
  "privacy": { "usageStatisticsEnabled": false },
  "mcpServers": {
    "filesystem": {
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "$UNDENIA_GATEWAY_TOKEN" }
    },
    "github": {
      "httpUrl": "http://127.0.0.1:8787/mcp/github",
      "headers": { "Authorization": "Bearer $UNDENIA_GATEWAY_TOKEN" }
    }
  }
}
```

Gemini CLI sustituye `$VAR` y `${VAR}` por el valor de la variable al cargar sus ajustes, así que el archivo nombra la variable y nunca contiene el token. `undenia-gateway mcp-config --client gemini --server <nombre>` muestra las entradas MCP. La credencial del servidor remoto se queda en la pasarela (`mcp.servers[].bearer`).

## Hacerlo obligatorio

Gemini CLI lee un archivo de ajustes de sistema que prevalece sobre los ajustes del usuario y del proyecto: `/etc/gemini-cli/settings.json` en Linux, o la ruta indicada en `GEMINI_CLI_SYSTEM_SETTINGS_PATH`. Ignora el archivo si algún directorio por encima puede ser modificado por otros usuarios. El [ejemplo](https://github.com/undenia/undenia/blob/main/integrations/gemini-cli/config/system-settings.json) fija la autenticación (`security.auth.selectedType` y `enforcedType`), define los servidores MCP que pasan por la pasarela y solo permite esos (`mcp.allowed`), y fija los ajustes de ocultamiento, privacidad y telemetría. Así los usuarios no pueden iniciar sesión con una cuenta de Google ni arrancar un servidor MCP que evite la pasarela. La dirección de la API es una variable de entorno: defínala en el entorno que su flota da a los desarrolladores, mantenga las credenciales de Google fuera de los equipos y bloquee la salida directa hacia las API de Google.

## OpenTelemetry

Gemini CLI exporta trazas, registros y métricas. Con `telemetry.logPrompts` desactivado, como lo escribe el script, contienen nombres, nombres de herramientas, identificadores de llamada, duraciones, recuentos de tokens y modelos, pero ningún prompt, respuesta, comando, argumento ni resultado. Con `logPrompts` activado, el valor por defecto de Gemini CLI en cuanto se activa la telemetría, los spans y los registros llevan el prompt, la respuesta y los argumentos y resultados de las herramientas en claro. En ambos casos, los atributos del recurso contienen la línea de comandos (y por tanto un prompt pasado con `-p`), el nombre del usuario y el nombre del equipo: envíe esta telemetría solo a un recolector de confianza.

`install --otel` envía las trazas y los registros al receptor OTLP/gRPC de la pasarela (`otlp.grpc_listen` en su configuración, puerto 4317 en el equipo de la pasarela por defecto, `--otlp-endpoint` para otra dirección), autenticados con `"otlpHeaders": {"Authorization": "Bearer ${UNDENIA_GATEWAY_TOKEN}"}`. OTLP/HTTP también funciona: indique `"otlpProtocol": "http"` y `"otlpEndpoint": "https://<pasarela>/v1/otlp"` (Gemini CLI añade `/v1/traces`, `/v1/logs` y `/v1/metrics`, que el receptor sirve). Las métricas se aceptan y se descartan.

El receptor convierte cada llamada a una herramienta integrada (span `tool_call`: comando de shell, escritura o edición de archivos, lectura de archivos...) en `mcp.call` + `mcp.result` declarados, con `server` = `gemini-cli:local`, el nombre de la herramienta y el identificador de llamada de Gemini CLI, y cada llamada al modelo (span `llm_call`) en `llm.request` + `llm.response` declarados, con el modelo y los recuentos de tokens. Con `logPrompts` desactivado, los eventos de herramienta solo llevan nombres (`args_missing`, `result_missing`); activado, el receptor calcula el hash de los argumentos y resultados al recibirlos y solo conserva los hashes (el contenido viaja igualmente en claro por la red hasta la pasarela: por eso el script deja `logPrompts` desactivado y `check` lo señala si está activado). Las herramientas MCP (`mcp_<servidor>_<herramienta>`) no dan ningún evento declarado: la pasarela ya las observa. Estos eventos los declara Gemini CLI, la pasarela los encadena y los firma, y se atribuyen al agente del token que los envió.

## Qué se registra

| Gemini CLI hace | Evento |
| --- | --- |
| una llamada al modelo (`streamGenerateContent`, en streaming) | `llm.request`, `llm.response` (`endpoint` con el nombre del modelo, `body_sha256`, `status`) |
| una llamada al modelo rechazada por el proveedor | `llm.response` con su estado HTTP |
| una llamada a una herramienta MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| una llamada a herramienta denegada por la política de la pasarela | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| una llamada a herramienta que necesita una persona | `approval.requested`, `approval.decided` |
| una herramienta integrada (comando de shell, escritura o edición de archivos), con `--otel` | `mcp.call`, `mcp.result` declarados a partir de la telemetría de Gemini CLI (`server: gemini-cli:local`, `tool`, `call_id`; hashes de argumentos y resultado solo con `logPrompts` activado); sin telemetría, sus argumentos y su resultado forman parte de la siguiente petición al modelo, registrada por hash |

Cada evento se atribuye al agente del token de la pasarela. La API de Gemini indica el modelo en la URL y describe el uso de tokens en `usageMetadata`: la pasarela lee ambos para un upstream `generic`, de modo que las llamadas al modelo llevan `model` (el modelo pedido y después la versión que respondió), `stream` y `tokens_in` / `tokens_out` (los tokens de salida incluyen los de razonamiento).

## Modelo de confianza, en pocas palabras

Gemini CLI no declara nada por sí mismo: la pasarela ve las llamadas porque pasan por ella y firma lo que ha visto. Quien controla el equipo puede dejar de usar la pasarela, pero no puede hacer que firme una llamada que no ha pasado por ella. Si la pasarela está caída, las llamadas al modelo y las llamadas a herramientas envueltas fallan: nada ocurre sin quedar registrado. Gemini CLI reintenta una conexión fallida durante unos minutos; `general.maxAttempts` y `general.retryFetchErrors: false` hacen que se rinda antes. Si el receptor de telemetría está caído, Gemini CLI solo muestra un error.

## Evitar que se eluda

Las herramientas integradas (el shell, la escritura y edición de archivos, `web_fetch`) se ejecutan dentro de Gemini CLI, así que la pasarela no puede verlas como llamadas a herramientas: limítelas con los ajustes de herramientas, aprobación y sandbox de Gemini CLI, que los ajustes de sistema pueden imponer. El inicio de sesión con Google, Vertex AI y las credenciales de Cloud Shell llaman a Google directamente: `enforcedType` los rechaza y `check` los señala. Las extensiones pueden traer sus propios servidores MCP: mantenga `mcp.allowed` en los ajustes de sistema. Mantenga las claves de Google fuera de los equipos y bloquee la salida directa hacia los proveedores, como describe la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela; el token de la pasarela no sirve de nada en Google.

## Límites

- Las herramientas integradas solo se registran con la telemetría activada (`--otel`, con `telemetry.traces`), como eventos declarados; sus argumentos y resultados solo se resumen con hash con `logPrompts` activado. Un comando de shell fallido (código de salida distinto de cero) no se marca como fallido: Gemini CLI lo indica en la salida de la herramienta, no en el estado del span.
- El historial local de Gemini CLI guarda los prompts y las respuestas en claro en el equipo.
- Vertex AI y el inicio de sesión con Google no están cubiertos: solo la autenticación con clave de la API de Gemini pasa por la pasarela.
- Gemini CLI 0.65 a 0.69 hacen pasar las llamadas al modelo y los servidores MCP stdio, pero su cliente MCP falla con el punto de acceso Streamable HTTP de la pasarela; las versiones anteriores a 0.65 no pueden autenticar su telemetría.
