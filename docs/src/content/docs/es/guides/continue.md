---
title: Continue
description: Registrar cada llamada al modelo y cada llamada a herramientas MCP de Continue haciéndolas pasar por undenia-gateway, con un archivo de configuración.
---

[Continue](https://continue.dev) es un asistente de programación para VS Code, JetBrains y el terminal. Haga pasar sus llamadas al modelo y sus servidores MCP por [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada llamada al modelo se convierte en un evento `llm.request` y un evento `llm.response`, cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`, observados, encadenados y firmados por el gateway. Solo se conservan los hashes del contenido.

:::caution
Los autores de Continue ya no lo mantienen: su repositorio es de solo lectura y nadie corrige sus problemas de seguridad. Esta configuración funciona con las últimas versiones. Para un proyecto nuevo, elija otro asistente.
:::

No hay nada que instalar en Continue. Probado con su línea de comandos (`cn`) 1.5.40 y 1.5.47. Las extensiones leen el mismo archivo de configuración, pero no forman parte de nuestras pruebas.

## Configuración

El gateway necesita un upstream llamado `openai`, que guarda la clave de su proveedor, y sus servidores MCP en `mcp.servers`. Cree un token por persona o por máquina:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent continue-alice --name "Continue (alice)"
```

Copie [`config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/continue/config/config.yaml) en `~/.continue/config.yaml` e indique la dirección de su gateway y los nombres de sus modelos y servidores:

```yaml
models:
  - name: GPT-4.1 (recorded)
    provider: openai
    model: gpt-4.1
    apiBase: https://gateway.example.com/openai/v1
    apiKey: ${{ secrets.UNDENIA_GATEWAY_TOKEN }}
    roles: [chat, edit, apply]

mcpServers:
  - name: records
    type: streamable-http
    url: https://gateway.example.com/mcp/records
    requestOptions:
      headers:
        Authorization: Bearer ${{ secrets.UNDENIA_GATEWAY_TOKEN }}
```

Ponga el token del gateway en el entorno, o en `~/.continue/.env`:

```bash
export UNDENIA_GATEWAY_TOKEN=<token del gateway>
cn
```

Dé a **cada** modelo su propio `apiBase`: sin él, Continue llama directamente al proveedor. Para un servidor MCP local (stdio), `undenia-gateway mcp-config --client continue` muestra la entrada que hay que añadir: vea [Clientes MCP](/es/guides/mcp-clients/).

## Qué se registra

| Acción de Continue | Eventos de Undenia |
| --- | --- |
| una llamada al modelo | `llm.request` + `llm.response`: modelo, estado, número de tokens, hashes de la petición y de la respuesta |
| una llamada que el proveedor rechaza | lo mismo, con su estado HTTP |
| una llamada a una herramienta MCP | `mcp.call` + `mcp.result`: servidor, herramienta, resultado, hashes de los argumentos y del resultado |
| una herramienta integrada (archivos, terminal) | nada en el gateway: el [sensor de Undenia](/es/getting-started/installation/) registra los procesos y los archivos en la máquina |

Los eventos se atribuyen al agente del token del gateway.

## Interrupciones del gateway

Si el gateway está caído o rechaza el token, Continue muestra un error: ninguna llamada puede ocurrir sin quedar registrada.

## Impedir que se eluda

Quien usa Continue puede cambiar su configuración. Guarde las claves de los proveedores solo en el gateway y bloquee el acceso directo a los proveedores, como se describe en [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Límites

- Continue guarda sus sesiones en claro en `~/.continue/sessions`. Undenia no cambia eso.
