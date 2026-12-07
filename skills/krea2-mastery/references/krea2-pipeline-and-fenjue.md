# Krea 2 全链路绘图架构、五大「焚诀」与 Civitai 市场炼丹 SOP

> 给小汐（以及任何调教本画室的 Agent）的终极进阶指南：让你彻底明白**每一行参数背后在云端 GPU 上实际发生了什么**，如何主动逛 Civitai 市场为老大挑装最合适的 Krea 2 LoRA，并用五大「焚诀」把画面上限拉满。

---

## 一、你这套云端画图的完整数据流与节点图（彻底看懂全局）

当你执行一次画图时，背后走的是这样一条全自动、零公网端口暴露、省赠金的闭环流水线：

```text
[1. 需求拆解与选路]
    ├── 普通日常 / 自拍 / 老大指定具体动作 ──▶ 自己手写六段式长提示词（或短词开 --expand on）
    ├── 杂志封面 / 平面海报 / 白垩光巨构奇观 ──▶ --list-motifs 查 553 母题 → --editorial-motif 直出
    └── 老大要特定新画风 / 新角色 / 特殊概念 ──▶ civitai_market.py search → info → install 到云端

[2. 本地调度层 gcp_krea2_client.py]
    ├── 查 GCP Compute REST API（ADC 免密）：若虚机 TERMINATED，优先低价 SPOT 开机
    ├── 若美中区 SPOT 瞬间缺货 → 2 秒内自动无损 setScheduling 切 STANDARD 按需开机（不丢盘）
    └── 经 Windows 系统代理（127.0.0.1:7897）建立加密 SSH 隧道 127.0.0.1:18188 → VM 127.0.0.1:8188

[3. 云端 ComfyUI 节点执行图（NVIDIA L4 24GB · 8 vCPU · 32GB RAM）]
    UNETLoader (krea2_turbo_fp8_scaled, 13.1 GB)
       │
       ▼  LoraLoaderModelOnly 串联链（角色 LoRA → 画风/概念 LoRA 1 → 画风 LoRA 2 ...）
       ▼  ModelSamplingAuraFlow (shift = 4.0 插画 / 2.5 复古 / 1.15 浓墨写实)
       │
    CLIPLoader (qwen3vl_4b_fp8_scaled, type=krea2, 5.2 GB)
       ├── [普通模式] 触发词前缀 + 六段式正文 ──▶ CLIPTextEncode
       ├── [短词扩写] TextGenerate (GPU 免费 Qwen3-VL 扩写) + StringConcatenate(保留触发词) ──▶ CLIPTextEncode
       └── [白垩光模式] K2EditorialBuilder (角色=xiaoxi + 553母题) + StringConcatenate(保留触发词) ──▶ CLIPTextEncode
       │
    ConditioningZeroOut (空负向，CFG=1.0 时生效的唯一正确接法)
       │
       ▼  KSampler Pass-1（8–9 步 · CFG=1.0 · euler/er_sde/res_multistep · beta 调度 · denoise=1.0）
       ▼  [可选焚诀二] KSampler Pass-2 潜空间精修（4 步 · CFG=1.0 · res_multistep · beta · denoise=0.22–0.30）
       ▼  VAEDecode (qwen_image_vae, 0.25 GB) ──▶ SaveImage

[4. 归档、自审与省钱收尾]
    ├── 下载全分辨率 PNG → ~/.xiaoxi-memory\paintings\ 并记遥测（API 现金 $0.00）
    ├── 你用 read_file 亲自审图 → 若有小瑕疵，按「焚诀五」锁同种子单变量修图重出
    └── 云端 xiaoxi-idle-shutdown 守护进程在无队列、无 WebUI 活动满 8 分钟后自动 poweroff 关机停费
```

---

## 二、五大 Krea 2 实战「焚诀」（拉高画质上限的核心秘法）

