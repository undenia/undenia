---
title: Cline
description: Enregistrer chaque appel d'outil de l'agent de code Cline grâce à ses hooks, et ses appels de modèle et MCP via undenia-gateway.
---

[Cline](https://github.com/cline/cline) fonctionne dans VS Code et, sans interface, sous forme de Cline CLI. Ses appels de modèle et ses appels MCP peuvent passer par `undenia-gateway`, qui les enregistre et les signe avec sa propre clé. Ses outils intégrés (commandes, lectures et modifications de fichiers) s'exécutent dans Cline : le paquet `@undenia/cline-hooks` installe des hooks Cline qui déclarent chacun d'eux sous la forme d'un événement `mcp.call` et d'un événement `mcp.result`. Seuls des hash des arguments et des résultats des outils quittent la machine.

| Cline | Événement Undenia | Enregistré par |
| --- | --- | --- |
| appel de modèle | `llm.request` / `llm.response` | `undenia-gateway` (observé) |
| appel MCP | `mcp.call` / `mcp.result` | `undenia-gateway` (observé) |
| outil intégré | `mcp.call` / `mcp.result`, `server: cline:local` | les hooks (déclaré) |

## Installer les hooks

Node.js 20.19 ou plus récent.

```bash
npm install --global @undenia/cline-hooks
undenia-cline-hooks install --endpoint https://gateway.example.com --token-file ~/.config/undenia/token
undenia-cline-hooks check --gateway https://gateway.example.com
```

`install` écrit un fichier de hook `PostToolUse` dans `<Documents>/Cline/Hooks/` (votre dossier Documents tel que Cline pour VS Code le trouve ; sur un poste habituel, `~/Documents/Cline/Hooks/`, que lit aussi Cline CLI : quand les deux diffèrent, `install` le signale et Cline CLI a besoin de `--hooks-dir ~/.cline/hooks`), et sa configuration dans `~/.config/undenia/cline-hooks.json`. Redémarrez Cline. Le jeton reste dans son fichier (mode 600) ou dans `UNDENIA_TOKEN` : il n'est jamais écrit dans les fichiers de hook. Cline pour VS Code démarre en général sans les variables de votre shell : préférez-y `--token-file`.

Options utiles : `--mode pre-and-post` (déclarer aussi chaque appel avant son exécution), `--strict`, `--project DOSSIER` (un seul espace de travail : `<DOSSIER>/.clinerules/hooks`), `--hooks-dir DOSSIER` (un autre dossier, par exemple `~/.cline/hooks`), `--agent-id`. `undenia-cline-hooks uninstall` les retire.

Testé avec Cline CLI 3.0.3, 3.0.77 et la dernière version chaque semaine, ainsi qu'avec Cline CLI 2.18.0, qui embarque le cœur de Cline pour VS Code et donne donc son format de hooks.

## Appels de modèle et serveurs MCP

Faites pointer le fournisseur de Cline vers la passerelle, avec le jeton de la passerelle comme clé d'API. La passerelle enregistre chaque appel de modèle, et la clé du fournisseur n'arrive jamais sur le poste.

```bash
# Cline CLI
cline auth -p openai -k "$UNDENIA_TOKEN" -b https://gateway.example.com/openai/v1 -m <modèle>
```

Dans Cline pour VS Code, choisissez le fournisseur **OpenAI Compatible**, avec l'URL de base `https://gateway.example.com/openai/v1` et le jeton de la passerelle comme clé d'API.

Pour les serveurs MCP, laissez la passerelle produire l'entrée de Cline et collez-la dans `cline_mcp_settings.json` (panneau Cline → MCP Servers → Configure ; Cline CLI : `~/.cline/data/settings/cline_mcp_settings.json`). Voir [Clients MCP](/fr/guides/mcp-clients/).

```bash
undenia-gateway mcp-config --client cline --server filesystem --gateway https://gateway.example.com \
  --token-file ~/.config/undenia/token -- npx -y @modelcontextprotocol/server-filesystem ~/work
```

Les hooks ignorent les serveurs MCP qui passent déjà par la passerelle : rien n'est enregistré deux fois. `undenia-cline-hooks check --gateway <url>` liste les serveurs MCP et le fournisseur de Cline CLI qui contournent la passerelle.

## Quel agent est enregistré

La passerelle attribue chaque événement au jeton qui l'a envoyé : donnez à chaque installation de Cline son propre jeton. Les hooks revendiquent l'identifiant d'agent de `--agent-id` (par défaut `cline`), conservé dans `declared_agent_id`, et ajoutent l'identifiant de tâche de Cline, son identifiant d'agent, l'agent parent (sous-agents) et le hash du chemin de l'espace de travail.

## Mode strict

Avec `--strict`, un hook `PreToolUse` envoie chaque `mcp.call` avant l'exécution de l'outil et attend qu'Undenia l'accepte. Si Undenia ne l'accepte pas à temps, Cline arrête la tâche avant que l'outil ne s'exécute : un hook Cline peut arrêter une tâche, pas sauter un seul appel. En mode normal, une panne d'Undenia ne casse ni ne ralentit jamais Cline : le hook laisse toujours l'appel se poursuivre, l'envoi est borné (2 s, une nouvelle tentative), et les événements perdus sont journalisés sans contenu et comptés dans les événements suivants (`connector_dropped`).

## Ce qui sort de Cline

Le nom de l'outil, les noms du serveur et de l'outil MCP, l'identifiant d'appel, les identifiants de tâche et d'agent de Cline, l'itération, le code de sortie d'une commande, le nombre d'éléments en échec, la durée, et les hash SHA-256 des arguments, du résultat, d'un texte d'erreur et du chemin de l'espace de travail. Jamais une commande, un nom ou un contenu de fichier, une sortie, un texte d'erreur, un prompt, l'identifiant utilisateur que Cline transmet aux hooks, ni un dépôt git distant.

## Modèle de confiance

Ce qu'enregistre la passerelle (appels de modèle et MCP) est observé et signé par la passerelle : Cline ne peut pas le modifier. Ce qu'enregistrent les hooks est déclaré par un programme qui tourne sous le compte de l'utilisateur de Cline : quelqu'un qui contrôle ce compte peut désactiver les hooks ou envoyer de faux événements. Undenia chaîne et signe ces événements, les attribue au jeton de la passerelle et les marque comme déclarés.

## Limites

- Les outils qui ne déclenchent aucun hook ne sont pas enregistrés : `attempt_completion` dans Cline pour VS Code.
- Cline pour VS Code 4.x transmet aux hooks le résultat des outils à sortie structurée sous la forme du texte `[object Object]` : son hash ne prouve alors pas grand-chose. Cline CLI 3.x transmet la vraie sortie.
- Cline conserve son propre historique de tâches, prompts compris, sur la machine.
- Sous Windows, Cline CLI exécute les hooks `.ps1` sans `-ExecutionPolicy Bypass` : autorisez les scripts locaux avec `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
