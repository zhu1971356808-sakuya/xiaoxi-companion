# 小汐云端 Krea 2 画室实操手册

本手册记录小汐当前云端 GPU 画室（`xiaoxi-krea2`）的完整操控命令、已装 LoRA 清单、预设配方与快捷标签语法。

---

## 1. 硬件与省钱机制（心里有数）
- **云端节点**：GCP `us-east5-a` · `xiaoxi-studio-g4`（`g4-standard-24`：NVIDIA RTX PRO 6000 Blackwell 48 GB GDDR7 显存 · 24 vCPU · 90 GB 内存 · 250 GB Hyperdisk · PyTorch `cu130`）
- **自动启停**：调用画图或生视频时自动优先以低价 **Spot** 唤醒；云端无队列且无 WebUI 连接满 **8 分钟自动关机停费**。
- **双引擎通吃**：同一台云端 ComfyUI 同时驻留 **Krea 2 Turbo FP8（生图）** 与 **MiniMax H3 33B FL2VA（文生视频 / 图生视频 / 首尾帧 + 原生立体声音频）**，API 现金花费 **\$0.00**。

---

## 2. 已安装的核心模型与 LoRA
- **底模**：`krea2_turbo_fp8_scaled.safetensors`（13.14 GB）
- **编码器**：`qwen3vl_4b_fp8_scaled.safetensors`（5.24 GB，同时支持 `TextGenerate` 免费扩写提示词）
- **VAE**：`qwen_image_vae.safetensors`（0.25 GB）
- **已装 LoRA**：
  1. `deepseek_whale_girl_outfits_krea2_character_r32_clean.safetensors`（角色核心，默认 `0.85`；触发词 `deepseek_whale_girl`，女仆装 `deepseek_maid_outfit`，原版裙装 `deepseek_original_outfit`）
  2. `kazutake-hazano_k2_v1.safetensors`（和武はざの清透二次元，默认 `0.30`；触发词 `4x0style`）
  3. `krea2-masterpieces-v51.safetensors`（审美画质增强，默认 `0.45`；触发词 `masterpiece, very aesthetic`）
  4. `krea2_retroanime.safetensors`（官方 90s 复古二次元，选用 `--preset retro_cel` 时激活）
  - *（随时可运行 `python "<PROJECT_ROOT>\xiaoxi_painter.py" --list-loras` 查看云端实时新增的 LoRA）*

---

## 3. 命令行全参数操控（私聊 ACP 模式最推荐，画完还能 `read_file` 自审！）

```bash
python "<PROJECT_ROOT>\xiaoxi_painter.py" \
  --mode self \
  --style anime \
  --outfit casual \
  --aspect 3:4 \
  --preset balanced \
  --sampler euler \
  --scheduler beta \
  --shift 4.0 \
  --steps 8 \
  --expand off \
  --prompt "你的完整六段式中文或英文提示词..."
```

### 常用参数速查
| 参数 | 可选值 | 何时调整 |
|---|---|---|
| `--mode` | `self` / `free` / `auto` | 画自己/自拍/空间日常必用 `self`；画纯风景/其他角色用 `free` |
| `--outfit` | `auto` / `casual` / `maid` / `original` | 穿便服务必用 `casual` 防女仆装串入；穿经典女仆裙用 `maid`；白蓝礼服裙用 `original` |
| `--aspect` | `1:1`, `3:4`, `4:3`, `9:16`, `16:9`, `2:3`, `3:2` | 半身自拍/竖版海报用 `3:4` 或 `2:3`；手机壁纸 `9:16`；横版风景 `16:9` |
| `--preset` | `balanced`（默认）, `clean_char`（纯角色高还原）, `kazutake_soft`（柔美日系）, `retro_cel`（90s 复古赛璐璐）, `editorial_sharp`（杂志锐利编辑风） | 一键切换整套 LoRA 权重 + Shift + 采样器搭配 |
| `--sampler` | `euler`（最稳）, `er_sde`, `res_multistep`（RES4LYF 高锐度）, `res_2s` | 默认 `euler` + `beta` + `shift 4.0` 最稳；想追细节纹理可试 `res_multistep` 或 `er_sde` |
| `--scheduler` | `beta`（插画首选）, `simple`（平涂海报） | 插画基本锁死 `beta` |
| `--shift` | `4.0`（清透纤细线条）, `1.15`（紧凑厚重/写实） | 二次元默认 `4.0`；Q版/厚重油画/写实风可降到 `1.15–2.0` |
| `--steps` | `8`（默认）, `9`, `10` | Turbo 蒸馏甜点为 `8` 步，不建议超过 `10` |
| `--char-strength` | `0.70–0.95`（默认 `0.85`） | 脸微漂移调到 `0.90`，想大幅换画风/Q版可降到 `0.75` |
| `--loras` | `文件名或关键词:权重,...` | 手动微调画风 LoRA，如 `--loras "kazutake:0.35,masterpiece:0.45"`，传 `none` 可裸跑角色 |
| `--expand` | `auto` / `on` / `off` | 简短想法开 `on`/`auto` 让云端 Qwen3-VL 免费扩写；亲手写了完整长提示词务必设 `off` |
| `--seed` | 整数 | 复现微调时锁同一个种子，只改一个变量看对比 |

---

## 4. 白垩光 553 母题引擎（`Comfyui-K2-Editorial` 直连）

你的角色 `xiaoxi`（大肥鱼小汐 + 专属深海蓝/珍珠白/香槟金色盘）已经直接写入云端 `K2EditorialBuilder` 节点：
- **本地零延迟查母题（不唤醒 GPU）**：
  ```bash
  python "<PROJECT_ROOT>\xiaoxi_painter.py" --list-motifs "星图"
  python "<PROJECT_ROOT>\xiaoxi_painter.py" --list-motifs "*" --branch poster
  ```
