---
title: LangChain et LangGraph
description: Enregistrer chaque appel de modèle de chat et d'outil des chaînes et agents LangChain et des graphes LangGraph, en Python et en TypeScript.
---

Le connecteur LangChain est un gestionnaire de callbacks LangChain. Chaque appel de modèle de chat ou de LLM devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil un événement `mcp.call` et un événement `mcp.result`, que l'appel ait lieu dans une chaîne, dans un agent préconstruit ou dans un graphe LangGraph. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des messages, des prompts, des réponses, des arguments et des résultats d'outils sortent de votre application.

## Installation

```bash
pip install langchain-undenia            # Python : LangChain et LangGraph
npm install @undenia/langchain           # TypeScript : LangChain.js et LangGraph.js
```

Python 3.11 ou plus récent avec `langchain-core` 1.0 ou plus récent ; Node.js 20.19 ou plus récent avec `@langchain/core` 1.x.

## Enregistrer un graphe

```python
from langchain_undenia import undenia_config

graph.invoke(inputs, config=undenia_config("billing-agent"))
```

```ts
import { undeniaConfig } from "@undenia/langchain";

await graph.invoke(inputs, undeniaConfig("billing-agent"));
```

Le gestionnaire lit `UNDENIA_ENDPOINT` (le capteur local par défaut, ou une adresse `https://` pour la passerelle) et `UNDENIA_TOKEN`. Vous pouvez aussi passer un gestionnaire à n'importe quel runnable, `config={"callbacks": [UndeniaCallbackHandler()]}`, ou, en Python, enregistrer toutes les exécutions LangChain du processus avec `langchain_undenia.enable()`.

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement à votre processus ou à son jeton de passerelle. Le connecteur enregistre aussi l'agent à l'origine de l'appel dans `declared_agent_id` : l'`undenia_agent_id` défini avec `undenia_config()` ou dans les métadonnées de l'exécution, sinon le nom du graphe LangGraph (`compile(name=...)`), sinon le nom de l'exécution. Chaque événement porte aussi le graphe, le nœud et l'étape LangGraph, ainsi qu'un hash de l'identifiant de fil (`thread_id`). `UNDENIA_LANGCHAIN_AGENT_FROM` change cet ordre, par exemple `node,graph`.

## Outils MCP

Les outils qui viennent de serveurs MCP via `langchain-mcp-adapters` sont enregistrés avec le nom de leur serveur si vous les chargez avec `get_mcp_tools(client)` au lieu de `client.get_tools()`, ou si vous les marquez avec `with_mcp_server(tools, "nom")` (`withMcpServer` en TypeScript). Les autres outils sont enregistrés avec `server` égal à `langchain:local`.

## Mode strict

Avec `strict=True` en Python, `strict: true` en TypeScript, ou `UNDENIA_LANGCHAIN_STRICT=true`, le connecteur déclare chaque appel de modèle et d'outil avant qu'il commence (`send_now()` / `sendNow()` du SDK, voir [SDK](/fr/guides/sdks/)). Si Undenia n'accepte pas la déclaration à temps (2 secondes par défaut ; `strictTimeoutMs` en TypeScript), le gestionnaire lève `UndeniaUnavailableError` et l'appel n'a pas lieu : le gestionnaire active pour cela l'option `raiseError` de LangChain. En mode par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais un appel. Les événements qui n'ont pas pu partir sont comptés, et ce compte est chaîné dans les événements suivants (`connector_dropped`).

## Installation la plus solide

Le connecteur fait de votre application un témoin : quelqu'un qui contrôle l'application pourrait omettre des appels. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par construction, faites pointer vos modèles de chat vers `undenia-gateway` (par exemple `ChatOpenAI(base_url="https://gateway.example.com/openai/v1", api_key=<jeton de la passerelle>)`). Le connecteur enregistre l'identifiant de réponse du fournisseur, ce qui permet de rapprocher chaque réponse déclarée de l'enregistrement fait par la passerelle.

## Limites

- Les hash portent sur ce qui a été dit : un message est réduit à son type, son contenu, son nom et ses appels d'outils avant d'être haché, si bien qu'une même conversation donne le même hash en Python et en TypeScript. Un contenu court ou facile à deviner peut être retrouvé à partir de son hash.
- Le connecteur ne connaît que ce que LangChain transmet aux callbacks. Un modèle ou un outil appelé directement, hors de LangChain, n'est pas enregistré.
- Les exécutions de retrievers (requêtes et documents RAG) ne sont pas enregistrées.
- Le paquet TypeScript n'a pas encore de `enable()` pour tout le processus.
