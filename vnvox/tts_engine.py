"""Pluggable TTS providers (Kokoro-ONNX, Piper, Edge-TTS, Windows SAPI, Core Hub Cloud, Mock) + LRU disk cache."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import math
import os
import platform
import shutil
import struct
import subprocess
import tempfile
import time
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from vnvox.config import DEFAULT_DATA_DIR, DEFAULT_MAX_CACHE_MB, SettingsStore
from vnvox.voice_mapper import VOICE_CATALOG

logger = logging.getLogger(__name__)


class TTSProviderError(RuntimeError):
    """Raised when a TTS provider cannot synthesize audio."""


@dataclass(slots=True)
class TTSResult:
    """Result of synthesizing or retrieving cached speech audio."""

    audio_path: Path
    provider: str
    voice_id: str
    speed: float
    cache_key: str
    cache_hit: bool
    elapsed_ms: float
    size_bytes: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "audio_path": str(self.audio_path),
            "provider": self.provider,
            "voice_id": self.voice_id,
            "speed": self.speed,
            "cache_key": self.cache_key,
            "cache_hit": self.cache_hit,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "size_bytes": self.size_bytes,
            "metadata": self.metadata,
        }


def compute_tts_cache_key(
    provider: str,
    voice_id: str,
    speed: float,
    clean_text: str,
    pitch: str = "+0Hz",
) -> str:
    """Compute SHA-256 disk cache key: `SHA256(provider|voice_id|speed|clean_text)`."""
    raw = f"{provider}|{voice_id}|{float(speed):.2f}|{clean_text.strip()}"
    if pitch and pitch != "+0Hz":
        raw = f"{raw}|{pitch}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_silent_wav_bytes(duration_ms: int = 80, sample_rate: int = 16000) -> bytes:
    """Generate a valid minimal 16-bit mono PCM WAV buffer with zero external dependencies."""
    num_frames = max(1, int(sample_rate * (duration_ms / 1000.0)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * num_frames)
    return buf.getvalue()


def float32_pcm_to_wav_bytes(samples: Any, sample_rate: int = 24000) -> bytes:
    """Convert float32 [-1.0, 1.0] PCM sequence/ndarray to standard 16-bit mono WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        # Fast path if numpy array
        try:
            import numpy as np  # type: ignore

            arr = np.asarray(samples, dtype=np.float32)
            clipped = np.clip(arr, -1.0, 1.0)
            pcm16 = (clipped * 32767.0).astype("<i2")
            wf.writeframes(pcm16.tobytes())
            return buf.getvalue()
        except Exception:
            pass

        packed = bytearray()
        for val in samples:
            f = max(-1.0, min(1.0, float(val)))
            packed.extend(struct.pack("<h", int(f * 32767.0)))
        wf.writeframes(bytes(packed))
    return buf.getvalue()


class BaseTTSProvider(ABC):
    """Abstract plugin interface for local and cloud TTS engines."""

    name: str = "base"
    display_name: str = "Base TTS"
    default_extension: str = ".wav"
    is_local: bool = True

    @abstractmethod
    def is_available(self) -> tuple[bool, str]:
        """Return `(available, human_readable_status)`."""

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        """Synthesize `text` into raw audio bytes (`.wav` or `.mp3`)."""

    def list_voices(self) -> list[dict[str, str]]:
        return [v.to_dict() for v in VOICE_CATALOG.get(self.name, [])]


