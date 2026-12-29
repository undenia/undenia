---
title: AutoGPT
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de vos agents et du chat AutoGPT en les faisant passer par undenia-gateway.
---

[AutoGPT](https://github.com/Significant-Gravitas/AutoGPT) est une plateforme pour créer et exécuter des agents faits de blocs, que vous pouvez héberger vous-même. Faites passer ses appels de modèle et ses serveurs MCP par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`, observés, chaînés et signés par le gateway. Seuls des hash du contenu sont conservés.

Il n'y a rien à installer dans AutoGPT. Testé avec l'image officielle tout-en-un `significantgravitas/autogpt` 0.12.2 et 0.12.27, et avec la dernière version chaque semaine.

## Environnement

Le gateway a besoin de vos fournisseurs comme upstreams (`openai`, `anthropic`) et de vos serveurs MCP sous `mcp.servers`. Créez un jeton pour l'installation AutoGPT :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent autogpt-prod --name "AutoGPT"
```

Ajoutez ces variables à AutoGPT ([`autogpt.env`](https://github.com/undenia/undenia/blob/main/integrations/autogpt/config/autogpt.env)) et redémarrez-le :

```bash
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
ANTHROPIC_BASE_URL=https://gateway.example.com/anthropic
CHAT_USE_LOCAL=true
CHAT_BASE_URL=https://gateway.example.com/openai/v1
CHAT_API_KEY=<jeton du gateway>
CHAT_FAST_STANDARD_MODEL=gpt-5-mini
GRAPHITI_LLM_MODEL=gpt-5-mini
GRAPHITI_RERANKER_MODEL=gpt-5-mini
GRAPHITI_EMBEDDER_MODEL=text-embedding-3-large
```

Les deux premières concernent les blocs d'IA. Les autres concernent le chat, sa mémoire et le résumé qu'AutoGPT écrit après chaque exécution. Vous pouvez remplacer `gpt-5-mini` par un autre modèle de l'upstream.

## Blocs d'IA

1. Dans les réglages des intégrations, ajoutez une clé d'API OpenAI ou Anthropic dont la valeur est le **jeton du gateway**. Vos clés de fournisseur restent sur le gateway.
2. Utilisez cette clé dans les blocs d'IA de vos agents, avec un modèle OpenAI ou Anthropic.

## Bloc MCP Tool

1. Dans un bloc **MCP Tool**, saisissez l'adresse de votre serveur sur le gateway, par exemple `https://gateway.example.com/mcp/records`.
2. Quand le bloc demande un jeton, saisissez le **jeton du gateway**, puis choisissez un outil.

AutoGPT n'envoie le jeton qu'en HTTPS. Il refuse aussi les adresses privées. Si votre gateway en a une, ajoutez-le à l'environnement :

```bash
TRUST_ENDPOINTS_FOR_REQUESTS=["https://gateway.example.com"]
```

## Ce qui est enregistré

| AutoGPT fait | Événements Undenia |
| --- | --- |
| un appel de modèle, par un bloc, le chat, sa mémoire ou un résumé d'exécution | `llm.request` + `llm.response` : modèle, statut, nombre de tokens, hash de la requête et de la réponse |
| un appel que le fournisseur refuse | la même chose, avec son statut HTTP, à chaque nouvel essai d'AutoGPT |
| un appel d'outil MCP | `mcp.call` + `mcp.result` : serveur, outil, issue, hash des arguments et du résultat |

Les événements sont attribués à l'agent du jeton. Pour distinguer deux agents, donnez à chacun sa propre clé d'API, avec son propre jeton.

## Pannes du gateway

Si le gateway est arrêté ou refuse le jeton, le bloc ne répond pas : aucun appel ne peut avoir lieu sans être enregistré.

## Limites

- Seuls les blocs avec un modèle OpenAI ou Anthropic passent ainsi par le gateway. AutoGPT appelle OpenRouter et les autres fournisseurs à des adresses fixes : n'enregistrez pas de clés pour eux.
- `CHAT_USE_LOCAL` désactive la réflexion approfondie du chat, qui a besoin du Claude Agent SDK.
- AutoGPT indexe ses blocs au démarrage, ce qui demande plus de 1 000 appels d'embeddings la première fois. Ils sont enregistrés aussi. Si le gateway répond 429, augmentez `limits.requests_per_minute` et `limits.burst` dans sa configuration.
- Les blocs qui appellent d'autres services, comme la recherche web ou les requêtes HTTP, ne passent pas par le gateway et ne sont pas enregistrés.
- La personne qui modifie les agents peut utiliser une autre clé. Gardez les clés de fournisseur uniquement sur le gateway et bloquez l'accès direct aux fournisseurs, comme décrit dans [Empêcher le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- AutoGPT conserve les entrées et les sorties des exécutions en clair dans sa propre base de données. Undenia n'y change rien.
