---
title: OpenCode
description: Registrar cada llamada a herramienta del agente de código OpenCode, y sus llamadas al modelo a través de undenia-gateway.
---

El plugin `opencode-undenia` se conecta a [OpenCode](https://github.com/anomalyco/opencode). Cada llamada a una herramienta (comando de shell, lectura o edición de archivos, herramienta MCP, subagente) se convierte en un evento `mcp.call` antes de ejecutarse y en un evento `mcp.result` después. Cada solicitud de permiso se convierte en un evento `approval.requested` y un evento `approval.decided`. Los eventos van al sensor local o a `undenia-gateway`, que los encadenan y los firman. Solo salen de OpenCode hashes de los argumentos y de las salidas de las herramientas.

## Instalación

```jsonc
// opencode.json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": ["opencode-undenia"]
}
```

OpenCode instala el plugin desde npm al arrancar. OpenCode 1.15 o posterior.

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock (por defecto)
export UNDENIA_TOKEN=<token de la pasarela>
opencode
```

El token solo se lee del entorno: el plugin lo rechaza en `opencode.json`, un archivo que a menudo se versiona.

## Llamadas al modelo

El plugin ve las llamadas a herramientas, no lo que OpenCode envía al proveedor del modelo. Para registrar también las llamadas al modelo, apunte el proveedor de OpenCode a `undenia-gateway`, con el token de la pasarela como clave de API. La pasarela registra cada llamada, firmada con su propia clave, y la clave del proveedor nunca llega al equipo.

```json
{
  "provider": {
    "openai": {
      "options": {
        "baseURL": "https://gateway.example.com/openai/v1",
        "apiKey": "{env:UNDENIA_TOKEN}"
      }
    }
  },
  "plugin": ["opencode-undenia"]
}
```

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de OpenCode o a su token de pasarela. El plugin también registra el agente de OpenCode que origina la llamada (`build`, `plan` o un subagente como `general`) en `declared_agent_id` (`opencode/build`), junto con el identificador de sesión y la sesión padre en el caso de los subagentes. `agentId` (o `UNDENIA_OPENCODE_AGENT`) cambia el prefijo `opencode`.

## Modo estricto

Con `"strict": true` (o `UNDENIA_OPENCODE_STRICT=true`), el plugin envía cada `mcp.call` antes de que se ejecute la herramienta y espera a que Undenia lo acepte. Si Undenia no lo acepta en `strictTimeout` segundos (2 por defecto), OpenCode informa de que la llamada a la herramienta ha fallado y la herramienta no se ejecuta. En el modo por defecto, un fallo de Undenia nunca bloquea ni ralentiza OpenCode. Los eventos que no se han podido enviar se cuentan, y ese recuento se encadena en los eventos siguientes (`connector_dropped`).

```json
{ "plugin": [["opencode-undenia", { "strict": true, "strictTimeout": 2 }]] }
```

## Qué sale de OpenCode

El nombre de la herramienta, el nombre del servidor MCP, el identificador de la llamada, el identificador de sesión, el nombre del agente, el código de salida del shell y hashes SHA-256 de los argumentos y de la salida. Nunca el comando, el contenido de los archivos, la salida, un mensaje de error, un prompt o una respuesta.

## Configuración más sólida

El plugin convierte a OpenCode en un testigo: alguien que controle la máquina podría desactivarlo. Para registrar también lo que realmente salió hacia el proveedor del modelo, firmado por construcción, haga pasar el proveedor de OpenCode por `undenia-gateway` como se muestra arriba y ejecute el sensor local, que observa por sí mismo los procesos y los archivos.

## Limitaciones

- Las llamadas al modelo solo las registra la pasarela. El plugin no declara eventos `llm.*`: los hooks de OpenCode no exponen ni la solicitud ni la respuesta.
- El modo estricto bloquea las llamadas a herramientas, no las llamadas al modelo.
- Con `opencode run` (modo no interactivo), OpenCode rechaza por sí mismo las solicitudes de permiso. La decisión se registra con el `approver` configurado (`local-user` por defecto).
