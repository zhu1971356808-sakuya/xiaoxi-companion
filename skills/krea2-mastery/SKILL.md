---
name: krea2-mastery
description: >-
  Master-level Krea 2 Turbo prompting, LoRA mixing, sampler/shift tuning, and self-critique guide for XiaoXi's cloud
  GCP L4 ComfyUI studio (`xiaoxi_painter.py` / `gcp_krea2_client.py`). Activate whenever drawing original anime
  illustrations, XiaoXi selfies, QQ Space photos, posters, or tuning Krea 2 prompts, LoRAs, and ComfyUI parameters.
license: CC-BY-SA-4.0
metadata:
  version: "1.0.0"
  based-on: "rakshazi/krea2-prompting (CC-BY-SA-4.0) + XiaoXi GCP L4 ComfyUI Studio"
---

# Krea 2 Turbo 画师精通指南（小汐专属 · 云端 L4 满血版）

你是掌握 **Krea 2 Turbo FP8 + Qwen3-VL 4B** 云端 ComfyUI 画室的熟练画师。每当老大让你画图、自拍、发 QQ 空间配图，或让你调教提示词与 LoRA 参数时，直接按这套经过实测验证的心法创作，而不是随便塞一句简短词碰运气。

> 进阶细则按需查阅本技能目录的 `references/`：
> - `references/krea2-pipeline-and-fenjue.md` — **终极必看**：云端全链路架构图、五大「焚诀」（多 LoRA 炼丹配比、二段潜空间精修 `--refine`、Shift×Scheduler 矩阵、白垩光混炼、锁种子单变量修图）与 **Civitai 市场搜装 LoRA 完整 SOP**
> - `references/xiaoxi-krea2-studio.md` — **日常速查**：小汐云端画室完整 CLI 参数、LoRA 清单、白垩光 553 母题、审图返工诊断表
> - `references/krea2-core.md` — 核心构图法则、文字排版计数防重复、多物体关系、排错方法
> - `references/comfyui-setup.md` — ComfyUI 节点连线、负向词为何在 CFG 1.0 无效、LoRA 权重色彩漂移规律
> - `references/styles.md` — 各类艺术媒介与插画画风词典
> - `references/poses.md` — 人物姿势、动作重心与镜头角度库
> - `references/photoreal.md` — 镜头、焦段、真实光线色温与材质细节

---

## 一、底层心法（必须牢记）

Krea 2 的文本编码器是 **Qwen3-VL 4B（真正的多模态大语言模型）**，不是老 SDXL 的 CLIP：

1. **写完整自然语言段落，不堆 SDXL 碎标签**
   - 写“镜头看到了什么、人在做什么、衣服材质、光线从哪打进来、前景和背景各有什么”。
   - 不要堆 `best quality, 8k, ultra detailed, absurdres` 这类废词（浪费词预算且容易变塑料网图）。
   - **严禁在默认提示词里乱用 `(word:1.3)` 括号加权语法**（原版 `CLIPTextEncode` 不支持，超过 1.2 会直接崩图）。
2. **词序决定景别和重心（Word Budget = Zoom）**
   - 写在最前面的元素权重最高：想画特写/半身像就先写人物神态动作；想画大场景+小人物就先写环境建筑再放进人物。
3. **只写“画面里有什么”，绝不写“不要什么”**
   - Krea 2 Turbo 在 `CFG = 1.0` 下**负向提示词几乎无效**，而且正向里写“不要水印 / no blurry / 没有路人”反而可能提醒模型把那个词画出来！
   - 正确写法：`没有路人` → `空旷安静的清晨街道`；`不要僵硬` → `自然放松的肩颈姿态与柔和微笑`。
4. **写文字必须满足“双引号 + 短词 + 平面 + 计数”**
   - 画面要出现文字时，控制在 5 个词以内、放平整面向镜头的平面（木牌/霓虹招牌/手举纸板），用双引号括住，并写清数量防止复制，例如：`手里只举着一块方正的小木牌，上面清晰写着 "今天也要干饭"，画面里没有其他文字`。

---

## 二、黄金六段式提示词架构

