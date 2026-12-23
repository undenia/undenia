---
title: Codex CLI
description: Registrar cada llamada al modelo y cada llamada a herramientas MCP de Codex CLI haciendo pasar su proveedor de modelos y sus servidores MCP por undenia-gateway.
---

[Codex CLI](https://github.com/openai/codex) envía sus llamadas al modelo a un proveedor configurable y sus llamadas a herramientas a servidores MCP. Haga pasar ambas por [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta MCP en un `mcp.call` y un `mcp.result`, observados y firmados por la pasarela. No se instala nada en Codex, y solo se encadenan los hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

Probado con Codex CLI 0.170.0 (versión mínima admitida), 0.179.0 y la última versión cada semana.

## Instalación

Necesita un `undenia-gateway` en marcha, con un proveedor upstream compatible con OpenAI llamado `openai`, y un token por cada instalación de Codex:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent codex-alice-laptop --name "Codex (alice, portátil)" --ttl 86400
```

Dé el token a Codex a través de su entorno:

```bash
export UNDENIA_TOKEN=<token de la pasarela>   # llamadas al modelo
export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN    # servidores MCP
```

Para sesiones largas, una tarea de rotación puede escribir el token en un archivo (`undenia-gateway token ... --out ~/.config/undenia/gateway-token`); pase `--token-file` al script y el token se vuelve a leer antes de cada uso.

Después ejecute el script de [`integrations/codex`](https://github.com/undenia/undenia/tree/main/integrations/codex), con `undenia-gateway` en el `PATH`:

```bash
uv run setup_codex.py install --gateway http://127.0.0.1:8787 --http github
uv run setup_codex.py check --gateway http://127.0.0.1:8787
```

`install` modifica `~/.codex/config.toml` y conserva sus comentarios. Declara el proveedor `undenia` y lo hace predeterminado, envuelve cada servidor MCP stdio con `undenia-gateway mcp-stdio`, dirige los servidores Streamable HTTP indicados con `--http` al proxy `/mcp/<nombre>` de la pasarela (las entradas salen de `undenia-gateway mcp-config --client codex`), oculta las variables `UNDENIA_*` a los comandos que ejecuta Codex y desactiva el envío de métricas integrado de Codex a OpenAI. El archivo anterior se conserva, y `restore` lo vuelve a poner. `check` termina con el código 1 y lista lo que todavía esquiva la pasarela.

## Configuración a mano

En `~/.codex/config.toml`:

```toml
model_provider = "undenia"

[model_providers.undenia]
name = "Undenia gateway"
base_url = "http://127.0.0.1:8787/openai/v1"
env_key = "UNDENIA_TOKEN"
wire_api = "responses"

[shell_environment_policy]
exclude = ["UNDENIA_*"]          # los comandos que lanza Codex no ven el token

[mcp_servers.filesystem]          # servidor local, envuelto
command = "undenia-gateway"
args = ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
        "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"]
env_vars = ["UNDENIA_GATEWAY_TOKEN"]

[mcp_servers.github]              # servidor remoto, declarado en mcp.servers de la pasarela
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

`undenia-gateway mcp-config --client codex --server <nombre>` imprime las entradas MCP. El token nunca se escribe en el archivo, y la credencial del servidor remoto se queda en la pasarela.

## Hacerlo obligatorio

