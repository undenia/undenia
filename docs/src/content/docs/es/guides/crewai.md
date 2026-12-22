---
title: CrewAI
description: Registrar cada llamada a un modelo y cada uso de herramienta de cada agente de un equipo de CrewAI.
---

El conector `crewai-undenia` escucha el bus de eventos de [CrewAI](https://github.com/crewAIInc/crewAI). Cada llamada a un modelo de un agente se convierte en un evento `llm.request` y un evento `llm.response`, y cada uso de herramienta (herramienta local o herramienta MCP) en un evento `mcp.call` y un evento `mcp.result`. Los eventos se declaran en nombre del agente `<nombre del equipo>/<rol del agente>` y se envían al sensor local o a `undenia-gateway`, que los encadenan y los firman. Del proceso de CrewAI solo salen hashes de los mensajes, las respuestas y los argumentos y resultados de las herramientas.

## Instalación

```bash
pip install crewai-undenia
```

Python 3.11 a 3.13, CrewAI 1.10 o posterior.

## Activación

Añade un import antes de lanzar tus equipos:

```python
import crewai_undenia.listener  # noqa: F401

from crewai import Agent, Crew, Task

crew = Crew(name="facturacion", agents=[...], tasks=[...])
crew.kickoff()
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # o unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<token de la pasarela>
python mi_equipo.py
```

Para configurarlo en el código, crea un único listener: `from crewai_undenia import UndeniaListener` y luego `listener = UndeniaListener(default_agent_id="mi-app")`. Solo uno por proceso: cada listener registra todas las llamadas.

## Qué agente se registra

La pasarela o el sensor atribuye cada evento al proceso de CrewAI o a su token de pasarela. El conector registra además el agente del equipo en `declared_agent_id`: `facturacion/Researcher` para el agente cuyo rol es `Researcher` en el equipo llamado `facturacion`. Pon un `name` a tus equipos: por defecto, CrewAI los llama `crew`. Un agente ejecutado fuera de un equipo se registra como `crewai/<rol>` (`UNDENIA_CREWAI_DEFAULT_AGENT` cambia el prefijo). La tarea se registra solo por su `name`, nunca por su descripción.

## Qué sale del proceso

Solo hashes de los mensajes, las respuestas, las definiciones de herramientas, los argumentos y resultados de las herramientas y los mensajes de error. En claro: el proveedor, el modelo, el identificador de llamada de CrewAI, el número de tokens, el nombre de la herramienta, el servidor MCP (host de su URL, o el comando y su primer argumento), la clase de error y el estado HTTP, el host de la API del modelo, las horas de inicio y fin, y los nombres del equipo, del rol y de la tarea.

Un fallo de Undenia nunca bloquea ni ralentiza un equipo. Los eventos pasan por una cola acotada que envía un hilo en segundo plano. Los eventos que no se pudieron enviar se cuentan, y el total se encadena en los eventos siguientes (`connector_dropped`).

## Con undenia-litellm

CrewAI envía algunas llamadas a modelos a través de LiteLLM. Si el logger de `undenia-litellm` está activo en el mismo proceso, esas llamadas se registrarían dos veces. Por defecto (`UNDENIA_CREWAI_LLM_EVENTS=auto`), el conector se las deja a `undenia-litellm` y sigue registrando los usos de herramientas. Usa `always` para registrar cada llamada a un modelo con el agente del equipo, o `never` para registrar solo las herramientas. CrewAI reemplaza `litellm.callbacks` antes de cada llamada: registra el logger de LiteLLM en `litellm.success_callback` y `litellm.failure_callback` si quieres que se mantenga.

## La configuración más sólida

El conector convierte a CrewAI en un testigo. Alguien que controle la máquina de CrewAI podría omitir llamadas. Para registrar también lo que realmente salió hacia el proveedor, firmado por construcción, apunta los modelos de los equipos a `undenia-gateway` (`LLM(base_url="https://gateway.example.com/openai/v1", api_key=<token de la pasarela>)`). La pasarela registra el tráfico hacia los modelos y el conector añade qué agente del equipo lo pidió, además de los usos de herramientas, que la pasarela nunca ve.

## Límites

- Todavía no hay modo estricto: las llamadas se registran a posteriori y nunca se rechazan cuando Undenia no está disponible.
- Los dos eventos de una llamada se envían al terminar la llamada; una llamada todavía en curso cuando se mata el proceso no se registra.
- El conector solo conoce lo que informan los eventos de CrewAI. Una herramienta ejecutada fuera del mecanismo de herramientas de CrewAI no se registra.
