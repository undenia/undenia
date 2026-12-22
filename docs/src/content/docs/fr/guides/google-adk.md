---
title: Google ADK
description: Enregistrer chaque appel de modèle et chaque appel d'outil des agents construits avec l'Agent Development Kit (ADK) de Google, avec un seul plugin sur l'application.
---

Le connecteur Google ADK est un plugin pour l'[Agent Development Kit](https://github.com/google/adk-python) de Google (`google-adk-undenia`). Enregistré une fois sur votre application, il voit chaque appel de modèle et chaque appel d'outil de chaque agent, sous-agent et outil. Chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil un événement `mcp.call` et un événement `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sortent de votre application.

## Installation

```bash
pip install google-adk-undenia      # Python 3.10+, google-adk 1.9+ (1.x et 2.x)
```

## Configuration

Ajoutez le plugin à votre application, en premier dans la liste :

```python
from google.adk.apps import App
from google_adk_undenia import UndeniaPlugin

app = App(name="support", root_agent=root_agent, plugins=[UndeniaPlugin()])
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton du gateway>
```

Avec les versions d'ADK antérieures à 1.14, passez-le plutôt au runner : `Runner(..., plugins=[UndeniaPlugin()])`. Avec `adk web` ou `adk api_server`, aucune ligne de code n'est nécessaire :

```bash
adk web --extra_plugins google_adk_undenia.UndeniaPlugin
```

Placez le plugin en premier : ADK s'arrête au premier plugin qui répond à un callback, et celui-ci ne répond jamais (sauf pour refuser un appel en mode strict). Les plugins suivants voient donc toujours chaque appel.

## Ce qui est enregistré

| Dans ADK | Dans Undenia |
| --- | --- |
| Un appel de modèle (Gemini, Vertex AI, modèles LiteLLM et Claude) | `llm.request` + `llm.response` : fournisseur, modèle, nombres de tokens, raison de fin, hash de la requête et de la réponse finale. Une réponse en streaming est enregistrée une seule fois, avec son nombre de fragments |
| Un appel de modèle en échec | `llm.response` avec `error` : la classe de l'exception, son code et son statut d'API (`INVALID_ARGUMENT`…), jamais le message |
| Un outil fonction, un agent utilisé comme outil, un outil OpenAPI | `mcp.call` + `mcp.result` sur le serveur `google-adk:local`, avec la classe d'outil ADK, les hash des arguments et du résultat |
| Un outil MCP | la même chose, sur le serveur `mcp:<hôte>` ou `mcp:stdio:<commande>` |
| Un appel d'outil en échec ou annulé | `mcp.result` avec `status` `error` ou `cancelled` et la classe de l'exception |

Chaque événement porte aussi le nom de l'application ADK, le nom de l'agent, l'identifiant d'invocation, et le SHA-256 de l'identifiant de session et de celui de l'utilisateur. Les identifiants eux-mêmes ne sortent jamais : les applications y mettent souvent une adresse e-mail ou un numéro de téléphone.

## Quel agent est enregistré

Le gateway ou le capteur attribue chaque événement au processus de votre application ou à son jeton de gateway. Le connecteur enregistre l'agent ADK à l'origine de l'appel dans `declared_agent_id`, sous la forme `<nom de l'application>/<nom de l'agent>` (par exemple `support/root_agent`). Changez ce modèle avec `UNDENIA_GOOGLE_ADK_AGENT_FORMAT` (variables `{app}` et `{agent}`), ou fixez un identifiant unique avec `UNDENIA_GOOGLE_ADK_AGENT_ID`.

## Pannes d'Undenia

Une panne d'Undenia ne bloque ni ne ralentit jamais vos agents. Les événements passent par une file bornée et sont envoyés en arrière-plan ; le plugin ne modifie jamais une requête, une réponse ou un résultat d'outil. Les événements qui n'ont pas pu être envoyés sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

## Mode strict

Quand un appel ne doit pas avoir lieu sans preuve, activez le mode strict :

```bash
export UNDENIA_GOOGLE_ADK_STRICT=all        # ou tools, ou models
export UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT=2  # secondes
```

Chaque appel d'outil (`tools`) ou de modèle (`models`) est alors déclaré avant de s'exécuter. Si Undenia n'accepte pas la déclaration à temps, l'appel n'a pas lieu : le modèle reçoit une erreur comme résultat de l'outil, ou le tour de l'agent se termine avec le code d'erreur `UNDENIA_NOT_RECORDED` et rien ne part vers le fournisseur. Le mode par défaut ne bloque jamais.

## Configuration la plus solide

Le connecteur fait de votre application un témoin. Quelqu'un qui la contrôle pourrait omettre des appels. Pour que les appels de modèle soient enregistrés indépendamment de l'application, faites passer les modèles LiteLLM (`LiteLlm(model="openai/...")`, `"anthropic/..."`) par `undenia-gateway` : il enregistre chaque appel qu'il transmet, signé avec sa propre clé, et le connecteur ajoute l'agent et les outils concernés. Le test de bout en bout du dépôt exécute ADK avec le plugin face au gateway et vérifie l'export avec les deux vérificateurs.

## Limites

- `undenia-gateway` ne sert pas encore de proxy à l'API Gemini : les appels Gemini ne sont enregistrés que par le plugin.
- Les outils que Gemini exécute côté Google (ancrage Google Search, exécution de code) n'atteignent jamais le plugin : ils ne sont couverts que par le hash de la réponse du modèle.
- Les sessions live (`run_live`, streaming bidirectionnel) sont enregistrées, mais pas encore couvertes par les tests.
- Un plugin placé avant celui-ci qui répond à un callback (un cache, un garde-fou) lui masque cet appel.
