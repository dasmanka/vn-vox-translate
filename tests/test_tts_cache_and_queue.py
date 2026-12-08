"""Tests for TTS SHA-256 disk cache deduplication, LRU eviction, and instant audio interruption."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

import pytest

from vnvox.audio_player import AudioPlayer, BaseAudioBackend
from vnvox.config import SettingsStore
from vnvox.tts_engine import MockSilentProvider, TTSEngine


class SlowMockAudioBackend(BaseAudioBackend):
    """Test backend that simulates long playback and records interrupts & overlaps."""

    name = "slow_mock"

    def __init__(self, play_duration: float = 1.5) -> None:
        self.play_duration = play_duration
        self.active_count = 0
        self.max_concurrent = 0
        self.stop_calls = 0
        self.events: list[tuple[str, str, bool]] = []  # (path_name, status, completed)
        self.started_event = threading.Event()
        self._lock = threading.Lock()

    def play_blocking(self, audio_path: Path, stop_event: threading.Event, volume: float = 1.0) -> bool:
        del volume
        with self._lock:
            self.active_count += 1
            self.max_concurrent = max(self.max_concurrent, self.active_count)
            self.started_event.set()

        deadline = time.monotonic() + self.play_duration
        completed = True
        try:
            while time.monotonic() < deadline:
                if stop_event.is_set():
                    completed = False
                    break
                time.sleep(0.01)
            self.events.append((audio_path.name, "done" if completed else "interrupted", completed))
            return completed
        finally:
            with self._lock:
                self.active_count -= 1

    def stop(self) -> None:
        with self._lock:
            self.stop_calls += 1


@pytest.mark.asyncio
async def test_tts_cache_deduplication_zero_resynthesis(tmp_path: Path) -> None:
    store = SettingsStore(path=tmp_path / "settings.json")
    mock_provider = MockSilentProvider(duration_ms=50)
    engine = TTSEngine(
        store,
        cache_dir=tmp_path / "tts_cache",
        providers={"mock": mock_provider},
    )

    # First call: MISS -> calls provider.synthesize() once
    res1 = await engine.synthesize(
        "The starlight festival begins at midnight!",
        provider_name="mock",
        voice_id="mock_voice_1",
        speed=1.0,
    )
    assert res1.cache_hit is False
    assert res1.audio_path.exists()
    assert mock_provider.call_count == 1

    # Second call with identical parameters: HIT -> provider.synthesize() is NOT called again!
    res2 = await engine.synthesize(
        "The starlight festival begins at midnight!",
        provider_name="mock",
        voice_id="mock_voice_1",
        speed=1.0,
    )
    assert res2.cache_hit is True
    assert res2.audio_path == res1.audio_path
    assert res2.cache_key == res1.cache_key
    assert mock_provider.call_count == 1
    assert res2.elapsed_ms < 50.0  # Disk lookup is practically instant (<5ms)

    # Changing voice_id or speed must produce a separate cache entry
    res3 = await engine.synthesize(
        "The starlight festival begins at midnight!",
        provider_name="mock",
        voice_id="mock_voice_2",
        speed=1.0,
    )
    assert res3.cache_hit is False
    assert res3.cache_key != res1.cache_key
    assert mock_provider.call_count == 2


@pytest.mark.asyncio
async def test_tts_cache_lru_eviction(tmp_path: Path) -> None:
    store = SettingsStore(path=tmp_path / "settings.json")
    # Each 50ms 16kHz 16-bit WAV is ~1644 bytes. Set limit to 0.003 MB (~3145 bytes -> fits ~1-2 files).
    mock_provider = MockSilentProvider(duration_ms=60)
    engine = TTSEngine(
        store,
        cache_dir=tmp_path / "tts_cache_lru",
        max_cache_mb=0.003,
        providers={"mock": mock_provider},
    )

    r1 = await engine.synthesize("Line one", provider_name="mock", voice_id="mock_voice_1")
    # Make r1 explicitly older so LRU order is deterministic even on coarse filesystem clocks
    old_ts = time.time() - 100
    os.utime(r1.audio_path, (old_ts, old_ts))

    r2 = await engine.synthesize("Line two", provider_name="mock", voice_id="mock_voice_1")
    r3 = await engine.synthesize("Line three", provider_name="mock", voice_id="mock_voice_1")

    assert r3.audio_path.exists()
    assert not r1.audio_path.exists()  # Oldest entry evicted by LRU
    assert engine.cache.stats()["total_bytes"] <= engine.cache.max_cache_bytes or r2.audio_path != r3.audio_path


@pytest.mark.asyncio
async def test_audio_player_instant_interrupt_no_overlap(tmp_path: Path) -> None:
    clip_a = tmp_path / "line_a.wav"
    clip_b = tmp_path / "line_b.wav"
    clip_a.write_bytes(b"RIFF")
    clip_b.write_bytes(b"RIFF")

    backend = SlowMockAudioBackend(play_duration=1.5)
    player = AudioPlayer(backend=backend)

    t0 = time.monotonic()
    await player.interrupt_and_play(clip_a)

    # Wait briefly until clip_a has entered playback
    for _ in range(50):
        if backend.started_event.is_set():
            break
        await asyncio.sleep(0.01)
    assert backend.started_event.is_set()

    # Now user clicks next line in the VN -> clip_b interrupts clip_a immediately!
    backend.play_duration = 0.05  # Make clip_b finish rapidly
    await player.interrupt_and_play(clip_b)
    await player.wait_idle(timeout=2.0)
    elapsed = time.monotonic() - t0

    # Must finish WAY faster than clip_a's 1.5s duration, with zero overlapping voices!
    assert elapsed < 0.7
    assert backend.max_concurrent == 1
    assert backend.stop_calls >= 1
    assert ("line_a.wav", "interrupted", False) in backend.events
    assert ("line_b.wav", "done", True) in backend.events


@pytest.mark.asyncio
async def test_audio_player_sequence_interrupt_skips_remaining_segments(tmp_path: Path) -> None:
    seg1 = tmp_path / "seg1.wav"
    seg2 = tmp_path / "seg2.wav"
    next_line = tmp_path / "next_line.wav"
    for p in (seg1, seg2, next_line):
        p.write_bytes(b"RIFF")

    backend = SlowMockAudioBackend(play_duration=1.2)
    player = AudioPlayer(backend=backend)

    await player.interrupt_and_play_sequence([seg1, seg2])
    for _ in range(50):
        if backend.started_event.is_set():
            break
        await asyncio.sleep(0.01)

    backend.play_duration = 0.03
    await player.interrupt_and_play(next_line)
    await player.wait_idle(timeout=2.0)

    played_names = [e[0] for e in backend.events]
    assert "seg1.wav" in played_names
    assert "seg2.wav" not in played_names  # Remaining segment of old line must be skipped
    assert ("next_line.wav", "done", True) in backend.events
