---
title: LiteLLM
description: Registrar cada llamada a un modelo y a una herramienta MCP que pasa por un proxy LiteLLM o por el SDK de LiteLLM.
---

El conector `undenia-litellm` se conecta a los callbacks de [LiteLLM](https://github.com/BerriAI/litellm). Cada llamada a un modelo se convierte en un evento `llm.request` y un evento `llm.response`, y cada llamada a una herramienta MCP en un evento `mcp.call` y un evento `mcp.result`. Los eventos se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. De LiteLLM solo salen hashes de los prompts, las respuestas y los argumentos y resultados de las herramientas.

## Instalación

```bash
pip install undenia-litellm
```

Python 3.11 o posterior, LiteLLM 1.100 o posterior (excepto la 1.107.0, la versión comprometida del 21 de octubre de 2026).

## Proxy de LiteLLM

```yaml
# config.yaml
litellm_settings:
  callbacks: undenia_litellm.proxy_handler_instance
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token de la pasarela>
litellm --config config.yaml
```

## SDK de LiteLLM

```python
import litellm
from undenia_litellm import UndeniaLogger

litellm.callbacks = [UndeniaLogger(default_agent_id="support-bot")]
```

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de LiteLLM o a su token de pasarela. El conector registra además el agente que originó la llamada en `declared_agent_id`. Toma el primer valor que encuentra entre el alias de la clave virtual, su equipo, su usuario de LiteLLM y el campo `user` de la petición. `UNDENIA_LITELLM_AGENT_FROM` cambia ese orden.

## Modo estricto

Con `UNDENIA_LITELLM_STRICT=true` (solo en el proxy), el conector declara cada llamada a un modelo antes de que LiteLLM la envíe. Si Undenia no acepta la declaración en `UNDENIA_LITELLM_STRICT_TIMEOUT` segundos (2 por defecto), la llamada se rechaza con un error HTTP 503 y nunca llega al proveedor. En el modo por defecto, un fallo de Undenia nunca bloquea ni ralentiza una llamada. Los eventos que no se pudieron enviar se cuentan, y ese recuento se encadena en los eventos siguientes (`connector_dropped`).

## La instalación más sólida

El conector convierte a LiteLLM en un testigo: alguien que controle la máquina de LiteLLM podría omitir llamadas. Para registrar también lo que realmente salió hacia el proveedor, firmado por construcción, haga pasar los modelos de LiteLLM por `undenia-gateway`. Es lo que hace el [ejemplo de Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/litellm/examples/compose).

## Límites

- El modo estricto cubre las llamadas a modelos en el proxy. Las llamadas a herramientas MCP a través de la pasarela MCP de LiteLLM se registran a posteriori.
- El conector solo conoce lo que LiteLLM le comunica. Una llamada hecha sin pasar por LiteLLM no se registra.