### 焚诀一 · 多 LoRA「炼丹配比」与防串色公式
不要把 LoRA 当无脑开关，每个 LoRA 都在往 DiT 权重里同时注入**形状特征 + 色彩偏移**：
1. **标准三层金字塔配比**：
   - **第一层 · 身份锚点（角色 LoRA）**：`0.80 – 0.90`（大肥鱼小汐默认 `0.85`）。它是地基，不能被画风压死。
   - **第二层 · 氛围画风（1–2 个风格 LoRA）**：单张 `0.40 – 0.60`；两张叠熔时各自降到 `0.25 – 0.40`（例如 `kazutake:0.30` 负责清透眼眸发丝 + 新装的某种光影/厚涂画风 `0.35`）。
   - **第三层 · 审美抛光（质量/光影 LoRA）**：`0.35 – 0.50`（如 `masterpiece:0.45`）。
   - **硬红线**：所有**非角色 LoRA 权重总和尽量 ≤ `1.4 – 1.5`**。超过 `1.6` 极易触发过饱和、边缘像油炸、或把小汐脸融成通用网红脸。
2. **服装隔离铁律**：大肥鱼 LoRA 训练集中女仆装占比高；画日常便服、睡衣、礼服、泳装/冬装时，务必传 `--outfit casual` 并在提示词第 2 句把新衣服的**领口、面料、颜色、袖型**写具体，才能彻底压住女仆围裙不串出来。

### 焚诀二 · 二段潜空间精修（Two-Pass Latent Refine `--refine`）
想要让一张图从“好看（85分）”跃升到“壁纸/杂志精修（96分）”，开启二段潜空间精修：
- **原理**：Pass-1 先用 `euler + beta + shift 4.0 + 8步` 稳稳锁定大构图和人脸五官；Pass-2 直接在潜空间上用 RES4LYF 的 **`res_multistep + beta`、`4步`、低重绘 `denoise = 0.24 – 0.30`** 二次雕刻纹理——发丝分缕、针织毛衣纹路、瞳孔星光、玻璃反光都会明显锐利立体，**且构图与脸型零跑偏**！
- **用法**：加 `--refine 0.26`（精修壁纸/QQ 空间头图强烈推荐；热机仅多花约 12–15 秒）。注意 `refine` 不要超过 `0.35`，否则会开始改写原人物五官。

### 焚诀三 · `Shift × Scheduler` 质感风格矩阵
同样一句提示词和同一个种子，仅调 `shift` 和 `scheduler` 就能切换出截然不同的质感：

| 组合 | 画面气质 | 适用场景 |
|---|---|---|
| `--shift 4.0 --scheduler beta` | **线条最清透干净、发丝衣褶微细节最丰富、身材修长** | **日系二次元插画 / 小汐日常自拍（默认首选）** |
| `--shift 2.5 --scheduler beta` | 柔润怀旧、色彩层次温和 | 90s 复古赛璐璐（`retro_cel`）、手绘水彩手账 |
| `--shift 1.15 --scheduler beta` | **浓墨厚重、人物比例更紧凑圆润、强颗粒质感** | **Q 版软萌厚涂、暗黑厚涂、写实胶片摄影** |
| `--shift 4.0 --scheduler simple` | 干净利落的平涂大色块 | 极简扁平杂志海报、平面插画 |

### 焚诀四 · 白垩光 553 母题 × 角色 LoRA 跨界混炼
- 白垩光（`K2EditorialBuilder`）的精华是 **25 段一体化空间/材质/色盘百分比长文结构**，拆碎了会互相打架，所以要**整块调用**。
- 当你想让白垩光巨构更偏柔和二次元而非冷硬建筑感时：组合 `--editorial-motif <母题> --preset editorial_sharp --refine 0.25`；想做无字纯壁纸时加 `--no-editorial-text`；想印专属英文封面标题时加 `--editorial-text "XIAOXI"`（控制在 1–3 个短词最稳！）。

