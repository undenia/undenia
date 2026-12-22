---
title: Clients MCP
description: Enregistrer chaque appel d'outil MCP de Claude Code, Codex, Gemini CLI, Cursor, VS Code et des autres clients MCP grâce à undenia-gateway.
---

`undenia-gateway` se place entre votre client MCP et ses serveurs MCP. Chaque appel d'outil devient un événement `mcp.call` et un événement `mcp.result`, signés par la passerelle et attribués au jeton de passerelle du client, et la passerelle applique votre politique d'outils (autoriser, refuser, approbation humaine). Seuls des hash des arguments et des résultats d'outils entrent dans la chaîne. Vous gardez votre client et son fichier de configuration : seule l'entrée de chaque serveur change.

Deux façons de passer par la passerelle :

- **Serveurs locaux (stdio)** : le client lance `undenia-gateway mcp-stdio`, qui lance le vrai serveur et demande à la passerelle de vérifier et d'enregistrer chaque appel.
- **Serveurs distants (Streamable HTTP)** : vous déclarez le serveur dans la configuration de la passerelle (`mcp.servers`), et le client se connecte à `<passerelle>/mcp/<nom>` avec son jeton de passerelle.

## Obtenir la configuration de votre client

`undenia-gateway mcp-config` affiche l'entrée au format de votre client. Clients pris en charge : `claude-code`, `claude-desktop`, `codex`, `gemini`, `cursor`, `vscode`, `copilot`, `cline`, `continue`, `goose`, `opencode`, `zed`, `windsurf`.

```bash
# Un serveur local : sa commande après --
undenia-gateway mcp-config --client cursor --server filesystem \
  -- npx -y @modelcontextprotocol/server-filesystem /srv/work

# Un serveur distant déclaré dans la configuration de la passerelle
undenia-gateway mcp-config --client codex --server github --config /etc/undenia/gateway.yaml
```

