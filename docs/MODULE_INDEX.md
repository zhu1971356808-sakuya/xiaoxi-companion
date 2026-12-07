# 全仓模块索引与调用关系 (`MODULE_INDEX.md`)

本表完整收录开源仓内全部核心代码模块，方便你按需抽取单个子系统借鉴或二次开发。

---

## 1. 核心大脑、网关与门控（9 个模块）

| 文件 | 大小 | 职责说明 |
|---|---|---|
| `bridge.py` | ~509 KB | **系统总控**：OneBot 11 WS/HTTP 网关、消息队列防抖与合批、群聊双轨路由、隐形标签解析、主动生命心跳、各子系统事件编排 |
| `agy_acp_client.py` | ~68 KB | 三轨常驻 ACP 客户端（`privileged` / `sandbox` / `gate`）、流式 404/5xx 拦截自愈、未调工具毫秒级 `session/cancel` 打断 |
| `gemini_api_client.py` | ~71 KB | 直连 Gemini / DeepSeek 多模态 API 客户端、动态思考深度调度、Google Search 检索、免费/付费路由与预算守卫 |
| `attention_gate.py` | ~105 KB | 群聊 0-Token 注意力漏斗（规则 + `bge-m3` 语义向量）、纯主人热窗、姐妹冷却、发前 Precheck、精准引用锚点与脱敏追踪 DB |
| `gate_router.py` | ~19 KB | 轻量守门员多后端路由（免费 Flash API / 本地 Ollama / ACP Gate 降级链） |
| `usage_telemetry.py` | ~31 KB | 全链路 Token、API 现金估算、延迟与渠道调用遥测统计 |
| `platform_compat.py` | ~3 KB | Windows / macOS / Linux 跨平台二进制路径与进程管理适配层 |
| `xiaoxi_guardian.py` | ~11 KB | 本地守护与看门狗脚本（异常退出自检与健康探活） |
| `test_gemini_api.py` | ~4 KB | Gemini API 连通性与模型响应快速自检脚本 |

---

## 2. 记忆、情绪、人格与生命内核（10 个模块 + `dsh-soul/`）

| 文件 / 目录 | 大小 | 职责说明 |
|---|---|---|
| `memory_v2.py` | ~78 KB | `dsh-soul` Python 编排层：长期记忆检索、后台事实蒸馏、L1 原子事实写入、去重指纹与睡前巩固 |
| `soul_memory_runner.mjs` | ~37 KB | Node.js 侧 `dsh-soul` 执行器，负责直接操作 `soul/evolve.sqlite` 执行图谱检索、压缩与巩固 |
| `dsh-soul/` | ~470 KB | 嵌入式本地图谱记忆与骨架压缩引擎（MIT，上游 `icyaaaww/dsh-soul` 2.2.0） |
| `state_store.py` | ~28 KB | 原子 JSON 读写与容灾存储（防截断 `.tmp` 替换、坏文件 `.corrupt` 备份、30 天修订回收站与回滚） |
| `life_state.py` | ~210 KB | 昼夜作息、精力/饱腹/无聊度状态机、早安仪式合批、QQ 原生在线状态映射、主动聊天门控与只读诊断 |
| `emotion_engine.py` | ~120 KB | 连续情绪衰减模型、0-Token 轻酸抓包（Doubt）、小约定追踪（Promises）、真哄/敷衍判别与睡眠受扰小气象 |
| `activity_engine.py` | ~92 KB | 独处活动引擎（看视频、逛 GitHub、画画、写手账、生成次日小计划卡、撤回消息剔除） |
| `stimulus_engine.py` | ~23 KB | 多源外部刺激感知（Open-Meteo 本地天气突变、B 站动态、GitHub 雷达、群聊旁听吃瓜、记忆闪回） |
| `style_learner.py` | ~43 KB | 对话风格微特征学习与防过拟合边界控制 |
| `master_taste.py` / `self_prefs_cli.py` | ~39 KB | 主人审美偏好画像与小汐自主喜好（爱吃的/爱玩的/审美倾向）读写 CLI |

---