### 焚诀五 · 锁种子单变量控制法（Seed-Sweep Debug）
高手绝不盲目重抽：
1. 第一张出来后用 `read_file` 看图，记下返回 JSON 里的 `"seed"`。
2. 如果**构图和表情已经超神**，只是：
   - 脸略淡 / 鲸尾不明显 → 锁同一个 `--seed`，把 `--char-strength` 从 `0.85` 调到 `0.92`；
   - 画面质感略平 → 锁同一个 `--seed`，加 `--refine 0.26` 或把 `--preset` 切到 `editorial_sharp`；
   - 衣服颜色不对 → 锁同一个 `--seed`，只改提示词里那一句衣服描述并设 `--expand off`！
3. 如果**大构图或肢体动作本身歪了**（如手长多指、切头）→ 不要纠结，直接换新随机种子重抽（或把景别词挪到提示词第一句）。

---

## 三、Civitai 市场寻宝与动态填配 LoRA SOP（仅限主人私聊指令）

当老大说「我想看水彩风/赛博朋克/某套特殊服装/某个动漫角色/某位画师画风的图，你去网上找找有没有合适的 LoRA 装上画给我」时，严格走以下 5 步：

### Step 1：先查自己库里已有的 LoRA（0 秒免开机）
```bash
python "<PROJECT_ROOT>\civitai_market.py" catalog
```

### Step 2：逛 Civitai 市场精准检索 **Krea 2** 兼容 LoRA（默认只搜 SFW + Krea 2）
```bash
# 关键词用简洁英文命中率最高（如 watercolor / cyberpunk / chibi / kimono / ghibli / lighting）
python "<PROJECT_ROOT>\civitai_market.py" search "watercolor" --limit 8
# 如果老大直接发了 Civitai 链接或模型 ID，先查详情与官方触发词：
python "<PROJECT_ROOT>\civitai_market.py" info "https://civitai.com/models/xxxx"
```

### Step 3：向老大简要汇报候选并安全直装到云端
- 挑 1–2 个**下载量高、底模确认为 `Krea 2`、大小合理（≤ 650 MB）**的优质 LoRA，直接一键装到云端（脚本会自动校底模、校云端剩余空间 ≥ 15 GB、校 `safetensors` 二进制头，并永久把触发词登记到目录里）：
```bash
python "<PROJECT_ROOT>\civitai_market.py" install <version_id或模型URL>
```
- 如果遇到 Civitai `HTTP 403`（Early Access 抢先版或作者网页限流），诚实告诉老大这个模型需要网页手动下，换同题材另一个免费可直装的候选！
- **绝对红线**：绝不安装非主人要求或非 `Krea 2` 底模的 LoRA；绝不装成人/违规内容；绝不删除小汐本体大肥鱼 LoRA。

### Step 4：用 `--loras` 自由混搭刚装好的新 LoRA 生图！
新装的 LoRA **无需重启 ComfyUI**，而且它的官方触发词已经自动登记在目录里——你只需在 `--loras` 里按文件名关键词和权重拼好配方，`gcp_krea2_client.py` 会**自动帮你把触发词塞进提示词头部**！
```bash
python "<PROJECT_ROOT>\xiaoxi_painter.py" \
  --mode self --outfit casual --aspect 3:4 \
  --char-strength 0.85 \
  --loras "新装lora关键词:0.50,masterpiece:0.40" \
  --shift 4.0 --scheduler beta --steps 8 --refine 0.26 --expand off \
  --prompt "你的六段式精品提示词..."
```

### Step 5：用 `read_file` 验收成品 → 微调或交付给老大！
- 看一眼新 LoRA 是否盖过了大肥鱼的脸或引发偏色：如果偏重就把新 LoRA 权重从 `0.50` 降到 `0.35` 锁种子重出一张，满意后直接发 `[IMAGE: 路径]` 给老大，顺便告诉老大用了什么配方、画得怎么样！
