---
title: Installation
description: Installer le capteur Undenia sous Windows, macOS, Linux ou Kubernetes.
---

:::caution[Version précoce]
Téléchargez les fichiers depuis les [versions GitHub](https://github.com/undenia/undenia/releases/latest) et [contrôlez leur signature](https://github.com/undenia/undenia/blob/main/SECURITY.md#supply-chain). Les paquets Windows et macOS ne sont pas encore signés avec un certificat d'éditeur : le système affiche un avertissement. Sous Linux, utilisez la version 0.1.2 ou une version ultérieure : le capteur 0.1.0 ne démarre pas, et le capteur 0.1.1 s'arrête juste après son démarrage sur les noyaux antérieurs à 6.4, comme ceux d'Ubuntu 22.04 et de Debian 12.
:::

Le capteur tourne comme service système. Il a besoin des droits d'administrateur pour observer le système d'exploitation ; vos agents, non.

| Plateforme | Paquet | Commande |
| --- | --- | --- |
| Windows 10 et 11 (x64) | MSI | Lancer `undenia-sensor-<version>-x64.msi` |
| macOS 13 ou ultérieur | PKG | `sudo installer -pkg undenia-sensor-<version>-macos.pkg -target /` |
| Linux (noyau 5.8 et glibc 2.34, ou ultérieurs) | DEB, RPM | `sudo apt install ./undenia-sensor_<version>-1_amd64.deb` ou `sudo dnf install ./undenia-sensor-<version>-1.x86_64.rpm` |
| Kubernetes | Chart Helm | `helm install undenia undenia/sensor` (voir [Kubernetes](/fr/guides/kubernetes/)) |

## Lancez vos agents sans droits d'administrateur

Le capteur se protège contre l'arrêt, la désinstallation ou la reconfiguration par un utilisateur qui n'est pas administrateur. Si un agent tourne **avec** des droits d'administrateur, il pourrait arrêter le capteur. Undenia enregistre un arrêt, ou le fait apparaître comme une absence de battements de cœur si le capteur est tué, mais ne peut pas l'empêcher : la configuration la plus sûre reste un compte dédié et sans privilèges pour chaque agent.

## Windows

Le MSI installe le capteur comme service Windows. Il n'installe aucun pilote noyau : sous Windows, le capteur observe les agents avec Event Tracing for Windows (ETW), et chaque bilan de santé du capteur indique ce mode de capture (`capture_mode: etw`).

| Ce qui se passe | Capteur Windows |
| --- | --- |
| Processus lancés et terminés par un agent, avec leur ligne de commande | Enregistré |
| Fichiers ouverts, écrits, supprimés ou renommés par un agent | Enregistré, après coup |
| Connexions réseau d'un agent | Enregistré |
| Événements de modèle, MCP et d'approbation envoyés par les SDK | Enregistré |
| Un agent qui modifie les fichiers, la configuration ou les clés du capteur | Enregistré, pas empêché |
| Un autre programme (par exemple le terminal d'un administrateur) qui modifie les fichiers du capteur | Non enregistré |
| Un administrateur qui arrête ou tue le capteur | Pas empêché. Un arrêt est enregistré ; un capteur tué apparaît comme une absence de battements de cœur |

Les droits d'accès Windows empêchent un utilisateur sans droits d'administrateur d'arrêter, de reconfigurer ou de lire le capteur. Ils n'arrêtent pas un administrateur.

## macOS

Le paquet installe le capteur comme service système (launchd). Il n'installe **aucune extension système** et ne demande aucune autorisation spéciale à Apple : sous macOS, le capteur observe les agents **en espace utilisateur**, en relevant régulièrement la liste des processus (toutes les 500 ms par défaut) et ce qu'ils ont ouvert. Chaque bilan de santé indique ce mode de capture (`capture_mode: userspace`).

Cette capture est **partielle** et le dit : chaque événement qu'elle produit est marqué `completeness: best_effort`. Le vérificateur le signale, et la console affiche un badge **Capture partielle** à côté de l'état de la chaîne. Les événements présents sont authentiques ; l'absence d'un événement ne prouve pas que rien ne s'est passé.

| Ce qui se passe | Capteur macOS |
| --- | --- |
| Processus lancés et terminés par un agent, avec leurs arguments | Enregistré s'ils durent assez pour être relevés ; les processus très courts peuvent manquer |
| Fichiers ouverts ou écrits par un agent | Seulement les fichiers encore ouverts au moment du relevé |
| Fichiers supprimés ou renommés par un agent | Non enregistré |
| Connexions réseau d'un agent | Seulement les connexions encore ouvertes au moment du relevé |
| Événements de modèle, MCP et d'approbation envoyés par les SDK | Enregistré |
| Un agent qui modifie les fichiers du capteur | Enregistré seulement s'il est vu en train de les écrire, pas empêché |
| Un administrateur qui arrête ou tue le capteur | Pas empêché. Un arrêt est enregistré ; un capteur tué apparaît comme une absence de battements de cœur |

Autorisations à accorder :

- le mot de passe administrateur à l'installation ;
- laisser **Undenia** autorisé dans *Réglages Système > Général > Ouverture et extensions > Autoriser en arrière-plan* (un profil MDM peut l'imposer) ;
- l'**accès complet au disque** pour `/Library/Application Support/Undenia/bin/undenia-sensor` est recommandé (*Réglages Système > Confidentialité et sécurité*) : sans lui, les modifications dans le Bureau, les Documents, les Téléchargements et les autres dossiers protégés ne déclenchent pas de relevé immédiat.

Une capture plus complète, fondée sur Endpoint Security d'Apple, est prévue pour une version ultérieure.

## Vérifier l'installation

| Système | Commande |
| --- | --- |
| Linux | `sudo undenia-sensor health` |
| Windows | `sc.exe query UndeniaSensor` |
| macOS | `sudo "/Library/Application Support/Undenia/bin/undenia-sensor" health` |

Sous Linux et macOS, la commande se termine avec le code 0 quand le capteur tourne. Sous Windows, l'état est `RUNNING`.

Étape suivante : [premier lancement](/fr/getting-started/first-run/).