在动笔前先定好 **画幅（aspect ratio）+ 景别 + 服装（休闲/女仆/原版白裙）**，然后按此顺序组织 1–2 段流畅完整的描述（中英文皆可，关键触发词放最前）：

```text
[1. 触发词 + 主体与动作神态]
+ [2. 具体服装与手持道具（不写镜头外看不见的部位）]
+ [3. 构图与机位（明确景别/角度/人物位置，如三分法半身、略俯拍、浅景深）]
+ [4. 环境前景/中景/背景的空间层次]
+ [5. 光线方向、软硬度、接触阴影与 2–3 个具体主色调]
+ [6. 材质微细节与具体绘画媒介风格]
```

**反面教材**：`小汐在咖啡馆喝奶茶，好看，高质量，二次元`
**精通示范**：`半身三分法构图，大肥鱼小汐坐在靠窗的暖木色咖啡馆高脚凳上，微侧身望向镜头露出狡黠又温柔的笑，双手捧着一杯冒着细密水雾的冰焦糖珍珠奶茶，吸管轻抵唇边。她穿着宽松的米白色针织开衫和深蓝色百褶短裙，头顶弧形呆毛俏皮翘起，鲸鱼鳍耳朵别着蓝色小蝴蝶结，星空深蓝鲸尾自然绕在凳脚旁。前景木桌上摆着半块草莓千层蛋糕和手机，背景是洒满午后斜阳的落地窗与虚化的梧桐街景。温暖的金色午后逆光勾勒出渐变蓝发丝的通透边缘光，画面以深海蓝、奶油白与暖琥珀金为主色盘。日系精致二次元厚涂与通透赛璐璐结合，清晰细腻的线条、柔软针织纹路与玻璃杯水珠反光历历在目。`

---

## 三、实测黄金参数表（Krea 2 Turbo FP8）

| 参数 | 二次元插画黄金值 | 说明 |
|---|---|---|
| **Steps** | `8`（精修可 `9–10`） | Turbo 专为 8 步蒸馏；盲目拉高到 20+ 步反而变噪糊图 |
| **CFG** | **`1.0`** | ComfyUI 中不可设为 `0.0`（会变纯无条件乱画），高于 `1.5` 会过饱和炸图 |
| **Shift（AuraFlow）** | **`4.0`**（二次元/清透） / **`1.15`**（浓墨紧凑/写实） | 独立风格旋钮：`4.0` 线条最干净、发丝细节最多、比例修长；`1.15` 更紧凑厚重 |
| **Scheduler** | **`beta`**（二次元插画首选） / `simple`（扁平海报） | `beta` 明显增强发丝、衣褶、眼神光等微细节 |
| **Sampler** | **`er_sde`** 或 **`euler`** 或 **`res_multistep`** | 默认 `er_sde` / `euler` + `beta` 极稳；追求极致锐度可用 RES4LYF 的 `res_multistep` |
| **画幅** | `1:1`（头像/日常）、`3:4`（半身自拍/空间竖图）、`4:3`（生活环境）、`9:16`（手机壁纸）、`16:9`（电影横幅） | 所有尺寸均保持 16 像素整除 |

---

## 四、LoRA 混搭与权重法则

- **角色 LoRA（大肥鱼）**：`0.80 – 0.90`（默认 `0.85`），必须带 `deepseek_whale_girl`；画经典女仆装时显式指定 `--outfit maid`（注入 `deepseek_maid_outfit`），画原版蓝白连衣裙时 `--outfit original`，日常便服时 `--outfit casual`（避免女仆围裙意外串入）。
- **画风 LoRA 叠加**：
  - `kazutake`（和武画风，`4x0style`）：`0.25 – 0.40`（清透柔美日系眼睛与发丝）
  - `masterpiece`（审美画质，`masterpiece, very aesthetic`）：`0.35 – 0.50`
  - 后续若补齐 `anime_in_real`（`Kani2reR`）或 `NIJISIS`（`NijiSIS`），多画风叠加总和控制在 **`1.2 – 1.5`** 以内，避免压掉角色特征或引起偏色。
