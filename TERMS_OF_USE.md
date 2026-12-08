# Terms of Use — VN-Vox & Translate

**Effective Date:** 2026-01-01  
**Product:** VN-Vox & Translate (Player-Side Accessibility, Multi-Voice Speech Synthesis & Context Translation Companion)

## 1. Nature of the Software
VN-Vox & Translate is an independent, player-side desktop accessibility and localization companion utility designed to read aloud dialogue lines and assist with real-time language translation for legally owned indie games, visual novels (Ren'Py, Unity, RPG Maker), and interactive fiction applications.

- The software runs locally on the user's device (`127.0.0.1`).
- The software does **not** bundle, distribute, pirate, or host any third-party game assets, scripts, translations, or copyrighted media.
- The non-destructive Ren'Py bridge (`99_vnvox_bridge.rpy`) only forwards dialogue text rendered on the user's screen to the user's local loopback server and can be cleanly removed in one click.

## 2. Permitted Use & User Responsibility
Users are solely responsible for:
1. Using VN-Vox & Translate only with software and text content they legally own or are authorized to access.
2. Complying with the Terms of Service and End User License Agreements (EULA) of third-party games and any Bring-Your-Own-Key (BYOK) AI providers they configure.
3. Ensuring that any text submitted through optional cloud translation or cloud TTS endpoints complies with applicable local laws and the upstream API provider's acceptable use policy.

## 3. Offline Pro License & Metered Proxy Credits
- **Offline Pro License (`VNV-...`)**: Verified strictly offline on the user's device using Ed25519 digital signatures. Grants local desktop features (unlimited per-character voice profiles per game, automatic LunaTranslator/XUnity voiceover playback).
- **Optional Syndicate Core Hub Proxy Credits**: Prepaid metered packages of LLM tokens or cloud TTS seconds accessed via a personal `sk-syn-...` API key. Users may alternatively run 100% locally (Kokoro-ONNX / Piper / SAPI) or use their own OpenAI-compatible BYOK API endpoint without purchasing proxy credits.

## 4. Privacy
- Game dialogue profiles, character voice mappings, local TTS audio cache (`data/tts_cache/`), and settings (`data/settings.json`) are stored strictly on the user's local machine.
- Text is transmitted over the network **only** when the user explicitly enables an online translation provider (Core Hub Proxy or BYOK) or an online TTS provider (Edge-TTS or Core Hub Cloud TTS).

## 5. Disclaimer of Warranty
The software is provided "as is", without warranty of any kind, express or implied. The authors are not liable for any damages, game save issues, or third-party service interruptions arising from the use of this utility.
