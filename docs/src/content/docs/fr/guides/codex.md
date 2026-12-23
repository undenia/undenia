---
title: Codex CLI
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de Codex CLI en faisant passer son fournisseur de modèles et ses serveurs MCP par undenia-gateway.
---

[Codex CLI](https://github.com/openai/codex) envoie ses appels de modèle à un fournisseur configurable et ses appels d'outils à des serveurs MCP. Faites passer les deux par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil MCP un `mcp.call` et un `mcp.result`, observés et signés par la passerelle. Rien n'est installé dans Codex, et seules les empreintes des prompts, des réponses, des arguments et des résultats d'outils sont chaînées.

Testé avec Codex CLI 0.170.0 (version minimale prise en charge), 0.179.0 et la dernière version chaque semaine.

## Installation

Il vous faut un `undenia-gateway` en marche, avec un fournisseur amont compatible OpenAI nommé `openai`, et un jeton par installation de Codex :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent codex-alice-laptop --name "Codex (alice, portable)" --ttl 86400
```

Donnez le jeton à Codex par son environnement :

```bash
export UNDENIA_TOKEN=<jeton de la passerelle>  # appels de modèle
export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN     # serveurs MCP
```

Pour les longues sessions, une tâche de rotation peut écrire le jeton dans un fichier (`undenia-gateway token ... --out ~/.config/undenia/gateway-token`) ; passez `--token-file` au script et le jeton est relu avant chaque usage.

Lancez ensuite le script de [`integrations/codex`](https://github.com/undenia/undenia/tree/main/integrations/codex), avec `undenia-gateway` dans le `PATH` :

```bash
uv run setup_codex.py install --gateway http://127.0.0.1:8787 --http github
uv run setup_codex.py check --gateway http://127.0.0.1:8787
```

`install` modifie `~/.codex/config.toml` en conservant vos commentaires. Il déclare le fournisseur `undenia` et en fait le fournisseur par défaut, enveloppe chaque serveur MCP stdio avec `undenia-gateway mcp-stdio`, dirige les serveurs Streamable HTTP indiqués par `--http` vers le proxy `/mcp/<nom>` de la passerelle (les entrées viennent de `undenia-gateway mcp-config --client codex`), masque les variables `UNDENIA_*` aux commandes que Codex exécute et coupe l'envoi des métriques intégrées de Codex vers OpenAI. L'ancien fichier est conservé, et `restore` le remet en place. `check` sort avec le code 1 et liste ce qui contourne encore la passerelle.

## Configuration à la main

Dans `~/.codex/config.toml` :

```toml
model_provider = "undenia"

[model_providers.undenia]
name = "Undenia gateway"
base_url = "http://127.0.0.1:8787/openai/v1"
env_key = "UNDENIA_TOKEN"
wire_api = "responses"

[shell_environment_policy]
exclude = ["UNDENIA_*"]          # les commandes lancées par Codex ne voient pas le jeton

[mcp_servers.filesystem]          # serveur local, enveloppé
command = "undenia-gateway"
args = ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
        "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"]
env_vars = ["UNDENIA_GATEWAY_TOKEN"]

[mcp_servers.github]              # serveur distant, déclaré dans mcp.servers de la passerelle
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

`undenia-gateway mcp-config --client codex --server <nom>` affiche les entrées MCP. Le jeton n'est jamais écrit dans le fichier, et l'identifiant du serveur distant reste sur la passerelle.

## Rendre la configuration obligatoire