class KokoroOnnxProvider(BaseTTSProvider):
    """Fast CPU/ONNX local neural TTS via `kokoro-onnx` (no RTX GPU required)."""

    name = "kokoro"
    display_name = "Kokoro-ONNX (Local CPU Neural)"
    default_extension = ".wav"
    is_local = True

    def __init__(self, models_dir: Path | None = None) -> None:
        self.models_dir = models_dir or (DEFAULT_DATA_DIR / "models" / "kokoro")
        self._instance: Any = None

    def _model_paths(self) -> tuple[Path, Path]:
        return (
            self.models_dir / "kokoro-v1.0.onnx",
            self.models_dir / "voices-v1.0.bin",
        )

    def is_available(self) -> tuple[bool, str]:
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError:
            return False, "Install optional `kokoro-onnx` (`pip install kokoro-onnx numpy`) to enable local Kokoro."

        model_path, voices_path = self._model_paths()
        if not model_path.exists() or not voices_path.exists():
            return (
                False,
                f"Download `kokoro-v1.0.onnx` and `voices-v1.0.bin` into `{self.models_dir}`.",
            )
        return True, "Ready (Local ONNX CPU)"

    def _get_engine(self) -> Any:
        if self._instance is None:
            from kokoro_onnx import Kokoro  # type: ignore

            model_path, voices_path = self._model_paths()
            self._instance = Kokoro(str(model_path), str(voices_path))
        return self._instance

    def _infer_lang(self, voice_id: str) -> str:
        prefix = (voice_id or "af_bella")[:1].lower()
        return {"a": "en-us", "b": "en-gb", "j": "ja", "z": "cmn", "e": "es", "f": "fr"}.get(prefix, "en-us")

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        del pitch
        ok, reason = self.is_available()
        if not ok:
            raise TTSProviderError(reason)

        def _run() -> bytes:
            kokoro = self._get_engine()
            lang = self._infer_lang(voice_id)
            samples, sample_rate = kokoro.create(text, voice=voice_id, speed=float(speed), lang=lang)
            return float32_pcm_to_wav_bytes(samples, sample_rate=int(sample_rate))

        return await asyncio.to_thread(_run)


class PiperTTSProvider(BaseTTSProvider):
    """Optional local Piper ONNX TTS via `piper` CLI binary."""

    name = "piper"
    display_name = "Piper ONNX (Local)"
    default_extension = ".wav"
    is_local = True

    def __init__(self, models_dir: Path | None = None) -> None:
        self.models_dir = models_dir or (DEFAULT_DATA_DIR / "models" / "piper")

    def is_available(self) -> tuple[bool, str]:
        piper_bin = shutil.which("piper")
        if not piper_bin:
            return False, "Piper CLI not found in PATH (optional local ONNX engine)."
        onnx_files = list(self.models_dir.glob("*.onnx")) if self.models_dir.exists() else []
        if not onnx_files:
            return False, f"Place a Piper `.onnx` voice model into `{self.models_dir}`."
        return True, f"Ready ({len(onnx_files)} local model(s))"

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        del pitch
        ok, reason = self.is_available()
        if not ok:
            raise TTSProviderError(reason)

        piper_bin = shutil.which("piper") or "piper"
        model_path = self.models_dir / f"{voice_id}.onnx"
        if not model_path.exists():
            candidates = sorted(self.models_dir.glob("*.onnx"))
            if not candidates:
                raise TTSProviderError(f"No Piper .onnx models in {self.models_dir}")
            model_path = candidates[0]

        length_scale = max(0.5, min(2.0, 1.0 / max(0.5, float(speed))))

        def _run() -> bytes:
            with tempfile.NamedTemporaryFile(prefix="vnvox_piper_", suffix=".wav", delete=False) as tf:
                out_path = Path(tf.name)
            try:
                proc = subprocess.run(
                    [
                        piper_bin,
                        "--model",
                        str(model_path),
                        "--length_scale",
                        f"{length_scale:.2f}",
                        "--output_file",
                        str(out_path),
                    ],
                    input=text.encode("utf-8"),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=30,
                    check=False,
                )
                if proc.returncode != 0 or not out_path.exists():
                    raise TTSProviderError(f"Piper failed: {proc.stderr.decode('utf-8', 'ignore')[:200]}")
                return out_path.read_bytes()
            finally:
                if out_path.exists():
                    try:
                        out_path.unlink()
                    except OSError:
                        pass

        return await asyncio.to_thread(_run)


