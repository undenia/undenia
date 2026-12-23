---
title: OpenAI Agents SDK
description: Enregistrer chaque appel de modèle, d'outil et d'outil MCP, chaque passage de relais et chaque garde-fou des agents construits avec l'OpenAI Agents SDK, en Python ou en JavaScript.
---

Le connecteur OpenAI Agents SDK est un processeur de traces pour l'[OpenAI Agents SDK](https://github.com/openai/openai-agents-python), en Python (`openai-agents-undenia`) et en JavaScript/TypeScript (`@undenia/openai-agents`). Chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil ou d'outil MCP un événement `mcp.call` et un événement `mcp.result`. Les passages de relais (handoffs) et les garde-fous (guardrails) sont notés sur les événements suivants, et un garde-fou qui arrête une exécution est enregistré comme une approbation refusée. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sortent de votre application.

## Installation

```bash
pip install openai-agents-undenia       # Python 3.11+, openai-agents 0.17+
npm install @undenia/openai-agents      # Node.js 22+, @openai/agents 0.20+
```

## Python

```python
from agents import add_trace_processor
from openai_agents_undenia import UndeniaTracingProcessor

add_trace_processor(UndeniaTracingProcessor())
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton de la passerelle>
```

`openai_agents_undenia.install(exclusive=True)` fait la même chose à partir des variables d'environnement, et remplace l'export par défaut du SDK vers le tableau de bord des traces d'OpenAI.

## JavaScript et TypeScript

```ts
import { addTraceProcessor } from "@openai/agents";
import { UndeniaTracingProcessor } from "@undenia/openai-agents";

addTraceProcessor(new UndeniaTracingProcessor());
```

Le SDK JavaScript désactive les traces quand `NODE_ENV` vaut `test`. Appelez `setTracingDisabled(false)` si vous voulez des preuves de vos exécutions de test.

## Ce qui est enregistré

| Dans l'Agents SDK | Dans Undenia |
| --- | --- |
| Un appel de modèle (API Responses, Chat Completions, modèles LiteLLM, transcription, synthèse vocale) | `llm.request` + `llm.response` : modèle, fournisseur, nombre de tokens, hash de l'entrée et de la réponse |
| Un outil fonction | `mcp.call` + `mcp.result` sur le serveur `openai-agents:local`, hash des arguments et du résultat |
| Un outil MCP, la liste des outils d'un serveur MCP | `mcp.call` + `mcp.result` sous le nom du serveur MCP |
| Un passage de relais | `handoff_from` et `handoff_to` sur le premier appel de l'agent qui reprend la main |
| Un garde-fou | son nom dans `guardrails` sur les événements suivants ; s'il se déclenche, aussi un `approval.decided` avec la décision `denied` |
| Un échec | `error` sur le second événement : le libellé d'erreur du SDK (`Error getting response`, `Error running tool`…) ou simplement `error`, jamais le message |

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus de votre application ou à son jeton de passerelle. Le connecteur enregistre l'agent à l'origine de l'appel dans `declared_agent_id` : le nom de l'agent englobant (`Agent(name=...)`), sinon le nom du workflow, sinon `openai-agents`.

## Données sensibles désactivées

Avec `trace_include_sensitive_data=False` (`traceIncludeSensitiveData: false` en JavaScript), l'Agents SDK ne transmet jamais les prompts, les réponses ni les données d'outils aux processeurs. Le connecteur enregistre quand même chaque appel, son modèle, ses tokens et son issue, avec `content_withheld: true` et le hash d'un contenu vide : un lecteur sait ainsi que le contenu n'a volontairement pas été tracé.

## Pannes d'Undenia

Par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais vos agents. Les événements passent par une file d'attente bornée et sont envoyés en arrière-plan. Ceux qui n'ont pas pu partir sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

## Mode strict

Le mode strict refuse un appel de modèle ou d'outil quand Undenia ne peut pas l'enregistrer, au lieu de le laisser s'exécuter sans preuve. En Python, activez-le avec `UNDENIA_OPENAI_AGENTS_STRICT=true` (ou `install(strict=True)`) et passez les hooks du connecteur à chaque exécution :

```python
processor = openai_agents_undenia.install()  # strict si UNDENIA_OPENAI_AGENTS_STRICT=true
result = await Runner.run(agent, "...", hooks=processor.run_hooks())
```

Avant chaque appel de modèle et chaque appel d'outil, les hooks déclarent la requête à Undenia et attendent qu'elle soit acceptée, au plus `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` secondes (2 par défaut). Si Undenia ne l'accepte pas, l'exécution s'arrête avec `UndeniaStrictModeError` et l'appel n'a jamais lieu. Chaque appel reste enregistré une seule fois : la requête avant l'appel, la réponse quand son span se termine. Si vous avez vos propres hooks, passez-les ainsi : `processor.run_hooks(mes_hooks)`. Sans mode strict, les hooks laissent simplement passer les appels : vous pouvez donc toujours les passer. Les agents utilisés comme outils sont couverts si vous passez les hooks à `as_tool(..., hooks=...)`.

En JavaScript, activez-le de la même façon (`UNDENIA_OPENAI_AGENTS_STRICT=true` ou `strict: true`) et enveloppez les modèles de vos agents, car le SDK JavaScript n'attend pas ses hooks d'exécution :

```ts
const processor = new UndeniaTracingProcessor(); // strict si UNDENIA_OPENAI_AGENTS_STRICT=true
setTraceProcessors([processor]);
// Agents dont le modèle est un nom :
const runner = new Runner({ modelProvider: processor.modelProvider(new OpenAIProvider()) });
// Agents dont le modèle est un objet Model :
const agent = new Agent({ name: "Analyst", model: processor.wrapModel(myModel), tools: [lookup] });
```

L'enveloppe déclare chaque requête au modèle avant son envoi, et chaque appel d'outil de la réponse du modèle avant que le runner ne la voie. Si Undenia n'accepte pas une déclaration dans les `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` secondes, l'exécution s'arrête avec `UndeniaStrictModeError` : la requête n'est jamais envoyée, ou aucun des appels d'outil ne s'exécute. Un modèle non enveloppé n'est pas contrôlé : le processeur compte ces appels dans `stats.strictUnmatched` et signale le premier via `onError`. Les détails sont dans le [README du paquet](https://github.com/undenia/undenia/tree/main/integrations/openai-agents/js#strict-mode).

## Configuration la plus solide

Le connecteur fait de votre application un témoin. Quelqu'un qui la contrôle pourrait omettre des appels. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par construction, faites passer le client OpenAI des agents par `undenia-gateway` :

```python
from openai import AsyncOpenAI
from agents import set_default_openai_client

set_default_openai_client(AsyncOpenAI(base_url="https://gateway.example.com/openai/v1", api_key=gateway_token))
```

La passerelle enregistre chaque appel qu'elle relaie, et le connecteur ajoute quel agent, quel outil, quel passage de relais et quel garde-fou étaient en jeu. Le test de bout en bout du dépôt fait tourner exactement cette configuration et vérifie l'export avec les deux vérificateurs.

## Limites

- Les outils exécutés par OpenAI (recherche web, recherche dans des fichiers, interpréteur de code) n'ont pas de span d'outil : ils ne sont couverts que par le hash de la réponse du modèle.
- Données sensibles désactivées, les événements de l'API Responses portent `model: "unknown"`, et en JavaScript aucun nombre de tokens : le SDK ne les a que dans la réponse qu'il retient.
- Le connecteur ne connaît que ce que l'Agents SDK trace. Un appel de modèle fait hors du SDK, ou avec les traces désactivées, n'est pas enregistré.
