# 参与贡献

[English](CONTRIBUTING.md) · [Русский](CONTRIBUTING.ru.md) · [Español](CONTRIBUTING.es.md) · [Français](CONTRIBUTING.fr.md) · **简体中文**

感谢你帮助改进 **DYNAMIS**：由所有者共享的显卡和模型，通过一个中继提供服务。

## 开始之前

- 阅读 [README](README.zh.md)，尤其是试点不承诺的内容：请求不保密，可用性取决于谁在线。
- 请提交小而聚焦的 pull request。修改智能体的防护、中继的路由或安装程序，需要附带一个在修改前会失败的测试。
- 安全问题请发邮件，不要开 issue：见 [SECURITY.zh.md](SECURITY.zh.md)。

## 开发与测试

```sh
# 中继服务器
pip install -r server/requirements.txt pytest httpx
PYTHONPATH=server python -m pytest -q server/tests

# 提供方智能体（Go，仅标准库）
cd clients/agent && go vet ./... && GOOS=windows go vet ./... && go test -race ./...

# 桌面面板（Flutter）
cd clients/provider-app && flutter analyze && flutter test
```

CI 在每次 push 和 pull request 时运行同样的命令。

## 我们接受什么

- 保持提供方电脑安全的修复：允许清单仍是允许清单，引擎仍在本地回环，面板仍是本地的。
- 路由与负载方面的修改，并附上所修复情形的测试（提供方繁忙、重量请求、过期的负载报告）。
- 当修改影响用户读到的内容时，提供全部五种语言（英语、俄语、西班牙语、法语、中文）的文档。
- 诚实的文案：不承诺试点并不提供的隐私、付款或可用性。

## 不要提交

- 密钥和令牌：发布密钥、提供方的签名密钥、`app-token`、`node-data/`、`.env`。
- 构建出的二进制文件（`clients/agent/dist/`）或下载目录。
- 真实人物姓名、私有主机或非公开的提供方身份。

## 许可证

提交贡献即表示你同意你的贡献以 [Apache License 2.0](LICENSE) 授权。
