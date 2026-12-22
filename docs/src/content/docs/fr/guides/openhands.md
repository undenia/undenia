---
title: OpenHands
description: Enregistrer chaque action, observation et appel de modèle des agents de code OpenHands.
---

Le connecteur `openhands-undenia` enregistre ce que font les agents [OpenHands](https://github.com/OpenHands/OpenHands). Il se branche de l'extérieur sur le SDK d'agents d'OpenHands : pas de fork, rien à changer dans vos agents. Chaque action (commande shell, modification de fichier, étape de navigation, outil MCP) devient un événement `mcp.call` et son observation un événement `mcp.result`, avec `server` à `openhands:runtime`. Chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, grâce au [connecteur LiteLLM](/fr/guides/litellm/). Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des commandes, des contenus de fichiers, des sorties, des prompts et des réponses sortent du processus OpenHands.

## Installation

À côté d'OpenHands, dans le même environnement Python :

```bash
pip install openhands-undenia
```

Python 3.12 ou plus récent, `openhands-sdk` 1.60 ou plus récent. Le paquet n'installe pas OpenHands lui-même.

## SDK d'agents

```python
import openhands_undenia

openhands_undenia.instrument()  # avant de créer les conversations

conversation = Conversation(agent=agent, workspace="/chemin/du/depot")
conversation.send_message("Corrige le test qui échoue")
conversation.run()
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<jeton de la passerelle>
```

## Serveur d'agents

Le serveur d'agents charge le connecteur avec sa propre option `--import-modules` :

```bash
python -m openhands.agent_server --import-modules openhands_undenia.auto --port 8000
```

`UNDENIA_OPENHANDS_AGENT_ID` fixe l'identifiant d'agent, `UNDENIA_OPENHANDS_LLM=false` laisse de côté les appels de modèle.

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus OpenHands ou à son jeton de passerelle. Le connecteur enregistre aussi l'agent à l'origine de l'événement dans `declared_agent_id` : l'identifiant de la conversation, avec la classe de l'agent dans le nom de l'agent. Les appels de modèle et les actions d'une même conversation portent le même agent.

## Ce qui est enregistré

- Actions : le nom de l'outil, le type d'action, l'identifiant de l'appel d'outil, le niveau de risque attribué par le modèle, l'identifiant de la réponse du modèle qui l'a demandée, et le hash des arguments.
- Observations : le type d'observation, l'échec éventuel de l'outil, le code de sortie des commandes shell, la durée, et le hash de la sortie. Un appel d'outil qui n'a pas pu s'exécuter ou qu'une personne a refusé est enregistré avec `error` à `agent_error` ou `rejected`.
- Appels de modèle : ce qu'enregistre le connecteur LiteLLM (fournisseur, modèle, nombre de tokens, erreurs).

Les réflexions et le raisonnement de l'agent ne sont jamais lus. Une panne d'Undenia ne bloque ni ne ralentit jamais l'agent. Les événements qui n'ont pas pu partir sont comptés, et ce compte est chaîné dans les événements suivants (`connector_dropped`).

## Installation la plus solide

Le connecteur fait du processus OpenHands un témoin : quelqu'un qui contrôle la machine de l'agent pourrait omettre des actions. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur du modèle, signé par construction, faites pointer l'URL de base du modèle vers `undenia-gateway`.

## Limites

- Pas encore de mode strict : une action s'exécute même quand Undenia ne peut pas l'enregistrer.
- Pour les outils MCP, le nom du serveur n'est pas connu : `tool` est le nom de l'outil et `tool_kind` vaut `mcp`.
- L'application graphique d'OpenHands impose une version de LiteLLM plus ancienne que celle que le connecteur prend en charge. Enregistrez ses appels de modèle avec `undenia-gateway`, et ses actions avec un serveur d'agents instrumenté.
