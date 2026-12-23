---
title: Dify
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de vos applications Dify en faisant passer le fournisseur de modèles et les serveurs MCP de Dify par undenia-gateway, avec en option les traces des applications.
---

[Dify](https://github.com/langgenius/dify) appelle des points d'accès de modèles compatibles OpenAI et des serveurs MCP. Faites passer les deux par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle de vos agents, chatflows et workflows devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil MCP un événement `mcp.call` et un événement `mcp.result`, observés et signés par la passerelle. En option, le fournisseur de traces OpenTelemetry intégré à Dify envoie aussi les traces de chaque application à la passerelle, sous forme d'événements déclarés qui nomment l'application. Rien n'est installé dans Dify, et seules les empreintes des prompts, des réponses, des arguments et des résultats d'outils sont chaînées.

Testé avec Dify 1.10.0 (version minimale prise en charge), 1.21.0 et la dernière version chaque semaine. Les traces des applications demandent Dify 1.20.0 ou plus récent.

## Installation

La configuration se trouve dans [`integrations/dify`](https://github.com/undenia/undenia/tree/main/integrations/dify). Avec le déploiement Docker Compose fourni par Dify, générez les clés de la passerelle et un jeton pour l'espace de travail Dify (seule la passerelle voit votre clé de fournisseur) :

```bash
cd integrations/dify/examples/compose
export OPENAI_API_KEY=...
./setup.sh            # écrit undenia.env et dify-token.env : ne les versionnez jamais
```

Déclarez vos serveurs MCP sous `mcp.servers` dans `gateway.yaml`. Ajoutez ensuite la passerelle au déploiement de Dify, dans le fichier `docker/.env` de Dify :

```bash
UNDENIA_DIR=/chemin/vers/undenia/integrations/dify/examples/compose
COMPOSE_FILE=docker-compose.yaml:/chemin/vers/undenia/integrations/dify/examples/compose/docker-compose.undenia.yaml
```

puis démarrez Dify comme d'habitude avec `docker compose up -d`. Le fichier complémentaire ajoute le service `undenia-gateway` au réseau de Dify et autorise le proxy SSRF de Dify à le joindre.

Enfin, reliez l'espace de travail à la passerelle avec `configure_dify.py` (bibliothèque standard de Python uniquement) :

```bash
set -a; . ./dify-token.env; set +a          # UNDENIA_TOKEN
export DIFY_URL=http://localhost DIFY_EMAIL=admin@example.com
read -rs DIFY_PASSWORD && export DIFY_PASSWORD
python3 ../../configure_dify.py model --model gpt-4o-mini --set-default
python3 ../../configure_dify.py mcp --server notes
python3 ../../configure_dify.py check
```

`model` installe le fournisseur de modèles OpenAI-API-compatible depuis la Marketplace de Dify s'il manque, puis ajoute le modèle avec la passerelle comme point d'accès et le jeton de la passerelle comme clé d'API. `mcp` ajoute un serveur MCP via le proxy `/mcp/<nom>` de la passerelle, avec le jeton dans ses en-têtes. `check` se termine avec le code 1 et liste les modèles et les serveurs MCP qui appellent autre chose que la passerelle. Relancer une commande met à jour ce qu'elle a écrit : c'est aussi ainsi que l'on renouvelle le jeton (un jeton dure 30 jours au plus).

## Configuration à la main

| Réglage de Dify | Valeur |
| --- | --- |
| Paramètres → Fournisseur de modèles → OpenAI-API-compatible → Ajouter un modèle | Clé d'API : le jeton de la passerelle ; URL du point d'accès : `http://undenia-gateway:8787/openai/v1` ; Appel de fonctions : Tool Call ; Appel de fonctions en flux : pris en charge |
| Outils → MCP → Ajouter un serveur MCP (HTTP) | URL du serveur : `http://undenia-gateway:8787/mcp/<nom>` ; en-têtes : `Authorization` = `Bearer <jeton de la passerelle>` |
| Une application → Supervision → Traçage → OpenTelemetry (option) | Point d'accès : `http://undenia-gateway:8787/v1/otlp/traces` ; en-têtes : `{"Authorization": "Bearer <jeton>"}` ; nom de service : le nom de l'application dans les preuves |

Hors Docker Compose, faites tourner la passerelle là où l'API, le worker et le démon de plugins de Dify peuvent la joindre, utilisez son adresse à la place de `http://undenia-gateway:8787`, et autorisez son hôte dans le proxy SSRF de Dify (`SSRF_PROXY_ALLOW_PRIVATE_DOMAINS`, Dify 1.15 ou plus récent).

## Traces des applications

```bash
./token.sh dify-app-support "Dify : agent de support" > app-token.env
set -a; . ./app-token.env; set +a
python3 ../../configure_dify.py trace --app <id de l'application> --service-name agent-support
```

Les appels de modèle et d'outils de l'application, tels que Dify les a vus, deviennent des événements `llm.*` et `mcp.*` avec `data.source = "declared"`, attribués au jeton et nommant l'application dans `declared_agent_id`. Ils couvrent aussi ce qui ne passe jamais par la passerelle : les outils intégrés et les outils de plugins de Dify. `trace` active l'option de contenu de Dify pour que la passerelle puisse calculer l'empreinte des prompts et des sorties ; `--no-content` garde le contenu dans Dify.

## Ce qui est enregistré

| Dify fait | Événement |
| --- | --- |
| un appel de modèle, en flux ou non | `llm.request`, `llm.response` (`body_sha256`, `status`, jetons), observés |
| un appel de modèle refusé par le fournisseur | `llm.response` avec son code HTTP |
| un appel d'outil MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`), observés |
| un appel d'outil refusé par la politique de la passerelle | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| avec les traces : un span LLM | `llm.request`, `llm.response`, déclarés, `declared_agent_id` = l'application |
| avec les traces : un span d'outil (MCP, intégré, plugin, nœud d'outil) | `mcp.call`, `mcp.result` (`server: <application>:local`), déclarés |

Les événements observés sont attribués au jeton de l'espace de travail : Dify conserve les identifiants de modèles et les serveurs MCP par espace de travail. Les traces distinguent les applications.

## Le modèle de confiance, simplement

Les appels de modèle et MCP sont enregistrés parce qu'ils passent par la passerelle, qui signe ce qu'elle a vu : Dify ne peut ni les modifier ni les omettre tant qu'il utilise la passerelle. Les traces sont ce que Dify déclare avoir fait : la passerelle les signe et les chaîne sous le jeton de l'application, mais Dify pourrait en omettre. Si la passerelle est arrêtée, les appels de modèle et MCP échouent dans Dify au lieu de se faire sans être enregistrés ; les traces partent après chaque exécution, depuis le worker de Dify, et ne ralentissent ni ne cassent jamais une application.

## Empêcher le contournement

Un administrateur de Dify peut ajouter un fournisseur de modèles ou un serveur MCP qui n'utilise pas la passerelle. `configure_dify.py check` les liste, y compris les fournisseurs qui utilisent les identifiants hébergés par Dify. Gardez les clés de fournisseurs hors de Dify et bloquez l'accès direct aux fournisseurs, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la passerelle.

## Limites

- Les événements observés ne distinguent pas les applications d'un même espace de travail : activez les traces, ou utilisez un espace de travail par équipe.
- Les appels d'outils déclarés nomment l'outil mais pas son serveur MCP.
- Les outils intégrés et de plugins de Dify, les nœuds de code et de requête HTTP et la recherche dans les bases de connaissances ne passent pas par la passerelle : seules les traces les enregistrent.
- Dify 1.10 à 1.19 n'ont pas de fournisseur de traces OpenTelemetry.
- Dify garde les prompts et les réponses en clair dans ses propres journaux et sa base de données.
