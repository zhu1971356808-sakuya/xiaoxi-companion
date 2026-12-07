# 开源脱敏与自动化验收报告 (`SANITIZATION_AUDIT.md`)

本仓库是从线上运行中的完整小汐工程经独立流水线复制、脱敏并全量验证生成的**公开开源就绪版本**。所有线上运行目录与私有记忆库均未受任何改动。

---

## 1. 排除项清单（彻底不进入开源仓）

| 类别 | 排除内容 | 原因 |
|---|---|---|
| **凭据与运行态配置** | `config.json`, `sessions.json`, `qq_status.json`, `web_test_sessions.json`, `.env`, `HANDOFF.md` | 含真实 API Key、OneBot Token、Cookie、账号 UIN 与历史对话态；已替换为完整无密钥模板 `config.example.json` |
| **私有记忆与日志** | `~/.xiaoxi-memory/` (`soul/evolve.sqlite`, 日记、情绪态、自拍画廊、私人表情包)、`bridge.log`, `dashboard.log` | 属于运行期个人隐私数据，由用户在本地首次启动时自动初始化 |
| **超大二进制与个人媒体** | 历史导出压缩包（~779 MB）、测试 APK（~1.36 GB）、临时图缓存、3D `.glb` 模型资产（~92 MB）、动态壁纸 `.webm/.mp4` 视频（~55 MB）、上游壁纸 PNG/MP3 资源（~90 MB） | 保持 Git 仓库轻量（< 10 MB，免 Git LFS 即可直接推送），同时保留 100% 资产生成工具源码与替换说明 |
| **第三方非 MIT 宿主与编译产物** | 第三方桌宠前端 UI 包、Java `.class`/`.jar`、Python `__pycache__`、`node_modules` | 严格遵守第三方开源协议边界，仅分发原创代码及保留原协议的 MIT / CC-BY-SA-4.0 组件 |

---

## 2. 源码级脱敏与可移植改造

1. **账号与标识脱敏**：所有代码中的默认主人/机器人/群号/姐妹机器人 UIN、贴吧 UID、B 站 UID、Minecraft 角色名均已替换为标准占位 ID（`100000001` / `100000002` / `200000001`）或由 `config.json` 动态读取。
2. **云端与中继脱敏**：真实 GCP Project ID、GCS Bucket、实例名、私人中继 URL、私有语音音色 ID、公网 IP 均已替换为标准示例占位值（如 `your-gcp-project-id`、`https://api.openai.com/v1`）。
3. **跨机器可移植路径改造**：将源码与启动脚本中约 45 处硬编码 Windows 用户目录路径全部改造为 `Path.home()` / `os.path.expanduser("~")` / `%~dp0` 相对路径，开箱即跨机器可运行。
4. **地理与个人称呼清理**：个人真实称呼、群名、真实常驻城市及经纬度已清理并改为环境变量可配置（`XIAOXI_WEATHER_CITY` / `XIAOXI_WEATHER_LAT` / `XIAOXI_WEATHER_LON`），同时保留正常中文语义（如“吃宵夜”）。
5. **额外顺手修复**：为开源导出中的 `xiaoxi_maa_bridge.py` 补全缺失的 `import sys`。

---

## 3. 自动化验收结果

由独立验证脚本对开源仓全部文件执行全量检查，结果如下：

| 验收项 | 检查范围 | 结果 |
|---|---|---|
| **禁止文件 / 危险后缀检查** | 全部导出文件（禁止 `config.json` / `*.sqlite` / `*.log` / `*.zip` / `*.mp4` / `*.glb` / `*.jar` 等） | **0 命中（通过）** |
| **零泄露正则与敏感词全扫** | 全部 200+ 文本/代码/文档/配置模板文件（覆盖 QQ/群号/IP/云项目 ID/私密路径/昵称/Key/Cookie/私钥） | **0 泄露（通过）** |
| **Python 全量语法编译 (`py_compile`)** | 全部 66 个 `.py` 模块 | **66 / 66 通过（0 错误）** |
| **Node.js 全量语法检查 (`node --check`)** | 全部 58 个非第三方 `.js` / `.mjs` 模块 | **58 / 58 通过（0 错误）** |
| **JSON 合法性校验** | 全部 16 个 `.json` 模板与 ComfyUI 工作流 | **16 / 16 通过（0 错误）** |
| **内置单元测试** | `xiaoxi-rain-wallpaper/tests/scene-router.test.mjs` | **100% PASS（0 fail）** |
