# DYNAMIS 提供方面板

[English](README.md) · [Русский](README.ru.md) · [Español](README.es.md) · [Français](README.fr.md) · **简体中文**

桌面面板显示本地 Dynamis 智能体、模型、最近的任务和可用的 GPU 指标。请先按[提供方指南](https://dynamis.modelmarket.dev/share)安装智能体。在同一台电脑上运行 Ollama 或 LM Studio，并在该引擎中管理模型的下载和加载。

实时面板通过 `127.0.0.1:7841` 读取本地智能体，使用用户 Dynamis 目录中的令牌。请妥善保管该令牌。可在面板中暂停或恢复请求服务，并设置工作时间。任务和模型可用性属于运行数据。试点期间付款功能关闭。

在没有桌面面板的电脑上（未安装 Windows 或 Linux 版本，或没有屏幕的服务器），智能体以网页形式提供同样的控制：运行 `dynamis-agent -panel`。

## 界面

<p><img src="docs/screenshots/en-1-dashboard.png" alt="en-1-dashboard" width="32%"> <img src="docs/screenshots/en-3-models.png" alt="en-3-models" width="32%"> <img src="docs/screenshots/en-4-pricing.png" alt="en-4-pricing" width="32%"></p>

使用演示数据的界面；从左到右：主页、模型目录、定价。

## 开发

在此目录运行 `flutter pub get`、`flutter analyze` 和 `flutter test`。在 macOS 上使用 `flutter run -d macos`，在 Windows 上使用 `flutter run -d windows`，并配备相应的 Flutter 桌面工具链。测试数据源包含模拟的 GPU 指标、任务和账单，供界面开发使用。

以 [Apache License 2.0](../../LICENSE) 授权。