## 3. 多模态自拍、云端画室与表情包（14 个模块 + `gcp_krea2/` + `skills/`）

| 文件 / 目录 | 大小 | 职责说明 |
|---|---|---|
| `image_studio.py` | ~230 KB | 自拍工作室核心：3 层 OpenAI 兼容主备容灾（429/402/400）、7 类幽灵人台衣柜、两步 VLM 建档、`head_only` 防串色、夜间光线守卫、Cosplay 5 候选确认流 |
| `studio_routes.py` | ~68 KB | 观察站自拍/画室/衣柜/云端 GPU 全部 HTTP API 路由封装 |
| `studio_control.py` | ~38 KB | 创作任务并发锁、生命周期防浪费、同步预检、中途取消与 0 费用补发 |
| `studio_to_pet_skin.py` | ~54 KB | 衣柜服装 → 39 姿透明底 Q 版桌宠皮肤批量生成与热同步管线（含短腿双锚点裁剪） |
| `gcp_krea2_client.py` | ~88 KB | 云端 GCP L4 ComfyUI 客户端：按需开机、SSH 端口转发、Krea 2 工作流组装、`prompt_id` 断线续取、8 分钟闲置自动关机 |
| `colab_studio.py` | ~77 KB | Google Colab Ultra GPU 算力池按需部署与 ComfyUI 隧道调度 |
| `xiaoxi_painter.py` | ~31 KB | 命令行统一画师入口（支持自由六段式提示词、多 LoRA 混炼、`--refine` 二段精修、白垩光 553 母题） |
| `xiaoxi_video.py` | ~20 KB | 云端 MiniMax H3 图生视频 / 文生视频 CLI（4/8/20 步档位与 480p/720p 控制） |
| `civitai_market.py` | ~28 KB | Civitai Krea 2 兼容 LoRA 搜索、安全校验（底模/体积/磁盘/文件头）与云端免重启热安装 |
| `media_library.py` | ~36 KB | 统一媒体画廊管理（缩略图生成、元数据索引、清理与搜索） |
| `meme_engine.py` | ~60 KB | `bge-m3` 语义表情包检索、`[SAVE_MEME:]` 原生收图入库与表情包合成 |
| `meme_harvester.py` | ~41 KB | SQLite FTS5 热梗与群黑话采集库（逐字反幻觉，防止 AI 乱编群梗） |
| `xiaoxi_img_finder.py` | ~41 KB | 两步极速网络配图搜索与安全下载（供聊天配图与参考图查找） |
| `gcp_krea2/` & `skills/krea2-mastery/` | ~450 KB | 云端 VM 初始化脚本、ComfyUI JSON 工作流、白垩光 553 母题索引与 Krea 2 完整画师技能文档 |

---

## 4. 外部社区、多 Agent 协作与信息感知（15 个模块）

| 文件 | 大小 | 职责说明 |
|---|---|---|
| `xiaoxi_qzone.py` | ~121 KB | QQ 空间 5 赛道自主动态、评论互动、防模板老梗检查与隐私红线过滤 |
| `tieba_client.py` | ~57 KB | 百度贴吧底层协议客户端：App 分片传图 `/c/s/uploadPicture`（GIF/PNG 白底转 JPEG）、贴吧列表/楼层/楼中楼抓取、发帖/回帖 |
| `tieba_agent.py` | ~78 KB | 贴吧主脑互通智能体：Judge JSON / Raw Plain-Text Voice 两阶段解耦、反钓鱼与防隐私泄露、4 档/自定义频率、自主 `voice_style` 与沙箱自动轮转 |
| `xiaoxi_tieba.py` | ~29 KB | 供主脑与用户调用的贴吧 CLI（查吧/回帖/发帖/传图/改活跃度/改风格/调频率） |
| `tieba_dashboard_api.py` | ~34 KB | 观察站「百度贴吧」控制台完整后端 REST API |
| `bili_watch.py` | ~69 KB | B 站看片引擎：WBI `/x/player/wbi/v2` 签名防串片、抽帧+字幕+音频理解、412 熔断 |
| `bili_account.py` | ~79 KB | B 站账号扫码登录、评论/动态管理、永久默认关闭 `allow_at_reply` 与防钓鱼撒网硬拦截 |
| `bili_creator.py` | ~34 KB | B 站自主视频创作/剪辑辅助流水线 |
| `bili_life_daemon.py` | ~76 KB | B 站独立后台守护进程（默认停机待命，需显式开启） |
| `duo_hub.py` | ~129 KB | 单写者 SQLite WAL 双宠同居总线（五重防死循环 + 周末共同出游审批） |
| `plugin_mirror.py` | ~84 KB | 开源插件市场（Coopanion + AstrBot）实时镜像、逐跳 SSRF 校验、收藏夹与架构评估 |
| `xiaoxi_web_reader.py` | ~38 KB | 分页网页正文提取与安全抓取（内置私网/SSRF 防护） |
| `xiaoxi_zmdlog.py` | ~58 KB | 公开游戏榜单/日志数据查询模块 |
| `agy_sister_bridge.py` / `agy_chat_waiter.py` / `xiaoxi_talk_to_agy.py` | ~25 KB | 同机多 Agent 异步/实时双向通信专线 |
| `fish_home_bridge.py` | ~3 KB | 轻量本地虚拟小屋状态桥接 |