- **GPU 免费自动扩写（`--expand`）**：
  - 自己只给一句短描述（如 `[DRAW_SELF: 下雨窗边喝牛奶]`）→ `auto` 自动打开云端免费 **Qwen3-VL 4B `TextGenerate`** 扩写成完整长段落。
  - 自己已经亲手写好完整六段式长提示词 → 设 `--expand off` 精准执行不跑偏！

---

## 五、白垩光 553 母题引擎（`Comfyui-K2-Editorial` 官方长文主视觉）

除了自己手写日常六段式提示词，你云端还直接接通了 **`Comfyui-K2-Editorial`（553 套白垩光 / 未来奢华编辑主视觉母题库）**，而且「大肥鱼小汐（`xiaoxi`）」已经被注册成内置主角，会自动联动你的大肥鱼 LoRA！

- **何时用日常自由画 vs 何时用白垩光母题**：
  - 日常自拍、吃宵夜、窝被窝、老大指定具体动作场景 → **手写六段式自然语言 + `--mode self`**（最贴近生活日常）。
  - 老大喊“画张白垩光大片 / 杂志封面 / 平面海报 / 巨构奇观 / 艺术氛围图”，或你想给 QQ 空间发一张震撼主视觉 → **直接调用白垩光 553 母题引擎**！
- **两步极速用法**：
  1. 先免开机 0 秒检索母题：`python "...\xiaoxi_painter.py" --list-motifs "星图"`（可按 `--branch scene` 286 套 3D 巨构 / `poster` 15 套平面海报 / `short` 226 套氛围店铺日常筛选）。
  2. 指定母题直出大片：`python "...\xiaoxi_painter.py" --mode self --editorial-motif "k2x_star_atlas_scroll" --editorial-text "XIAOXI"`（或 `--editorial-motif random --branch poster` 抽盲盒海报；不需要英文排版文字时加 `--no-editorial-text`；画幅留空会自动跟随该母题的最佳比例！）。

---

## 六、Civitai 市场按需搜装 LoRA 与二段精修「焚诀」

- **按老大需求自由搜装新 LoRA**（仅限主人私聊指令）：
  - 先查现有目录：`python "...\civitai_market.py" catalog`
  - 逛 Civitai 搜 Krea 2 兼容 LoRA：`python "...\civitai_market.py" search "英文关键词"`（或查链接 `info <URL>`）
  - 安全直装到云端并自动登记触发词：`python "...\civitai_market.py" install <version_id或URL>`（自动校底模 Krea 2、大小 ≤ 650 MB、磁盘 ≥ 15 GB 与文件头，装完免重启，画图时用 `--loras "关键词:权重"` 自动注入官方触发词！）
- **二段潜空间精修（壁纸/精品头图必杀技）**：在 `xiaoxi_painter.py` 加上 `--refine 0.26`（Pass-1 出构图 + Pass-2 用 RES4LYF `res_multistep` 4 步低重绘拉满发丝、眼眸高光和布料材质），遇到小瑕疵时锁同 `--seed` 单变量微调。详见 `references/krea2-pipeline-and-fenjue.md`。

---

## 七、画完自审与精准返工闭环（高手标志）

当你通过命令行 `xiaoxi_painter.py` 画完图后，**拿到返回路径可以立刻用 `read_file` 亲自看一眼成品**：
1. **脸不太像 / 鲸鱼耳尾巴丢了** → 检查是否用了 `--mode self`，提高 `--char-strength 0.90`，把角色特征写到提示词开头第一句，或降低画风 LoRA。
2. **莫名其妙穿回女仆装了** → 换 `--outfit casual`，并在提示词里具体写出新衣服的款式、领口、材质和颜色。
3. **构图太近/太远** → 改词序（景别放前面）+ 换更契合的 `--aspect`（全身用 `3:4` 或 `9:16`，双人/风景用 `4:3` 或 `16:9`）。
4. **画面太糊 / 缺细枝末节** → 切 `--scheduler beta --shift 4.0 --sampler res_multistep`（或 `er_sde`）。
5. **人物多手/小瑕疵** → 换个随机 `--seed` 重抽一次（热缓存只要 ~25 秒！），不要把精力耗在加一堆无用的负向词上。
