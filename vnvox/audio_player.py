"""Asynchronous audio playback queue with instant interruption on next dialogue click."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import platform
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

logger = logging.getLogger(__name__)


class BaseAudioBackend(ABC):
    """Low-level blocking audio playback backend supporting instant external stop()."""

    name: str = "base"

    @abstractmethod
    def play_blocking(self, audio_path: Path, stop_event: threading.Event, volume: float = 1.0) -> bool:
        """Play `audio_path` until finished or `stop_event` is set.

        Returns `True` if played to natural completion, `False` if interrupted.
        """

    @abstractmethod
    def stop(self) -> None:
        """Immediately halt any active sound output."""


class NullAudioBackend(BaseAudioBackend):
    """No-op silent backend for headless environments or muted playback."""

    name = "null"

    def play_blocking(self, audio_path: Path, stop_event: threading.Event, volume: float = 1.0) -> bool:
        del audio_path, volume
        return not stop_event.is_set()

    def stop(self) -> None:
        return None


class SoundDeviceBackend(BaseAudioBackend):
    """Optional `sounddevice` + `soundfile` backend with instant `sd.stop()`."""

    name = "sounddevice"

    def __init__(self) -> None:
        import sounddevice as sd  # type: ignore
        import soundfile as sf  # type: ignore

        self._sd = sd
        self._sf = sf

    def play_blocking(self, audio_path: Path, stop_event: threading.Event, volume: float = 1.0) -> bool:
        if stop_event.is_set():
            return False
        data, samplerate = self._sf.read(str(audio_path), dtype="float32")
        if volume != 1.0:
            data = data * max(0.0, min(1.5, float(volume)))
        self._sd.play(data, samplerate)
        duration = len(data) / float(samplerate or 24000)
        deadline = time.monotonic() + duration + 0.05
        while time.monotonic() < deadline:
            if stop_event.is_set():
                self._sd.stop()
                return False
            time.sleep(0.015)
        return not stop_event.is_set()

    def stop(self) -> None:
        try:
            self._sd.stop()
        except Exception:
            pass


class WindowsMCIBackend(BaseAudioBackend):
    """Built-in Windows MCI (`winmm.dll`) backend supporting both `.mp3` and `.wav` with zero installs."""

    name = "windows_mci"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_alias: str | None = None
        self._winmm = ctypes.windll.winmm  # type: ignore[attr-defined]

    def _mci(self, command: str) -> tuple[int, str]:
        buf = ctypes.create_unicode_buffer(256)
        err = self._winmm.mciSendStringW(command, buf, 255, 0)
        return int(err), buf.value

    def _close_alias(self, alias: str) -> None:
        try:
            self._mci(f"stop {alias}")
            self._mci(f"close {alias}")
        except Exception:
            pass

    def play_blocking(self, audio_path: Path, stop_event: threading.Event, volume: float = 1.0) -> bool:
        if stop_event.is_set():
            return False

        alias = f"vnvox_{time.time_ns() % 1_000_000_000}"
        ext = audio_path.suffix.lower()
        media_type = "mpegvideo" if ext == ".mp3" else "waveaudio"
        safe_path = str(audio_path.resolve()).replace('"', "")

        with self._lock:
            if self._active_alias:
                self._close_alias(self._active_alias)
            self._active_alias = alias

        try:
            err, _ = self._mci(f'open "{safe_path}" type {media_type} alias {alias}')
            if err != 0:
                # Fallback without explicit type
                err, _ = self._mci(f'open "{safe_path}" alias {alias}')
            if err != 0:
                return False

            if media_type == "mpegvideo":
                vol_int = max(0, min(1000, int(round(float(volume) * 1000))))
                self._mci(f"setaudio {alias} volume to {vol_int}")

            err, _ = self._mci(f"play {alias}")
            if err != 0:
                return False

            while not stop_event.is_set():
                err_s, mode = self._mci(f"status {alias} mode")
                if err_s != 0 or mode.strip().lower() not in ("playing", "seeking"):
                    return not stop_event.is_set()
                time.sleep(0.02)

            return False
        finally:
            with self._lock:
                self._close_alias(alias)
                if self._active_alias == alias:
                    self._active_alias = None

    def stop(self) -> None:
        with self._lock:
            if self._active_alias:
                self._close_alias(self._active_alias)
                self._active_alias = None


class SubprocessPlayerBackend(BaseAudioBackend):
    """Cross-platform subprocess backend (`ffplay`, `mpv`, `paplay`, `aplay`) with instant terminate."""

    name = "subprocess"

    def __init__(self, binary: str, kind: str) -> None:
        self.binary = binary
        self.kind = kind
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _build_cmd(self, audio_path: Path, volume: float) -> list[str]:
        vol_100 = max(0, min(100, int(round(float(volume) * 100))))
        if self.kind == "ffplay":
            return [
                self.binary,
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "quiet",
                "-volume",
                str(vol_100),
                str(audio_path),
            ]
        if self.kind == "mpv":
            return [self.binary, "--no-video", "--really-quiet", f"--volume={vol_100}", str(audio_path)]
        return [self.binary, str(audio_path)]

    def play_blocking(self, audio_path: Path, stop_event: threading.Event, volume: float = 1.0) -> bool:
        if stop_event.is_set():
            return False
        cmd = self._build_cmd(audio_path, volume)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        with self._lock:
            self._proc = proc
        try:
            while proc.poll() is None:
                if stop_event.is_set():
                    self._terminate(proc)
                    return False
                time.sleep(0.015)
            return not stop_event.is_set()
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None

    @staticmethod
    def _terminate(proc: subprocess.Popen[bytes]) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=0.3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                self._terminate(self._proc)
            self._proc = None


def create_default_audio_backend() -> BaseAudioBackend:
    """Select the best zero-friction local audio backend for the host OS."""
    system = platform.system().lower()
    if system == "windows":
        try:
            return WindowsMCIBackend()
        except Exception:
            pass

    for kind, exe in (("ffplay", "ffplay"), ("mpv", "mpv"), ("paplay", "paplay"), ("aplay", "aplay")):
        found = shutil.which(exe)
        if found:
            return SubprocessPlayerBackend(found, kind)

    try:
        return SoundDeviceBackend()
    except Exception:
        pass

    return NullAudioBackend()


class AudioPlayer:
    """Asynchronous playback queue with instant interruption when a new dialogue line arrives.

    Guarantees:
    - Calling `interrupt_and_play(new_path)` or `interrupt_and_play_sequence(paths)` immediately
      signals and stops any active playback before starting the new clip(s).
    - No two voices ever overlap on top of each other.
    """

    def __init__(self, backend: BaseAudioBackend | None = None) -> None:
        self._backend: BaseAudioBackend = backend or create_default_audio_backend()
        self._generation: int = 0
        self._stop_event: threading.Event = threading.Event()
        self._current_task: asyncio.Task[None] | None = None
        self._current_path: Path | None = None
        self._is_playing: bool = False
        self._play_lock = asyncio.Lock()

    @property
    def backend_name(self) -> str:
        return self._backend.name

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def current_generation(self) -> int:
        return self._generation

    @property
    def current_path(self) -> Path | None:
        return self._current_path

    async def stop(self) -> None:
        """Immediately interrupt any playing or queued dialogue line."""
        self._generation += 1
        self._stop_event.set()
        self._backend.stop()
        task = self._current_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
        self._is_playing = False
        self._current_path = None

    async def interrupt_and_play(self, audio_path: Path, *, volume: float = 1.0) -> int:
        """Interrupt active speech immediately and begin playing `audio_path` asynchronously."""
        return await self.interrupt_and_play_sequence([audio_path], volume=volume)

    async def interrupt_and_play_sequence(
        self,
        audio_paths: Sequence[Path],
        *,
        volume: float = 1.0,
    ) -> int:
        """Interrupt active speech and play an ordered list of clips (e.g., narrator action -> character speech)."""
        paths = [Path(p) for p in audio_paths if p]
        async with self._play_lock:
            # 1. Immediately invalidate & halt previous dialogue line
            self._generation += 1
            my_gen = self._generation
            self._stop_event.set()
            self._backend.stop()

            prev_task = self._current_task
            if prev_task is not None and not prev_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(prev_task), timeout=1.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    prev_task.cancel()

            if not paths:
                self._is_playing = False
                self._current_path = None
                return my_gen

            # 2. Launch fresh playback task with a clean stop_event
            my_stop = threading.Event()
            self._stop_event = my_stop
            self._is_playing = True
            self._current_path = paths[0]

            async def _runner() -> None:
                try:
                    for clip_path in paths:
                        if my_stop.is_set() or self._generation != my_gen:
                            break
                        self._current_path = clip_path
                        completed = await asyncio.to_thread(
                            self._backend.play_blocking,
                            clip_path,
                            my_stop,
                            float(volume),
                        )
                        if not completed or my_stop.is_set() or self._generation != my_gen:
                            break
                except Exception as exc:
                    logger.warning("Audio playback error on %s: %s", self._current_path, exc)
                finally:
                    if self._generation == my_gen:
                        self._is_playing = False
                        self._current_path = None

            self._current_task = asyncio.create_task(_runner(), name=f"vnvox-audio-{my_gen}")
            return my_gen

    async def wait_idle(self, timeout: float = 5.0) -> None:
        """Wait until current playback finishes (handy for deterministic tests)."""
        task = self._current_task
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
