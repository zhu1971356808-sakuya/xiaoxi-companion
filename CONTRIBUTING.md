# Contributing to XiaoXi · 参与贡献指南

欢迎任何形式的讨论、架构交流、Bug 修复或模块优化！

## 交流与提问前的小建议
- 想借鉴整体架构思路或排查常见坑点，建议先读 [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) 和 [`docs/EVOLUTION_AND_PITFALLS.md`](./docs/EVOLUTION_AND_PITFALLS.md)。
- 复现部署遇到问题时，请先对照 [`docs/SETUP_GUIDE.md`](./docs/SETUP_GUIDE.md) 检查 Python/Node/Ollama 与 `config.json` 配置。

## 提交 Pull Request 铁律
1. **零隐私与零密钥**：严禁提交 `config.json`、`sessions.json`、真实 QQ/群号、API Key、Cookie（如 `BDUSS`/`STOKEN`）或硬编码的个人绝对路径（如 `C:\Users\<YourName>`），路径一律使用 `Path.home()` / `os.path.expanduser("~")` 或配置项读取。
2. **保持单模块解耦**：可选子系统（自拍工作室、贴吧、B 站、手游、Minecraft、云端 GPU）均需在未配置时优雅跳过，不影响核心 QQ 聊天与观察站启动。
3. **验证通过再提交**：提交前请确保修改的 Python 文件通过 `python -m py_compile`，修改的 JS/MJS 文件通过 `node --check`。
