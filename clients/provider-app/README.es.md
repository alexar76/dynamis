# Panel del proveedor DYNAMIS

[English](README.md) · [Русский](README.ru.md) · **Español** · [Français](README.fr.md) · [简体中文](README.zh.md)

El panel de escritorio muestra el agente local de Dynamis, los modelos, los trabajos recientes y las métricas de GPU disponibles. Instale primero el agente con la [guía del proveedor](https://dynamis.modelmarket.dev/share). Ejecute Ollama o LM Studio en el mismo equipo y gestione la descarga y la carga de modelos en ese motor.

El panel en vivo lee el agente local en `127.0.0.1:7841` con el token del directorio de Dynamis del usuario. Mantenga ese token en privado. Use el panel para pausar o reanudar el servicio de solicitudes y fijar el horario de trabajo. Los trabajos y la disponibilidad de modelos son datos operativos. Los pagos están desactivados en el piloto.

En un equipo sin el panel de escritorio (compilaciones de Windows o Linux no instaladas, o un servidor sin pantalla), el agente ofrece los mismos controles como página web: ejecute `dynamis-agent -panel`.

## Pantallas

<p><img src="docs/screenshots/en-1-dashboard.png" alt="en-1-dashboard" width="32%"> <img src="docs/screenshots/en-3-models.png" alt="en-3-models" width="32%"> <img src="docs/screenshots/en-4-pricing.png" alt="en-4-pricing" width="32%"></p>

Pantallas con datos de demostración; de izquierda a derecha: inicio, catálogo de modelos, precios.

## Desarrollo

Desde este directorio, ejecute `flutter pub get`, `flutter analyze` y `flutter test`. Use `flutter run -d macos` en macOS o `flutter run -d windows` en Windows con el conjunto de herramientas de escritorio de Flutter correspondiente. La fuente de datos de prueba tiene métricas de GPU, trabajos y facturación simulados para desarrollar la interfaz.

Con licencia [Apache 2.0](../../LICENSE).