class EdgeTTSProvider(BaseTTSProvider):
    """Out-of-the-box neural TTS via `edge-tts` (RU/EN/JA voices, zero large downloads)."""

    name = "edge"
    display_name = "Edge-TTS (Ready Out-of-the-Box)"
    default_extension = ".mp3"
    is_local = False

    def is_available(self) -> tuple[bool, str]:
        try:
            import edge_tts  # noqa: F401

            return True, "Ready (Free Neural RU/EN/JA voices)"
        except ImportError:
            return False, "Install `edge-tts` (`pip install edge-tts`)."

    @staticmethod
    def _format_rate(speed: float) -> str:
        pct = int(round((float(speed) - 1.0) * 100))
        pct = max(-50, min(100, pct))
        return f"+{pct}%" if pct >= 0 else f"{pct}%"

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        try:
            import edge_tts  # type: ignore
        except ImportError as exc:
            raise TTSProviderError("`edge-tts` package is not installed.") from exc

        rate = self._format_rate(speed)
        effective_voice = voice_id or "ru-RU-SvetlanaNeural"
        communicate = edge_tts.Communicate(
            text=text,
            voice=effective_voice,
            rate=rate,
            pitch=pitch or "+0Hz",
        )
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                data = chunk.get("data")
                if data:
                    chunks.append(bytes(data))
        if not chunks:
            raise TTSProviderError("Edge-TTS returned empty audio stream.")
        return b"".join(chunks)


class WindowsSAPIProvider(BaseTTSProvider):
    """Zero-dependency offline Windows SAPI speech synthesizer."""

    name = "sapi"
    display_name = "Windows SAPI (Offline Built-in)"
    default_extension = ".wav"
    is_local = True

    def is_available(self) -> tuple[bool, str]:
        if platform.system().lower() != "windows":
            return False, "Available only on Windows."
        return True, "Ready (Built-in Offline Windows Speech)"

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        del pitch
        ok, reason = self.is_available()
        if not ok:
            raise TTSProviderError(reason)

        sapi_rate = max(-10, min(10, int(round((float(speed) - 1.0) * 10))))

        def _run() -> bytes:
            with tempfile.NamedTemporaryFile(prefix="vnvox_sapi_", suffix=".wav", delete=False) as tf:
                out_path = Path(tf.name)
            try:
                ps_script = (
                    "Add-Type -AssemblyName System.Speech; "
                    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$s.Rate = {sapi_rate}; "
                    "$v = $env:VNVOX_SAPI_VOICE; "
                    "if ($v -and $v -ne 'default') { try { $s.SelectVoice($v) } catch {} }; "
                    "$s.SetOutputToWaveFile($env:VNVOX_SAPI_OUT); "
                    "$s.Speak($env:VNVOX_SAPI_TEXT); "
                    "$s.Dispose();"
                )
                env = os.environ.copy()
                env["VNVOX_SAPI_OUT"] = str(out_path)
                env["VNVOX_SAPI_TEXT"] = text
                env["VNVOX_SAPI_VOICE"] = voice_id or "default"
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=20,
                    check=False,
                )
                if proc.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
                    raise TTSProviderError(f"Windows SAPI error: {proc.stderr.decode('utf-8', 'ignore')[:200]}")
                return out_path.read_bytes()
            finally:
                if out_path.exists():
                    try:
                        out_path.unlink()
                    except OSError:
                        pass

        return await asyncio.to_thread(_run)


