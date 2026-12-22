---
title: Goose
description: Enregistrer chaque appel de modèle et chaque appel d'outil MCP de Goose en faisant passer son fournisseur et ses extensions par undenia-gateway.
---

[Goose](https://github.com/aaif-goose/goose) envoie ses appels de modèle à un fournisseur et ses appels d'outils à des extensions MCP. Il suffit de faire pointer les deux vers [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil un événement `mcp.call` et un événement `mcp.result`, observés et signés par la passerelle. Rien n'est installé dans Goose, et seuls des hash des prompts, des réponses, des arguments et des résultats d'outils sont chaînés.

Testé avec Goose 1.30.0 (plus ancienne version prise en charge), 1.64.0 et la dernière version publiée, chaque semaine. Le [plugin de hooks](#outils-intégrés-plugin-de-hooks) pour les outils intégrés demande Goose 1.34.0 ou plus récent.

## Installation

Il faut un `undenia-gateway` en service avec un upstream compatible OpenAI nommé `openai`, et un jeton par installation de Goose :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent goose-alice-laptop --name "Goose (alice, portable)" --ttl 86400
```

Donnez le jeton à Goose par son environnement :

```bash
export UNDENIA_TOKEN=<jeton de la passerelle>  # clé du fournisseur et extensions HTTP
export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN    # lu par undenia-gateway mcp-stdio
```

Lancez ensuite le script de configuration de [`integrations/goose`](https://github.com/undenia/undenia/tree/main/integrations/goose) :

```bash
uv run setup_goose.py install --gateway http://127.0.0.1:8787 \
  --model gpt-4o-mini --http github --set-default --strict
uv run setup_goose.py check --gateway http://127.0.0.1:8787
```

`install` écrit le fournisseur `undenia` (`custom_providers/undenia.json`), place chaque extension stdio derrière `undenia-gateway mcp-stdio`, fait pointer les extensions Streamable HTTP nommées avec `--http` vers le proxy `/mcp/<nom>` de la passerelle, fait d'`undenia` le fournisseur par défaut et désactive les extensions qui tournent dans Goose. L'ancien `config.yaml` est conservé, et `restore` le remet en place. `check` sort avec le code 1 et liste ce qui contourne encore la passerelle.

## Configuration à la main

Le fournisseur, dans `~/.config/goose/custom_providers/undenia.json` :

```json
{
  "name": "undenia",
  "engine": "openai",
  "display_name": "Undenia gateway",
  "api_key_env": "UNDENIA_TOKEN",
  "base_url": "http://127.0.0.1:8787/openai/v1/chat/completions",
  "models": [{ "name": "gpt-4o-mini", "context_limit": 128000 }],
  "supports_streaming": true,
  "requires_auth": true
}
```

Les extensions, dans `~/.config/goose/config.yaml` :

```yaml
GOOSE_PROVIDER: undenia
GOOSE_MODEL: gpt-4o-mini
extensions:
  filesystem:                      # serveur local, encapsulé
    type: stdio
    name: filesystem
    description: Fichiers du projet
    enabled: true
    cmd: undenia-gateway
    args: [mcp-stdio, --server, filesystem, --gateway, "http://127.0.0.1:8787",
           --, npx, -y, "@modelcontextprotocol/server-filesystem@2.4.3", /srv/project]
    env_keys: [UNDENIA_GATEWAY_TOKEN]
    timeout: 300
  github:                          # serveur distant, déclaré dans mcp.servers de la passerelle
    type: streamable_http
    name: github
    description: GitHub
    enabled: true
    uri: http://127.0.0.1:8787/mcp/github
    headers:
      Authorization: Bearer ${UNDENIA_TOKEN}
    env_keys: [UNDENIA_TOKEN]
    timeout: 300
```

Goose remplace `${UNDENIA_TOKEN}` à partir de l'environnement ou de son coffre de secrets : le jeton n'est jamais écrit dans un fichier. Le fournisseur OpenAI intégré à Goose fonctionne aussi : `GOOSE_PROVIDER=openai`, `OPENAI_HOST=http://127.0.0.1:8787`, `OPENAI_BASE_PATH=openai/v1/chat/completions`, `OPENAI_API_KEY=$UNDENIA_TOKEN`.

## La recette undenia-audited

```bash
goose run --recipe recipes/undenia-audited.yaml \
  --params task="Liste les fichiers du projet" --params workdir=/srv/project
```

La recette choisit le fournisseur `undenia` et liste ses extensions explicitement : Goose ne charge rien d'autre.

## Outils intégrés (plugin de hooks)

Le shell et l'éditeur de fichiers de `developer`, comme les autres extensions `platform`, tournent dans Goose : leurs appels n'atteignent jamais la passerelle. Pour les garder actifs *et* dans la preuve, installez le plugin [`undenia-goose-hooks`](https://github.com/undenia/undenia/tree/main/integrations/goose-hooks) (Goose 1.34.0 ou plus récent). Ses hooks `PostToolUse` / `PostToolUseFailure` déclarent chaque appel à la passerelle sous la forme `mcp.call` + `mcp.result` avec le serveur `goose:local`, uniquement des hash :

```bash
pipx install undenia-goose-hooks
undenia-goose-hooks install --endpoint https://gateway.example.com --agent-id goose-alice-laptop
undenia-goose-hooks check
uv run setup_goose.py check --gateway http://127.0.0.1:8787 --allow-hooks
```

`install` écrit le plugin dans `~/.agents/plugins/undenia/`, où Goose le trouve à son prochain démarrage. Il lit le jeton dans `UNDENIA_TOKEN` (ou dans un `--token-file` en mode 600) et ignore les extensions qui passent déjà par la passerelle : rien n'est enregistré deux fois. `--mode pre-and-post` déclare aussi chaque appel avant l'exécution de l'outil. `check --allow-hooks` accepte les extensions internes à Goose dès que le plugin est en place.

Le hook ne casse jamais Goose : il se termine toujours avec le code 0, n'écrit rien sur la sortie standard et abandonne au bout de `--timeout` secondes (2 par défaut). Un événement perdu est journalisé sans contenu et compté, et le compte part avec les événements suivants. Goose 1.34 à 1.47 n'envoie pas d'identifiant d'appel d'outil, et Goose avant 1.64 ne transmet pas le résultat de l'outil aux hooks : les résultats sont alors déclarés avec `result_missing: true`.

Ces événements sont **déclarés** par un processus qui tourne sous le compte de l'utilisateur de Goose, et non observés par la passerelle : qui contrôle ce compte peut retirer le plugin ou envoyer de fausses déclarations. `--strict` (outils intégrés désactivés) reste la configuration la plus sûre.

## Ce qui est enregistré

| Ce que fait Goose | Événement |
| --- | --- |
| un appel de modèle, en streaming ou non | `llm.request`, `llm.response` (`body_sha256`, `status`, jetons) |
| un appel de modèle refusé par le fournisseur | `llm.response` avec son statut HTTP |
| un appel d'outil MCP | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| un appel d'outil refusé par la politique de la passerelle | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| un appel d'outil qui attend une validation humaine | `approval.requested`, `approval.decided` |
| un appel d'outil intégré, avec le plugin de hooks | `mcp.call`, `mcp.result` (`server: goose:local`, déclarés) |

Chaque événement est attribué à l'agent du jeton de la passerelle.

## Le modèle de confiance, en clair

Goose ne rapporte rien lui-même : la passerelle voit les appels parce qu'ils passent par elle, et signe ce qu'elle a vu. Quelqu'un qui contrôle la machine de Goose peut cesser d'utiliser la passerelle, mais ne peut pas lui faire signer un appel qui ne l'a pas traversée. Si la passerelle est arrêtée, les appels de modèle et les appels d'outils encapsulés échouent : rien ne se passe sans être enregistré.

## Empêcher le contournement

Les extensions de type `builtin` ou `platform` (le shell et l'éditeur de `developer`, `extensionmanager`, `summon`…) tournent dans Goose : la passerelle ne voit pas leurs appels. `--strict` les désactive et `check` signale celles qui sont actives, sauf si le [plugin de hooks](#outils-intégrés-plugin-de-hooks) les déclare et que vous passez `--allow-hooks`. Ne laissez pas de clé de fournisseur sur la machine de Goose et bloquez l'accès direct aux fournisseurs, comme l'explique la section [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la passerelle.

## Limites

- Les extensions `builtin` et `platform` ne sont pas enregistrées par la passerelle ; le plugin de hooks ne fait que les déclarer.
- Les journaux locaux de Goose gardent les prompts et les réponses en clair sur la machine de Goose.
- Goose sait exporter des traces OpenTelemetry, mais elles contiennent les prompts dans des champs hérités même quand la capture du contenu est désactivée, et le récepteur OpenTelemetry d'Undenia n'est pas encore disponible.
- Le fichier du fournisseur `undenia` doit exister sur la machine : une recette ne peut pas fixer l'URL d'un fournisseur.
