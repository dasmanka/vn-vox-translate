"""SQLite game profiles, Free vs Pro multi-voice assignment, and consistency glossaries."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vnvox.config import DEFAULT_DATA_DIR

NARRATOR_SPEAKER_KEY = "__narrator__"


class ProRequiredError(PermissionError):
    """Raised when a Free user attempts a Pro-only multi-voice operation."""


@dataclass(frozen=True, slots=True)
class VoiceChoice:
    """Metadata describing an available voice in a TTS provider catalog."""

    voice_id: str
    label: str
    language: str
    gender: str
    provider: str

    def to_dict(self) -> dict[str, str]:
        return {
            "voice_id": self.voice_id,
            "label": self.label,
            "language": self.language,
            "gender": self.gender,
            "provider": self.provider,
        }


@dataclass(frozen=True, slots=True)
class ResolvedVoice:
    """Concrete TTS voice parameters resolved for a character or narrator."""

    game_id: str
    speaker_key: str
    display_name: str
    role: str
    provider: str
    voice_id: str
    speed: float = 1.0
    pitch: str = "+0Hz"
    is_free_limited: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "game_id": self.game_id,
            "speaker_key": self.speaker_key,
            "display_name": self.display_name,
            "role": self.role,
            "provider": self.provider,
            "voice_id": self.voice_id,
            "speed": self.speed,
            "pitch": self.pitch,
            "is_free_limited": self.is_free_limited,
        }


VOICE_CATALOG: dict[str, list[VoiceChoice]] = {
    "edge": [
        VoiceChoice("ru-RU-SvetlanaNeural", "Svetlana (RU Female)", "ru", "female", "edge"),
        VoiceChoice("ru-RU-DmitryNeural", "Dmitry (RU Male / Narrator)", "ru", "male", "edge"),
        VoiceChoice("en-US-AriaNeural", "Aria (EN-US Female)", "en", "female", "edge"),
        VoiceChoice("en-US-GuyNeural", "Guy (EN-US Male)", "en", "male", "edge"),
        VoiceChoice("en-US-JennyNeural", "Jenny (EN-US Female)", "en", "female", "edge"),
        VoiceChoice("en-US-AndrewNeural", "Andrew (EN-US Male)", "en", "male", "edge"),
        VoiceChoice("en-GB-SoniaNeural", "Sonia (EN-GB Female)", "en", "female", "edge"),
        VoiceChoice("en-GB-RyanNeural", "Ryan (EN-GB Male)", "en", "male", "edge"),
        VoiceChoice("ja-JP-NanamiNeural", "Nanami (JA Female)", "ja", "female", "edge"),
        VoiceChoice("ja-JP-KeitaNeural", "Keita (JA Male)", "ja", "male", "edge"),
        VoiceChoice("en-US-AvaNeural", "Ava (EN-US Female)", "en", "female", "edge"),
        VoiceChoice("en-AU-NatashaNeural", "Natasha (EN-AU Female)", "en", "female", "edge"),
    ],
    "kokoro": [
        VoiceChoice("af_bella", "Bella (EN-US Female)", "en", "female", "kokoro"),
        VoiceChoice("am_adam", "Adam (EN-US Male / Narrator)", "en", "male", "kokoro"),
        VoiceChoice("af_sarah", "Sarah (EN-US Female)", "en", "female", "kokoro"),
        VoiceChoice("af_nicole", "Nicole (EN-US Female)", "en", "female", "kokoro"),
        VoiceChoice("af_sky", "Sky (EN-US Female)", "en", "female", "kokoro"),
        VoiceChoice("am_michael", "Michael (EN-US Male)", "en", "male", "kokoro"),
        VoiceChoice("bf_emma", "Emma (EN-GB Female)", "en", "female", "kokoro"),
        VoiceChoice("bf_isabella", "Isabella (EN-GB Female)", "en", "female", "kokoro"),
        VoiceChoice("bm_george", "George (EN-GB Male)", "en", "male", "kokoro"),
        VoiceChoice("bm_lewis", "Lewis (EN-GB Male)", "en", "male", "kokoro"),
        VoiceChoice("jf_alpha", "Alpha (JA Female)", "ja", "female", "kokoro"),
        VoiceChoice("jm_kumo", "Kumo (JA Male)", "ja", "male", "kokoro"),
    ],
    "piper": [
        VoiceChoice("ru_RU-irina-medium", "Irina (RU Female ONNX)", "ru", "female", "piper"),
        VoiceChoice("ru_RU-denis-medium", "Denis (RU Male ONNX)", "ru", "male", "piper"),
        VoiceChoice("en_US-lessac-medium", "Lessac (EN-US Female ONNX)", "en", "female", "piper"),
        VoiceChoice("en_US-ryan-medium", "Ryan (EN-US Male ONNX)", "en", "male", "piper"),
        VoiceChoice("en_GB-alba-medium", "Alba (EN-GB Female ONNX)", "en", "female", "piper"),
    ],
    "sapi": [
        VoiceChoice("default", "Windows Default Voice", "auto", "neutral", "sapi"),
    ],
    "cloud": [
        VoiceChoice("nova", "Nova (Cloud Warm Female)", "multi", "female", "cloud"),
        VoiceChoice("onyx", "Onyx (Cloud Deep Narrator)", "multi", "male", "cloud"),
        VoiceChoice("alloy", "Alloy (Cloud Balanced)", "multi", "neutral", "cloud"),
        VoiceChoice("shimmer", "Shimmer (Cloud Expressive)", "multi", "female", "cloud"),
        VoiceChoice("echo", "Echo (Cloud Male)", "multi", "male", "cloud"),
        VoiceChoice("fable", "Fable (Cloud Storyteller)", "multi", "neutral", "cloud"),
    ],
    "mock": [
        VoiceChoice("mock_narrator", "Mock Narrator", "en", "neutral", "mock"),
        VoiceChoice("mock_voice_1", "Mock Voice 1", "en", "female", "mock"),
        VoiceChoice("mock_voice_2", "Mock Voice 2", "en", "male", "mock"),
        VoiceChoice("mock_voice_3", "Mock Voice 3", "en", "female", "mock"),
        VoiceChoice("mock_voice_4", "Mock Voice 4", "en", "male", "mock"),
        VoiceChoice("mock_voice_5", "Mock Voice 5", "en", "female", "mock"),
    ],
}

DEFAULT_NARRATOR_VOICE: dict[str, str] = {
    "edge": "ru-RU-DmitryNeural",
    "kokoro": "am_adam",
    "piper": "ru_RU-denis-medium",
    "sapi": "default",
    "cloud": "onyx",
    "mock": "mock_narrator",
}

DEFAULT_FREE_BASE_VOICE: dict[str, str] = {
    "edge": "ru-RU-SvetlanaNeural",
    "kokoro": "af_bella",
    "piper": "ru_RU-irina-medium",
    "sapi": "default",
    "cloud": "alloy",
    "mock": "mock_voice_1",
}


def normalize_speaker_key(speaker: str | None, role: str = "character") -> tuple[str, str]:
    """Return `(speaker_key, display_name)` normalized for SQLite storage."""
    if role == "narrator" or not speaker or not speaker.strip():
        return NARRATOR_SPEAKER_KEY, "Narrator"
    display = speaker.strip()
    return display.lower(), display


def compute_glossary_hash(entries: dict[str, str]) -> str:
    """Compute a deterministic SHA-256 short digest for a glossary mapping."""
    if not entries:
        return ""
    canonical = json.dumps(
        {str(k).strip(): str(v).strip() for k, v in sorted(entries.items()) if str(k).strip()},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class VoiceMapper:
    """SQLite-backed per-game character voice mapper and glossary store."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (DEFAULT_DATA_DIR / "vnvox.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS games (
                    game_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    game_path TEXT DEFAULT '',
                    hub_glossary_id TEXT DEFAULT '',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS character_voices (
                    game_id TEXT NOT NULL,
                    speaker_key TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    voice_id TEXT NOT NULL,
                    speed REAL NOT NULL DEFAULT 1.0,
                    pitch TEXT NOT NULL DEFAULT '+0Hz',
                    is_pro_assigned INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (game_id, speaker_key)
                );

                CREATE TABLE IF NOT EXISTS glossary_entries (
                    game_id TEXT NOT NULL,
                    source_term TEXT NOT NULL,
                    target_term TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (game_id, source_term)
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def list_catalog_voices(provider: str) -> list[dict[str, str]]:
        voices = VOICE_CATALOG.get(provider, VOICE_CATALOG["edge"])
        return [v.to_dict() for v in voices]

    def ensure_game(self, game_id: str, *, title: str | None = None, game_path: str | None = None) -> dict[str, Any]:
        gid = (game_id or "default_game").strip() or "default_game"
        now = int(time.time())
        with self._lock:
            row = self._conn.execute("SELECT * FROM games WHERE game_id = ?", (gid,)).fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO games (game_id, title, game_path, hub_glossary_id, created_at, updated_at)
                    VALUES (?, ?, ?, '', ?, ?)
                    """,
                    (gid, (title or gid).strip(), (game_path or "").strip(), now, now),
                )
                self._conn.commit()
            elif title or game_path:
                self._conn.execute(
                    """
                    UPDATE games
                    SET title = COALESCE(NULLIF(?, ''), title),
                        game_path = COALESCE(NULLIF(?, ''), game_path),
                        updated_at = ?
                    WHERE game_id = ?
                    """,
                    ((title or "").strip(), (game_path or "").strip(), now, gid),
                )
                self._conn.commit()
            row = self._conn.execute("SELECT * FROM games WHERE game_id = ?", (gid,)).fetchone()
            return dict(row)

    def list_games(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM games ORDER BY updated_at DESC, game_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def _pick_free_voice_id(self, provider: str, preferred_default: str | None = None) -> str:
        catalog_ids = [v.voice_id for v in VOICE_CATALOG.get(provider, [])]
        if preferred_default and (not catalog_ids or preferred_default in catalog_ids):
            return preferred_default
        return DEFAULT_FREE_BASE_VOICE.get(provider, catalog_ids[0] if catalog_ids else "default")

    def _pick_next_pro_voice_id(self, game_id: str, provider: str, role: str) -> str:
        catalog = VOICE_CATALOG.get(provider, VOICE_CATALOG["edge"])
        narrator_default = DEFAULT_NARRATOR_VOICE.get(provider, catalog[0].voice_id)

        if role == "narrator":
            return narrator_default

        # Collect voices already assigned to Pro characters for this game & provider
        rows = self._conn.execute(
            """
            SELECT voice_id FROM character_voices
            WHERE game_id = ? AND provider = ? AND is_pro_assigned = 1
            """,
            (game_id, provider),
        ).fetchall()
        used = {r["voice_id"] for r in rows}

        # Prefer voices other than the narrator's voice first
        character_pool = [v.voice_id for v in catalog if v.voice_id != narrator_default]
        if not character_pool:
            character_pool = [v.voice_id for v in catalog]

        for vid in character_pool:
            if vid not in used:
                return vid

        # Deterministic round-robin when cast exceeds pool size
        count = len(rows)
        return character_pool[count % len(character_pool)]

    def resolve_voice(
        self,
        *,
        game_id: str,
        speaker: str | None,
        role: str,
        provider: str,
        is_pro: bool,
        default_voice_id: str | None = None,
        default_speed: float = 1.0,
    ) -> ResolvedVoice:
        """Resolve (and persist) the voice for a narrator/character segment.

        - Free tier (`is_pro=False`): ALWAYS uses 1 base local voice for Narrator + all characters,
          while still recording cast members so upgrading to Pro keeps the game's character list.
        - Pro tier (`is_pro=True`): Unlimited unique voices per game, auto-assigned from the
          provider pool and persisted permanently in SQLite.
        """
        gid = (game_id or "default_game").strip() or "default_game"
        speaker_key, display_name = normalize_speaker_key(speaker, role)
        now = int(time.time())

        with self._lock:
            self.ensure_game(gid)
            existing = self._conn.execute(
                "SELECT * FROM character_voices WHERE game_id = ? AND speaker_key = ?",
                (gid, speaker_key),
            ).fetchone()

            if not is_pro:
                free_voice = self._pick_free_voice_id(provider, default_voice_id)
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO character_voices
                            (game_id, speaker_key, display_name, role, provider, voice_id, speed, pitch, is_pro_assigned, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, '+0Hz', 0, ?)
                        """,
                        (gid, speaker_key, display_name, role, provider, free_voice, float(default_speed), now),
                    )
                    self._conn.commit()
                return ResolvedVoice(
                    game_id=gid,
                    speaker_key=speaker_key,
                    display_name=display_name,
                    role=role,
                    provider=provider,
                    voice_id=free_voice,
                    speed=float(default_speed),
                    pitch="+0Hz",
                    is_free_limited=True,
                )

            # Pro tier: honor existing Pro voice if matching active provider; else auto-assign unique voice
            catalog_ids = {v.voice_id for v in VOICE_CATALOG.get(provider, [])}
            if existing is not None and existing["provider"] == provider and int(existing["is_pro_assigned"]) == 1:
                voice_id = existing["voice_id"]
                if catalog_ids and voice_id not in catalog_ids:
                    voice_id = self._pick_next_pro_voice_id(gid, provider, role)
                    self._conn.execute(
                        """
                        UPDATE character_voices
                        SET voice_id = ?, updated_at = ?
                        WHERE game_id = ? AND speaker_key = ?
                        """,
                        (voice_id, now, gid, speaker_key),
                    )
                    self._conn.commit()
                return ResolvedVoice(
                    game_id=gid,
                    speaker_key=speaker_key,
                    display_name=existing["display_name"],
                    role=existing["role"],
                    provider=provider,
                    voice_id=voice_id,
                    speed=float(existing["speed"]),
                    pitch=str(existing["pitch"]),
                    is_free_limited=False,
                )

            chosen_voice = self._pick_next_pro_voice_id(gid, provider, role)
            speed_val = float(existing["speed"]) if existing is not None else float(default_speed)
            pitch_val = str(existing["pitch"]) if existing is not None else "+0Hz"

            self._conn.execute(
                """
                INSERT INTO character_voices
                    (game_id, speaker_key, display_name, role, provider, voice_id, speed, pitch, is_pro_assigned, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(game_id, speaker_key) DO UPDATE SET
                    display_name = excluded.display_name,
                    role = excluded.role,
                    provider = excluded.provider,
                    voice_id = excluded.voice_id,
                    speed = excluded.speed,
                    pitch = excluded.pitch,
                    is_pro_assigned = 1,
                    updated_at = excluded.updated_at
                """,
                (gid, speaker_key, display_name, role, provider, chosen_voice, speed_val, pitch_val, now),
            )
            self._conn.commit()

            return ResolvedVoice(
                game_id=gid,
                speaker_key=speaker_key,
                display_name=display_name,
                role=role,
                provider=provider,
                voice_id=chosen_voice,
                speed=speed_val,
                pitch=pitch_val,
                is_free_limited=False,
            )

    def set_character_voice(
        self,
        *,
        game_id: str,
        speaker_key: str,
        display_name: str | None,
        provider: str,
        voice_id: str,
        speed: float = 1.0,
        pitch: str = "+0Hz",
        is_pro: bool = True,
    ) -> ResolvedVoice:
        """Persist a user-selected voice for a character (Pro required for multi-voice customization)."""
        if not is_pro:
            raise ProRequiredError(
                "Per-character multi-voice customization requires an offline VN-Vox Pro license (VNV-...)."
            )

        gid = (game_id or "default_game").strip() or "default_game"
        skey = speaker_key.strip().lower()
        role = "narrator" if skey == NARRATOR_SPEAKER_KEY else "character"
        label = (display_name or ("Narrator" if role == "narrator" else speaker_key)).strip()
        speed_clamped = max(0.5, min(2.0, float(speed)))
        now = int(time.time())

        with self._lock:
            self.ensure_game(gid)
            self._conn.execute(
                """
                INSERT INTO character_voices
                    (game_id, speaker_key, display_name, role, provider, voice_id, speed, pitch, is_pro_assigned, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(game_id, speaker_key) DO UPDATE SET
                    display_name = excluded.display_name,
                    provider = excluded.provider,
                    voice_id = excluded.voice_id,
                    speed = excluded.speed,
                    pitch = excluded.pitch,
                    is_pro_assigned = 1,
                    updated_at = excluded.updated_at
                """,
                (gid, skey, label, role, provider, voice_id.strip(), speed_clamped, pitch.strip() or "+0Hz", now),
            )
            self._conn.commit()

        return ResolvedVoice(
            game_id=gid,
            speaker_key=skey,
            display_name=label,
            role=role,
            provider=provider,
            voice_id=voice_id.strip(),
            speed=speed_clamped,
            pitch=pitch.strip() or "+0Hz",
            is_free_limited=False,
        )

    def list_game_voices(self, game_id: str) -> list[dict[str, Any]]:
        gid = (game_id or "default_game").strip() or "default_game"
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT game_id, speaker_key, display_name, role, provider, voice_id, speed, pitch, updated_at
                FROM character_voices
                WHERE game_id = ?
                ORDER BY CASE WHEN speaker_key = ? THEN 0 ELSE 1 END, display_name ASC
                """,
                (gid, NARRATOR_SPEAKER_KEY),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Glossary management ---

    def get_glossary(self, game_id: str) -> dict[str, str]:
        gid = (game_id or "default_game").strip() or "default_game"
        with self._lock:
            rows = self._conn.execute(
                "SELECT source_term, target_term FROM glossary_entries WHERE game_id = ? ORDER BY source_term ASC",
                (gid,),
            ).fetchall()
            return {r["source_term"]: r["target_term"] for r in rows}

    def upsert_glossary_entry(self, game_id: str, source_term: str, target_term: str) -> dict[str, str]:
        gid = (game_id or "default_game").strip() or "default_game"
        src = source_term.strip()
        dst = target_term.strip()
        if not src or not dst:
            raise ValueError("Both source_term and target_term must be non-empty.")
        now = int(time.time())
        with self._lock:
            self.ensure_game(gid)
            self._conn.execute(
                """
                INSERT INTO glossary_entries (game_id, source_term, target_term, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(game_id, source_term) DO UPDATE SET
                    target_term = excluded.target_term,
                    updated_at = excluded.updated_at
                """,
                (gid, src, dst, now),
            )
            self._conn.commit()
        return self.get_glossary(gid)

    def delete_glossary_entry(self, game_id: str, source_term: str) -> dict[str, str]:
        gid = (game_id or "default_game").strip() or "default_game"
        with self._lock:
            self._conn.execute(
                "DELETE FROM glossary_entries WHERE game_id = ? AND source_term = ?",
                (gid, source_term.strip()),
            )
            self._conn.commit()
        return self.get_glossary(gid)

    def get_hub_glossary_id(self, game_id: str) -> str | None:
        gid = (game_id or "default_game").strip() or "default_game"
        with self._lock:
            row = self._conn.execute(
                "SELECT hub_glossary_id FROM games WHERE game_id = ?",
                (gid,),
            ).fetchone()
            if row and row["hub_glossary_id"]:
                return str(row["hub_glossary_id"])
            return None

    def set_hub_glossary_id(self, game_id: str, glossary_id: str) -> None:
        gid = (game_id or "default_game").strip() or "default_game"
        now = int(time.time())
        with self._lock:
            self.ensure_game(gid)
            self._conn.execute(
                "UPDATE games SET hub_glossary_id = ?, updated_at = ? WHERE game_id = ?",
                (glossary_id.strip(), now, gid),
            )
            self._conn.commit()
