# Desktop Pet Bridge Server (`integrations/desk-pet-server`)

This directory contains our original Node.js desktop-pet bridge server (`server.mjs`) and action-library manager (`shenshen_manager.mjs`) that connect a transparent always-on-top desktop pet window to XiaoXi's live brain, Observatory (`:3018`), and `~/.xiaoxi-memory/pet_sense.json` / `qq_status.json`.

> **Licensing note**: The transparent desktop Electron host UI (`desk-pet-runtime` / Coopanion `cortico-world-desktop-pet` web assets) and third-party character sprite packs are **not** bundled here to respect third-party copyright. Point `config.json -> petRuntimeDir` to your own Electron/WebView transparent window host that speaks the JSON WebSocket/HTTP protocol implemented in `server.mjs`.

## Key Features
- **Bi-directional Live State**: Reads `qq_status.json` + `pet_sense.json` so the pet reflects thinking/chatting/sleeping/eating/outfit changes in real time.
- **Desktop Direct Chat**: Lets you type or paste images directly to the pet, routing straight into XiaoXi's main brain & `dsh-soul` memory.
- **Hot-Swap Wardrobe & Skin Sync**: Pairs with `studio_to_pet_skin.py` in the repository root to convert Selfie Studio 7-category wardrobe outfits into live transparent-background Q-chibi sprite sheets.
- **Action Pack Manager (`shenshen_manager.mjs`)**: Modular download/sync manager for optional action libraries with SHA-256 verification.

## Usage
1. Copy `config.example.json` to `config.json` and adjust `qqBridgeDir`, `memoryHome`, and `petRuntimeDir`.
2. Start with `node server.mjs` (default port `17895`).
