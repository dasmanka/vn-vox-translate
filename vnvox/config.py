"""Persistent user settings (`data/settings.json`) and built-in Hub constants."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"

HUB_ED25519_PUBLIC_KEY_B64 = "EO9UmJBAzhTz68U2bBJJHiUak1oZezF9KC0o89mAfx0="
DEFAULT_HUB_API_URL = "https://hub.dasmanka.ru"
HUB_BOT_USERNAME = "dasmanka_tools_bot"

DEFAULT_SERVER_HOST = "127.0.0.1"
DEFAULT_SERVER_PORT = 17420
DEFAULT_MAX_CACHE_MB = 500.0


class AppSettings(BaseModel):
    """User-configurable settings stored in `data/settings.json`."""

    # Offline Pro license (Ed25519 VNV-...)
    license_key: str = ""

    # Syndicate Core Hub Metered Proxy
    hub_api_url: str = DEFAULT_HUB_API_URL
    hub_api_key: str = ""
    hub_bot_username: str = HUB_BOT_USERNAME
    hub_public_key_b64: str = HUB_ED25519_PUBLIC_KEY_B64
    hub_model: str = "syn-translate"

    # Translation engine settings
    translation_mode: Literal["core_hub", "byok", "disabled"] = "core_hub"
    translate_on_hook: bool = False
    byok_base_url: str = "https://api.openai.com/v1"
    byok_api_key: str = ""
    byok_model: str = "gpt-4o-mini"
    source_lang: str = "auto"
    target_lang: str = "ru"

    # TTS & Audio settings
    tts_enabled: bool = True
    tts_provider: Literal["edge", "kokoro", "piper", "sapi", "cloud", "mock"] = "edge"
    tts_default_voice: str = "ru-RU-SvetlanaNeural"
    tts_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    tts_volume: float = Field(default=1.0, ge=0.0, le=1.0)
    max_cache_mb: float = Field(default=DEFAULT_MAX_CACHE_MB, ge=1.0, le=10000.0)

    # LunaTranslator / XUnity bridge voiceover (Pro feature)
    luna_xunity_tts_enabled: bool = False

    # Active game & UI preferences
    active_game_id: str = "default_game"
    last_renpy_game_path: str = ""
    ui_language: Literal["ru", "en"] = "ru"

    @property
    def buy_pro_url(self) -> str:
        return f"https://t.me/{self.hub_bot_username}?start=buy_vnv_pro"

    @property
    def buy_tokens_url(self) -> str:
        return f"https://t.me/{self.hub_bot_username}?start=buy_vnv_3m"

    def sanitized_dict(self) -> dict[str, Any]:
        """Return settings dictionary safe for frontend display (masks secret keys)."""
        data = self.model_dump()
        data["has_hub_api_key"] = bool(self.hub_api_key.strip())
        data["hub_api_key_masked"] = _mask_secret(self.hub_api_key)
        data["has_byok_api_key"] = bool(self.byok_api_key.strip())
        data["byok_api_key_masked"] = _mask_secret(self.byok_api_key)
        data["has_license_key"] = bool(self.license_key.strip())
        data["buy_pro_url"] = self.buy_pro_url
        data["buy_tokens_url"] = self.buy_tokens_url
        # Do not expose full raw secret API keys unnecessarily to browser JS unless edited
        data["hub_api_key"] = ""
        data["byok_api_key"] = ""
        return data


def _mask_secret(secret: str) -> str:
    val = (secret or "").strip()
    if not val:
        return ""
    if len(val) <= 10:
        return val[:3] + "***"
    return f"{val[:7]}...{val[-4:]}"


class SettingsStore:
    """Thread-safe JSON persistence layer for `data/settings.json`."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (DEFAULT_DATA_DIR / "settings.json")
        self._lock = threading.RLock()
        self._settings: AppSettings = self._load_from_disk()

    def _load_from_disk(self) -> AppSettings:
        if not self.path.exists():
            return AppSettings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return AppSettings.model_validate(raw)
        except Exception:
            pass
        return AppSettings()

    def get(self) -> AppSettings:
        with self._lock:
            return self._settings.model_copy(deep=True)

    def save(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            self._settings = settings.model_copy(deep=True)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(self._settings.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, self.path)
            return self._settings.model_copy(deep=True)

    def update(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            current = self._settings.model_dump()
            for key, value in patch.items():
                if key in current and value is not None:
                    # Preserve existing API key if UI submitted empty string unintentionally
                    if key in ("hub_api_key", "byok_api_key") and value == "":
                        continue
                    current[key] = value
            updated = AppSettings.model_validate(current)
            return self.save(updated)
