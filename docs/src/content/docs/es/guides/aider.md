---
title: Aider
description: Registrar cada llamada al modelo de Aider haciéndola pasar por undenia-gateway, con un archivo de configuración.
---

[Aider](https://aider.chat) modifica su código desde un terminal, consultando a un modelo. Haga pasar sus llamadas al modelo por [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): cada una se convierte en un evento `llm.request` y un evento `llm.response`, observados, encadenados y firmados por el gateway. Solo se conservan los hashes de los prompts y de las respuestas.

No hay nada que instalar en Aider: basta con un archivo de configuración. Probado con Aider 0.84.0 y 0.86.2, y con la última versión cada semana.

## Configuración

El gateway necesita un upstream llamado `openai`, que guarda la clave de su proveedor. Cree un token por persona o por máquina:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent aider-alice --name "Aider (alice)"
```

Copie [`aider.conf.yml`](https://github.com/undenia/undenia/blob/main/integrations/aider/config/aider.conf.yml) en `~/.aider.conf.yml`, o en `.aider.conf.yml` en la raíz de un repositorio, e indique la dirección de su gateway:

```yaml
openai-api-base: https://gateway.example.com/openai/v1
model: openai/gpt-4.1
weak-model: openai/gpt-4.1-mini
stream: false
analytics-disable: true
```

Después dé a Aider el token del gateway en lugar de una clave de proveedor, y úselo como siempre:

```bash
export OPENAI_API_KEY=<token del gateway>
aider
```

Mantenga el prefijo `openai/` en los nombres de los modelos: Aider envía los demás directamente a su proveedor. En modo arquitecto, configure `editor-model` de la misma manera.

## Qué se registra

| Acción de Aider | Eventos de Undenia |
| --- | --- |
| una llamada al modelo, en streaming o no | `llm.request` + `llm.response`: modelo, estado, número de tokens, hashes de la petición y de la respuesta |
| un mensaje de commit o un resumen | lo mismo, con el modelo secundario |
| una llamada que el proveedor rechaza | lo mismo, con su estado HTTP |
| una modificación, un commit, un comando lanzado con `/run` | nada en el gateway: el [sensor de Undenia](/es/getting-started/installation/) registra los procesos y los archivos en la máquina |

Los eventos se atribuyen al agente del token del gateway.

## Interrupciones del gateway

Si el gateway está caído o rechaza el token, Aider no modifica nada: ninguna llamada puede ocurrir sin quedar registrada. Aider reintenta durante cerca de un minuto antes de abandonar.

## Impedir que se eluda

Quien usa Aider puede cambiar su configuración. Guarde las claves de los proveedores solo en el gateway y bloquee el acceso directo a los proveedores, como se describe en [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Límites

- Con `stream: true`, las llamadas se registran sin número de tokens: Aider no los pide.
- Aider guarda la conversación en claro en `.aider.chat.history.md`, en su repositorio. Undenia no cambia eso.