class CoreHubCloudTTSProvider(BaseTTSProvider):
    """Metered Cloud Premium TTS via Syndicate Core Hub (`POST /v1/audio/speech`)."""

    name = "cloud"
    display_name = "Syndicate Core Hub Cloud TTS"
    default_extension = ".mp3"
    is_local = False

    def __init__(
        self,
        settings_store: SettingsStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings_store = settings_store
        self._transport = transport

    def is_available(self) -> tuple[bool, str]:
        cfg = self.settings_store.get()
        if not cfg.hub_api_key.strip():
            return False, "Enter your Syndicate `sk-syn-...` key in Settings to use Cloud TTS."
        return True, "Ready (Metered Audio Balance)"

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        del pitch
        cfg = self.settings_store.get()
        api_key = cfg.hub_api_key.strip()
        if not api_key:
            raise TTSProviderError("Syndicate Core Hub API key (sk-syn-...) is required for Cloud TTS.")

        url = f"{cfg.hub_api_url.rstrip('/')}/v1/audio/speech"
        payload = {
            "model": "tts-1",
            "input": text,
            "voice": voice_id or "alloy",
            "response_format": "mp3",
            "speed": max(0.25, min(4.0, float(speed))),
        }

        client_kwargs: dict[str, Any] = {"timeout": 45.0}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise TTSProviderError(f"Core Hub Cloud TTS network error: {exc}") from exc

        if resp.status_code >= 400:
            raise TTSProviderError(f"Core Hub Cloud TTS returned HTTP {resp.status_code}: {resp.text[:200]}")
        if not resp.content:
            raise TTSProviderError("Core Hub Cloud TTS returned empty audio payload.")
        return resp.content


class MockSilentProvider(BaseTTSProvider):
    """Deterministic silent WAV generator for fast offline CI/pytest runs."""

    name = "mock"
    display_name = "Mock Silent (CI / Testing)"
    default_extension = ".wav"
    is_local = True

    def __init__(self, *, duration_ms: int = 80, synthetic_delay_sec: float = 0.0) -> None:
        self.duration_ms = max(10, int(duration_ms))
        self.synthetic_delay_sec = max(0.0, float(synthetic_delay_sec))
        self.call_count: int = 0
        self.calls: list[dict[str, Any]] = []

    def is_available(self) -> tuple[bool, str]:
        return True, "Ready (Deterministic Silent WAV)"

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        *,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> bytes:
        if self.synthetic_delay_sec > 0:
            await asyncio.sleep(self.synthetic_delay_sec)
        self.call_count += 1
        self.calls.append({"text": text, "voice_id": voice_id, "speed": speed, "pitch": pitch})
        return build_silent_wav_bytes(duration_ms=self.duration_ms)


class TTSDiskCache:
    """Disk-backed WAV/MP3 cache with SHA-256 keys and automatic LRU eviction."""

    def __init__(self, cache_dir: Path | None = None, *, max_cache_mb: float = DEFAULT_MAX_CACHE_MB) -> None:
        self.cache_dir = cache_dir or (DEFAULT_DATA_DIR / "tts_cache")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_cache_bytes = max(1024, int(float(max_cache_mb) * 1024 * 1024))
        self.hits: int = 0
        self.misses: int = 0

    def set_max_cache_mb(self, max_cache_mb: float) -> None:
        self.max_cache_bytes = max(1024, int(float(max_cache_mb) * 1024 * 1024))
        self.enforce_lru_limit()

    def path_for(self, cache_key: str, ext: str) -> Path:
        clean_ext = ext if ext.startswith(".") else f".{ext}"
        return self.cache_dir / f"{cache_key}{clean_ext}"

    def get(self, cache_key: str, ext: str) -> Path | None:
        target = self.path_for(cache_key, ext)
        if target.exists() and target.stat().st_size > 0:
            try:
                now = time.time()
                os.utime(target, (now, now))
            except OSError:
                pass
            self.hits += 1
            return target
        self.misses += 1
        return None

    def put(self, cache_key: str, ext: str, audio_bytes: bytes) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.path_for(cache_key, ext)
        tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
        tmp_path.write_bytes(audio_bytes)
        os.replace(tmp_path, target)
        self.enforce_lru_limit(protect=target)
        return target

    def enforce_lru_limit(self, *, protect: Path | None = None) -> int:
        """Evict oldest files by mtime when cache exceeds `max_cache_bytes`."""
        if not self.cache_dir.exists():
            return 0
        entries: list[tuple[float, int, Path]] = []
        total_size = 0
        for item in self.cache_dir.iterdir():
            if not item.is_file() or item.name.startswith("."):
                continue
            try:
                st = item.stat()
            except OSError:
                continue
            total_size += st.st_size
            entries.append((st.st_mtime, st.st_size, item))

        if total_size <= self.max_cache_bytes:
            return 0

        entries.sort(key=lambda e: e[0])  # oldest first
        evicted = 0
        for _mtime, size, path in entries:
            if total_size <= self.max_cache_bytes:
                break
            if protect is not None and path == protect:
                continue
            try:
                path.unlink()
                total_size -= size
                evicted += 1
            except OSError:
                pass
        return evicted

    def clear(self) -> int:
        removed = 0
        if self.cache_dir.exists():
            for item in self.cache_dir.iterdir():
                if item.is_file():
                    try:
                        item.unlink()
                        removed += 1
                    except OSError:
                        pass
        return removed

    def stats(self) -> dict[str, Any]:
        total_bytes = 0
        file_count = 0
        if self.cache_dir.exists():
            for item in self.cache_dir.iterdir():
                if item.is_file() and not item.name.startswith("."):
                    try:
                        total_bytes += item.stat().st_size
                        file_count += 1
                    except OSError:
                        pass
        return {
            "cache_dir": str(self.cache_dir),
            "file_count": file_count,
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 2),
            "max_cache_mb": round(self.max_cache_bytes / (1024 * 1024), 2),
            "hits": self.hits,
            "misses": self.misses,
        }


