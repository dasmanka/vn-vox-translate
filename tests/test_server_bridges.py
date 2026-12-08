"""Tests for FastAPI server bridges: Ren'Py `/api/hook`, `/api/translate_sync`, and Luna/XUnity `/v1/chat/completions`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from vnvox.audio_player import AudioPlayer, NullAudioBackend
from vnvox.config import SettingsStore
from vnvox.licensing import generate_keypair, issue_license
from vnvox.server import create_app
from vnvox.translator import TranslatorClient
from vnvox.tts_engine import MockSilentProvider, TTSEngine
from vnvox.voice_mapper import VoiceMapper


def _make_test_env(tmp_path: Path):
    """Create isolated app + captured Core Hub requests + mock TTS provider."""
    kp = generate_keypair()
    store = SettingsStore(path=tmp_path / "settings.json")
    store.update(
        {
            "hub_public_key_b64": kp.public_key_b64,
            "hub_api_url": "http://corehub.local",
            "hub_api_key": "sk-syn-test-key-12345",
            "translation_mode": "core_hub",
            "translate_on_hook": True,
            "tts_enabled": True,
            "tts_provider": "mock",
            "tts_default_voice": "mock_voice_1",
            "active_game_id": "aethel_chronicles",
        }
    )

    captured_requests: list[dict[str, Any]] = []

    def _hub_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured_requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "body": body,
            }
        )

        if request.url.path == "/v1/chat/completions":
            user_msg = ""
            for m in reversed(body.get("messages", [])):
                if m.get("role") == "user":
                    user_msg = str(m.get("content", ""))
                    break
            return httpx.Response(
                status_code=200,
                json={
                    "id": "chatcmpl-test-1",
                    "object": "chat.completion",
                    "model": "deepseek-chat",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": f"*вздыхает* «Перевод: {user_msg}»",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 12, "total_tokens": 37},
                },
                headers={
                    "X-Syndicate-Cache": "MISS",
                    "X-Syndicate-Tokens-Charged": "37",
                    "X-Syndicate-Token-Balance": "2999963",
                    "X-Syndicate-Model": "deepseek-chat",
                },
            )

        if request.url.path == "/api/v1/glossaries":
            return httpx.Response(
                status_code=200,
                json={
                    "glossary_id": "gl_aethel_001",
                    "name": body.get("name"),
                    "entries_count": len(body.get("entries", {})),
                    "entries": body.get("entries", {}),
                    "updated_at": 1700000000,
                },
            )

        if request.url.path == "/api/v1/me/balance":
            return httpx.Response(
                status_code=200,
                json={
                    "user_id": 1,
                    "tg_id": 999,
                    "audio_seconds_balance": 900,
                    "audio_minutes_balance": 15.0,
                    "token_balance": 3000000,
                    "referral_count_month": 0,
                },
            )

        return httpx.Response(status_code=404, json={"error": "not found"})

    transport = httpx.MockTransport(_hub_handler)
    mapper = VoiceMapper(db_path=tmp_path / "vnvox.db")
    translator = TranslatorClient(store, transport=transport)
    mock_tts = MockSilentProvider(duration_ms=40)
    tts_engine = TTSEngine(store, cache_dir=tmp_path / "tts_cache", providers={"mock": mock_tts})
    player = AudioPlayer(backend=NullAudioBackend())

    app = create_app(
        settings_store=store,
        voice_mapper=mapper,
        translator=translator,
        tts_engine=tts_engine,
        audio_player=player,
    )
    return app, kp, store, mapper, mock_tts, captured_requests


@pytest.mark.asyncio
async def test_renpy_hook_cleans_translates_speaks_and_caches(tmp_path: Path) -> None:
    app, _kp, _store, mapper, mock_tts, captured = _make_test_env(tmp_path)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # First verify dashboard serves cleanly
                home = await client.get("/")
                assert home.status_code == 200
                assert "VN-Vox" in home.text

                # First Ren'Py hook call
                resp = await client.post(
                    "/api/hook",
                    json={
                        "game_id": "aethel_chronicles",
                        "speaker": "{color=#38bdf8}Alice{/color}",
                        "text": '{color=#f00}Hello{/color}{w=0.5} *sighs* "Wait!"',
                        "lang": "en",
                    },
                )
                assert resp.status_code == 200
                data = resp.json()
                assert data["ok"] is True
                assert data["speaker"] == "Alice"
                assert data["original_text"] == 'Hello *sighs* "Wait!"'
                assert data["translated_text"] is not None
                assert len(data["segments"]) == 2  # *вздыхает* (narrator) + «Перевод: ...» (character)
                assert data["segments"][0]["role"] == "narrator"
                assert data["segments"][1]["role"] == "character"
                assert mock_tts.call_count == 2
                assert len(captured) == 1

                # Second identical hook call hits local translation cache AND disk WAV cache (0 extra TTS synth!)
                resp2 = await client.post(
                    "/api/hook",
                    json={
                        "game_id": "aethel_chronicles",
                        "speaker": "Alice",
                        "text": '{color=#f00}Hello{/color}{w=0.5} *sighs* "Wait!"',
                        "lang": "en",
                    },
                )
                assert resp2.status_code == 200
                data2 = resp2.json()
                assert all(seg["cache_hit"] is True for seg in data2["segments"])
                assert mock_tts.call_count == 2  # Still 2 -> zero re-synthesis!
                assert len(captured) == 1  # Local translation cache prevented duplicate LLM call
    finally:
        mapper.close()


@pytest.mark.asyncio
async def test_luna_xunity_chat_completions_bridge_glossary_and_pro_tts(tmp_path: Path) -> None:
    app, kp, store, mapper, mock_tts, captured = _make_test_env(tmp_path)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 1. Add glossary entry & verify automatic Core Hub sync returns X-Glossary-Id
                g_resp = await client.put(
                    "/api/games/aethel_chronicles/glossary",
                    json={
                        "source_term": "Kingdom of Aethel",
                        "target_term": "Королевство Этель",
                        "sync_hub": True,
                    },
                )
                assert g_resp.status_code == 200
                assert g_resp.json()["hub_glossary_id"] == "gl_aethel_001"

                # 2. Enable Luna/XUnity auto-TTS while still on Free tier
                store.update({"luna_xunity_tts_enabled": True})

                luna_payload = {
                    "model": "gpt-4o-mini",  # Arbitrary client model name -> mapped to syn-translate
                    "messages": [
                        {"role": "system", "content": "Translate to Russian."},
                        {"role": "user", "content": "Welcome to the Kingdom of Aethel!"},
                    ],
                    "temperature": 0.0,
                }
                bridge_free = await client.post(
                    "/v1/chat/completions",
                    json=luna_payload,
                    headers={"Authorization": "Bearer vnvox-local"},
                )
                assert bridge_free.status_code == 200
                assert bridge_free.headers.get("x-vn-vox-tts") == "pro-required"
                assert bridge_free.headers.get("x-vn-vox-glossary-id") == "gl_aethel_001"
                assert bridge_free.headers.get("x-syndicate-token-balance") == "2999963"
                assert "choices" in bridge_free.json()

                # Verify upstream request sent to Core Hub carried Bearer sk-syn-..., syn-translate, and X-Glossary-Id!
                chat_req = [r for r in captured if r["url"].endswith("/v1/chat/completions")][-1]
                assert chat_req["headers"]["authorization"] == "Bearer sk-syn-test-key-12345"
                assert chat_req["headers"]["x-glossary-id"] == "gl_aethel_001"
                assert chat_req["body"]["model"] == "syn-translate"
                assert chat_req["body"]["stream"] is False
                await app.state.wait_background_tasks()
                assert mock_tts.call_count == 0  # Free tier must NOT synthesize bridge TTS

                # 3. Explicit incoming X-Glossary-Id header takes precedence over default game glossary
                bridge_explicit = await client.post(
                    "/v1/chat/completions",
                    json=luna_payload,
                    headers={"X-Glossary-Id": "gl_custom_override"},
                )
                assert bridge_explicit.status_code == 200
                chat_req2 = [r for r in captured if r["url"].endswith("/v1/chat/completions")][-1]
                assert chat_req2["headers"]["x-glossary-id"] == "gl_custom_override"

                # 4. Activate offline Ed25519 Pro license (`VNV-...`) -> bridge TTS now works!
                pro_key = issue_license(
                    app_id="vnvox",
                    tier="pro",
                    uid="gamer_42",
                    private_key_b64=kp.private_key_b64,
                    exp_ts=0,
                )
                act = await client.post("/api/license/activate", json={"license_key": pro_key})
                assert act.status_code == 200
                assert act.json()["license"]["is_pro"] is True

                bridge_pro = await client.post(
                    "/v1/chat/completions",
                    json=luna_payload,
                    headers={"X-VN-Vox-Speaker": "Captain Elena"},
                )
                assert bridge_pro.status_code == 200
                assert bridge_pro.headers.get("x-vn-vox-tts") == "scheduled"
                await app.state.wait_background_tasks()
                assert mock_tts.call_count >= 1

                # 5. Balance endpoint proxies Core Hub /api/v1/me/balance
                bal = await client.get("/api/balance")
                assert bal.status_code == 200
                assert bal.json()["token_balance"] == 3000000
                assert bal.json()["audio_minutes_balance"] == 15.0
    finally:
        mapper.close()


@pytest.mark.asyncio
async def test_renpy_translate_sync_endpoint(tmp_path: Path) -> None:
    app, _kp, _store, mapper, _mock_tts, captured = _make_test_env(tmp_path)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                resp = await client.post(
                    "/api/translate_sync",
                    json={
                        "game_id": "aethel_chronicles",
                        "speaker": "Rowan",
                        "text": "{i}Follow the lighthouse beam.{/i}",
                        "lang": "en",
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["ok"] is True
                assert body["original_text"] == "Follow the lighthouse beam."
                assert "Follow the lighthouse beam." in body["translated_text"]
                assert len(captured) == 1
                await app.state.wait_background_tasks()
    finally:
        mapper.close()
