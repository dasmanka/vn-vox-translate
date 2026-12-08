"""Local FastAPI server on 127.0.0.1:17420: Ren'Py hook, Luna/XUnity OpenAI bridge, WebSocket feed & UI."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from vnvox import __version__
from vnvox.audio_player import AudioPlayer
from vnvox.config import (
    DEFAULT_SERVER_HOST,
    DEFAULT_SERVER_PORT,
    SettingsStore,
)
from vnvox.injector import InjectorError, get_bridge_status, install_bridge, uninstall_bridge
from vnvox.licensing import LicenseVerificationResult, verify_vnvox_license
from vnvox.text_parser import clean_renpy_text, clean_speaker_name, parse_dialogue
from vnvox.translator import TranslationError, TranslatorClient
from vnvox.tts_engine import TTSEngine, TTSProviderError
from vnvox.voice_mapper import ProRequiredError, VoiceMapper

logger = logging.getLogger(__name__)
UI_DIR = Path(__file__).resolve().parent / "ui"


class HookRequest(BaseModel):
    game_id: str = Field(default="renpy_game", max_length=128)
    speaker: str | None = Field(default=None, max_length=128)
    text: str = Field(..., min_length=1, max_length=8192)
    lang: str = Field(default="default", max_length=32)


class LicenseActivateRequest(BaseModel):
    license_key: str = Field(..., min_length=1, max_length=2048)


class VoiceUpdateRequest(BaseModel):
    display_name: str | None = None
    provider: str | None = None
    voice_id: str = Field(..., min_length=1, max_length=128)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pitch: str = Field(default="+0Hz", max_length=16)


class GlossaryEntryRequest(BaseModel):
    source_term: str = Field(..., min_length=1, max_length=256)
    target_term: str = Field(..., min_length=1, max_length=256)
    sync_hub: bool = True


class PreviewRequest(BaseModel):
    text: str = Field(
        default="Welcome back, traveler. All voice channels are ready.",
        min_length=1,
        max_length=512,
    )
    provider: str | None = None
    voice_id: str | None = None
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pitch: str = Field(default="+0Hz", max_length=16)


class InjectorRequest(BaseModel):
    game_path: str = Field(..., min_length=1, max_length=1024)
    sync_translate: bool = False
    force: bool = False


class ChatCompletionProxyRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = Field(default="syn-translate", min_length=1, max_length=128)
    messages: list[dict[str, Any]] = Field(..., min_length=1)
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    stream: bool = False


class FeedBroadcaster:
    """Manages WebSocket subscribers and an in-memory rolling buffer of live dialogue events."""

    def __init__(self, max_history: int = 80) -> None:
        self._clients: set[WebSocket] = set()
        self._history: deque[dict[str, Any]] = deque(maxlen=max_history)
        self._seq: int = 0

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        await ws.send_json({"type": "history", "items": list(self._history)})

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    def recent_items(self) -> list[dict[str, Any]]:
        return list(self._history)

    async def publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        envelope = {
            "id": self._seq,
            "type": event_type,
            "ts": int(time.time()),
            **payload,
        }
        if event_type == "dialogue":
            self._history.append(envelope)

        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(envelope)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)
        return envelope


def create_app(
    *,
    settings_store: SettingsStore | None = None,
    voice_mapper: VoiceMapper | None = None,
    translator: TranslatorClient | None = None,
    tts_engine: TTSEngine | None = None,
    audio_player: AudioPlayer | None = None,
    server_url: str = f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}",
) -> FastAPI:
    """Create the local VN-Vox & Translate FastAPI application."""
    store = settings_store or SettingsStore()
    mapper = voice_mapper or VoiceMapper()
    trans = translator or TranslatorClient(store)
    tts = tts_engine or TTSEngine(store)
    player = audio_player or AudioPlayer()
    broadcaster = FeedBroadcaster()
    bg_tasks: set[asyncio.Task[Any]] = set()

    def _license_status() -> LicenseVerificationResult:
        cfg = store.get()
        return verify_vnvox_license(cfg.license_key, public_key_b64=cfg.hub_public_key_b64)

    def _spawn_bg(coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)
        return task

    async def _wait_background_tasks(timeout: float = 5.0) -> None:
        pending = [t for t in list(bg_tasks) if not t.done()]
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=timeout)

    async def _speak_text_pipeline(
        *,
        game_id: str,
        speaker: str | None,
        text_for_speech: str,
        play_audio: bool,
    ) -> tuple[list[dict[str, Any]], list[Path]]:
        cfg = store.get()
        lic = _license_status()
        segments = parse_dialogue(speaker, text_for_speech)
        rendered_segments: list[dict[str, Any]] = []
        audio_paths: list[Path] = []

        for seg in segments:
            resolved = mapper.resolve_voice(
                game_id=game_id,
                speaker=seg.speaker,
                role=seg.role,
                provider=cfg.tts_provider,
                is_pro=lic.is_pro,
                default_voice_id=cfg.tts_default_voice,
                default_speed=cfg.tts_speed,
            )
            seg_info: dict[str, Any] = {
                "role": seg.role,
                "speaker": seg.speaker,
                "kind": seg.kind,
                "text": seg.text,
                "voice": resolved.to_dict(),
                "cache_hit": False,
                "elapsed_ms": 0.0,
                "tts_error": None,
            }
            if cfg.tts_enabled and play_audio:
                try:
                    tts_res = await tts.synthesize(
                        seg.text,
                        provider_name=cfg.tts_provider,
                        voice_id=resolved.voice_id,
                        speed=resolved.speed,
                        pitch=resolved.pitch,
                    )
                    seg_info["cache_hit"] = tts_res.cache_hit
                    seg_info["elapsed_ms"] = round(tts_res.elapsed_ms, 2)
                    seg_info["audio_file"] = tts_res.audio_path.name
                    audio_paths.append(tts_res.audio_path)
                except TTSProviderError as exc:
                    seg_info["tts_error"] = str(exc)
            rendered_segments.append(seg_info)

        if audio_paths and cfg.tts_enabled and play_audio:
            await player.interrupt_and_play_sequence(audio_paths, volume=cfg.tts_volume)

        return rendered_segments, audio_paths

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.settings_store = store
        application.state.voice_mapper = mapper
        application.state.translator = trans
        application.state.tts_engine = tts
        application.state.audio_player = player
        application.state.broadcaster = broadcaster
        application.state.server_url = server_url
        application.state.wait_background_tasks = _wait_background_tasks
        try:
            yield
        finally:
            await player.stop()
            await _wait_background_tasks(timeout=2.0)

    app = FastAPI(
        title="VN-Vox & Translate",
        version=__version__,
        description="Player-side Accessibility, Multi-Voice AI Dubbing & Context Translation Companion",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if UI_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_dashboard() -> FileResponse:
        index_path = UI_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="UI dashboard assets missing.")
        return FileResponse(index_path)

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        cfg = store.get()
        lic = _license_status()
        return {
            "status": "ok",
            "version": __version__,
            "tts_provider": cfg.tts_provider,
            "audio_backend": player.backend_name,
            "license": lic.to_status_dict(),
        }

    @app.get("/api/state")
    async def get_state(game_id: str | None = None) -> dict[str, Any]:
        cfg = store.get()
        lic = _license_status()
        active_gid = (game_id or cfg.active_game_id or "default_game").strip() or "default_game"
        mapper.ensure_game(active_gid)
        return {
            "version": __version__,
            "server_url": server_url,
            "settings": cfg.sanitized_dict(),
            "license": lic.to_status_dict(),
            "active_game_id": active_gid,
            "games": mapper.list_games(),
            "characters": mapper.list_game_voices(active_gid),
            "providers": tts.list_providers(),
            "voices_catalog": mapper.list_catalog_voices(cfg.tts_provider),
            "glossary": {
                "game_id": active_gid,
                "hub_glossary_id": mapper.get_hub_glossary_id(active_gid),
                "entries": mapper.get_glossary(active_gid),
            },
            "cache": tts.cache.stats(),
            "feed": broadcaster.recent_items(),
            "audio": {
                "backend": player.backend_name,
                "is_playing": player.is_playing,
            },
        }

    @app.post("/api/settings")
    async def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
        # Allow explicit clearing of API keys if caller passes `clear_hub_api_key` / `clear_byok_api_key`
        clear_hub = bool(patch.pop("clear_hub_api_key", False))
        clear_byok = bool(patch.pop("clear_byok_api_key", False))
        updated = store.update(patch)
        if clear_hub or clear_byok:
            if clear_hub:
                updated.hub_api_key = ""
            if clear_byok:
                updated.byok_api_key = ""
            updated = store.save(updated)
        tts.cache.set_max_cache_mb(updated.max_cache_mb)
        lic = _license_status()
        return {
            "ok": True,
            "settings": updated.sanitized_dict(),
            "license": lic.to_status_dict(),
        }

    @app.post("/api/license/activate")
    async def activate_license(body: LicenseActivateRequest) -> dict[str, Any]:
        cfg = store.get()
        res = verify_vnvox_license(body.license_key, public_key_b64=cfg.hub_public_key_b64)
        if not res.valid:
            raise HTTPException(
                status_code=400,
                detail={"message": res.reason or "Invalid Ed25519 license key.", "reason": res.reason},
            )
        store.update({"license_key": "".join(body.license_key.split()).upper()})
        status = res.to_status_dict()
        await broadcaster.publish("license_updated", {"license": status})
        return {"ok": True, "license": status}

    @app.delete("/api/license")
    async def deactivate_license() -> dict[str, Any]:
        cfg = store.get()
        cfg.license_key = ""
        store.save(cfg)
        status = _license_status().to_status_dict()
        await broadcaster.publish("license_updated", {"license": status})
        return {"ok": True, "license": status}

    @app.get("/api/balance")
    async def get_balance() -> dict[str, Any]:
        bal = await trans.fetch_hub_balance()
        return bal

    # --- Ren'Py Bridge Endpoints ---

    @app.post("/api/hook")
    async def renpy_hook(body: HookRequest) -> dict[str, Any]:
        """Non-blocking Ren'Py dialogue hook: clean, optionally translate, speak & broadcast."""
        cfg = store.get()
        gid = (body.game_id or cfg.active_game_id or "renpy_game").strip() or "renpy_game"
        if gid != cfg.active_game_id:
            store.update({"active_game_id": gid})

        cleaned_speaker = clean_speaker_name(body.speaker)
        cleaned_original = clean_renpy_text(body.text)
        if not cleaned_original:
            return {"ok": True, "skipped": True, "reason": "empty_after_clean"}

        translated_text: str | None = None
        translation_error: str | None = None
        translation_cached = False

        if cfg.translate_on_hook and cfg.translation_mode != "disabled":
            try:
                t_res = await trans.translate_line(
                    cleaned_original,
                    speaker=cleaned_speaker,
                    source_lang=cfg.source_lang,
                    target_lang=cfg.target_lang,
                    glossary_id=mapper.get_hub_glossary_id(gid),
                    glossary_entries=mapper.get_glossary(gid),
                )
                translated_text = t_res.translated_text
                translation_cached = t_res.cached
            except TranslationError as exc:
                translation_error = str(exc)

        speech_text = translated_text or cleaned_original
        segments, _audio_paths = await _speak_text_pipeline(
            game_id=gid,
            speaker=cleaned_speaker,
            text_for_speech=speech_text,
            play_audio=True,
        )

        event = await broadcaster.publish(
            "dialogue",
            {
                "source": "renpy",
                "game_id": gid,
                "speaker": cleaned_speaker,
                "original_text": cleaned_original,
                "translated_text": translated_text,
                "translation_cached": translation_cached,
                "translation_error": translation_error,
                "segments": segments,
                "characters": mapper.list_game_voices(gid),
            },
        )
        return {
            "ok": True,
            "event_id": event["id"],
            "game_id": gid,
            "speaker": cleaned_speaker,
            "original_text": cleaned_original,
            "translated_text": translated_text,
            "translation_error": translation_error,
            "segments": segments,
        }

    @app.post("/api/translate_sync")
    async def renpy_translate_sync(body: HookRequest) -> dict[str, Any]:
        """Synchronous Ren'Py translation hook returning translated dialogue directly to the game."""
        cfg = store.get()
        gid = (body.game_id or cfg.active_game_id or "renpy_game").strip() or "renpy_game"
        if gid != cfg.active_game_id:
            store.update({"active_game_id": gid})

        cleaned_speaker = clean_speaker_name(body.speaker)
        cleaned_original = clean_renpy_text(body.text)
        if not cleaned_original:
            return {"ok": True, "original_text": body.text, "translated_text": body.text, "cached": True}

        translated_text = cleaned_original
        cached = False
        translation_error: str | None = None

        if cfg.translation_mode != "disabled":
            try:
                t_res = await trans.translate_line(
                    cleaned_original,
                    speaker=cleaned_speaker,
                    source_lang=cfg.source_lang,
                    target_lang=cfg.target_lang,
                    glossary_id=mapper.get_hub_glossary_id(gid),
                    glossary_entries=mapper.get_glossary(gid),
                    timeout=2.2,
                )
                translated_text = t_res.translated_text
                cached = t_res.cached
            except TranslationError as exc:
                translation_error = str(exc)

        async def _speak_and_emit() -> None:
            segments, _ = await _speak_text_pipeline(
                game_id=gid,
                speaker=cleaned_speaker,
                text_for_speech=translated_text,
                play_audio=True,
            )
            await broadcaster.publish(
                "dialogue",
                {
                    "source": "renpy_sync",
                    "game_id": gid,
                    "speaker": cleaned_speaker,
                    "original_text": cleaned_original,
                    "translated_text": translated_text,
                    "translation_cached": cached,
                    "translation_error": translation_error,
                    "segments": segments,
                    "characters": mapper.list_game_voices(gid),
                },
            )

        _spawn_bg(_speak_and_emit())

        return {
            "ok": True,
            "game_id": gid,
            "speaker": cleaned_speaker,
            "original_text": cleaned_original,
            "translated_text": translated_text,
            "cached": cached,
            "translation_error": translation_error,
        }

    # --- OpenAI-Compatible Bridge for LunaTranslator, XUnity.AutoTranslator & SillyTavern ---

    @app.get("/v1/models")
    async def list_openai_models() -> dict[str, Any]:
        now = int(time.time())
        return {
            "object": "list",
            "data": [
                {"id": "syn-translate", "object": "model", "created": now, "owned_by": "vn-vox-bridge"},
                {"id": "syn-fast", "object": "model", "created": now, "owned_by": "vn-vox-bridge"},
                {"id": "deepseek-chat", "object": "model", "created": now, "owned_by": "vn-vox-bridge"},
            ],
        }

    @app.post("/v1/chat/completions")
    async def openai_bridge_chat_completions(
        body: ChatCompletionProxyRequest,
        request: Request,
    ) -> JSONResponse:
        """Transparent OpenAI bridge for LunaTranslator, XUnity.AutoTranslator, and SillyTavern."""
        cfg = store.get()
        lic = _license_status()
        gid = (request.headers.get("x-vnvox-game-id") or cfg.active_game_id or "default_game").strip()
        speaker_hdr = request.headers.get("x-vnvox-speaker")
        active_glossary_id = mapper.get_hub_glossary_id(gid)
        active_glossary_entries = mapper.get_glossary(gid)

        try:
            proxy_res = await trans.proxy_chat_completions(
                body.model_dump(exclude_none=True),
                incoming_headers=dict(request.headers),
                glossary_id=active_glossary_id,
                glossary_entries=active_glossary_entries,
            )
        except TranslationError as exc:
            err_body = exc.payload or {
                "error": {
                    "message": str(exc),
                    "type": "vnvox_proxy_error",
                    "code": "proxy_error",
                }
            }
            return JSONResponse(status_code=exc.status_code, content=err_body)

        should_speak = bool(cfg.luna_xunity_tts_enabled and lic.is_pro and proxy_res.assistant_text)
        tts_header = "scheduled" if should_speak else (
            "pro-required" if (cfg.luna_xunity_tts_enabled and not lic.is_pro) else "disabled"
        )

        async def _post_bridge_tasks() -> None:
            segments: list[dict[str, Any]] = []
            if proxy_res.assistant_text:
                segments, _ = await _speak_text_pipeline(
                    game_id=gid,
                    speaker=clean_speaker_name(speaker_hdr),
                    text_for_speech=proxy_res.assistant_text,
                    play_audio=should_speak,
                )
            await broadcaster.publish(
                "dialogue",
                {
                    "source": "luna_xunity_bridge",
                    "game_id": gid,
                    "speaker": clean_speaker_name(speaker_hdr),
                    "original_text": clean_renpy_text(proxy_res.source_text),
                    "translated_text": proxy_res.assistant_text,
                    "glossary_id": proxy_res.glossary_id_used,
                    "tts_mode": tts_header,
                    "segments": segments,
                    "characters": mapper.list_game_voices(gid),
                },
            )

        _spawn_bg(_post_bridge_tasks())

        out_headers = dict(proxy_res.headers)
        out_headers["X-VN-Vox-TTS"] = tts_header
        if proxy_res.glossary_id_used:
            out_headers["X-VN-Vox-Glossary-Id"] = proxy_res.glossary_id_used

        return JSONResponse(
            status_code=proxy_res.status_code,
            content=proxy_res.data,
            headers=out_headers,
        )

    # --- Voices, Games & Audio Control Endpoints ---

    @app.get("/api/games")
    async def list_games() -> dict[str, Any]:
        return {"games": mapper.list_games(), "active_game_id": store.get().active_game_id}

    @app.get("/api/games/{game_id}/voices")
    async def get_game_voices(game_id: str) -> dict[str, Any]:
        cfg = store.get()
        return {
            "game_id": game_id,
            "provider": cfg.tts_provider,
            "characters": mapper.list_game_voices(game_id),
            "catalog": mapper.list_catalog_voices(cfg.tts_provider),
            "is_pro": _license_status().is_pro,
        }

    @app.put("/api/games/{game_id}/voices/{speaker_key}")
    async def update_character_voice(game_id: str, speaker_key: str, body: VoiceUpdateRequest) -> dict[str, Any]:
        cfg = store.get()
        lic = _license_status()
        provider = (body.provider or cfg.tts_provider).strip()
        try:
            updated = mapper.set_character_voice(
                game_id=game_id,
                speaker_key=speaker_key,
                display_name=body.display_name,
                provider=provider,
                voice_id=body.voice_id,
                speed=body.speed,
                pitch=body.pitch,
                is_pro=lic.is_pro,
            )
        except ProRequiredError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "pro_required", "message": str(exc), "buy_pro_url": cfg.buy_pro_url},
            ) from exc
        return {"ok": True, "voice": updated.to_dict(), "characters": mapper.list_game_voices(game_id)}

    @app.post("/api/tts/preview")
    async def preview_voice(body: PreviewRequest) -> dict[str, Any]:
        cfg = store.get()
        provider = (body.provider or cfg.tts_provider).strip()
        voice_id = (body.voice_id or cfg.tts_default_voice).strip()
        try:
            res = await tts.synthesize(
                body.text,
                provider_name=provider,
                voice_id=voice_id,
                speed=body.speed,
                pitch=body.pitch,
            )
        except TTSProviderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await player.interrupt_and_play(res.audio_path, volume=cfg.tts_volume)
        return {"ok": True, "result": res.to_dict()}

    @app.post("/api/audio/stop")
    async def stop_audio() -> dict[str, Any]:
        await player.stop()
        return {"ok": True, "is_playing": player.is_playing}

    @app.post("/api/cache/clear")
    async def clear_tts_cache() -> dict[str, Any]:
        removed = tts.cache.clear()
        trans.clear_local_cache()
        return {"ok": True, "removed_files": removed, "cache": tts.cache.stats()}

    # --- Glossary Endpoints ---

    @app.get("/api/games/{game_id}/glossary")
    async def get_game_glossary(game_id: str) -> dict[str, Any]:
        return {
            "game_id": game_id,
            "hub_glossary_id": mapper.get_hub_glossary_id(game_id),
            "entries": mapper.get_glossary(game_id),
        }

    @app.put("/api/games/{game_id}/glossary")
    async def upsert_game_glossary(game_id: str, body: GlossaryEntryRequest) -> dict[str, Any]:
        try:
            entries = mapper.upsert_glossary_entry(game_id, body.source_term, body.target_term)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        hub_glossary_id = mapper.get_hub_glossary_id(game_id)
        sync_error: str | None = None
        if body.sync_hub and store.get().hub_api_key.strip():
            try:
                synced = await trans.sync_glossary_to_hub(
                    game_id=game_id,
                    entries=entries,
                    existing_glossary_id=hub_glossary_id,
                )
                hub_glossary_id = str(synced.get("glossary_id") or hub_glossary_id or "")
                if hub_glossary_id:
                    mapper.set_hub_glossary_id(game_id, hub_glossary_id)
            except TranslationError as exc:
                sync_error = str(exc)

        return {
            "ok": True,
            "game_id": game_id,
            "hub_glossary_id": hub_glossary_id or None,
            "entries": entries,
            "sync_error": sync_error,
        }

    @app.delete("/api/games/{game_id}/glossary/{source_term:path}")
    async def delete_game_glossary(game_id: str, source_term: str) -> dict[str, Any]:
        entries = mapper.delete_glossary_entry(game_id, source_term)
        hub_glossary_id = mapper.get_hub_glossary_id(game_id)
        sync_error: str | None = None
        if store.get().hub_api_key.strip() and hub_glossary_id:
            try:
                await trans.sync_glossary_to_hub(
                    game_id=game_id,
                    entries=entries,
                    existing_glossary_id=hub_glossary_id,
                )
            except TranslationError as exc:
                sync_error = str(exc)
        return {
            "ok": True,
            "game_id": game_id,
            "hub_glossary_id": hub_glossary_id,
            "entries": entries,
            "sync_error": sync_error,
        }

    @app.post("/api/games/{game_id}/glossary/sync")
    async def sync_game_glossary(game_id: str) -> dict[str, Any]:
        entries = mapper.get_glossary(game_id)
        existing_id = mapper.get_hub_glossary_id(game_id)
        try:
            synced = await trans.sync_glossary_to_hub(
                game_id=game_id,
                entries=entries,
                existing_glossary_id=existing_id,
            )
        except TranslationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        new_id = str(synced.get("glossary_id") or "")
        if new_id:
            mapper.set_hub_glossary_id(game_id, new_id)
        return {
            "ok": True,
            "game_id": game_id,
            "hub_glossary_id": new_id or existing_id,
            "entries_count": len(entries),
            "entries": entries,
        }

    # --- 1-Click Ren'Py Bridge Injector Endpoints ---

    @app.post("/api/injector/status")
    async def injector_status(body: InjectorRequest) -> dict[str, Any]:
        try:
            st = get_bridge_status(body.game_path)
        except InjectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "bridge": st.to_dict()}

    @app.post("/api/injector/install")
    async def injector_install(body: InjectorRequest) -> dict[str, Any]:
        try:
            st = install_bridge(
                body.game_path,
                server_url=server_url,
                sync_translate=body.sync_translate,
                force=body.force,
            )
        except InjectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.update({"last_renpy_game_path": str(st.game_root)})
        mapper.ensure_game(st.game_root.name, title=st.game_root.name, game_path=str(st.game_root))
        return {"ok": True, "bridge": st.to_dict()}

    @app.post("/api/injector/uninstall")
    async def injector_uninstall(body: InjectorRequest) -> dict[str, Any]:
        try:
            st = uninstall_bridge(body.game_path, force=body.force)
        except InjectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "bridge": st.to_dict()}

    # --- WebSocket Live Feed ---

    @app.websocket("/ws/feed")
    async def ws_live_feed(ws: WebSocket) -> None:
        await broadcaster.connect(ws)
        try:
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_json({"type": "pong", "ts": int(time.time())})
        except WebSocketDisconnect:
            broadcaster.disconnect(ws)
        except Exception:
            broadcaster.disconnect(ws)

    return app


app = create_app()
