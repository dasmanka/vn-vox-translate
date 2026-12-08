"""Translation & OpenAI proxy client for Syndicate Core Hub (`sk-syn-...`) and BYOK endpoints."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import httpx

from vnvox.config import AppSettings, SettingsStore
from vnvox.voice_mapper import compute_glossary_hash

logger = logging.getLogger(__name__)

GLOSSARY_BLOCK_HEADER = "[CONSISTENCY GLOSSARY — STRICTLY USE THESE EXACT NAME TRANSLATIONS]:"
CORE_HUB_VALID_MODELS = {"syn-translate", "syn-fast", "deepseek-chat", "syn-fallback", "gemini-flash"}


class TranslationError(RuntimeError):
    """Raised when an upstream translation or proxy call fails."""

    def __init__(self, message: str, *, status_code: int = 502, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


@dataclass(slots=True)
class TranslationResult:
    """Result of translating a single dialogue line."""

    original_text: str
    translated_text: str
    cached: bool = False
    provider: str = "core_hub"
    model: str = "syn-translate"
    glossary_id: str | None = None
    tokens_charged: int | None = None
    token_balance: int | None = None


@dataclass(slots=True)
class ProxyChatResult:
    """Result of proxying an OpenAI `/v1/chat/completions` request."""

    status_code: int
    data: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)
    source_text: str = ""
    assistant_text: str = ""
    glossary_id_used: str | None = None
    upstream_mode: str = "core_hub"


def inject_glossary_into_messages(
    messages: list[dict[str, Any]],
    entries: dict[str, str],
) -> list[dict[str, Any]]:
    """Inject deterministic glossary consistency rules into system prompt (for BYOK mode)."""
    cloned = [dict(m) for m in messages]
    if not entries:
        return cloned

    lines = [GLOSSARY_BLOCK_HEADER]
    for src, dst in sorted(entries.items(), key=lambda item: item[0]):
        lines.append(f"- {src}: {dst}")
    glossary_block = "\n".join(lines)

    for msg in cloned:
        if str(msg.get("role", "")).lower() == "system":
            existing = str(msg.get("content") or "").strip()
            msg["content"] = f"{existing}\n\n{glossary_block}" if existing else glossary_block
            return cloned

    cloned.insert(0, {"role": "system", "content": glossary_block})
    return cloned


def extract_assistant_text(openai_response: dict[str, Any]) -> str:
    """Safely extract text content from an OpenAI Chat Completions JSON response."""
    choices = openai_response.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"]
            return " ".join(p for p in parts if p).strip()
    text = first.get("text")
    return str(text).strip() if isinstance(text, str) else ""


def extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    """Extract the most recent user message text from OpenAI messages list."""
    for msg in reversed(messages):
        if str(msg.get("role", "")).lower() == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"]
                return " ".join(p for p in parts if p).strip()
    return ""


class TranslatorClient:
    """Context-aware VN translation client & LunaTranslator/XUnity OpenAI proxy."""

    def __init__(
        self,
        settings_store: SettingsStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_local_cache: int = 4096,
    ) -> None:
        self.settings_store = settings_store
        self._transport = transport
        self._max_local_cache = max(64, int(max_local_cache))
        self._local_cache: OrderedDict[str, str] = OrderedDict()

    def _build_client(self, timeout: float = 30.0) -> httpx.AsyncClient:
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=timeout)
        return httpx.AsyncClient(timeout=timeout)

    def _cache_get(self, key: str) -> str | None:
        val = self._local_cache.get(key)
        if val is not None:
            self._local_cache.move_to_end(key)
        return val

    def _cache_put(self, key: str, value: str) -> None:
        self._local_cache[key] = value
        self._local_cache.move_to_end(key)
        while len(self._local_cache) > self._max_local_cache:
            self._local_cache.popitem(last=False)

    def clear_local_cache(self) -> None:
        self._local_cache.clear()

    def _resolve_hub_model(self, requested: str | None, settings: AppSettings) -> str:
        req = (requested or "").strip().lower()
        if req in CORE_HUB_VALID_MODELS:
            return req
        return (settings.hub_model or "syn-translate").strip() or "syn-translate"

    async def translate_line(
        self,
        text: str,
        *,
        speaker: str | None = None,
        source_lang: str | None = None,
        target_lang: str | None = None,
        glossary_id: str | None = None,
        glossary_entries: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> TranslationResult:
        """Translate a single visual novel line via Syndicate Core Hub Proxy or BYOK."""
        clean_src = (text or "").strip()
        if not clean_src:
            return TranslationResult(original_text=text, translated_text=text, cached=True)

        settings = self.settings_store.get()
        mode = settings.translation_mode
        if mode == "disabled":
            return TranslationResult(
                original_text=clean_src,
                translated_text=clean_src,
                cached=True,
                provider="disabled",
                model="passthrough",
            )

        src_lang = (source_lang or settings.source_lang or "auto").strip()
        dst_lang = (target_lang or settings.target_lang or "ru").strip()
        glossary_hash = compute_glossary_hash(glossary_entries or {})
        effective_model = settings.hub_model if mode == "core_hub" else settings.byok_model

        cache_key = hashlib.sha256(
            f"{mode}|{effective_model}|{src_lang}|{dst_lang}|{glossary_id or ''}|{glossary_hash}|{speaker or ''}|{clean_src}".encode(
                "utf-8"
            )
        ).hexdigest()

        cached_text = self._cache_get(cache_key)
        if cached_text is not None:
            return TranslationResult(
                original_text=clean_src,
                translated_text=cached_text,
                cached=True,
                provider=mode,
                model=effective_model,
                glossary_id=glossary_id,
            )

        speaker_hint = f"Speaker: {speaker}. " if speaker else "Speaker: Narrator. "
        system_prompt = (
            f"You are an expert visual novel localization translator. "
            f"Translate the dialogue line from {src_lang} into natural, expressive {dst_lang}. "
            f"{speaker_hint}"
            "Preserve any *action* markers and quotation marks. "
            "Output ONLY the translated line with zero explanations or quotes added around the whole answer."
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": clean_src},
        ]

        proxy_res = await self.proxy_chat_completions(
            payload={
                "model": effective_model,
                "messages": messages,
                "temperature": 0.1,
                "stream": False,
            },
            glossary_id=glossary_id,
            glossary_entries=glossary_entries,
            timeout=timeout,
        )

        translated = proxy_res.assistant_text or clean_src
        self._cache_put(cache_key, translated)

        tokens_charged: int | None = None
        token_balance: int | None = None
        if "x-syndicate-tokens-charged" in proxy_res.headers:
            try:
                tokens_charged = int(proxy_res.headers["x-syndicate-tokens-charged"])
            except ValueError:
                pass
        if "x-syndicate-token-balance" in proxy_res.headers:
            try:
                token_balance = int(proxy_res.headers["x-syndicate-token-balance"])
            except ValueError:
                pass

        return TranslationResult(
            original_text=clean_src,
            translated_text=translated,
            cached=proxy_res.headers.get("x-syndicate-cache", "").upper() == "HIT",
            provider=proxy_res.upstream_mode,
            model=proxy_res.headers.get("x-syndicate-model", effective_model),
            glossary_id=proxy_res.glossary_id_used,
            tokens_charged=tokens_charged,
            token_balance=token_balance,
        )

    async def proxy_chat_completions(
        self,
        payload: dict[str, Any],
        *,
        incoming_headers: dict[str, str] | None = None,
        glossary_id: str | None = None,
        glossary_entries: dict[str, str] | None = None,
        timeout: float = 45.0,
    ) -> ProxyChatResult:
        """Transparently proxy OpenAI `/v1/chat/completions` for LunaTranslator, XUnity, and internal calls."""
        settings = self.settings_store.get()
        mode = settings.translation_mode
        if mode == "disabled":
            raise TranslationError(
                "Translation proxy is disabled in VN-Vox settings. Enable Core Hub or BYOK mode.",
                status_code=503,
            )

        incoming_lower = {k.lower(): v for k, v in (incoming_headers or {}).items()}
        effective_glossary_id = (incoming_lower.get("x-glossary-id") or glossary_id or "").strip() or None

        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise TranslationError("Request must contain a non-empty 'messages' array.", status_code=400)

        source_text = extract_last_user_text(messages)
        out_payload = dict(payload)

        if mode == "core_hub":
            api_key = settings.hub_api_key.strip()
            if not api_key:
                # Allow caller-provided sk-syn-... Authorization header as fallback
                auth_header = incoming_lower.get("authorization", "")
                if auth_header.lower().startswith("bearer sk-syn-"):
                    api_key = auth_header.split(None, 1)[1].strip()
            if not api_key:
                raise TranslationError(
                    "Syndicate Core Hub API key (sk-syn-...) is not configured in VN-Vox Settings.",
                    status_code=401,
                )

            url = f"{settings.hub_api_url.rstrip('/')}/v1/chat/completions"
            out_payload["model"] = self._resolve_hub_model(str(payload.get("model", "")), settings)
            out_payload["stream"] = False  # Core Hub metered proxy requires non-streaming requests

            headers: dict[str, str] = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "X-Cache-Enable": "1",
            }
            if effective_glossary_id:
                headers["X-Glossary-Id"] = effective_glossary_id
            elif glossary_entries:
                # If glossary wasn't synced yet, still inject into system prompt locally so consistency holds
                out_payload["messages"] = inject_glossary_into_messages(messages, glossary_entries)
        else:
            # BYOK OpenAI-compatible mode (OpenAI, DeepSeek direct, OpenRouter, Ollama, LM Studio, etc.)
            base_url = settings.byok_base_url.strip().rstrip("/")
            if not base_url:
                raise TranslationError("BYOK Base URL is not configured.", status_code=400)
            url = f"{base_url}/chat/completions"
            api_key = settings.byok_api_key.strip()
            if not api_key:
                auth_header = incoming_lower.get("authorization", "")
                if auth_header.lower().startswith("bearer "):
                    api_key = auth_header.split(None, 1)[1].strip()

            if settings.byok_model.strip():
                out_payload["model"] = settings.byok_model.strip()
            out_payload["stream"] = False
            if glossary_entries:
                out_payload["messages"] = inject_glossary_into_messages(messages, glossary_entries)

            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

        try:
            async with self._build_client(timeout=timeout) as client:
                resp = await client.post(url, headers=headers, json=out_payload)
        except httpx.TimeoutException as exc:
            raise TranslationError(f"Upstream translation timed out: {exc}", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise TranslationError(f"Upstream translation network error: {exc}", status_code=502) from exc

        try:
            data = resp.json()
        except ValueError:
            data = {"error": {"message": resp.text[:400], "code": "invalid_upstream_json"}}

        if resp.status_code >= 400:
            err_msg = ""
            if isinstance(data, dict):
                err_obj = data.get("error")
                if isinstance(err_obj, dict):
                    err_msg = str(err_obj.get("message") or "")
                elif isinstance(data.get("detail"), str):
                    err_msg = data["detail"]
            raise TranslationError(
                err_msg or f"Upstream returned HTTP {resp.status_code}",
                status_code=resp.status_code,
                payload=data if isinstance(data, dict) else None,
            )

        if not isinstance(data, dict):
            raise TranslationError("Upstream returned unexpected non-object JSON.", status_code=502)

        passthrough_headers: dict[str, str] = {}
        for h_name in (
            "x-syndicate-cache",
            "x-syndicate-tokens-charged",
            "x-syndicate-token-balance",
            "x-syndicate-model",
            "x-syndicate-provider",
        ):
            val = resp.headers.get(h_name)
            if val is not None:
                passthrough_headers[h_name] = val

        return ProxyChatResult(
            status_code=resp.status_code,
            data=data,
            headers=passthrough_headers,
            source_text=source_text,
            assistant_text=extract_assistant_text(data),
            glossary_id_used=effective_glossary_id,
            upstream_mode=mode,
        )

    async def sync_glossary_to_hub(
        self,
        *,
        game_id: str,
        entries: dict[str, str],
        existing_glossary_id: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Upsert a game's consistency glossary on Syndicate Core Hub (`POST /api/v1/glossaries`)."""
        settings = self.settings_store.get()
        api_key = settings.hub_api_key.strip()
        if not api_key:
            raise TranslationError(
                "Syndicate Core Hub API key (sk-syn-...) is required to sync glossaries.",
                status_code=401,
            )

        url = f"{settings.hub_api_url.rstrip('/')}/api/v1/glossaries"
        payload: dict[str, Any] = {
            "name": f"vnvox:{game_id}",
            "entries": entries,
        }
        if existing_glossary_id:
            payload["glossary_id"] = existing_glossary_id

        try:
            async with self._build_client(timeout=timeout) as client:
                resp = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise TranslationError(f"Failed to reach Core Hub glossary endpoint: {exc}", status_code=502) from exc

        if resp.status_code >= 400:
            raise TranslationError(
                f"Core Hub glossary sync failed (HTTP {resp.status_code}): {resp.text[:250]}",
                status_code=resp.status_code,
            )
        return resp.json()

    async def fetch_hub_balance(self, *, timeout: float = 10.0) -> dict[str, Any]:
        """Fetch live token and audio balances from `GET ${HUB_API_URL}/api/v1/me/balance`."""
        settings = self.settings_store.get()
        api_key = settings.hub_api_key.strip()
        if not api_key:
            return {
                "configured": False,
                "token_balance": 0,
                "audio_seconds_balance": 0,
                "audio_minutes_balance": 0.0,
                "error": "No Syndicate API key (sk-syn-...) configured",
            }

        url = f"{settings.hub_api_url.rstrip('/')}/api/v1/me/balance"
        try:
            async with self._build_client(timeout=timeout) as client:
                resp = await client.get(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                )
        except httpx.HTTPError as exc:
            return {
                "configured": True,
                "reachable": False,
                "token_balance": 0,
                "audio_seconds_balance": 0,
                "audio_minutes_balance": 0.0,
                "error": f"Core Hub unreachable: {exc}",
            }

        if resp.status_code >= 400:
            return {
                "configured": True,
                "reachable": True,
                "token_balance": 0,
                "audio_seconds_balance": 0,
                "audio_minutes_balance": 0.0,
                "error": f"Core Hub returned HTTP {resp.status_code}",
            }

        data = resp.json()
        return {
            "configured": True,
            "reachable": True,
            "user_id": data.get("user_id"),
            "token_balance": int(data.get("token_balance") or 0),
            "audio_seconds_balance": int(data.get("audio_seconds_balance") or 0),
            "audio_minutes_balance": float(data.get("audio_minutes_balance") or 0.0),
            "error": None,
        }
