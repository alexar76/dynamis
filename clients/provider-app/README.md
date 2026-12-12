# DYNAMIS provider panel

**English** · [Русский](README.ru.md) · [Español](README.es.md) · [Français](README.fr.md) · [简体中文](README.zh.md)

The desktop panel shows the local Dynamis agent, models, recent jobs and available GPU metrics. Install the agent first through the [provider guide](https://dynamis.modelmarket.dev/share). Run Ollama or LM Studio on the same machine and manage model downloads and loading in that engine.

The live panel reads the local agent at `127.0.0.1:7841` with the token in the per-user Dynamis directory. Keep that token private. Use the panel to pause or resume serving requests and set working hours. Jobs and model availability are operational data. Payments are off in the pilot.

On a computer without the desktop panel (Windows or Linux builds not installed, or a server without a screen), the agent serves the same controls as a web page: run `dynamis-agent -panel`.

## Screens

<p><img src="docs/screenshots/en-1-dashboard.png" alt="en-1-dashboard" width="32%"> <img src="docs/screenshots/en-3-models.png" alt="en-3-models" width="32%"> <img src="docs/screenshots/en-4-pricing.png" alt="en-4-pricing" width="32%"></p>

Screens with demo data (the panel speaks five languages); from left: dashboard, model catalogue, pricing.

## Develop

From this directory, run `flutter pub get`, `flutter analyze` and `flutter test`. Use `flutter run -d macos` on macOS or `flutter run -d windows` on Windows with the corresponding Flutter desktop toolchain. The test data source has simulated GPU metrics, jobs and billing for UI development.

Licensed under the [Apache License 2.0](../../LICENSE).
