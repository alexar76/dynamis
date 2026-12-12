# Panneau du fournisseur DYNAMIS

[English](README.md) · [Русский](README.ru.md) · [Español](README.es.md) · **Français** · [简体中文](README.zh.md)

Le panneau de bureau affiche l’agent Dynamis local, les modèles, les travaux récents et les mesures GPU disponibles. Installez d’abord l’agent avec le [guide du fournisseur](https://dynamis.modelmarket.dev/share). Lancez Ollama ou LM Studio sur la même machine et gérez le téléchargement et le chargement des modèles dans ce moteur.

Le panneau en direct lit l’agent local sur `127.0.0.1:7841` avec le jeton du répertoire Dynamis de l’utilisateur. Gardez ce jeton privé. Utilisez le panneau pour suspendre ou reprendre le service des requêtes et fixer les heures de travail. Les travaux et la disponibilité des modèles sont des données d’exploitation. Les paiements sont désactivés dans le pilote.

Sur un ordinateur sans panneau de bureau (versions Windows ou Linux non installées, ou serveur sans écran), l’agent propose les mêmes commandes sous forme de page web : lancez `dynamis-agent -panel`.

## Écrans

<p><img src="docs/screenshots/en-1-dashboard.png" alt="en-1-dashboard" width="32%"> <img src="docs/screenshots/en-3-models.png" alt="en-3-models" width="32%"> <img src="docs/screenshots/en-4-pricing.png" alt="en-4-pricing" width="32%"></p>

Écrans avec données de démonstration ; de gauche à droite : accueil, catalogue de modèles, tarifs.

## Développer

Depuis ce répertoire, lancez `flutter pub get`, `flutter analyze` et `flutter test`. Utilisez `flutter run -d macos` sur macOS ou `flutter run -d windows` sur Windows avec la chaîne d’outils Flutter de bureau correspondante. La source de données de test contient des mesures GPU, des travaux et une facturation simulés pour le développement de l’interface.

Sous [licence Apache 2.0](../../LICENSE).
