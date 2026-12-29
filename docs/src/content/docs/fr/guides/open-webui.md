---
title: Open WebUI
description: Enregistrer chaque échange avec un modèle et chaque appel d'outil d'Open WebUI avec une fonction de filtre, par hash, sans changer la façon de discuter.
---

[Open WebUI](https://github.com/open-webui/open-webui) est une interface de discussion auto-hébergée dont les modèles peuvent utiliser des outils. Le filtre Undenia est un fichier Python qu'un administrateur y ajoute. Chaque échange devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un événement `mcp.call` et un événement `mcp.result`, chaînés et signés par le capteur local ou par `undenia-gateway`. Les messages, les arguments et les résultats sont réduits à des hash SHA-256 à l'intérieur d'Open WebUI.

Testé dans un vrai Open WebUI 0.11.4 et 0.14.3, et avec la dernière version chaque semaine.

## Installation

1. Dans Open WebUI, ouvrez **Panneau d'administration → Fonctions** et créez une fonction.
2. Collez le contenu de [`undenia_filter.py`](https://github.com/undenia/undenia/blob/main/integrations/open-webui/undenia_filter.py) et enregistrez. Open WebUI installe le paquet `undenia` dont le filtre a besoin.
3. Activez la fonction et rendez-la **globale**, pour qu'elle s'applique à tous les modèles.

Un serveur sans accès à internet (`OFFLINE_MODE`) n'installe pas de paquet : ajoutez d'abord `undenia` à son image.

## Configuration

Créez un jeton de gateway (`undenia-gateway token --agent open-webui-prod`), puis remplissez les réglages de la fonction (`endpoint`, `token`), ou définissez deux variables sur le serveur Open WebUI :

```bash
UNDENIA_ENDPOINT=https://gateway.example.com
UNDENIA_TOKEN=<jeton du gateway>
```

Les réglages sont conservés dans la base de données d'Open WebUI, pas les variables. Sans l'un ni l'autre, les événements vont au capteur de la même machine.

| Réglage | Par défaut | Effet |
| --- | --- | --- |
| `endpoint`, `token` | vide | où envoyer les événements ; vide : les variables ci-dessus |
| `agent_id` | `open-webui` | le nom de cette installation dans les événements |
| `record_user` | désactivé | ajoute le SHA-256 de l'identifiant de l'utilisateur |
| `priority` | 1000 | élevée, pour qu'Undenia voie les messages après les autres filtres |

## Ce qui est enregistré

| Dans Open WebUI | Événements Undenia |
| --- | --- |
| un message envoyé à un modèle, depuis le navigateur ou l'API | `llm.request` : modèle, discussion, hash des messages |
| sa réponse | `llm.response` : hash, nombre de tokens, durée, nombre d'appels au fournisseur (`model_calls`) |
| un appel d'outil, d'un ensemble d'outils de l'espace de travail ou d'un serveur MCP | `mcp.call` + `mcp.result` : outil, serveur, hash des arguments et du résultat, durée |
| un outil qui échoue | la même chose, avec `error: tool_failed` |

Un modèle de votre espace de travail est enregistré avec son modèle de base dans `model` et son propre nom dans `workspace_model`. L'utilisateur n'est jamais enregistré, sauf si vous activez `record_user`, et alors seulement sous forme de hash.

## Pannes d'Undenia

Le filtre ne modifie et ne bloque jamais un message. Les événements attendent en mémoire et sont renvoyés pendant un court moment ; si certains sont perdus, l'événement suivant dit combien (`connector_dropped`).

## Limites

- Une réponse qui utilise des outils demande plusieurs appels au modèle. Ils forment ici un seul échange, avec leur nombre et le total de leurs tokens.
- Un appel de modèle qui échoue laisse un `llm.request` sans réponse.
- Les appels qu'Open WebUI fait de lui-même, comme les titres des discussions, ne passent pas par les filtres.
- Un administrateur peut désactiver le filtre. Pour enregistrer ce qui part réellement chez le fournisseur, titres compris, réglez aussi l'adresse de la connexion OpenAI sur `https://gateway.example.com/openai/v1`, avec le jeton du gateway comme clé, et [empêchez le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