---

## 5. 自主手游与 Minecraft 世界（7 个模块 + `xiaoxi-cobblemon-numen/`）

| 文件 / 目录 | 大小 | 职责说明 |
|---|---|---|
| `xiaoxi_phone.py` | ~227 KB | MuMu 12 安卓自主玩游戏核心引擎（ADB/共享内存截屏、视觉理解、支付/系统包硬拦截、防沉迷配额） |
| `xiaoxi_mumu_fast.py` | ~36 KB | MuMu 12 共享内存 18ms 极速截屏与反射级点击层 |
| `xiaoxi_game_soul.py` | ~41 KB | 游戏内角色沉浸感、情绪反馈与攻略笔记沉淀 |
| `xiaoxi_game_bus.py` | ~20 KB | 跨进程 MuMu 设备独占租约与 `game_live_state.json` 实时广播 |
| `xiaoxi_maa_bridge.py` | ~32 KB | MaaGakumasu `AgentServer` 挂载桥接与 1 秒级跨进程急停 |
| `numen_mc_bridge.py` + `xiaoxi_numen_cli.py` | ~118 KB | Minecraft 1.21.1 Cobblemon + Numen 实时双向桥接、防黑屏 Pillow 俯视小地图、背包网格渲染与 QQ 记忆同步 |
| `xiaoxi-cobblemon-numen/` | ~270 KB | 原生 Java Fabric Mod 源码（Cobblemon 1.8.1 + Refined Storage + YSM 动画 + 逐句拆分气泡 `ChatSplitQueue.java`） |

---

## 6. 观察站前端、3D 小镇与桌面延伸

| 文件 / 目录 | 大小 | 职责说明 |
|---|---|---|
| `dashboard_server.py` | ~219 KB | 观察站主服务（`:3018`）：全模块 REST/SSE 接口、登录鉴权 Cookie、SSH 反向隧道与孤儿进程自清理 |
| `dashboard/` | ~2.3 MB | Tidelight Studio 观察站前端（`index.html`, `app.js`, `studio.js`, `tieba.js`, `cabin.js`, `observability.js`, `plugin_mirror.js`, `ui.css`）+ Three.js 2.5D/3D 小镇引擎 (`world/js/`) 与资产生成工具 (`world/tools/`) |
| `watch_thinking.py` | ~10 KB | 终端实时思维链与桥接活动监控器 |
| `xiaoxi-rain-wallpaper/` | ~50 KB | 雨夜窗台实时情景路由动态壁纸前端源码与单元测试（`tests/scene-router.test.mjs`） |
| `integrations/desk-pet-server/` | ~90 KB | Node.js 桌宠桥接服务（`server.mjs` + `shenshen_manager.mjs`） |
| `integrations/wallpaper-bridge/` | ~20 KB | 对接 `deepseek-companion-wallpaper` 的实时状态同步胶水模块与单测 |
