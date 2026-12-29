---
title: Letta
description: Registrar cada llamada al modelo y cada llamada a herramientas MCP de los agentes de Letta Code haciéndolas pasar por undenia-gateway, con dos comandos.
---

[Letta Code](https://docs.letta.com/letta-code/) ejecuta agentes que conservan una memoria entre conversaciones. Haga pasar sus llamadas al modelo y sus servidores MCP por [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`, observados, encadenados y firmados por el gateway. Solo se conservan los hashes del contenido.

No hay nada que instalar en Letta: bastan dos comandos. Probado con Letta Code 0.32.0 y 0.34.129, y con la última versión cada semana.

## Configuración

El gateway necesita un upstream llamado `openai`, que guarda la clave de su proveedor, y sus servidores MCP en `mcp.servers`. Cree un token por persona o por máquina:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent letta-alice --name "Letta (alice)"
```

Mantenga los agentes en su máquina y conecte Letta al gateway:

```bash
export UNDENIA_GATEWAY_TOKEN=<token del gateway>
letta backend local
letta connect openai-compatible \
  --base-url https://gateway.example.com/openai/v1 --api-key "$UNDENIA_GATEWAY_TOKEN"
letta --new-agent -m openai-compatible/gpt-4.1
```

Después, en `letta`, añada al agente cada servidor MCP del gateway:

```text
/mcp add --transport http records https://gateway.example.com/mcp/records --auth-env UNDENIA_GATEWAY_TOKEN
```

Letta guarda la clave dada a `letta connect` en claro en `~/.letta`, legible solo por usted. Es el token del gateway, nunca una clave de proveedor: cuando caduque, ejecute de nuevo `letta connect` con otro token.

## Qué se registra

| Acción de Letta | Eventos de Undenia |
| --- | --- |
| una llamada al modelo | `llm.request` + `llm.response`: modelo, estado, número de tokens, hashes de la petición y de la respuesta |
| la lista de modelos, leída al arrancar | lo mismo, con el endpoint `/v1/models` y sin modelo |
| una llamada que el proveedor rechaza | lo mismo, con su estado HTTP |
| una llamada a una herramienta MCP | `mcp.call` + `mcp.result`: servidor, herramienta, resultado, hashes de los argumentos y del resultado |
| una herramienta integrada (shell, archivos, memoria) | nada en el gateway: el [sensor de Undenia](/es/getting-started/installation/) registra los procesos y los archivos en la máquina |

Los eventos se atribuyen al agente del token del gateway.

## Interrupciones del gateway

Si el gateway está caído o rechaza el token, la ejecución falla: ninguna llamada puede ocurrir sin quedar registrada.

## Impedir que se eluda

Quien usa Letta puede conectar otro proveedor u otro servidor MCP. Guarde las claves de los proveedores solo en el gateway y bloquee el acceso directo a los proveedores, como se describe en [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Límites

- Los agentes de Letta Cloud no están cubiertos: son los servidores de Letta los que llaman a los modelos, fuera del alcance de su gateway. Mantenga `letta backend local`.
- La memoria y las conversaciones de los agentes quedan en claro en `~/.letta`. Undenia no cambia eso.
- Letta envía estadísticas de uso a sus autores. Defina `LETTA_CODE_TELEM=0` para desactivarlas.
