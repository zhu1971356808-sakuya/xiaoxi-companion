# Third-Party Notices & Attributions

This project builds on and integrates with several outstanding open-source projects and community specifications. All bundled third-party code retains its original license.

## 1. Bundled Components

### `dsh-soul` (`./dsh-soul/`)
- **Upstream**: https://github.com/icyaaaww/dsh-soul
- **Copyright**: Copyright (c) 2026 icyaaaww
- **License**: MIT License (full license text preserved in `dsh-soul/LICENSE`)
- **Role**: Local SQLite graph memory, hybrid FTS5 + embedding recall, skeleton compaction, and sleep-time consolidation engine.

### `krea2-mastery` Skill (`./skills/krea2-mastery/`)
- **Based on**: `rakshazi/krea2-prompting` + XiaoXi Cloud ComfyUI Studio workflows
- **License**: CC-BY-SA-4.0 (Creative Commons Attribution-ShareAlike 4.0 International)
- **Role**: Natural-language prompting guide, Shift/Scheduler tuning, and LoRA workflow reference for Krea 2 Turbo FP8 + Qwen3-VL 4B.

### `Three.js` (`./dashboard/vendor/three/`)
- **Upstream**: https://github.com/mrdoob/three.js
- **License**: MIT License
- **Role**: 3D WebGL rendering runtime (`three.module.js`, `GLTFLoader.js`, `OrbitControls.js`, `BufferGeometryUtils.js`) powering the Tidelight World view inside the Observatory.

## 2. Optional External Ecosystem Integrations (Not Bundled)

- **SnowLuma / OneBot 11**: QQ OneBot v11 WebSocket + HTTP bridge protocol layer.
- **deepseek-companion-wallpaper** (MIT): https://github.com/fjdsjd/deepseek-companion-wallpaper — upstream interactive Wallpaper Engine UI; only our custom XiaoXi bridge glue (`integrations/wallpaper-bridge/src/xiaoxi-bridge.mjs`) is included here.
- **Ollama + `bge-m3`**: Local zero-cost multilingual dense embedding model for semantic memory recall, 0-token group attention gate, and meme search.
- **ComfyUI / Krea 2 Turbo / Comfyui-K2-Editorial**: Optional cloud GPU illustration & video workflows (`gcp_krea2/`).
- **Minecraft Fabric / Cobblemon / Numen**: Optional Minecraft 1.21.1 companion integration (`xiaoxi-cobblemon-numen/`).
- **MAA / MaaGakumasu & MuMu Player 12**: Optional Android emulator autonomous gaming backend (`xiaoxi_phone.py`, `xiaoxi_maa_bridge.py`).
- **AstrBot / Coopanion Plugin Registries**: Referenced read-only by `plugin_mirror.py` for local architecture research.
