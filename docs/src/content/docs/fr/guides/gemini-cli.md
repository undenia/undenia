---
title: Gemini CLI
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de Gemini CLI en faisant passer ses appels à l'API Gemini et ses serveurs MCP par undenia-gateway.
---

[Gemini CLI](https://github.com/google-gemini/gemini-cli) envoie ses appels de modèle à l'API Gemini, à une adresse qu'il lit dans son environnement, et ses appels d'outils à des serveurs MCP. Faites passer les deux par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil MCP un `mcp.call` et un `mcp.result`, observés et signés par la passerelle. Rien n'est installé dans Gemini CLI, aucune clé Google ne se trouve sur le poste du développeur, et seules les empreintes des prompts, des réponses, des arguments et des résultats d'outils sont chaînées.

Testé avec Gemini CLI 0.70.0 (version minimale prise en charge), 0.74.1 et la dernière version chaque semaine.

## Installation

Il vous faut un `undenia-gateway` en marche, avec un fournisseur amont générique pour l'API Gemini. La passerelle détient la vraie clé d'API Google et l'envoie dans l'en-tête `x-goog-api-key` :

```yaml
upstreams:
  - name: gemini
    kind: generic
    provider: google
    base_url: https://generativelanguage.googleapis.com
    api_key: { env: GEMINI_API_KEY }   # la vraie clé, sur la passerelle seulement
    auth_header: x-goog-api-key
```

Émettez un jeton par installation de Gemini CLI :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent gemini-alice-laptop --name "Gemini CLI (alice, portable)" --ttl 86400
```

Donnez à Gemini CLI l'adresse de la passerelle et le jeton par son environnement. Gemini CLI n'a pas de réglage pour l'adresse de l'API, seulement cette variable ; il envoie `GEMINI_API_KEY` dans l'en-tête `x-goog-api-key`, que la passerelle accepte comme jeton de l'agent :

```bash
export GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:8787/gemini
export GEMINI_API_KEY=<jeton de la passerelle>
export UNDENIA_GATEWAY_TOKEN=$GEMINI_API_KEY   # serveurs MCP et télémétrie
```

Lancez ensuite le script d'installation de [`integrations/gemini-cli`](https://github.com/undenia/undenia/tree/main/integrations/gemini-cli) (bibliothèque standard seulement), avec `undenia-gateway` dans le `PATH` :

```bash
python3 setup_gemini.py install --gateway http://127.0.0.1:8787 --http github
python3 setup_gemini.py check --gateway http://127.0.0.1:8787
```

`install` modifie `~/.gemini/settings.json` (ou le fichier donné par `--settings`). Il choisit l'authentification par clé d'API Gemini, enveloppe chaque serveur MCP stdio avec `undenia-gateway mcp-stdio`, dirige les serveurs distants nommés par `--http` vers le proxy `/mcp/<nom>` de la passerelle et retire leur identifiant (les entrées viennent de `undenia-gateway mcp-config --client gemini`), active le masquage des variables d'environnement de Gemini CLI pour que les commandes qu'il lance ne puissent pas lire le jeton, et désactive les statistiques d'usage que Gemini CLI envoie à Google ainsi que l'export des prompts en clair. Le fichier précédent est conservé, et `restore` le remet en place. `check` lit les réglages utilisateur et système ainsi que l'environnement, sort avec le code 1 et liste ce qui contourne encore la passerelle.

Les serveurs MCP stdio ne démarrent que dans un dossier auquel Gemini CLI fait confiance.

## Configuration à la main

Dans `~/.gemini/settings.json` :

```json
{
  "security": {
    "auth": { "selectedType": "gemini-api-key" },
    "environmentVariableRedaction": { "enabled": true, "allowed": ["UNDENIA_GATEWAY_TOKEN"] }
  },
  "privacy": { "usageStatisticsEnabled": false },
  "mcpServers": {
    "filesystem": {
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "$UNDENIA_GATEWAY_TOKEN" }
    },
    "github": {
      "httpUrl": "http://127.0.0.1:8787/mcp/github",
      "headers": { "Authorization": "Bearer $UNDENIA_GATEWAY_TOKEN" }
    }
  }
}
```

Gemini CLI remplace `$VAR` et `${VAR}` par la valeur de la variable au chargement de ses réglages : le fichier nomme la variable et ne contient jamais le jeton. `undenia-gateway mcp-config --client gemini --server <nom>` affiche les entrées MCP. L'identifiant du serveur distant reste sur la passerelle (`mcp.servers[].bearer`).

## Rendre le passage obligatoire

Gemini CLI lit un fichier de réglages système qui l'emporte sur les réglages de l'utilisateur et du projet : `/etc/gemini-cli/settings.json` sous Linux, ou le chemin donné par `GEMINI_CLI_SYSTEM_SETTINGS_PATH`. Il ignore ce fichier si un répertoire au-dessus est modifiable par d'autres utilisateurs. L'[exemple](https://github.com/undenia/undenia/blob/main/integrations/gemini-cli/config/system-settings.json) fixe l'authentification (`security.auth.selectedType` et `enforcedType`), définit les serveurs MCP qui passent par la passerelle et n'autorise qu'eux (`mcp.allowed`), et fixe les réglages de masquage, de confidentialité et de télémétrie. Les utilisateurs ne peuvent alors ni se connecter avec un compte Google ni démarrer un serveur MCP qui contourne la passerelle. L'adresse de l'API est une variable d'environnement : définissez-la dans l'environnement que votre parc fournit aux développeurs, gardez les identifiants Google hors des postes et bloquez la sortie directe vers les API de Google.

## OpenTelemetry

Gemini CLI exporte des traces, des journaux et des métriques. Avec `telemetry.logPrompts` désactivé, comme l'écrit le script, ils contiennent des noms, des noms d'outils, des identifiants d'appel, des durées, des nombres de jetons et des modèles, mais aucun prompt, réponse, commande, argument ni résultat. Avec `logPrompts` activé, la valeur par défaut de Gemini CLI dès que la télémétrie est active, les spans et les journaux portent le prompt, la réponse ainsi que les arguments et résultats d'outils en clair. Dans les deux cas, les attributs de ressource contiennent la ligne de commande (donc un prompt passé avec `-p`), le nom de l'utilisateur et le nom de la machine : n'envoyez cette télémétrie qu'à un collecteur de confiance.

`install --otel` envoie les traces et les journaux à l'écouteur OTLP/gRPC de la passerelle (`otlp.grpc_listen` dans sa configuration, port 4317 sur la machine de la passerelle par défaut, `--otlp-endpoint` pour une autre adresse), authentifiés par `"otlpHeaders": {"Authorization": "Bearer ${UNDENIA_GATEWAY_TOKEN}"}`. OTLP/HTTP fonctionne aussi : indiquez `"otlpProtocol": "http"` et `"otlpEndpoint": "https://<passerelle>/v1/otlp"` (Gemini CLI ajoute `/v1/traces`, `/v1/logs` et `/v1/metrics`, que le récepteur sert). Les métriques sont acceptées puis ignorées.

Le récepteur transforme chaque appel d'outil intégré (span `tool_call` : commande shell, écriture ou modification de fichier, lecture de fichier...) en `mcp.call` + `mcp.result` déclarés, avec `server` = `gemini-cli:local`, le nom de l'outil et l'identifiant d'appel de Gemini CLI, et chaque appel de modèle (span `llm_call`) en `llm.request` + `llm.response` déclarés, avec le modèle et les nombres de jetons. Avec `logPrompts` désactivé, les événements d'outil ne portent que des noms (`args_missing`, `result_missing`) ; activé, le récepteur hache les arguments et les résultats dès réception et n'en garde que les empreintes (le contenu traverse quand même le réseau en clair jusqu'à la passerelle : c'est pourquoi le script laisse `logPrompts` désactivé et `check` le signale s'il est activé). Les outils MCP (`mcp_<serveur>_<outil>`) ne donnent pas d'événement déclaré : la passerelle les observe déjà. Ces événements sont déclarés par Gemini CLI, chaînés et signés par la passerelle, et attribués à l'agent du jeton qui les a envoyés.

## Ce qui est enregistré

| Gemini CLI fait | Événement |
| --- | --- |
| un appel de modèle (`streamGenerateContent`, en flux) | `llm.request`, `llm.response` (`endpoint` avec le nom du modèle, `body_sha256`, `status`) |
| un appel de modèle refusé par le fournisseur | `llm.response` avec son statut HTTP |
| un appel d'outil MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| un appel d'outil refusé par la politique de la passerelle | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| un appel d'outil qui demande une validation humaine | `approval.requested`, `approval.decided` |
| un outil intégré (commande shell, écriture ou modification de fichier), avec `--otel` | `mcp.call`, `mcp.result` déclarés depuis la télémétrie de Gemini CLI (`server: gemini-cli:local`, `tool`, `call_id` ; empreintes des arguments et du résultat seulement avec `logPrompts` activé) ; sans télémétrie, ses arguments et son résultat font partie de la requête de modèle suivante, enregistrée par empreinte |

Chaque événement est attribué à l'agent du jeton de la passerelle. L'API Gemini nomme le modèle dans l'URL et décrit l'usage des jetons dans `usageMetadata` : la passerelle lit les deux pour un upstream `generic`, si bien que les appels de modèle portent `model` (le modèle demandé, puis la version qui a répondu), `stream` et `tokens_in` / `tokens_out` (les jetons de sortie incluent ceux de réflexion).

## Modèle de confiance, en clair

Gemini CLI ne déclare rien lui-même : la passerelle voit les appels parce qu'ils passent par elle, et signe ce qu'elle a vu. Quelqu'un qui contrôle le poste peut cesser d'utiliser la passerelle, mais ne peut pas lui faire signer un appel qui n'est pas passé par elle. Si la passerelle est arrêtée, les appels de modèle et les appels d'outils enveloppés échouent : rien ne se passe sans être enregistré. Gemini CLI réessaie une connexion qui échoue pendant quelques minutes ; `general.maxAttempts` et `general.retryFetchErrors: false` le font abandonner plus tôt. Si le récepteur de télémétrie est arrêté, Gemini CLI affiche seulement une erreur.

## Empêcher le contournement

Les outils intégrés (le shell, l'écriture et la modification de fichiers, `web_fetch`) s'exécutent dans Gemini CLI, donc la passerelle ne peut pas les voir comme des appels d'outils : limitez-les avec les réglages d'outils, d'approbation et de bac à sable de Gemini CLI, que les réglages système peuvent imposer. La connexion avec un compte Google, Vertex AI et les identifiants de Cloud Shell appellent Google directement : `enforcedType` les refuse et `check` les signale. Les extensions peuvent apporter leurs propres serveurs MCP : gardez `mcp.allowed` dans les réglages système. Gardez les clés Google hors des postes et bloquez la sortie directe vers les fournisseurs, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la passerelle ; le jeton de la passerelle ne sert à rien chez Google.

## Limites

- Les outils intégrés ne sont enregistrés qu'avec la télémétrie (`--otel`, avec `telemetry.traces`), comme événements déclarés ; leurs arguments et résultats ne sont hachés qu'avec `logPrompts` activé. Une commande shell en échec (code de sortie non nul) n'est pas marquée en échec : Gemini CLI l'indique dans la sortie de l'outil, pas dans le statut du span.
- L'historique local de Gemini CLI garde les prompts et les réponses en clair sur le poste.
- Vertex AI et la connexion avec un compte Google ne sont pas couverts : seule l'authentification par clé d'API Gemini passe par la passerelle.
- Gemini CLI 0.65 à 0.69 font passer les appels de modèle et les serveurs MCP stdio, mais leur client MCP échoue sur le point d'accès Streamable HTTP de la passerelle ; les versions antérieures à 0.65 ne peuvent pas authentifier leur télémétrie.
