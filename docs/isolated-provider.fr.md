# Fournisseur DYNAMIS isolé : guide court

[English](isolated-provider.md) · [Русский](isolated-provider.ru.md) · [Español (breve)](isolated-provider.es.md) · [中文（简明）](isolated-provider.zh.md)

Un fournisseur qui accepte des placements exécute des fichiers de notre magasin de modèles. Les signatures et les
sommes SHA-256 prouvent que le fichier est celui publié sur Hugging Face, pas qu’il est inoffensif : des failles
mémoire ont déjà été trouvées dans des analyseurs GGUF. L’agent **et** le moteur tournent donc là où vos fichiers, vos
clés et votre réseau local sont hors d’atteinte. Depuis l’agent 0.2.1, les placements ne vont qu’à un fournisseur qui
déclare une isolation.

Ceci est un guide court. Le guide complet (ce que l’isolation protège et ne protège pas, comment fermer le réseau
local, que faire en cas de compromission soupçonnée) existe en anglais ([isolated-provider.md](isolated-provider.md))
et en russe ([isolated-provider.ru.md](isolated-provider.ru.md)).

## Ce que chaque système installe

- **Linux :** deux services système, `dynamis-engine` (son propre Ollama sur 127.0.0.1:11435) et `dynamis-agent`,
  avec des utilisateurs dynamiques, sans accès à `/home` ni au réseau privé.
- **macOS :** son propre Ollama signé par Ollama et un second agent dans `~/.dynamis-isolated`, chacun en LaunchAgent
  sous un profil `sandbox-exec` qui part de « tout refuser ». Sans sudo.
- **Windows :** un service, `DynamisProvider`, avec un compte virtuel, un SID restreint, des privilèges minimaux, une
  règle de pare-feu contre les réseaux privés et son propre Ollama dans `C:\ProgramData\Dynamis`. Avec `-Wsl`, une
  distribution WSL2 à part à la place.

Votre propre Ollama, LM Studio et votre agent DYNAMIS habituel ne sont pas touchés.

## Commandes

Chaque agent isolé a son panneau sur **127.0.0.1:7842** ; un agent habituel sur le même ordinateur reste sur 7841. La
commande du panneau ouvre le navigateur avec le jeton de cet ordinateur, ou affiche l’adresse s’il n’y a pas de
navigateur. Relancer l’installateur met l’installation à jour et conserve l’identité du fournisseur et les modèles
placés.

**macOS** (sans sudo) :

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated            # installer ou mettre à jour
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                     # panneau
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --uninstall-isolated  # désinstaller
```

**Linux** (root) :

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated            # installer ou mettre à jour
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                                     # panneau
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --uninstall-isolated  # désinstaller
```

**Windows** (PowerShell en administrateur). Installer ou mettre à jour :

```powershell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
```

Panneau. Le dossier `C:\ProgramData\Dynamis` n’est lisible que par SYSTEM, les administrateurs et le service lui-même ;
il faut donc aussi un PowerShell en administrateur :

```powershell
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

Désinstaller : la même ligne d’installation avec `-UninstallIsolated` au lieu de `-Isolated` (`-Purge` supprime aussi
la clé du fournisseur).

**Windows avec WSL2** (`-Isolated -Wsl`). La commande du panneau affiche l’adresse ; ouvrez-la dans le navigateur de
Windows, car WSL redirige 127.0.0.1 vers Windows par défaut :

```powershell
wsl -d dynamis -u root -- env DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 /opt/dynamis/bin/dynamis-agent -panel
```

Remarques :
- Depuis 0.2.7, chaque installateur affiche à la fin la commande de son panneau. Avant 0.2.7, les agents Linux et WSL
  avaient leur panneau sur 7841 ; relancer l’installateur le déplace sur 7842.
- Le service Windows s’installe sur un Windows qui n’est pas en anglais depuis 0.2.8. L’installateur 0.2.7 nommait le
  groupe Administrateurs en anglais et s’arrêtait sur un Windows russe avec `IdentityNotMappedException` ; 0.2.8 utilise
  des SID connus. Lancer l’installateur 0.2.8 sur une telle installation inachevée la termine et garde l’Ollama déjà
  téléchargé.
- Les commandes macOS ont été exécutées sur un Mac M4 le 2026-12-13. Les commandes du panneau pour Linux, Windows et
  WSL suivent les chemins des installateurs et n’ont pas encore été exécutées sur ces systèmes.

## Versions

Les placements exigent l’agent 0.2.4 ou plus récent (il exige la signature du propriétaire sur chaque modèle placé ;
la 0.2.5 vérifie aussi que le moteur converse avec le modèle de conversation de l’agent), Ollama 0.17.1 ou plus récent
et l’une de ces installations isolées. Avec un agent plus ancien, les installateurs laissent les placements désactivés.
