---
title: OpenHands
description: Enregistrer chaque action, observation et appel de modèle des agents de code OpenHands.
---

Le connecteur `openhands-undenia` enregistre ce que font les agents [OpenHands](https://github.com/OpenHands/OpenHands). Il se branche de l'extérieur sur le SDK d'agents d'OpenHands : pas de fork, rien à changer dans vos agents. Chaque action (commande shell, modification de fichier, étape de navigation, outil MCP) devient un événement `mcp.call` et son observation un événement `mcp.result`. `server` est le serveur MCP pour un outil MCP, et `openhands:runtime` pour les autres outils. Chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, grâce au [connecteur LiteLLM](/fr/guides/litellm/). Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des commandes, des contenus de fichiers, des sorties, des prompts et des réponses sortent du processus OpenHands.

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

`UNDENIA_OPENHANDS_AGENT_ID` fixe l'identifiant d'agent, `UNDENIA_OPENHANDS_LLM=false` laisse de côté les appels de modèle, `UNDENIA_OPENHANDS_STRICT=true` active le mode strict.

## Mode strict

Avec `UNDENIA_OPENHANDS_STRICT=true` (ou `instrument(strict=True)`), le connecteur déclare chaque action avant son exécution et attend que le capteur ou la passerelle l'accepte, pendant `UNDENIA_OPENHANDS_STRICT_TIMEOUT` secondes au plus (2 par défaut). En cas d'échec, l'action ne s'exécute pas. OpenHands la bloque comme une action refusée par un hook `PreToolUse` : le modèle reçoit un message de refus au lieu d'un résultat, et le connecteur enregistre un `mcp.result` avec `error: "rejected"` et `rejection_source: "hook"`. L'appel déclaré porte `declared_before_call: true` et n'est envoyé qu'une fois.

- `finish` et `think` ne sont pas contrôlés : ils n'agissent sur rien en dehors de la conversation.
- Une action déjà bloquée par l'un de vos hooks `PreToolUse` est enregistrée sans attendre.
- Si vous attachez le callback vous-même (`auto_attach=False`), appelez `callback.attach(conversation)` une fois la conversation créée : le mode strict en a besoin pour bloquer une action.
- Le connecteur ne contrôle pas les appels de modèle. Pour refuser ceux qui ne peuvent pas être enregistrés, faites passer le modèle par `undenia-gateway`.

## Interface graphique d'OpenHands

L'interface graphique (`openhands-ai`, image `docker.openhands.dev/openhands/openhands`) exécute chaque conversation dans un bac à sable lancé depuis sa propre image de serveur d'agents, avec un SDK et un LiteLLM plus anciens que ceux que le connecteur prend en charge. Enregistrez-la plutôt avec `undenia-gateway` :

- Settings → LLM → Advanced : URL de base `http://host.docker.internal:8787/openai/v1`, clé d'API = un jeton de la passerelle, modèle avec le préfixe `openai/` ;
- Settings → MCP : serveurs distants à l'adresse `http://host.docker.internal:8787/mcp/<nom>`, déclarés dans la configuration de la passerelle, avec le jeton de la passerelle comme bearer.

La passerelle enregistre chaque appel de modèle et chaque appel d'outil MCP des conversations de l'interface, attribués au jeton. L'[exemple Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/openhands/examples/compose) met tout cela en place (`configure.sh` enregistre les réglages par l'API REST de l'interface), et la CI le fait tourner avec une vraie interface et un vrai bac à sable. Les commandes shell et les modifications de fichiers dans le bac à sable ne passent pas par la passerelle : faites tourner le capteur Undenia sur l'hôte Docker pour les observer.

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus OpenHands ou à son jeton de passerelle. Le connecteur enregistre aussi l'agent à l'origine de l'événement dans `declared_agent_id` : l'identifiant de la conversation, avec la classe de l'agent dans le nom de l'agent. Les appels de modèle et les actions d'une même conversation portent le même agent.

## Ce qui est enregistré

- Actions : le nom de l'outil, le type d'action, l'identifiant de l'appel d'outil, le niveau de risque attribué par le modèle, l'identifiant de la réponse du modèle qui l'a demandée, et le hash des arguments.
- Outils MCP : `server` est le nom du serveur dans la configuration MCP de l'agent et `tool` le nom de l'outil sur ce serveur, comme les enregistre `undenia-gateway`. Quand OpenHands présente l'outil sous un autre nom (`<serveur>_<outil>` quand l'agent a plusieurs serveurs), ce nom figure dans `agent_tool`. Quand le serveur ne peut pas être déterminé, `server` reste `openhands:runtime`.
- Agents exécutés par l'Agent Client Protocol (`ACPAgent` : Claude Code, Codex, Gemini CLI...) : chaque appel d'outil devient un `mcp.call` et un `mcp.result`, avec `server` = `openhands:acp` et `tool` = le type d'outil ACP (`execute`, `read`, `edit`...), déclarés une fois l'appel terminé (réussi ou en échec). Le titre que le serveur ACP donne à l'appel est haché. Ces appels s'exécutent déjà dans le processus du serveur ACP : le mode strict ne peut pas les bloquer.
- Observations : le type d'observation, l'échec éventuel de l'outil, le code de sortie des commandes shell, la durée, et le hash de la sortie. Un appel d'outil qui n'a pas pu s'exécuter ou qu'une personne a refusé est enregistré avec `error` à `agent_error` ou `rejected`.
- Appels de modèle : ce qu'enregistre le connecteur LiteLLM (fournisseur, modèle, nombre de tokens, erreurs).

Les réflexions et le raisonnement de l'agent ne sont jamais lus. Hors mode strict, une panne d'Undenia ne bloque ni ne ralentit jamais l'agent. Les événements qui n'ont pas pu partir sont comptés, et ce compte est chaîné dans les événements suivants (`connector_dropped`).

## Installation la plus solide

Le connecteur fait du processus OpenHands un témoin : quelqu'un qui contrôle la machine de l'agent pourrait omettre des actions. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur du modèle, signé par construction, faites pointer l'URL de base du modèle vers `undenia-gateway`.

## Limites

- Le mode strict couvre les actions, pas les appels de modèle (passez par la passerelle) ni les appels d'outils ACP (ils s'exécutent dans le serveur ACP).
- L'interface graphique n'est enregistrée que par la passerelle : ses appels de modèle et ses appels MCP, pas les actions exécutées dans ses bacs à sable.
