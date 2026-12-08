# VN-Vox & Translate

**Accessibility, Multi-Voice AI Dubbing & Context Translation Companion for Ren'Py, Unity, RPGM & Indie Visual Novels**

---

## English Overview

**VN-Vox & Translate** is a portable, player-side accessibility and localization companion that brings live multi-voice text-to-speech (TTS) and glossary-consistent context translation to visual novels and narrative indie games.

### Key Features
- **Zero SmartScreen Friction & Cross-Platform**: Ships as a clean portable Python package with 1-click launchers (`start_vnvox.bat` on Windows, `start_vnvox.sh` on Linux / Steam Deck) and a modern dark web dashboard at `http://127.0.0.1:17420`.
- **Non-Destructive 1-Click Ren'Py Bridge (`99_vnvox_bridge.rpy`)**: Compatible with both **Ren'Py 7 (Python 2.7)** and **Ren'Py 8 (Python 3.9+)**. Chains safely with existing `config.say_arguments_callback` handlers, introduces `0.0 ms` delay if VN-Vox is closed, supports optional in-game synchronous translation, and uninstalls cleanly with zero leftover files.
- **Instant Bridge for `LunaTranslator`, `XUnity.AutoTranslator` & `SillyTavern`**: Built-in OpenAI-compatible endpoint at `POST http://127.0.0.1:17420/v1/chat/completions` proxies seamlessly to **Syndicate Core Hub** (`syn-translate` + `X-Glossary-Id`) or any **BYOK** OpenAI-compatible endpoint — with optional automatic local voiceover *(Pro)*.
- **Smart Dialogue Parser**: Strips Ren'Py markup tags (`{color=...}`, `{w=0.5}`, `{fast}`, `{i}`, `[var]`, `{{`) and separates **Narrator**, **Character**, and mixed `*action* "speech"` segments into distinct voices.
- **Multi-Voice Cast Profiles & Consistency Glossary**:
  - **Free**: 1 base local voice for all lines + full Ren'Py / Luna / XUnity translation bridge.
  - **Pro (`VNV-...` Offline Ed25519 License)**: Unlimited unique voices per game (auto-assigned and saved in SQLite), per-character speed/pitch tuning, and automatic TTS voiceover for LunaTranslator / XUnity translations.
  - **Glossary Sync**: Add `Original -> Translation` pairs (e.g. `Kingdom of Aethel -> Королевство Этель`) and sync directly to Syndicate Core Hub (`X-Glossary-Id`).
- **Fast Plugin TTS + `<5 ms` Disk Cache + Instant Interrupt**:
  - Supports **Kokoro-ONNX** (fast local CPU neural TTS), **Piper ONNX**, **Edge-TTS** (works out of the box), **Windows SAPI** (offline fallback), and **Core Hub Cloud TTS**.
  - SHA-256 disk cache (`data/tts_cache/`, automatic 500 MB LRU cleanup) makes dialog rollbacks instant (`<5 ms`).
  - Clicking to the next dialogue line immediately interrupts previous playback with zero voice overlap.

### Quick Start
1. **Windows**: Double-click `start_vnvox.bat` (auto-creates `.venv`, installs dependencies, and opens `http://127.0.0.1:17420`).
2. **Linux / Steam Deck**: Run `chmod +x start_vnvox.sh && ./start_vnvox.sh`.
3. **Connect a Ren'Py game**: Open the **Bridges** tab in the dashboard, paste the path to your game folder, and click **Install Bridge (`99_vnvox_bridge.rpy`)**.

### Connecting `LunaTranslator` / `XUnity.AutoTranslator` (10 seconds)
1. Open your translator's **OpenAI / LLM** provider settings.
2. Set **API Base URL** to: `http://127.0.0.1:17420/v1` (or full endpoint `http://127.0.0.1:17420/v1/chat/completions`).
3. Set **Model** to: `syn-translate` (any model name also works — VN-Vox maps it cleanly).
4. Set **API Key** to any placeholder (e.g. `vnvox-local`) — VN-Vox attaches your Syndicate Core Hub `sk-syn-...` key or BYOK key automatically.
5. Enable **Voice over Luna/XUnity translations** *(Pro)* in the VN-Vox panel to hear every translated line spoken aloud.

### Optional Local Kokoro-ONNX Setup (CPU Neural TTS)
```bash
.venv/Scripts/pip install kokoro-onnx numpy
```
Place `kokoro-v1.0.onnx` and `voices-v1.0.bin` into `data/models/kokoro/`, then select **Kokoro-ONNX** in Settings.

---

## Описание на русском языке

**VN-Vox & Translate** — портативная клиентская утилита доступности, многоголосой нейроозвучки и контекстного перевода для визуальных новелл и инди-игр (Ren'Py, Unity, RPG Maker, интерактивные истории).

### Возможности
- **Запуск в 1 клик без красного экрана Windows SmartScreen**: чистый Python-пакет с лаунчерами `start_vnvox.bat` (Windows) и `start_vnvox.sh` (Linux / Steam Deck). Панель управления открывается в браузере по адресу `http://127.0.0.1:17420`.
- **Неразрушающий мост для Ren'Py (`99_vnvox_bridge.rpy`)**: работает в **Ren'Py 7 (Python 2.7)** и **Ren'Py 8 (Python 3.9+)**, сохраняет существующие коллбэки игры по цепочке, не тормозит игру при выключенном VN-Vox (`0.0 мс`), поддерживает синхронный перевод прямо в окно диалога и удаляется в 1 клик без следов.
- **Мост для `LunaTranslator`, `XUnity.AutoTranslator` и `SillyTavern`**: локальный OpenAI-эндпоинт `http://127.0.0.1:17420/v1/chat/completions` проксирует запросы в **Syndicate Core Hub** (с глоссарием `X-Glossary-Id` и кэшем) либо на ваш **BYOK**-ключ, а в Pro-версии сразу озвучивает перевод локальным голосом.
- **Разделение голосов и очистка тегов**: очищает разметку Ren'Py (`{color=...}`, `{w=0.5}`, `{fast}`, `{i}`, `[var]`), отделяет **Рассказчика** от **Персонажей** и разбивает реплики вида `*вздыхает* "Подожди!"` на разные голоса.
- **Кэш `< 5 мс` и мгновенное прерывание**: повторные реплики и откат диалога воспроизводятся мгновенно с диска (`data/tts_cache/`, LRU до 500 МБ). При клике на следующую реплику предыдущий голос обрывается мгновенно, без наложений.
- **Офлайн-лицензия `VNV-...` (Ed25519)**:
  - **Free**: 1 базовый локальный голос + перевод через BYOK или Core Hub.
  - **Pro**: безлимитная карта уникальных голосов персонажей для каждой игры + озвучка переводов из LunaTranslator / XUnity.

### Запуск автотестов
```bash
pytest -v
```