class TTSEngine:
    """High-level TTS manager coordinating plugin providers and `<5 ms` disk cache."""

    def __init__(
        self,
        settings_store: SettingsStore,
        *,
        cache_dir: Path | None = None,
        max_cache_mb: float | None = None,
        providers: dict[str, BaseTTSProvider] | None = None,
        cloud_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings_store = settings_store
        cfg = settings_store.get()
        self.cache = TTSDiskCache(
            cache_dir=cache_dir,
            max_cache_mb=max_cache_mb if max_cache_mb is not None else cfg.max_cache_mb,
        )
        self._providers: dict[str, BaseTTSProvider] = {}
        self._inflight_locks: dict[str, asyncio.Lock] = {}

        if providers is not None:
            for p in providers.values():
                self.register_provider(p)
        else:
            self.register_provider(EdgeTTSProvider())
            self.register_provider(KokoroOnnxProvider())
            self.register_provider(PiperTTSProvider())
            self.register_provider(WindowsSAPIProvider())
            self.register_provider(CoreHubCloudTTSProvider(settings_store, transport=cloud_transport))
            self.register_provider(MockSilentProvider())

    def register_provider(self, provider: BaseTTSProvider) -> None:
        self._providers[provider.name] = provider

    def get_provider(self, name: str) -> BaseTTSProvider:
        provider = self._providers.get(name)
        if provider is None:
            raise TTSProviderError(f"Unknown TTS provider: {name!r}")
        return provider

    def list_providers(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for provider in self._providers.values():
            available, status = provider.is_available()
            result.append(
                {
                    "name": provider.name,
                    "display_name": provider.display_name,
                    "available": available,
                    "status": status,
                    "is_local": provider.is_local,
                    "extension": provider.default_extension,
                    "voices": provider.list_voices(),
                }
            )
        return result

    async def synthesize(
        self,
        text: str,
        *,
        provider_name: str,
        voice_id: str,
        speed: float = 1.0,
        pitch: str = "+0Hz",
    ) -> TTSResult:
        """Return cached audio path in `<5 ms` on HIT, or synthesize & cache on MISS."""
        clean_text = (text or "").strip()
        if not clean_text:
            raise TTSProviderError("Cannot synthesize empty text.")

        provider = self.get_provider(provider_name)
        cache_key = compute_tts_cache_key(provider.name, voice_id, speed, clean_text, pitch=pitch)
        ext = provider.default_extension

        t0 = time.perf_counter()
        cached_path = self.cache.get(cache_key, ext)
        if cached_path is not None:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return TTSResult(
                audio_path=cached_path,
                provider=provider.name,
                voice_id=voice_id,
                speed=float(speed),
                cache_key=cache_key,
                cache_hit=True,
                elapsed_ms=elapsed_ms,
                size_bytes=cached_path.stat().st_size,
            )

        lock = self._inflight_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            # Double-check after acquiring per-key lock (singleflight deduplication)
            second_check = self.cache.path_for(cache_key, ext)
            if second_check.exists() and second_check.stat().st_size > 0:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return TTSResult(
                    audio_path=second_check,
                    provider=provider.name,
                    voice_id=voice_id,
                    speed=float(speed),
                    cache_key=cache_key,
                    cache_hit=True,
                    elapsed_ms=elapsed_ms,
                    size_bytes=second_check.stat().st_size,
                )

            audio_bytes = await provider.synthesize(
                clean_text,
                voice_id,
                speed=float(speed),
                pitch=pitch,
            )
            saved_path = self.cache.put(cache_key, ext, audio_bytes)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return TTSResult(
                audio_path=saved_path,
                provider=provider.name,
                voice_id=voice_id,
                speed=float(speed),
                cache_key=cache_key,
                cache_hit=False,
                elapsed_ms=elapsed_ms,
                size_bytes=len(audio_bytes),
            )
