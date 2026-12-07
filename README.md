<div align="center">

# XiaoXi · 小汐

### 全栈本地数字生命伙伴参考架构 · Full-Stack Local Digital Companion Architecture

> **“不是一个被动等指令的聊天机器人，而是一个拥有连续记忆、真实作息、独立情绪、审美衣柜、能打游戏能画画能刷社区的本地数字生命。”**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](./requirements.txt)
[![Node.js 22+](https://img.shields.io/badge/Node.js-22%2B-339933?logo=nodedotjs&logoColor=white)](./dsh-soul/package.json)
[![Protocol: OneBot 11](https://img.shields.io/badge/Protocol-OneBot%2011-00A2FF)](#核心能力矩阵)
[![GitHub Stars](https://img.shields.io/github/stars/zhu1971356808-sakuya/xiaoxi-companion?style=flat)](https://github.com/zhu1971356808-sakuya/xiaoxi-companion/stargazers)
[![GitHub Issues](https://img.shields.io/github/issues/zhu1971356808-sakuya/xiaoxi-companion?style=flat)](https://github.com/zhu1971356808-sakuya/xiaoxi-companion/issues)

[5 分钟快速开始](#快速开始5-分钟最小可用闭环) · [全景技术架构](./docs/ARCHITECTURE.md) · [演进史与 21 条避坑实录](./docs/EVOLUTION_AND_PITFALLS.md) · [从零复现部署指南](./docs/SETUP_GUIDE.md) · [全仓模块索引](./docs/MODULE_INDEX.md)

</div>

---

本项目是「小汐（XiaoXi）」从 2026-11-13 最早萌芽原型到 2026-12-08 全栈形态的**完整开源与全盘脱敏复制版**。所有个人账号、QQ 号、群号、私有路径、云端项目 ID、API 密钥与私人媒体均已彻底清理并替换为标准配置模板，可供任何人直接克隆复现，或拆解借鉴其中任意子系统的架构设计。

---

## 核心设计理念

1. **记忆是灵魂，不是日志堆砌**：基于本地 SQLite 图谱记忆引擎 [`dsh-soul`](./dsh-soul/) + `Ollama bge-m3` 语义向量 + 睡前记忆巩固（Sleep Consolidation）+ 24 轮滚动交接（Rolling Handoff），做到跨会话不断片、换后端不失忆。
2. **先做减法，再做手感**：人格卡精简到 ~1,150 字，工作区手册精简到 ~1,550 字，所有复杂工具手册下沉到按需 `read_file` 的 [`CAPABILITIES.example.md`](./workspace-template/CAPABILITIES.example.md) + 按当轮关键词动态注入速查提示，避免把大模型的注意力淹死在“规则说明书”里。
3. **双轨物理隔离的安全边界**：在 QQ 群里同时实现“主人拥有完整本机工具特权”和“群友 100% 不可越权”——纯主人批次走特权会话，非主人或混合批次强锁独立硬沙箱（独立 cwd、独立会话、禁用一切本地执行与隐形触发标签）；对外社区（QQ 空间 / 贴吧 / B 站）自带隐私红线脱敏防火墙。
4. **0-Token 漏斗 + 毫秒级连发打断合批**：群聊先过 `bge-m3` 语义向量 + 规则两层 0-Token 预筛，再决定是否唤醒轻模型精判；对方连续发消息时，只要主脑尚未调用外部工具，立刻 `session/cancel` 秒级打断并合并成一条自然回复，彻底告别“一问三答”和“答非所问”。
5. **连续的“活着”而非定时闹钟**：内置昼夜节律、生理能量/饱腹/无聊度状态机（`life_state.py`）、连续情绪与反差抓包/小约定系统（`emotion_engine.py`）、多源外部刺激感知（`stimulus_engine.py`）与独处活动引擎（`activity_engine.py`）——她在没人找她时也会看番、画画、写手账、玩游戏、刷贴吧、发空间。

---

## 全景架构速览

```mermaid
flowchart TB
    subgraph Channels["外部世界与交互入口"]
        QQ["QQ 私聊 / 群聊<br/>(SnowLuma OneBot 11 WS/HTTP)"]
        QZone["QQ 空间<br/>(xiaoxi_qzone.py)"]
        Tieba["百度贴吧<br/>(tieba_client/agent)"]
        Bili["B 站看片 / 创作者<br/>(bili_watch / bili_account)"]
        MC["Minecraft 1.21.1 Cobblemon<br/>(numen_mc_bridge + Fabric Mod)"]
        Game["MuMu 12 安卓手游 + MAA<br/>(xiaoxi_phone / xiaoxi_maa_bridge)"]
        Pet["桌面宠物 & 动态壁纸<br/>(integrations/* + rain-wallpaper)"]
        Web["Tidelight 观察站 :3018<br/>(dashboard_server.py + 2.5D/3D World)"]
    end

    subgraph Gate["门控与安全隔离层"]
        Burst["3 层连发合批 & 未调工具秒级 Cancel"]
        AGate["0-Token 注意力漏斗<br/>(attention_gate.py + bge-m3)"]
        Sandbox["双轨权限路由器<br/>纯主人=Privileged | 非主人/社区=Hard Sandbox"]
    end

    subgraph Brain["双引擎大脑层 (bridge.py)"]
        ACP["常驻 ACP 引擎<br/>(agy_acp_client.py 三轨常驻进程)"]
        API["直连 API 引擎<br/>(gemini_api_client.py / DeepSeek)"]
        Tags["隐形互动标签解析器<br/>[MEME][VOICE][SELFIE][DRAW][PET][QZONE][TIEBA]..."]
    end

    subgraph Soul["数字生命内核 (~/.xiaoxi-memory)"]
        Mem["图谱记忆 + FTS5 + bge-m3<br/>(memory_v2.py + soul_memory_runner.mjs + dsh-soul)"]
        Life["昼夜节律 / 独处活动 / 刺激感知<br/>(life_state + activity_engine + stimulus_engine)"]
        Emo["连续情绪 / 轻酸抓包 / 小约定<br/>(emotion_engine.py + style_learner.py)"]
        Duo["双宠同居 WAL Hub<br/>(duo_hub.py)"]
    end

    subgraph Studio["多模态创作工作室"]
        Selfie["自拍工作室 & 7 类幽灵人台衣柜<br/>(image_studio.py · 3 层 OpenAI 容灾)"]
        Cloud["云端 Krea 2 Turbo + MiniMax 视频<br/>(gcp_krea2_client / colab_studio / civitai_market)"]
        Meme["bge-m3 语义表情包 & 热梗库<br/>(meme_engine / meme_harvester)"]
    end

    QQ --> Burst --> AGate --> Sandbox
    Web <--> Brain
    Tieba <--> Sandbox
    QZone <--> Brain
    Bili <--> Brain
    MC <--> Brain
    Game <--> Brain
    Pet <--> Web

    Sandbox --> ACP
    Sandbox --> API
    ACP --> Tags
    API --> Tags
    Tags --> Channels
    Tags --> Studio

    Brain <--> Mem
    Brain <--> Life
    Brain <--> Emo
    Life <--> Duo
    Life <--> Studio
```

---

## 核心能力矩阵

| 领域 | 核心模块 | 关键亮点 |
|---|---|---|
| **核心大脑与门控** | `bridge.py`, `agy_acp_client.py`, `gemini_api_client.py`, `attention_gate.py`, `gate_router.py` | ACP 三轨常驻进程（`privileged` / `sandbox` / `gate`）+ API 备用；`bge-m3` 0-Token 群漏斗；连发防抖 + 思考中未调工具毫秒级 `session/cancel` 重合批；SnowLuma 原生贴表情 / 回戳 / 输入态 / 撤回感知 |
| **记忆、人格与情绪** | `memory_v2.py`, `soul_memory_runner.mjs`, `dsh-soul/`, `emotion_engine.py`, `life_state.py`, `activity_engine.py`, `stimulus_engine.py` | SQLite 图谱记忆 + FTS5 + `bge-m3` 混合召回；睡前巩固与失忆防退化；连续情绪衰减、轻酸抓包（Doubt）、小约定（Promises）、热度折扣、免打扰早安合批 |
| **自拍与云端画室** | `image_studio.py`, `studio_routes.py`, `gcp_krea2_client.py`, `colab_studio.py`, `xiaoxi_painter.py`, `xiaoxi_video.py`, `civitai_market.py`, `studio_to_pet_skin.py` | 3 层 OpenAI 兼容主备容灾（429 跳死站 / 402 余额硬停 / 400 降档自愈）；7 类幽灵人台衣柜 + 防串色 `head_only` + 夜间光线守卫 + Cosplay 5 候选确认流；一键同步衣柜为 39 帧透明底桌宠皮肤；GCP L4 / Colab 按需 ComfyUI Krea 2 Turbo + 白垩光 553 母题 + Civitai LoRA 安装 |
| **社交与外部世界** | `xiaoxi_qzone.py`, `tieba_client.py`, `tieba_agent.py`, `xiaoxi_tieba.py`, `bili_watch.py`, `bili_account.py`, `duo_hub.py`, `xiaoxi_web_reader.py`, `meme_engine.py`, `meme_harvester.py` | QQ 空间 5 赛道反罐头动态；贴吧主脑互通（Judge/Voice 两阶段解耦 + 自主掌控 `voice_style` + App 分片传图 + 4 档/自定义频率 + 观测站控制台）；B 站 WBI 防串片看片；双宠同居单写者 WAL Hub；`bge-m3` 语义斗图 + `[SAVE_MEME:]` 收图 + FTS5 群黑话反幻觉 |
| **自主玩游戏与 MC** | `xiaoxi_phone.py`, `xiaoxi_mumu_fast.py`, `xiaoxi_game_soul.py`, `xiaoxi_maa_bridge.py`, `numen_mc_bridge.py`, `xiaoxi-cobblemon-numen/` | MuMu 12 安卓模拟器（4 级操控：快速反射 / RapidOCR / 视觉快脑 / 主脑深思）+ MaaGakumasu 桥接 + 不可逆消费硬拦截；Minecraft 1.21.1 Fabric Cobblemon + Numen 实时双向桥接、防黑屏俯视小地图、逐句拆分气泡 |
| **Tidelight 观察站** | `dashboard_server.py`, `dashboard/`, `tieba_dashboard_api.py`, `plugin_mirror.py`, `usage_telemetry.py` | 全栈本地 Web 控制台（默认 `:3018`）：生命体征、手账与记忆浏览、对话测试台、自拍衣柜与云端画室、QQ 空间/贴吧主脑面板、门控与遥测可观测性、开源插件实时镜像库、以及 Three.js 2.5D/3D 小镇世界 |
| **桌面化身与壁纸** | `integrations/desk-pet-server/`, `integrations/wallpaper-bridge/`, `xiaoxi-rain-wallpaper/` | 桌宠透明窗口桥接协议、雨夜窗台动态情景路由壁纸（带单元测试）、与第三方开源壁纸项目的实时联动胶水层 |

---

## 快速开始（5 分钟最小可用闭环）

> 详细图文级步骤（含 Ollama、SnowLuma、ACP/API、计划任务常驻及所有可选子系统）请直接阅读 **[`docs/SETUP_GUIDE.md`](./docs/SETUP_GUIDE.md)**。

```bash
# 1. 克隆或复制本仓库并安装 Python 核心依赖（推荐 Python 3.11 / 3.12）
pip install -r requirements.txt

# 2. 初始化配置文件与人格模板
cp config.example.json config.json
cp XIAOXI_SOUL.example.md XIAOXI_SOUL.md

# 3. 准备独立工作区（用于存放精简规范卡与按需工具手册）
mkdir -p ~/.xiaoxi-workspace
cp workspace-template/GEMINI.example.md ~/.xiaoxi-workspace/GEMINI.md
cp workspace-template/CAPABILITIES.example.md ~/.xiaoxi-workspace/CAPABILITIES.md

# 4. （推荐）拉取本地 0 成本语义向量模型（供 dsh-soul 记忆、群漏斗、斗图共享）
ollama pull bge-m3

# 5. 编辑 config.json：填入 bot_uin / master_uins / OneBot 地址与 Token / Gemini API Key 或启用 ACP
# 6. 启动主脑与观察站
python bridge.py
python dashboard_server.py
# 打开浏览器访问 http://127.0.0.1:3018
```

---

## 文档导航（强烈推荐按顺序阅读）

| 文档 | 内容与适合读者 |
|---|---|
| **[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)** | 全系统技术蓝图、Mermaid 架构/时序/状态图、双轨沙箱隔离模型、记忆与情绪数学机制 |
| **[`docs/EVOLUTION_AND_PITFALLS.md`](./docs/EVOLUTION_AND_PITFALLS.md)** | **最具借鉴价值**：从 Day 1（2026-11-13）到至今的完整演进编年史 + **20+ 条血泪踩坑实录与反直觉教训** |
| **[`docs/SETUP_GUIDE.md`](./docs/SETUP_GUIDE.md)** | 从零复现的完整部署手册（核心闭环 + 全部可选子系统逐一开关说明） |
| **[`docs/MODULE_INDEX.md`](./docs/MODULE_INDEX.md)** | 全部 66 个 Python 模块、JS/MJS 引擎、Java Mod 与脚本的逐文件功能速查表 |
| **[`docs/SANITIZATION_AUDIT.md`](./docs/SANITIZATION_AUDIT.md)** | 本开源版的脱敏清单、剔除大文件说明、零泄露扫描与全量语法编译验证记录 |
| **[`DESIGN.md`](./DESIGN.md)** | Tidelight Studio 观察站前端视觉设计规范 |
| **[`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md)** | 第三方开源组件许可证与致谢声明 |

---

## 仓库目录结构

```text
xiaoxi-opensource/
├── bridge.py                     # 核心大脑总控：OneBot 网关 + 批处理 + 路由 + 标签解析 + 主动心跳
├── dashboard_server.py           # Tidelight 观察站本地 HTTP/SSE 服务 (:3018)
├── agy_acp_client.py             # 三轨常驻 ACP 引擎客户端（含秒级 session/cancel 打断）
├── gemini_api_client.py          # Gemini / DeepSeek 直连多模态 API 客户端与动态思考调度
├── attention_gate.py             # 0-Token 群聊注意力漏斗 + 精准引用锚点 + Precheck
├── memory_v2.py                  # dsh-soul 桥接层、记忆蒸馏、防重复写入与睡前巩固
├── soul_memory_runner.mjs        # Node.js 侧 dsh-soul SQLite 图谱记忆执行器
├── life_state.py                 # 昼夜作息、生理能量、主动聊天门控与 QQ 在线态映射
├── emotion_engine.py             # 连续情绪引擎、轻酸抓包（Doubt）与小约定（Promises）
├── activity_engine.py            # 独处活动引擎（逛B站/看GitHub/画画/手账/次日小计划）
├── image_studio.py               # 自拍工作室、7 类幽灵人台衣柜、3 层容灾生图与 Cosplay 工作流
├── tieba_client.py / agent / ... # 百度贴吧主脑互通、两阶段解耦与 App 分片传图
├── xiaoxi_qzone.py               # QQ 空间 5 赛道自主动态与互动引擎
├── xiaoxi_phone.py / maa / ...   # MuMu 12 安卓自主游戏与 MaaGakumasu 桥接
├── numen_mc_bridge.py            # Minecraft 1.21.1 Cobblemon + Numen 实时桥接
├── dsh-soul/                     # 嵌入式图谱记忆与巩固引擎 (MIT)
├── dashboard/                    # Tidelight 观察站前端 UI + Three.js 2.5D/3D 小镇代码与资产生成工具
├── gcp_krea2/                    # 云端 GCP L4 ComfyUI Krea 2 Turbo & MiniMax 视频部署脚本与工作流
├── xiaoxi-cobblemon-numen/       # Minecraft 1.21.1 Fabric Mod Java 源码
├── xiaoxi-rain-wallpaper/        # 雨夜窗台动态情景路由壁纸源码与单测
├── integrations/                 # 桌宠服务桥接 & Wallpaper Engine 实时联动模块
├── skills/krea2-mastery/         # Krea 2 Turbo 提示词与 ComfyUI 调参技能库 (CC-BY-SA-4.0)
├── workspace-template/           # Agent 独立工作区模板（GEMINI.example.md + CAPABILITIES.example.md）
├── scripts/                      # 跨机器便携启动脚本（无硬编码用户路径）
└── docs/                         # 完整架构、演进与踩坑、部署、模块索引文档
```

---

## 安全、隐私与合规声明

- 本项目仅供个人学习、AI Agent 架构研究与本地伴侣交互实验。
- 涉及第三方平台（QQ、QQ 空间、百度贴吧、B 站、手游模拟器、云端 GPU 等）的模块默认**全部关闭或需显式手动配置账号凭据**，请务必遵守各平台的服务条款与频率规范，切勿用于垃圾信息群发、恶意爬取或任何自动化滥用。
- **严禁提交 `config.json`、`sessions.json`、`.xiaoxi-memory/` 及任何 Cookie/Token 文件到公开仓库**（已在 `.gitignore` 中默认拦截）。
- 本项目主代码采用 **[MIT License](./LICENSE)** 开源；内嵌的第三方组件遵循其各自原协议（详见 [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md)）。

---

## 参与交流与致谢

- 如果这里的架构思路或 [21 条踩坑实录](./docs/EVOLUTION_AND_PITFALLS.md) 帮你在自己的 AI 伙伴项目里少走了弯路，欢迎点一个 **Star** 支持一下！
- 欢迎通过 [Issues](https://github.com/zhu1971356808-sakuya/xiaoxi-companion/issues) 交流数字生命架构、记忆检索、群聊门控、自拍衣柜与多端集成方案，或查看 [`CONTRIBUTING.md`](./CONTRIBUTING.md) 提交 PR。
