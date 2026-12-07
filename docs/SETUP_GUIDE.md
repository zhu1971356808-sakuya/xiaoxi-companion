# 从零复现部署指南 (`SETUP_GUIDE.md`)

本指南帮助你在一台干净的电脑上（Windows 11 为主，同时给出 macOS / Linux 差异说明），从零跑通小汐的**最小可用核心闭环**，再按需逐步开启各个进阶子系统。

---

## 第一阶段：环境准备（必需）

| 组件 | 推荐版本 | 用途 |
|---|---|---|
| **Python** | `3.11` 或 `3.12` | 主脑网关 `bridge.py`、观察站 `dashboard_server.py` 及全部子模块 |
| **Node.js** | `>= 22`（推荐 `24+`，内置 `node:sqlite`） | 运行 `soul_memory_runner.mjs` 与 `dsh-soul 2.2.0` 图谱记忆引擎 |
| **Ollama**（强烈推荐） | 最新版 + `ollama pull bge-m3` | 本地 0 成本向量嵌入，供 `dsh-soul` 记忆检索、群聊 0-Token 注意力漏斗、语义表情包检索共享 |
| **OneBot 11 协议端** | SnowLuma / NapCat / Lagrange 等 | 提供 QQ 收发消息的 WebSocket（默认 `:3011`）与 HTTP API（默认 `:3010`） |
| **大模型后端（二选一或混用）** | Gemini API Key **或** Antigravity CLI (`agy acp`) **或** DeepSeek API | 驱动主脑思考、视觉看图与轻模型守门 |

### 1. 安装依赖

```bash
# 进入本仓库目录
cd xiaoxi-opensource

# 安装 Python 核心依赖（建议使用虚拟环境 venv）
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate
pip install -r requirements.txt

# 验证 Node 版本（确保 >= 22，支持 node:sqlite 或检查 dsh-soul 依赖）
node -v

# 拉取本地免费向量模型 bge-m3（约 1.2GB）
ollama pull bge-m3
```

---

## 第二阶段：初始化配置与独立工作区（5 分钟）

### 1. 创建配置文件与人格卡

```bash
cp config.example.json config.json
cp XIAOXI_SOUL.example.md XIAOXI_SOUL.md
```

打开 `config.json`，先只填最核心的几项即可跑通：

| 字段 | 说明 | 示例 |
|---|---|---|
| `bot_uin` | 机器人自己的 QQ 号（字符串） | `"123456789"` |
| `master_uins` | 主人 QQ 号数组（仅这些 QQ 拥有私聊与群内完整特权） | `[987654321]` |
| `allow_groups` | 允许响应的 QQ 群白名单（初期建议先填 1 个测试群或留空 `[]`） | `[111222333]` |
| `ws_url` / `http_port` / `access_token` | 你的 OneBot 11 服务端地址与鉴权 Token | `"ws://127.0.0.1:3011"` |
| `backend` / `use_acp` | 如果你本机安装了 `agy` CLI 可设为 `"acp"` + `true`；如果仅使用官方 API，请设为 `"api"` + `false` 并填写 `gemini_api_key` | `"api"` / `"acp"` |
| `workspace_dir` | 独立 Agent 工作区路径（与代码仓库分离） | `"~/.xiaoxi-workspace"` |
| `memory_home` | 长期记忆与媒体库根目录 | `"~/.xiaoxi-memory"` |
| `system_prompt_file` | 人格卡文件路径 | `"XIAOXI_SOUL.md"` |

> **定制你的专属角色**：打开 `XIAOXI_SOUL.md`，把名字、称呼、性格底色改成你想要的数字生命设定。**强烈建议将人格卡字数控制在 1,000 ~ 1,500 字以内**，把详细工具说明书留在工作区的 `CAPABILITIES.md` 里，不要堆长篇大论。

### 2. 初始化独立工作区

```bash
# Windows PowerShell:
New-Item -ItemType Directory -Force "$HOME\.xiaoxi-workspace"
Copy-Item ".\workspace-template\GEMINI.example.md" "$HOME\.xiaoxi-workspace\GEMINI.md"
Copy-Item ".\workspace-template\CAPABILITIES.example.md" "$HOME\.xiaoxi-workspace\CAPABILITIES.md"

# macOS / Linux:
mkdir -p ~/.xiaoxi-workspace
cp workspace-template/GEMINI.example.md ~/.xiaoxi-workspace/GEMINI.md
cp workspace-template/CAPABILITIES.example.md ~/.xiaoxi-workspace/CAPABILITIES.md
```

### 3. 本地城市天气配置（可选）
`stimulus_engine.py` 默认通过免费免 Key 的 Open-Meteo 获取本地天气，默认坐标为上海。可通过环境变量覆盖为你所在的城市：
- `XIAOXI_WEATHER_CITY="北京"`
- `XIAOXI_WEATHER_LAT="39.9042"`
- `XIAOXI_WEATHER_LON="116.4074"`

---

## 第三阶段：启动与首轮验收

### 方式 A：前台调试启动（推荐首次排查问题时使用）
打开两个终端分别运行：

```bash
# 终端 1：启动主脑与 QQ 网关
python bridge.py

# 终端 2：启动 Tidelight 观察站 (:3018)
python dashboard_server.py
```

打开浏览器访问 **`http://127.0.0.1:3018`**，检查：
1. 顶部状态显示 `在线` / `online: true`；
2. 可以在观察站「对话测试台」直接发消息，无需连 QQ 也能测试主脑与记忆；
3. 用主人 QQ 给机器人私聊发一条“在吗”，确认收到回复、且 `~/.xiaoxi-memory/soul/evolve.sqlite` 已自动初始化创建。

