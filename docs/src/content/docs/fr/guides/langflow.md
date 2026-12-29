---
title: Langflow
description: Enregistrer chaque appel de modèle, chaque appel d'outil MCP et chaque appel d'outil intégré de vos flux Langflow, en pointant le fournisseur, les serveurs MCP et le traceur de Langflow vers undenia-gateway.
---

[Langflow](https://www.langflow.org) permet de construire des agents et des flux visuellement. Pointez vers `undenia-gateway` trois éléments que Langflow possède déjà, et chaque exécution est enregistrée comme une preuve infalsifiable :

| Dans Langflow | Pointe vers | Enregistré comme |
| --- | --- | --- |
| Le fournisseur OpenAI (Agent, Language Model et les autres composants qui choisissent un modèle dans la liste des fournisseurs) | le proxy LLM de la passerelle | `llm.request` + `llm.response`, **observés** : signés par la passerelle, qui a vu l'appel |
| Les serveurs MCP (composant MCP Tools, outils MCP des agents) | le proxy MCP de la passerelle | `mcp.call` + `mcp.result`, **observés**, avec la politique d'outils de la passerelle (autoriser, refuser, approbation) |
| Le traceur Arize Phoenix intégré | le [récepteur OpenTelemetry](/fr/guides/otel/) de la passerelle | événements `llm.*` et `mcp.*`, **déclarés** : les outils intégrés de Langflow (calculatrice, URL, requête API...), les composants personnalisés utilisés comme outils, et chaque appel de modèle tel que Langflow l'a vu |

Rien à installer côté Undenia en dehors de la passerelle : aucun paquet, quelques variables d'environnement et un réglage par serveur MCP.

Testé avec Langflow 1.13.3 et 1.14.1 (versions prises en charge : 1.13.3 et suivantes, avant 2), sans interface et par l'API.

## Configuration

Émettez un jeton de passerelle pour le déploiement Langflow (`undenia-gateway token --agent langflow-comptabilite --ttl 86400 ...`), puis démarrez Langflow avec cet environnement (`langflow run --env-file langflow.env`, `env_file:` dans Docker Compose, ou un Secret Kubernetes) :

```bash
# Appels de modèle par le proxy LLM.
OPENAI_API_KEY=<jeton de passerelle>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS=gateway.example.com

# Traceur Phoenix de Langflow vers le récepteur.
PHOENIX_COLLECTOR_ENDPOINT=https://gateway.example.com/v1/otlp/traces#
PHOENIX_API_KEY=<jeton de passerelle>
ARIZE_PHOENIX_BATCH=true
OTEL_SERVICE_NAME=langflow-comptabilite
```

- Langflow copie `OPENAI_API_KEY` dans une variable globale au démarrage ; `OPENAI_BASE_URL` envoie le fournisseur OpenAI vers la passerelle. Langflow refuse d'envoyer une clé issue de son propre environnement à un autre hôte qu'`api.openai.com`, sauf si cet hôte figure dans `LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS` (écrivez `http://hôte` pour un hôte joint en HTTP simple).
- Si la passerelle a une adresse privée (RFC 1918, boucle locale), ajoutez-la aussi à `LANGFLOW_SSRF_ALLOWED_HOSTS` : par défaut, Langflow bloque les URL de fournisseur et de serveur MCP situées sur un réseau interne.
- Le `#` final de `PHOENIX_COLLECTOR_ENDPOINT` compte : le traceur ajoute `/v1/traces` à l'adresse, et le `#` en fait un fragment d'URL, qui n'est jamais envoyé ; les spans arrivent donc sur `/v1/otlp/traces`.
- `ARIZE_PHOENIX_BATCH=true` est obligatoire. Sans lui, le traceur envoie chaque span sur le chemin du flux, une requête par span : une passerelle lente ralentit alors chaque exécution, et un Langflow chargé atteint la limite de débit par jeton de la passerelle.
- `OTEL_SERVICE_NAME` nomme le déploiement dans les événements (`via`, `server = <nom>:local`).

Enregistrez ensuite chaque serveur MCP avec l'URL de la passerelle, une fois pour toutes, dans **Settings → MCP Servers** : URL `https://gateway.example.com/mcp/<nom>`, en-tête `Authorization: Bearer <jeton de passerelle>`. Le serveur doit être déclaré dans `mcp.servers` de la passerelle. La même chose par script, avec l'API de Langflow :

```bash
export LANGFLOW_API_KEY=...      # Settings → Langflow API Keys
export UNDENIA_TOKEN=...         # le jeton de passerelle
python configure.py --langflow http://127.0.0.1:7860 --gateway https://gateway.example.com --mcp github
```

[`configure.py`](https://github.com/undenia/undenia/blob/main/integrations/langflow/examples/configure.py) (bibliothèque standard uniquement) peut aussi enregistrer la passerelle comme fournisseur OpenAI avec `--openai`, à la place de l'environnement. Langflow vérifie une nouvelle clé de fournisseur par un petit appel de modèle (prompt `test`) à l'adresse de base du fournisseur : le script enregistre d'abord l'adresse de base, et cet appel est enregistré par la passerelle comme tous les autres. L'environnement d'exemple est [`langflow.env`](https://github.com/undenia/undenia/blob/main/integrations/langflow/examples/langflow.env).

Les flux ne changent pas. Les composants qui choisissent un modèle dans la liste des fournisseurs de Langflow passent par la passerelle dès que le fournisseur pointe vers elle ; le composant OpenAI a son propre champ « OpenAI API Base » pour la même chose.

## Ce qui est enregistré

| Source | Événements Undenia | Remarques |
| --- | --- | --- |
| appel de modèle, par le proxy LLM | `llm.request` + `llm.response` | observés : modèle, statut, jetons, `body_sha256` des octets envoyés et reçus, appels en flux compris ; un appel en échec garde le statut du fournisseur (400, 429...) |
| appel d'outil MCP, par le proxy MCP | `mcp.call` + `mcp.result` | observés : serveur, outil, `args_sha256`, `result_sha256`, `status` (`ok`, `tool_error`, `blocked`...) et la décision de la politique |
| span d'appel de modèle (`ChatOpenAI`, `Language Model`) | `llm.request` + `llm.response` | déclarés : `provider`, `model`, `tokens_in`, `tokens_out`, `finish_reasons`, empreintes des messages et de la réponse |
| span d'appel d'outil (outils intégrés, composants personnalisés, outils MCP) | `mcp.call` + `mcp.result` | déclarés : `tool`, `server` = `<OTEL_SERVICE_NAME>:local`, `call_id` (l'identifiant du span), `args_sha256`, `result_sha256` |
| appel de modèle ou d'outil en échec | `error` | le type d'exception (`ValueError`...) et `error_message_sha256` ; le message lui-même n'est pas enregistré |
| exécutions de composants, span d'exécution | aucun | contexte |

Chaque événement est attribué à l'agent du jeton de passerelle. Les appels d'outils MCP apparaissent deux fois, observés par le proxy et déclarés par le traceur, ce qui permet de comparer ce que Langflow a rapporté avec ce qui s'est réellement passé.

## Capture du contenu

Les proxys calculent l'empreinte de ce qui les traverse, et ne stockent les corps que selon les réglages `recording` de la passerelle (chiffrés, expurgés). Le traceur place les prompts, les réponses, les arguments et les résultats des outils dans ses spans, en clair, envoyés sous TLS à la passerelle, qui n'en garde que les empreintes SHA-256 et jette le reste dès la réception. Langflow masque les champs nommés comme `api_key` ou `password` dans les entrées des composants avant qu'ils n'atteignent le traceur. Si le contenu ne doit jamais atteindre le récepteur de la passerelle, réglez `otlp.content: reject` sur la passerelle : les spans du traceur sont alors refusés, et les événements observés des proxys restent.

## Identité de l'agent

Le jeton de passerelle fait l'identité : un jeton par déploiement Langflow, ou par équipe. Le nom du flux ne figure que sur le span d'exécution, que le récepteur ne lit pas : les événements déclarés portent donc le nom du service comme `declared_agent_id`. Pour une identité par flux, donnez à chaque équipe ou à chaque flux son propre utilisateur Langflow, avec son propre jeton de passerelle dans ses variables globales et ses réglages de serveurs MCP.

## Comportement en cas de panne

- **Proxys** : la passerelle est sur le chemin des appels. Si elle est en panne, les appels de modèle et MCP échouent, comme ils échoueraient si le fournisseur l'était ; si un événement ne peut pas être enregistré, l'appel est refusé (échec fermé).
- **Traceur** : avec `ARIZE_PHOENIX_BATCH=true`, les spans partent d'un fil d'exécution en arrière-plan. Une passerelle lente, qui refuse le jeton (401), limite (429), échoue (500, 503) ou est injoignable ne casse ni ne ralentit jamais une exécution ; les tests le chronomètrent sur un vrai Langflow. Les spans encore en file quand Langflow s'arrête (jusqu'à 5 secondes) sont perdus.

## Limites

- Chaque exécution d'un composant Language Model apparaît aussi comme un appel de modèle déclaré avec `model = unknown` (le span propre de Langflow pour le composant, à côté de l'appel de modèle lui-même). Reconnaissable et sans conséquence ; une correction du récepteur est prévue.
- Les événements déclarés portent le nom de `OTEL_SERVICE_NAME`, pas celui du flux.
- La partie traceur demande Langflow 1.13.3 ou plus récent : les versions antérieures mélangent les spans de flux exécutés en même temps. Les proxys fonctionnent avec toutes les versions.
- L'export OpenTelemetry propre à Langflow (`OTEL_EXPORTER_OTLP_*`) ne transporte que la télémétrie applicative (requêtes, durées d'exécution), jamais les prompts ni les appels d'outils : il ne remplace pas le traceur.
- Le traceur Traceloop, lui aussi intégré à Langflow, atteint aussi le récepteur, mais Langflow envoie ses spans sans les regrouper, sur le chemin du flux : utilisez le traceur Phoenix.
