---
title: Docker MCP Gateway
description: Enregistrer chaque appel d'outil passé par Docker MCP Gateway en plaçant undenia-gateway devant lui, en HTTP ou en stdio.
---

[Docker MCP Gateway](https://github.com/docker/mcp-gateway) exécute des serveurs MCP dans des conteneurs et les présente à votre assistant comme un seul serveur MCP. Placez [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) devant lui : chaque appel d'outil devient un événement `mcp.call` et un événement `mcp.result`, chaînés et signés. Seuls des hash des arguments et des résultats sont conservés.

Il n'y a rien à installer dans Docker. Testé avec l'image officielle 0.40.4 et 0.44.3, et avec la dernière version chaque semaine.

## Nommer clairement les outils

`undenia-gateway` voit Docker MCP Gateway comme un seul serveur. Deux de ses fonctions décident de ce que dit la preuve :

```bash
docker mcp feature enable tool-name-prefix
docker mcp feature disable dynamic-tools
```

Avec la première, un outil porte le nom de son serveur, par exemple `github__create_issue`. La seconde permet à un modèle de lancer un outil à travers un autre, `mcp-exec` : la preuve dirait alors `mcp-exec`, et le vrai nom ne serait que dans les arguments hachés. Elle est activée par défaut.

## Votre assistant démarre le gateway (stdio)

C'est le cas le plus courant. `undenia-gateway mcp-stdio` démarre Docker MCP Gateway et fait vérifier et enregistrer chaque appel. Dans la configuration de votre client MCP ([`mcp.json`](https://github.com/undenia/undenia/blob/main/integrations/docker-mcp-gateway/config/mcp.json)), remplacez l'entrée `docker` par :

```json
{
  "mcpServers": {
    "docker": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": [
        "mcp-stdio",
        "--server",
        "docker",
        "--gateway",
        "http://127.0.0.1:8787",
        "--",
        "docker",
        "mcp",
        "gateway",
        "run"
      ],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

`undenia-gateway mcp-config --client <client> --server docker -- docker mcp gateway run` affiche la même entrée pour votre client : voir [Clients MCP](/fr/guides/mcp-clients/).

## Le gateway tourne comme un service (HTTP)

Démarrez Docker MCP Gateway avec un jeton de votre choix :

```bash
export MCP_GATEWAY_AUTH_TOKEN=$(openssl rand -hex 32)
docker mcp gateway run --transport streaming --port 8811
```

Ajoutez-le à la configuration d'`undenia-gateway` ([`gateway.yaml`](https://github.com/undenia/undenia/blob/main/integrations/docker-mcp-gateway/config/gateway.yaml)), avec la même valeur dans `DOCKER_MCP_TOKEN` :

```yaml
# Add to the configuration of undenia-gateway. Clients then use
# https://<undenia-gateway>/mcp/docker, with their gateway token.
mcp:
  servers:
    - name: docker
      # Docker MCP Gateway, started with --transport streaming --port 8811.
      url: http://127.0.0.1:8811/mcp
      # The value of its MCP_GATEWAY_AUTH_TOKEN.
      bearer: { env: DOCKER_MCP_TOKEN }
  # Host names that clients use to reach undenia-gateway.
  allowed_hosts: [localhost, 127.0.0.1]
  policy:
    version: 1
    default: allow
```

Donnez ensuite à vos clients `https://<undenia-gateway>/mcp/docker` et un jeton d'`undenia-gateway`. Ils ne voient jamais le jeton de Docker MCP Gateway.

## Ce qui est enregistré

| À travers Docker MCP Gateway | Événements Undenia |
| --- | --- |
| un appel d'outil | `mcp.call` + `mcp.result` : serveur `docker`, outil, issue, hash des arguments et du résultat |
| un outil qui échoue | la même chose, avec le statut `tool_error` |
| Docker MCP Gateway est arrêté | la même chose, avec le statut `upstream_error` |

Les événements sont attribués à l'agent du jeton. Pour refuser certains outils ou demander une approbation, utilisez la [politique MCP](https://github.com/undenia/undenia/blob/main/gateway/README.md#mcp-policy-and-approvals).

## Pannes d'Undenia

Si `undenia-gateway` est arrêté ou refuse le jeton, l'appel d'outil est refusé : aucun appel ne peut avoir lieu sans être enregistré.

## Limites

- La personne qui configure le client peut appeler Docker MCP Gateway directement. Quand il tourne comme un service, gardez son jeton sur `undenia-gateway` uniquement et [empêchez le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Les intercepteurs de Docker (`--interceptor`) ne sont pas utilisés : celui qui s'exécute après un appel ne reçoit ni le nom de l'outil ni ses arguments.