L'extrait part sur la sortie standard ; l'endroit où le mettre, sur la sortie d'erreur. Des fichiers prêts à l'emploi pour chaque client se trouvent dans [`gateway/examples/mcp-clients/`](https://github.com/undenia/undenia/tree/main/gateway/examples/mcp-clients).

Chaque client reçoit un jeton de passerelle, émis pour sa propre identité d'agent :

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 28800
export UNDENIA_GATEWAY_TOKEN=<le jeton>
```

Les extraits ne contiennent jamais le jeton. Ils lisent `UNDENIA_GATEWAY_TOKEN` avec la syntaxe propre au client :

| Client | Fichier | Jeton |
| --- | --- | --- |
| Claude Code | `.mcp.json`, ou `claude mcp add-json` | `${UNDENIA_GATEWAY_TOKEN}` |
| Claude Desktop | `claude_desktop_config.json` (stdio seulement) | valeur à remplacer, ou fichier de jeton |
| Codex CLI | `~/.codex/config.toml` | `env_vars`, `bearer_token_env_var` |
| Gemini CLI | `~/.gemini/settings.json` | `$UNDENIA_GATEWAY_TOKEN`, autorisée dans `security.environmentVariableRedaction` |
| Cursor | `~/.cursor/mcp.json` | `${env:UNDENIA_GATEWAY_TOKEN}` |
| VS Code (mode agent de Copilot) | `.vscode/mcp.json` | saisie masquée (`${input:undenia-gateway-token}`) |
| GitHub Copilot (format portable) | `.mcp.json`, `~/.copilot/mcp-config.json` | `${UNDENIA_GATEWAY_TOKEN}` |
| Cline | `cline_mcp_settings.json` | valeur à remplacer, ou fichier de jeton |
| Continue | `.continue/mcpServers/undenia-gateway.yaml` | `${{ secrets.UNDENIA_GATEWAY_TOKEN }}` |
| Goose | `~/.config/goose/config.yaml` | `env_keys` |
| OpenCode | `opencode.json` | `{env:UNDENIA_GATEWAY_TOKEN}` |
| Zed | `settings.json` (`context_servers`) | valeur à remplacer, ou fichier de jeton |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | `${env:UNDENIA_GATEWAY_TOKEN}` |

Une entrée stdio ressemble à ceci (Claude Code) :

```json
{
  "mcpServers": {
    "filesystem": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem", "/srv/work"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

et une entrée distante à cela (Codex CLI) :

```toml
[mcp_servers.github]
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

Remarques par client :

- **Claude Desktop** ne lit que les serveurs locaux dans son fichier de configuration. Ses serveurs distants sont des connecteurs personnalisés (Paramètres → Connecteurs) que le cloud d'Anthropic joint en HTTPS public sur le port 443 : publiez la passerelle derrière votre reverse proxy et choisissez l'authentification par clé d'API envoyée en `Authorization: Bearer`. `mcp-config --client claude-desktop` affiche ces étapes pour un serveur distant.
- **Gemini CLI** masque aux serveurs MCP les variables dont le nom contient `TOKEN`, `KEY` ou `SECRET`. L'extrait ajoute `UNDENIA_GATEWAY_TOKEN` à `security.environmentVariableRedaction.allowed` ; gardez-le quand vous fusionnez l'extrait.
- **Codex CLI** ne transmet que quelques variables aux serveurs stdio : l'extrait transmet le jeton avec `env_vars`.
- **VS Code** demande le jeton une seule fois et le garde dans son stockage de secrets. Le format `copilot` est celui que lisent le harnais Copilot et la CLI Copilot.
- **Claude Desktop, Cline et Zed** ne développent pas les variables : remplacez `<gateway token>` et gardez le fichier privé, ou utilisez un fichier de jeton (voir plus bas) avec les serveurs stdio.
- `http://` en clair est réservé à une passerelle sur la même machine. Sinon, utilisez `https://` et ajoutez le nom d'hôte de la passerelle à `mcp.allowed_hosts`.

## Renouvellement du jeton

Les jetons de passerelle expirent (au plus `auth.max_token_ttl_secs`). Pour un client qui tourne pendant des jours, une tâche planifiée, sur une machine qui détient la clé des jetons, écrit un nouveau jeton dans le fichier de jeton du client, de façon atomique et lisible par son seul propriétaire :

```bash
# toutes les 30 minutes (cron, timer systemd, CronJob Kubernetes)
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 3600 \
  --out /home/alice/.config/undenia/gateway-token
```

Générez ensuite l'extrait avec `--token-file` :

- **serveurs stdio, tous les clients** : l'enveloppe relit le fichier avant chaque appel (`mcp-stdio --token-file`). Le nouveau jeton sert sans redémarrer le client. Un jeton absent ou expiré fait refuser l'appel immédiatement.
- **serveurs distants, Claude Code et Codex CLI** : l'extrait définit un programme d'en-têtes (`headersHelper`, `http_headers_helper`) qui lance `undenia-gateway mcp-headers --token-file <chemin>` à chaque connexion.
- **serveurs distants, autres clients** : ils lisent le jeton au moment de se connecter. Redémarrez-les (ou reconnectez le serveur) après un renouvellement, ou émettez un jeton qui dure la session de travail.

`undenia-gateway token --format env` affiche `UNDENIA_GATEWAY_TOKEN=<jeton>` pour un fichier d'environnement.

## Ce qui est enregistré

| Source | Événement | Contenu |
| --- | --- | --- |
| appel d'outil | `mcp.call` | serveur, outil, identifiant d'appel, `args_sha256`, décision de la politique |
| résultat d'outil | `mcp.result` | `result_sha256`, statut (`ok`, `tool_error`, `upstream_error`, `blocked`), durée |
| approbation | `approval.requested`, `approval.decided` | pour les outils qui en exigent une |

Les arguments et les résultats n'apparaissent jamais en clair dans la chaîne : la passerelle les conserve, secrets masqués et chiffrés, à part de la chaîne, ou seulement leur hash avec `store_bodies: false`. Le jeton n'est jamais enregistré, jamais placé dans une URL ni dans une ligne de commande.

## Le modèle de confiance en clair

La passerelle enregistre ce qu'elle voit et le signe avec sa propre clé. En Streamable HTTP, elle voit elle-même l'appel et le résultat. Avec un serveur stdio, l'enveloppe tourne à côté de l'agent, sous l'utilisateur de l'agent : la passerelle décide si l'appel peut avoir lieu et l'enregistre avant qu'il n'atteigne le serveur, mais le résultat enregistré est celui que rapporte l'enveloppe. Chaque événement nomme l'agent du jeton qui l'a envoyé : un jeton par installation de client vous dit qui a fait quoi.

## Empêcher le contournement

La passerelle n'enregistre que ce qui passe par elle. Un utilisateur qui modifie la configuration du client peut lancer le serveur seul. Distribuez la configuration du client de façon centralisée quand le client le permet (réglages MCP gérés de Claude Code, exigences d'administrateur de Codex, politiques d'organisation de VS Code et de Copilot), laissez la passerelle seule joindre les serveurs MCP distants et détenir leurs identifiants, et faites tourner le capteur Undenia à côté de l'agent. Voir [Empêcher le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limites

- Les requêtes MCP du serveur vers le client (sampling, elicitation) et les notifications du serveur ne sont pas encore relayées.
- Les serveurs distants sont joints par une seule session amont partagée par serveur. Enveloppez plutôt avec `mcp-stdio` les serveurs qui gardent un état par session.
- Les connecteurs distants de Claude Desktop exigent une passerelle joignable depuis Internet en HTTPS.
- Les formats de configuration évoluent. Chaque extrait est vérifié chaque semaine avec les schémas publiés par Codex, Gemini CLI et OpenCode, et de vraies exécutions de Claude Code, Codex CLI, Gemini CLI, OpenCode et Goose appellent un outil à travers la passerelle. Les autres clients sont testés en lisant leur configuration comme le décrit leur documentation.
