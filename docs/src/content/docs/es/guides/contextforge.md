---
title: ContextForge
description: Registrar cada llamada a una herramienta que pasa por la pasarela MCP ContextForge, con un solo plugin en su configuración.
---

El conector ContextForge es un plugin para [ContextForge](https://github.com/IBM/mcp-context-forge), la pasarela MCP de código abierto de IBM (`contextforge-undenia`). Añadido una sola vez a la configuración de la pasarela, ve cada llamada a una herramienta de cada agente: las herramientas de los servidores MCP federados y los servicios REST, gRPC y A2A expuestos como herramientas. Cada llamada se convierte en un evento `mcp.call` y un evento `mcp.result`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de ContextForge hashes de los argumentos y los resultados.

## Instalación

En el entorno de Python que ejecuta ContextForge:

```bash
pip install contextforge-undenia      # Python 3.12 o 3.13, ContextForge 1.0.7+ (1.x)
```

## Configuración

Añada el plugin a `plugins/config.yaml`:

```yaml
plugins:
  - name: Undenia
    kind: contextforge_undenia.UndeniaPlugin
    hooks: [tool_pre_invoke, tool_post_invoke]
    mode: sequential
    priority: 1000
```

```bash
export PLUGINS_ENABLED=true
export PLUGINS_CONFIG_FILE=plugins/config.yaml
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token del gateway>
```

Dé al plugin el número de `priority` más alto, para que se ejecute el último. Lo que se registra es entonces lo que realmente se envía a la herramienta, después de los cambios de los demás plugins. Una llamada que otro plugin rechaza antes no se ejecuta y no se registra.

## Qué se registra

| En ContextForge | En Undenia |
| --- | --- |
| Una herramienta de un servidor MCP federado | `mcp.call` + `mcp.result` en el servidor `mcp:<host>`: el nombre original de la herramienta, su nombre en ContextForge, los hashes de los argumentos y del resultado, la duración |
| Una herramienta REST, gRPC o A2A | lo mismo, en el servidor `contextforge:local` |
| Una llamada fallida, un tiempo agotado | `mcp.result` con `status: error` y el código HTTP si lo hay, nunca el mensaje |

Cada evento lleva también el SHA-256 del usuario y del identificador de correlación. Los valores nunca salen: ContextForge identifica a los usuarios por su dirección de correo electrónico.

## Qué agente se registra

El gateway o el sensor atribuye cada evento al proceso de ContextForge o a su token de gateway. El conector registra un solo identificador de agente para toda la pasarela en `declared_agent_id`: `contextforge`, o el valor de `UNDENIA_CONTEXTFORGE_AGENT_ID`. El hash del usuario distingue a quienes llaman.

## Interrupciones de Undenia

Una interrupción de Undenia nunca bloquea ni ralentiza una llamada a una herramienta. Los eventos pasan por una cola limitada y se envían en segundo plano. Los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

## Modo estricto

Cuando una llamada no debe ocurrir sin prueba, active el modo estricto en la entrada del plugin y pida a ContextForge que se detenga si no puede cargar el plugin:

```yaml
    config:
      strict: true
      strict_timeout: 2   # segundos
```

```bash
export PLUGINS_FAIL_ON_PLUGIN_ERROR=true
```

Cada llamada se declara entonces antes de ejecutarse. Si Undenia no acepta la declaración a tiempo, ContextForge rechaza la llamada con el código `UNDENIA_NOT_RECORDED` y nunca se llega a la herramienta. Sin `PLUGINS_FAIL_ON_PLUGIN_ERROR`, ContextForge arranca sin un plugin que no puede cargar, y las llamadas pasan sin registrarse.

## Límites

- Los prompts y los recursos leídos a través de ContextForge no se registran, solo las llamadas a herramientas.
- Las llamadas que llegan a un servidor sin pasar por ContextForge no se ven.
- No etiquete el plugin como `preview_safe`: los ensayos en seco se registrarían como llamadas.
