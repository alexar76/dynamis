# Contribuer

[English](CONTRIBUTING.md) · [Русский](CONTRIBUTING.ru.md) · [Español](CONTRIBUTING.es.md) · **Français** · [简体中文](CONTRIBUTING.zh.md)

Merci d’aider à améliorer **DYNAMIS** : des GPU et des modèles partagés par leurs propriétaires, servis par un seul relais.

## Avant de commencer

- Lisez le [README](README.fr.md), surtout ce que le pilote ne promet pas : les requêtes ne sont pas confidentielles et la disponibilité dépend de qui est en ligne.
- Préférez des pull requests petites et ciblées. Un changement de la protection de l’agent, du routage du relais ou d’un installateur demande un test qui aurait échoué avant.
- Un problème de sécurité se signale par courriel, pas dans une issue : voir [SECURITY.fr.md](SECURITY.fr.md).

## Développer et tester

```sh
# serveur relais
pip install -r server/requirements.txt pytest httpx
PYTHONPATH=server python -m pytest -q server/tests

# agent du fournisseur (Go, bibliothèque standard uniquement)
cd clients/agent && go vet ./... && GOOS=windows go vet ./... && go test -race ./...

# panneau de bureau (Flutter)
cd clients/provider-app && flutter analyze && flutter test
```

La CI lance les mêmes commandes à chaque push et pull request.

## Ce que nous acceptons

- Les correctifs qui gardent l’ordinateur du fournisseur sûr : les listes blanches (allowlist) restent des listes blanches, le moteur reste en loopback, le panneau reste local.
- Les changements de routage et de charge avec un test du cas qu’ils corrigent (fournisseur occupé, requête lourde, rapport de charge périmé).
- La documentation dans les cinq langues (anglais, russe, espagnol, français, chinois) quand un changement modifie ce que lit l’utilisateur.
- Des textes honnêtes : aucune promesse de confidentialité, de paiements ou de disponibilité que le pilote n’offre pas.

## Ne commitez pas

- Clés et jetons : la clé de publication, la clé de signature d’un fournisseur, `app-token`, `node-data/`, `.env`.
- Les binaires compilés (`clients/agent/dist/`) ni le répertoire des téléchargements.
- Les noms de personnes réelles, d’hôtes privés ou d’identités de fournisseurs non publiques.

## Licence

En contribuant, vous acceptez que vos contributions soient sous [licence Apache 2.0](LICENSE).
