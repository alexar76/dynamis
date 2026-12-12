# Politique de sécurité

[English](SECURITY.md) · [Русский](SECURITY.ru.md) · [Español](SECURITY.es.md) · **Français** · [简体中文](SECURITY.zh.md)

## Signaler une vulnérabilité

Écrivez à **qwezzy721@gmail.com** avec « DYNAMIS security » en objet. N’ouvrez pas d’issue publique pour une vulnérabilité. Indiquez ce que vous avez trouvé, comment le reproduire et ce que gagne un attaquant. Nous lisons chaque signalement et répondons par courriel ; laissez-nous le temps de corriger avant de publier.

Dans le périmètre : le serveur relais (`server/`), le nœud de fédération (`node/`), l’agent du fournisseur et son panneau local (`clients/agent/`), le panneau de bureau (`clients/provider-app/`), les installateurs (`server/dynamis_server/web/install.ps1`, `install.sh`) et le relais public https://dynamis.modelmarket.dev.

Hors périmètre : le contenu des réponses des modèles ; une charge qui épuise simplement un pilote gratuit ; des découvertes qui exigent le compte, le jeton ou la clé de signature du fournisseur lui-même.

## Ce que DYNAMIS protège, et ce qu’il ne protège pas

- **Les requêtes ne sont pas confidentielles.** Le relais et l’ordinateur du fournisseur peuvent lire chaque requête et réponse. N’envoyez au marché ouvert que des données publiques ou synthétiques.
- **L’ordinateur du fournisseur.** L’agent n’ouvre aucun port vers le réseau : il garde un seul tunnel TLS sortant. Il ne répond qu’à quatre chemins (models, chat, completions, embeddings), reconstruit le corps de chaque requête depuis une liste blanche (allowlist) : texte seulement, tailles bornées, `max_tokens` imposé ; ne sert que des modèles du bon type et, avec LM Studio, seulement ceux que le propriétaire a chargés. Il refuse de servir un moteur joignable depuis le réseau. Les réponses sont plafonnées à 16 Mio et les requêtes s’arrêtent après 5 minutes.
- **Isolation.** L’agent tourne sous l’utilisateur du propriétaire. Sur macOS, dans un profil de bac à sable qui limite fichiers et réseau ; sur Linux, sous systemd avec un système en lecture seule.
- **Le panneau local** n’écoute que sur 127.0.0.1, exige le jeton du répertoire Dynamis du propriétaire, refuse les requêtes dont le Host n’est pas local (DNS rebinding) et ne peut pas être encadré.
- **Téléchargements.** Les installateurs vérifient un manifeste SHA-256 signé avec une clé publique épinglée, puis chaque fichier d’après le manifeste. Sous Windows, l’installateur d’Ollama ne s’exécute qu’avec une signature valide d’Ollama ; sur macOS, seulement si codesign et Gatekeeper l’acceptent.
- **Admission.** Le relais n’admet que des identités de fournisseurs approuvées par son opérateur ; une identité est la clé de signature du fournisseur lui-même.

## Versions prises en charge

Le pilote suit `main`. Les correctifs de sécurité y arrivent ainsi que sur le relais public ; il n’y a pas encore de branches de versions maintenues.
