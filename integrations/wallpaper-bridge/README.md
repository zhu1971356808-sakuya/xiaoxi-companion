# Wallpaper Engine Live Bridge (`integrations/wallpaper-bridge`)

This directory contains our custom bridge module (`src/xiaoxi-bridge.mjs`) and unit test (`tests/xiaoxi-bridge.test.mjs`) that connects the open-source MIT project [`fjdsjd/deepseek-companion-wallpaper`](https://github.com/fjdsjd/deepseek-companion-wallpaper) directly to XiaoXi's Observatory API (`http://127.0.0.1:3018/api/overview`).

Instead of bundling 90 MB of upstream PNG/MP3 assets into this repository, clone the upstream repository separately and drop `src/xiaoxi-bridge.mjs` into its `src/` folder so your interactive Wallpaper Engine desktop reacts in real time to XiaoXi's mood, phase, active conversation, and music/study state.
