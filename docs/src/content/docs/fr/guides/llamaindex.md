---
title: LlamaIndex
description: Enregistrer chaque appel de LLM et d'outil des agents, workflows et moteurs de requête LlamaIndex.
---

Le connecteur `llama-index-instrumentation-undenia` enregistre ce que font les agents et applications [LlamaIndex](https://github.com/run-llama/llama_index). Il se branche sur le module d'instrumentation de LlamaIndex : rien à changer dans vos agents, vos workflows ou vos moteurs de requête. Chaque appel de LLM (chat ou complétion, en streaming ou non) devient un événement `llm.request` et un événement `llm.response`. Chaque appel d'outil (outils fonction, outils de moteur de requête, outils MCP, passages de relais entre agents) devient un événement `mcp.call` et un événement `mcp.result`, avec `server` à `llamaindex:local`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des messages, des prompts, des réponses, des arguments et des résultats d'outils sortent de votre processus.

## Installation

À côté de LlamaIndex, dans le même environnement Python :

```bash
pip install llama-index-instrumentation-undenia
```

Python 3.11 ou plus récent, `llama-index-core` 0.13 ou plus récent (avant 0.15). Le paquet n'installe pas LlamaIndex lui-même : il ne change donc jamais votre version de LlamaIndex.

## Activation

Une ligne, avant que vos agents tournent :

```python
import undenia_llamaindex

undenia_llamaindex.enable()

agent = FunctionAgent(name="contract_review", tools=[...], llm=OpenAI(model="gpt-4.1"))
await agent.run(user_msg="Peut-on résilier le contrat en avance ?")
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton de la passerelle>
```

`enable()` attache le connecteur au dispatcher racine de LlamaIndex : il voit ainsi chaque agent (`FunctionAgent`, `ReActAgent`, `AgentWorkflow`), vos propres workflows, les moteurs de requête et de chat, et les appels directs `llm.chat()` ou `tool.call()`. `disable()` le détache. Pour le configurer dans le code, créez un `UndeniaRecorder(endpoint, token=...)` et appelez `recorder.attach()`.

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement à votre processus ou à son jeton de passerelle. Le connecteur enregistre aussi l'agent qui se trouve derrière, dans `declared_agent_id`, à partir de la première source qui a une valeur :

1. le nom que vous donnez à un bloc d'appels avec `undenia_agent("contract-review")` ;
2. l'agent LlamaIndex qui fait l'appel : `FunctionAgent(name=...)`, ou l'agent courant d'un `AgentWorkflow`, qui change à chaque passage de relais ;
3. le nom de classe de votre workflow.

Sinon, l'agent est `llamaindex` (`UNDENIA_LLAMAINDEX_DEFAULT_AGENT` permet de le changer). Chaque événement porte aussi la classe du workflow, le nom de l'agent et l'identifiant de l'exécution du workflow.

## Ce qui est enregistré

- Appels de LLM : le fournisseur (`openai`, `anthropic`...), le modèle, le nombre de tokens, l'identifiant de réponse du fournisseur, le mode streaming ou non, la durée, et les hash des messages et de la réponse. Un appel en échec est enregistré avec la classe de l'exception, jamais son message.
- Appels d'outils : le nom de l'outil, le serveur, l'identifiant d'appel d'outil donné par le modèle, la durée, et les hash des arguments et du résultat. Un outil en échec est enregistré avec `error` ou `tool_status: "error"`.

Pour les outils chargés depuis un serveur MCP, `with_mcp_server(tools, "contracts")` enregistre le nom du serveur à la place de `llamaindex:local`.

Une panne d'Undenia ne bloque ni ne ralentit jamais LlamaIndex. Les événements qui n'ont pas pu partir sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

## Limites

- Il n'y a pas de mode strict : LlamaIndex ignore les erreurs de ses handlers, le connecteur ne peut donc pas empêcher un appel qu'Undenia n'a pas enregistré.
- Les recherches de documents, les embeddings et le reranking ne sont pas encore enregistrés (aucun type d'événement ne les couvre) ; les appels de LLM qui en découlent, si.
- Le hash d'un contenu court ou prévisible peut être retrouvé en essayant des candidats. Pensez-y avant de partager un export.

## Configuration la plus solide

Le connecteur fait de votre application un témoin : quelqu'un qui la contrôle pourrait omettre des appels. Pour enregistrer aussi ce qui est vraiment parti vers le fournisseur du modèle, signé par construction, faites pointer l'`api_base` de votre LLM vers `undenia-gateway`. Le `response_id` déclaré correspond alors au `upstream_response_id` de la passerelle.
