---
title: OpenClaw
description: Registrar cada llamada a un modelo y cada llamada a una herramienta de sus agentes OpenClaw, con la opción de bloquear las llamadas a herramientas que no se puedan registrar.
---

El plugin `@undenia/openclaw` se conecta al sistema de plugins de [OpenClaw](https://github.com/openclaw/openclaw). Cada intento de llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta (shell, archivos, servidores MCP, herramientas de plugins) en un evento `mcp.call` y un evento `mcp.result`. Los eventos se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. De OpenClaw solo salen hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

## Instalación

```bash
openclaw plugins install @undenia/openclaw
openclaw plugins enable undenia
```

OpenClaw 2026.11.1 o posterior, Node.js 24.16 o posterior. Durante la instalación, OpenClaw le pide que apruebe el acceso de lectura a las conversaciones: los hooks de modelo lo necesitan, y el plugin solo calcula el hash de lo que lee.

## Configuración

```json
{
  "plugins": {
    "entries": {
      "undenia": {
        "enabled": true,
        "config": { "endpoint": "https://gateway.example.com" }
      }
    }
  }
}
```

```bash
export UNDENIA_TOKEN=<token de la gateway>   # en el entorno de la Gateway de OpenClaw
```

Con el sensor local no hace falta ningún ajuste: el plugin usa por defecto el socket del sensor. Si carga el plugin desde una carpeta (`plugins.load.paths`) en lugar de instalarlo, añada `"hooks": { "allowConversationAccess": true }` a la entrada; sin ello, se registran las llamadas a herramientas, pero no las llamadas a modelos.

| Ajuste | Por defecto |
| --- | --- |
| `endpoint` (`unix://`, `pipe://` o `https://`) | `UNDENIA_ENDPOINT`, si no, el sensor local |
| `token` | `UNDENIA_TOKEN` |
| `strict` | `false` (`UNDENIA_OPENCLAW_STRICT`) |
| `strictTimeoutMs` | `2000` |
| `agentId` | el identificador del agente de OpenClaw, si no, el de la sesión |
| `recordModelCalls`, `recordToolCalls` | `true` |

## Qué agente se registra

La gateway o el sensor atribuye cada evento al proceso de OpenClaw o a su token de gateway. El plugin también registra el agente de OpenClaw que actuó (`main` por defecto) en `declared_agent_id`. Configure `agentId` para declarar un nombre fijo en su lugar.

## Qué sale de OpenClaw

Hashes del prompt de sistema, del prompt y del historial de cada intento, de la respuesta, y de los argumentos, resultados y mensajes de error de las herramientas. En claro: el proveedor, el modelo, el número de tokens, el motivo de finalización, el nombre de la herramienta, el nombre del servidor MCP (`openclaw:local` para las herramientas integradas), los identificadores de ejecución, de sesión y de llamada a herramienta de OpenClaw, las duraciones, y el tipo y el código de un error. Nunca la clave de sesión, el remitente, el canal ni una ruta del workspace.

## Modo estricto

Con `"strict": true`, el plugin declara cada llamada a una herramienta antes de que se ejecute y espera a que el sensor o la gateway acepte la declaración. Si falla o tarda más de `strictTimeoutMs`, OpenClaw bloquea la llamada y le explica el motivo al modelo. El plugin se ejecuta después de las políticas de herramientas de los demás plugins, así que es el último control antes de la llamada. En el modo por defecto, un fallo de Undenia nunca bloquea ni ralentiza OpenClaw: los eventos que no se pudieron enviar se cuentan, y ese número se encadena en los eventos siguientes (`connector_dropped`).

El modo estricto cubre las llamadas a herramientas. Las llamadas a modelos se registran, pero el plugin nunca las bloquea: para rechazar las llamadas a modelos que no se puedan registrar, hágalas pasar por `undenia-gateway`.

## Configuración más sólida

El plugin convierte a OpenClaw en un testigo. Alguien que controle la máquina de OpenClaw podría omitir llamadas. Para registrar también lo que realmente salió hacia el proveedor del modelo, firmado por construcción, apunte el proveedor de modelos de OpenClaw a `undenia-gateway` (la URL de la gateway como `baseUrl`, el token de la gateway como clave de API). El [ejemplo de Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/openclaw/examples/compose) hace exactamente eso.

## Límites

- Un par de eventos por intento de llamada a un modelo, no por petición HTTP: un intento que llama a herramientas hace varias peticiones al proveedor (`provider_calls`).
- OpenClaw emite estos hooks para los runtimes que gestiona (el runtime integrado, `openclaw agent exec`, los backends CLI como `claude-cli`). Donde un runtime no los emite, no se registra nada: las versiones antiguas de OpenClaw no ejecutaban los hooks de plugins con el runtime delegado de Claude CLI, los descendientes anidados de un backend CLI no informan de los resultados de sus herramientas, y las sesiones de incógnito no tienen hooks de modelo. Ponga `undenia-gateway` en el camino de los modelos para cubrir estos casos.
- Un `mcp.call` sin `mcp.result` significa que la llamada se declaró pero no se ejecutó o no se informó (bloqueada después, aprobación denegada, detenida).
