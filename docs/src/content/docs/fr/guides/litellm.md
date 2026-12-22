---
title: LiteLLM
description: Enregistrer chaque appel de modèle et d'outil MCP qui passe par un proxy LiteLLM ou par le SDK LiteLLM.
---

Le connecteur `undenia-litellm` se branche sur les callbacks de [LiteLLM](https://github.com/BerriAI/litellm). Chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sortent de LiteLLM.

## Installation

```bash
pip install undenia-litellm
```

Python 3.11 ou plus récent, LiteLLM 1.100 ou plus récent (sauf la 1.107.0, la version compromise du 21 octobre 2026).

## Proxy LiteLLM

```yaml
# config.yaml
litellm_settings:
  callbacks: undenia_litellm.proxy_handler_instance
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton de la passerelle>
litellm --config config.yaml
```

## SDK LiteLLM

```python
import litellm
from undenia_litellm import UndeniaLogger

litellm.callbacks = [UndeniaLogger(default_agent_id="support-bot")]
```

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus LiteLLM ou à son jeton de passerelle. Le connecteur enregistre aussi l'agent à l'origine de l'appel dans `declared_agent_id`. Il prend la première valeur trouvée parmi l'alias de la clé virtuelle, son équipe, son utilisateur LiteLLM et le champ `user` de la requête. `UNDENIA_LITELLM_AGENT_FROM` change cet ordre.

## Mode strict

Avec `UNDENIA_LITELLM_STRICT=true` (proxy seulement), le connecteur déclare chaque appel de modèle avant que LiteLLM l'envoie. Si Undenia n'accepte pas la déclaration dans les `UNDENIA_LITELLM_STRICT_TIMEOUT` secondes (2 par défaut), l'appel est refusé avec une erreur HTTP 503 et n'atteint jamais le fournisseur. En mode par défaut, une panne d'Undenia ne bloque ni ne ralentit jamais un appel. Les événements qui n'ont pas pu partir sont comptés, et ce compte est chaîné dans les événements suivants (`connector_dropped`).

## Installation la plus solide

Le connecteur fait de LiteLLM un témoin : quelqu'un qui contrôle la machine de LiteLLM pourrait omettre des appels. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par construction, faites passer les modèles de LiteLLM par `undenia-gateway`. C'est ce que fait l'[exemple Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/litellm/examples/compose).

## Limites

- Le mode strict couvre les appels de modèle sur le proxy. Les appels d'outils MCP via la passerelle MCP de LiteLLM sont enregistrés après coup.
- Le connecteur ne connaît que ce que LiteLLM lui rapporte. Un appel fait sans passer par LiteLLM n'est pas enregistré.