Codex lee un archivo de administración que los usuarios no pueden anular: `/etc/codex/requirements.toml` en Linux y macOS, o la configuración gestionada de la plataforma. El [ejemplo](https://github.com/undenia/undenia/blob/main/integrations/codex/config/requirements.toml) fija el proveedor `undenia` (`model_provider`, `allowed_model_providers`, `[model_providers.undenia]`) y lista los servidores MCP que pueden arrancar: los servidores locales cuyo comando es `undenia-gateway` y los remotos en la dirección de la pasarela. Cualquier otro servidor se rechaza, y ni los perfiles ni las opciones `-c` pueden elegir otro proveedor.

## OpenTelemetry

Codex exporta dos tipos de telemetría. Sus **trazas** contienen los nombres de los spans y de las herramientas, los identificadores de llamada, las duraciones, los tokens consumidos y tamaños, pero ningún prompt, comando, argumento ni resultado. Sus **eventos de log** contienen en claro los argumentos de las herramientas y los primeros 2 KiB de cada resultado.

`install --otel --token-file <archivo>` envía ambos al receptor de la pasarela (`/v1/otlp/traces` y `/v1/otlp/logs`), autenticados por `undenia-gateway mcp-headers` (Codex no puede leer una variable en las cabeceras OTel). El receptor convierte cada llamada a herramienta de Codex, herramientas integradas incluidas, en un evento `mcp.call` y un evento `mcp.result` declarados por Codex:

- `server` es `codex:local` para una herramienta integrada (comando de shell, edición de archivos...) y el nombre del servidor MCP para una herramienta MCP; `tool` y `call_id` son los de Codex;
- `status` es `ok`, o `error` (con `error: tool_failed`) cuando Codex indica que la llamada falló;
- `args_sha256` y `result_sha256` son hashes del evento de log `codex.tool_result` de la llamada: el receptor calcula el hash de los argumentos y del resultado en cuanto llega el log y no guarda ninguno de los dos. El resultado es la vista previa de Codex, cortada en `otel.tool_result.max_bytes` (2 KiB por defecto); `result_truncated: true` indica que se cortó.

Un span de llamada a herramienta espera su evento de log, que Codex exporta por separado, hasta `otlp.logs_wait_ms` (2 segundos por defecto); sin él, los hashes se marcan como ausentes (`args_missing`, `result_missing`). Los demás spans y eventos de log de Codex no dan ningún evento. Envíe los eventos de log de Codex solo a la pasarela o a un colector de confianza.

## Qué se registra

| Codex hace | Evento |
| --- | --- |
| una llamada al modelo (API Responses, en streaming) | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens) |
| una llamada al modelo rechazada por el proveedor | `llm.response` con su estado HTTP |
| una llamada a una herramienta MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| una llamada denegada por la política de la pasarela | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| una llamada que necesita la aprobación de una persona | `approval.requested`, `approval.decided` |
| una herramienta integrada (comando de shell, edición de archivos) | con `--otel`: `mcp.call`, `mcp.result` declarados por Codex (`server: codex:local`); si no, ningún evento propio, sus argumentos y su resultado forman parte de la siguiente llamada al modelo, registrada por hash |
| cualquier llamada a herramienta, con `--otel` | también `mcp.call`, `mcp.result` declarados por Codex, a través del receptor OTLP (`convention: codex`) |

Cada evento se atribuye al agente del token de la pasarela. Con `--otel`, una llamada a una herramienta MCP aparece dos veces: observada por la pasarela camino del servidor, y declarada por Codex. Compararlas revela una llamada que no pasó por la pasarela.

## Modelo de confianza, en pocas palabras

Las llamadas al modelo y a herramientas MCP no las declara Codex: la pasarela las ve porque pasan por ella, y firma lo que ha visto. Las llamadas a herramientas que vienen de la telemetría de Codex (`--otel`) son lo que Codex declara: firmadas por la pasarela y atribuidas al token, pero no observadas. Quien controle la máquina de Codex puede dejar de usar la pasarela, pero no puede hacer que firme una llamada que no la ha atravesado. Si la pasarela está caída, las llamadas al modelo y las llamadas a herramientas envueltas fallan: nada ocurre sin quedar registrado. Codex reintenta la conexión sin límite; `features.unbounded_connection_retries = false` hace que se detenga enseguida. Si el receptor de telemetría está caído, Codex solo muestra un aviso.

## Evitar que se esquive

Las herramientas integradas (el shell, que también edita archivos) se ejecutan dentro de Codex, así que la pasarela no puede observarlas: con `--otel` Codex las declara, y puede limitarlas con los ajustes de sandbox y de aprobación de Codex. Los perfiles, `--oss`, `-c model_provider=...` y el inicio de sesión con ChatGPT pueden elegir otro proveedor: `check` avisa de los perfiles, y `requirements.toml` se impone a todos ellos. No deje claves de proveedor en la máquina de Codex y bloquee el acceso directo a los proveedores, como describe la sección [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la pasarela.

## Límites

- Las herramientas integradas solo se registran como eventos propios con `--otel`, declaradas por Codex; el hash de su resultado cubre la vista previa de Codex (2 KiB por defecto), no el resultado completo. Una llamada que Codex interrumpe antes de terminar no tiene evento `codex.tool_result` y no se registra.
- El historial local de Codex guarda los prompts y las respuestas en claro en su máquina.
- Con un exportador de logs OTLP configurado, Codex pide al proveedor el coste de los turnos a través de la pasarela; esos intercambios se registran con su propio `endpoint`.
- Codex 0.160 hace pasar las llamadas al modelo y MCP pero no puede autenticar la exportación de sus trazas; Codex 0.140 no puede usar un archivo de token para los servidores MCP remotos.