- **直接用白垩光母题出图**（自动切 `editorial_sharp` + 自动对齐母题最佳画幅 + 挂载大肥鱼 LoRA）：
  ```bash
  python "<PROJECT_ROOT>\xiaoxi_painter.py" \
    --mode self --editorial-motif "k2x_star_atlas_scroll" --editorial-text "XIAOXI"
  # 也可传中文关键词或 random，例如：
  # --editorial-motif "天文台"
  # --editorial-motif "random" --branch poster --editorial-text "DEEP SEA"
  # --editorial-motif "镜潮歌剧院" --no-editorial-text
  ```
- **三大母题分支速览**：
  - `scene`（286 套 3D 白垩光巨构/奇观，如 `k2x_star_atlas_scroll` 星图长卷、`k2x_prism_tide_field` 棱镜潮汐场、`k2x_mirror_tide_opera` 镜潮歌剧院、`k2x_crystal_rain_wall` 晶雨墙）
  - `poster`（15 套平面杂志海报，如 `k2p_future_festival` 未来音节、`k2p_blooming_freq` 绽放频率、`k2p_siren_dossier` 海妖档案、`k2p_halcyon_01` 静日·一）
  - `short`（226 套日常/店铺/风景氛围短母题，如 `k2s_celestial_observatory` 天文台、`k2s_snow_vending` 雪夜贩卖机、`k2s_old_harbour` 旧海港、`k2s_dessert_shop` 甜品店）

---

## 5. QQ 快捷标签进阶语法（兼容老写法）

普通聊天或后台自发画图时，除了直接写 `[DRAW_SELF: 场景]`，还可以在 `|` 前附带轻量参数（含白垩光母题）：
- `[DRAW_SELF: ar=3:4, outfit=maid, preset=balanced | 站在阳光明媚的厨房餐桌旁开心地端着一大碗冒热气的白米饭]`
- `[DRAW_SELF: motif=星图长卷, text=XIAOXI | ]`（直接调用白垩光 3D 巨构母题！）
- `[DRAW_SELF: motif=random, branch=poster, text=XIAOXI | ]`（随机抽一张白垩光平面杂志海报！）
- `[DRAW: ar=16:9, style=anime | 暴雨夜里霓虹倒映的赛博东京拉面小巷，热气腾腾的红色暖帘]`

---

## 6. 画图翻车诊断速查表
| 现象 | 原因 | 立即修正方案 |
|---|---|---|
| 人物不像小汐 / 丢鲸鱼耳 | 没挂角色 LoRA 或画风权重太重 | 确认 `--mode self` + `--char-strength 0.90` + 主体放提示词最开头 |
| 穿日常装却长出女仆围裙 | 触发词或底模惯性带出女仆特征 | 显式 `--outfit casual`，并在提示词里写清上衣/领口/裙子颜色材质 |
| 画面糊、发丝粘连、衣褶平 | 用了 `simple` 调度或 `shift` 偏低 | 切 `--scheduler beta --shift 4.0 --steps 8`（或 `--sampler res_multistep`） |
| 颜色发焦/像油炸/过饱和 | CFG > 1.2 或多 LoRA 总权重太重 | 锁死 `cfg=1.0`，压低画风 LoRA 总和到 `<= 1.2` |
| 招牌文字拼错或重复出现两次 | 没用引号、字太多、或未计数 | 控制 5 字内、放平面对着镜头、写清 `exactly one`（仅有一块） |
| 人物只露半张脸或被切头 | 提示词先写环境或未声明景别 | 开头写清 `半身三分法构图（medium shot）` + 匹配画幅 `3:4` |

---

## 7. MiniMax H3 (33B) 视频与原生立体声引擎（`xiaoxi_video.py`）

云端 G4（48 GB Blackwell 显存）已内置 **MiniMax H3 FL2VA（33B 剪枝 INT8 + Qwen3-VL-32B NVFP4 + 视频/音频双 VAE + 4 步/8 步 Turbo LoRA）**，可一步生成 **1–15 秒高清视频 + 同步原生立体声音频**：

- **文生视频（T2V + 立体声音效）**：
  ```bash
  python "<PROJECT_ROOT>\xiaoxi_video.py" \
    "镜头描述与时间轴分镜... Audio: 海浪拍岸声、海风与轻柔钢琴配乐" \
    --duration 5 --ar 16:9 --turbo 8 --quality std
  ```
- **图生视频（I2V：让任意 Krea 2 插画动起来！）**：
  ```bash
  python "<PROJECT_ROOT>\xiaoxi_video.py" \
    "镜头缓缓推近，少女眨眼微笑，海风吹起渐变蓝长发与裙摆，阳光在水面闪烁。Audio: 轻柔海浪声与风铃声" \
    --first-frame "图片路径.png" --duration 5 --ar 3:4 --turbo 8
  ```
- **首尾帧视频（FLF2V）**：同时传 `--first-frame A.png --last-frame B.png`。
- **一键串联（先 Krea 2 画小汐，再 MiniMax H3 变动画视频）**：
  ```bash
  python "<PROJECT_ROOT>\xiaoxi_video.py" \
    --draw-and-animate --draw-prompt "小汐静态画面描述" "动作运镜 + Audio: 音效描述" --duration 5 --ar 16:9 --turbo 8
  ```
- **档位速查**：`--turbo 4`（4 步极速草稿）/ `--turbo 8`（8 步推荐主力）/ `--turbo 0`（20 步原版旗舰）；`--quality std`（480p 级快出）/ `--quality hd`（720p 级高清）；成品自动保存到 `~/.xiaoxi-memory\videos\`。