Codex lit un fichier d'administration que les utilisateurs ne peuvent pas surcharger : `/etc/codex/requirements.toml` sous Linux et macOS, ou la configuration gérée de la plateforme. L'[exemple](https://github.com/undenia/undenia/blob/main/integrations/codex/config/requirements.toml) impose le fournisseur `undenia` (`model_provider`, `allowed_model_providers`, `[model_providers.undenia]`) et liste les serveurs MCP autorisés à démarrer : les serveurs locaux dont la commande est `undenia-gateway`, les serveurs distants à l'adresse de la passerelle. Tout autre serveur est refusé, et ni les profils ni les options `-c` ne peuvent choisir un autre fournisseur.

## OpenTelemetry

Codex exporte deux sortes de télémétrie. Ses **traces** contiennent les noms des spans et des outils, les identifiants d'appel, les durées, le nombre de jetons et des tailles, mais aucun prompt, commande, argument ni résultat. Ses **événements de journal** contiennent en clair les arguments des outils et les 2 premiers Kio de chaque résultat.

`install --otel --token-file <fichier>` envoie les deux au récepteur de la passerelle (`/v1/otlp/traces` et `/v1/otlp/logs`), authentifiés par `undenia-gateway mcp-headers` (Codex ne sait pas lire une variable dans les en-têtes OTel). Le récepteur fait de chaque appel d'outil de Codex, outils intégrés compris, un événement `mcp.call` et un événement `mcp.result` déclarés par Codex :

- `server` vaut `codex:local` pour un outil intégré (commande shell, modification de fichier...) et le nom du serveur MCP pour un outil MCP ; `tool` et `call_id` sont ceux de Codex ;
- `status` vaut `ok`, ou `error` (avec `error: tool_failed`) quand Codex signale que l'appel a échoué ;
- `args_sha256` et `result_sha256` sont des empreintes de l'événement de journal `codex.tool_result` de l'appel : le récepteur calcule l'empreinte des arguments et du résultat dès que le journal arrive et ne garde ni l'un ni l'autre. Le résultat est l'aperçu de Codex, coupé à `otel.tool_result.max_bytes` (2 Kio par défaut) ; `result_truncated: true` indique qu'il a été coupé.

Un span d'appel d'outil attend son événement de journal, que Codex exporte à part, jusqu'à `otlp.logs_wait_ms` (2 secondes par défaut) ; sans lui, les empreintes sont marquées manquantes (`args_missing`, `result_missing`). Les autres spans et événements de journal de Codex ne donnent aucun événement. N'envoyez les événements de journal de Codex qu'à la passerelle ou à un collecteur de confiance.

## Ce qui est enregistré

| Codex fait | Événement |
| --- | --- |
| un appel de modèle (API Responses, en flux) | `llm.request`, `llm.response` (`body_sha256`, `status`, jetons) |
| un appel de modèle refusé par le fournisseur | `llm.response` avec son statut HTTP |
| un appel d'outil MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| un appel d'outil refusé par la politique de la passerelle | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| un appel d'outil qui demande une validation humaine | `approval.requested`, `approval.decided` |
| un outil intégré (commande shell, modification de fichier) | avec `--otel` : `mcp.call`, `mcp.result` déclarés par Codex (`server: codex:local`) ; sinon pas d'événement propre, ses arguments et son résultat font partie de la requête de modèle suivante, enregistrée par empreinte |
| tout appel d'outil, avec `--otel` | aussi `mcp.call`, `mcp.result` déclarés par Codex, par le récepteur OTLP (`convention: codex`) |

Chaque événement est attribué à l'agent du jeton de la passerelle. Avec `--otel`, un appel d'outil MCP apparaît deux fois : observé par la passerelle sur le chemin du serveur, et déclaré par Codex. Les comparer révèle un appel qui n'est pas passé par la passerelle.

## Modèle de confiance, en clair

Les appels de modèle et d'outils MCP ne sont pas déclarés par Codex : la passerelle les voit parce qu'ils passent par elle, et signe ce qu'elle a vu. Les appels d'outils issus de la télémétrie de Codex (`--otel`) sont ce que Codex déclare : signés par la passerelle et attribués au jeton, mais pas observés. Quelqu'un qui contrôle la machine de Codex peut cesser d'utiliser la passerelle, mais ne peut pas lui faire signer un appel qui ne l'a pas traversée. Si la passerelle est arrêtée, les appels de modèle et les appels d'outils enveloppés échouent : rien ne se passe sans être enregistré. Codex retente la connexion sans fin ; `features.unbounded_connection_retries = false` le fait abandonner aussitôt. Si le récepteur de télémétrie est arrêté, Codex affiche seulement un avertissement.

## Empêcher le contournement

Les outils intégrés (le shell, qui sert aussi à modifier des fichiers) s'exécutent dans Codex : la passerelle ne peut pas les observer. Avec `--otel`, Codex les déclare ; limitez-les avec les réglages de bac à sable et d'approbation de Codex. Les profils, `--oss`, `-c model_provider=...` et la connexion ChatGPT peuvent choisir un autre fournisseur : `check` signale les profils, et `requirements.toml` l'emporte sur tous. Ne laissez pas de clés de fournisseur sur la machine de Codex et bloquez l'accès direct aux fournisseurs, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la passerelle.

## Limites

- Les outils intégrés ne sont enregistrés comme des événements à part qu'avec `--otel`, déclarés par Codex ; l'empreinte de leur résultat couvre l'aperçu de Codex (2 Kio par défaut), pas le résultat entier. Un appel d'outil que Codex interrompt avant la fin n'a pas d'événement `codex.tool_result` et n'est pas enregistré.
- L'historique local de Codex garde les prompts et les réponses en clair sur sa machine.
- Avec un exportateur de journaux OTLP configuré, Codex demande au fournisseur le coût des tours en passant par la passerelle ; ces échanges sont enregistrés avec leur propre `endpoint`.
- Codex 0.160 fait passer les appels de modèle et MCP mais ne sait pas authentifier l'export de ses traces ; Codex 0.140 ne sait pas utiliser un fichier de jeton pour les serveurs MCP distants.