### 方式 B：Windows 后台常驻（生产推荐，防终端关闭掉线）
> **Windows 铁律**：不要依赖临时终端后台挂起进程。推荐使用自带的 `scripts/run_hidden.vbs` 配合 **Windows 任务计划程序（Task Scheduler）** 创建登录自启任务：

```powershell
# 示例：用 PowerShell 创建一条后台静默任务（路径按实际位置调整）
$repo = (Resolve-Path ".").Path
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$repo\scripts\run_hidden.vbs`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "XiaoXi_Bridge_Dashboard" -Action $action -Trigger $trigger -Description "XiaoXi Bridge & Observatory"
Start-ScheduledTask -TaskName "XiaoXi_Bridge_Dashboard"
```

---

## 第四阶段：按需开启进阶子系统

所有进阶功能默认相互解耦，**不配置也不影响核心聊天与观察站运行**：

### 1. 自拍工作室 & 7 类幽灵人台衣柜
- 打开观察站 `http://127.0.0.1:3018` → **「自拍工作室」** 标签页；
- 在配置栏填入你的 OpenAI 兼容生图端点（Base URL、API Key、主/备模型名称），可选配置独立副站做 429 容灾；
- 上传角色正面基准图与服装参考图，系统自动通过两步 VLM 解析建档，聊天中即可触发 `[SELFIE: 画面描述]` 或 `/cos`。

### 2. 云端按需 GPU 画室（GCP L4 ComfyUI + Krea 2 Turbo）
- 在 GCP 创建一台 L4 实例，运行 `gcp_krea2/setup_vm.sh` 完成 ComfyUI、Krea 2 Turbo FP8、Qwen3-VL 4B 与 `Comfyui-K2-Editorial` 安装；
- 在 `config.json` 填入 `gcp_krea2_project`、`gcp_krea2_zone`、`gcp_krea2_instance`、`gcp_krea2_ssh_key`；
- 在观察站点击开机或直接运行 `python xiaoxi_painter.py --mode self "场景描述"`（8 分钟闲置自动关机省钱）。
- 完整提示词与调参心法见 [`skills/krea2-mastery/SKILL.md`](../skills/krea2-mastery/SKILL.md)。

### 3. QQ 空间与百度贴吧主脑互通
- **QQ 空间**：由 SnowLuma OneBot 提供凭证上下文，观察站「QQ 空间」页可一键启用/停用 5 赛道自主说说，支持隐私红线过滤与每日上限保护。
- **百度贴吧**：打开观察站 **「百度贴吧」** 页，填入你自己的 `BDUSS`（建议同时提供完整 `STOKEN`）与目标贴吧名，按需开启自动巡检/自动发帖/表情包配图/自定义频率，也可在 QQ 里直接自然对话让小汐改自己的贴吧 `voice_style`。
- **安全提醒**：请务必保持合理冷却间隔与每日发帖上限，勿高频刷屏。

### 4. B 站看片 & 语音条
- **B 站看片**：在观察站 B 站面板扫码登录（或保持免登录仅看公开视频），`bili_watch.py` 会自动走 WBI 签名拉流抽帧与字幕；**安全默认值 `allow_at_reply=False` 请勿随意放开**以防钓鱼挂人。
- **QQ 语音条**：默认支持零配置 `edge-tts`；如需克隆声线可在 `numen_mc_bridge.py` / `config.json` 中配置你自己的 Fish Audio / Breeze TTS 密钥与音色 ID。

### 5. MuMu 12 安卓自主游戏 & MaaGakumasu
- 安装 MuMu 模拟器 12，在 `config.json -> phone_control` 将 `enabled` 设为 `true`，填入 `mumu_path` 与 `adb_serial`；
- 确认 `blocked_packages`（微信/支付宝/设置/应用商店）与 `blocked_keywords`（支付/充值/密码）处于开启状态；
- 如需挂载 MaaGakumasu，将 `maa_gakumasu_dir` 指向你的本地 Maa 目录。

### 6. Minecraft 1.21.1 Cobblemon Numen
- 进入 `xiaoxi-cobblemon-numen/`，设置 `JAVA_HOME`（JDK 21+）后运行 `python build.py` 编译 Fabric Mod `.jar`；
- 将生成的 `.jar` 放入已安装 Fabric + Cobblemon + Numen 的 MC 1.21.1 客户端 `mods/` 目录，再在观察站开启 MC 桥接。

### 7. 远程公网加密访问观察站（可选）
- 若希望手机出门也能访问观察站，在 `config.json -> remote_dashboard` 填入你的 VPS SSH 信息、设置强密码 `password` 与随机 `session_secret`，将 `enabled` 设为 `true` 即可自动维护 SSH 反向隧道与登录鉴权 Cookie。

### 8. 2.5D / 3D Tidelight 小镇与动态壁纸（可选）
- 3D 小镇前端代码位于 `dashboard/world/`，可通过 `dashboard/world/tools/` 中的脚本在本地或 Colab 生成你自己的 `.glb` 地标与环境音效；
- 雨夜窗台动态壁纸源码位于 `xiaoxi-rain-wallpaper/`，放入自己的场景循环视频后运行 `node build-and-sync.mjs`；
- 桌宠协议与第三方壁纸桥接见 `integrations/desk-pet-server/` 与 `integrations/wallpaper-bridge/`。
