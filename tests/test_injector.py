"""Tests for `injector.py` and `99_vnvox_bridge.rpy` clean install, chaining, and zero-trace uninstall."""

from __future__ import annotations

import textwrap
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from vnvox.audio_player import AudioPlayer, NullAudioBackend
from vnvox.config import SettingsStore
from vnvox.injector import (
    BRIDGE_FILENAME,
    BRIDGE_MANAGED_MARKER,
    InjectorError,
    get_bridge_status,
    install_bridge,
    uninstall_bridge,
)
from vnvox.server import create_app
from vnvox.tts_engine import MockSilentProvider, TTSEngine
from vnvox.voice_mapper import VoiceMapper


def _extract_renpy_init_python_block(rpy_text: str) -> str:
    """Extract the indented Python body after `init 999 python:` so we can execute it in Python."""
    lines = rpy_text.splitlines()
    idx = next(i for i, line in enumerate(lines) if line.strip() == "init 999 python:")
    body = "\n".join(lines[idx + 1 :])
    return textwrap.dedent(body)


def test_injector_clean_install_update_and_zero_trace_uninstall(tmp_path: Path) -> None:
    fake_game_root = tmp_path / "StarlightDemo"
    fake_game_dir = fake_game_root / "game"
    fake_game_dir.mkdir(parents=True)
    orig_script = fake_game_dir / "script.rpy"
    orig_script.write_text('label start:\n    "Welcome to Starlight Demo."\n', encoding="utf-8")

    # 1. Before install
    st_before = get_bridge_status(fake_game_root)
    assert st_before.installed is False
    assert st_before.game_dir == fake_game_dir

    # 2. Clean 1-click install (async default mode)
    st_installed = install_bridge(fake_game_root, sync_translate=False)
    bridge_file = fake_game_dir / BRIDGE_FILENAME
    assert st_installed.installed is True
    assert st_installed.managed_by_vnvox is True
    assert st_installed.sync_translate is False
    assert bridge_file.exists()
    content = bridge_file.read_text(encoding="utf-8")
    assert BRIDGE_MANAGED_MARKER in content
    assert "_VNVOX_SYNC_TRANSLATE = False" in content

    # 3. Re-install with synchronous translation enabled + accepting direct `game/` path
    st_sync = install_bridge(fake_game_dir, sync_translate=True)
    assert st_sync.installed is True
    assert st_sync.sync_translate is True
    assert "_VNVOX_SYNC_TRANSLATE = True" in bridge_file.read_text(encoding="utf-8")

    # 4. Simulate Ren'Py compiling 99_vnvox_bridge.rpyc next to .rpy, then uninstall cleanly!
    compiled_rpyc = fake_game_dir / "99_vnvox_bridge.rpyc"
    compiled_rpyc.write_bytes(b"FAKE_RPYC")

    st_removed = uninstall_bridge(fake_game_root)
    assert st_removed.installed is False
    assert not bridge_file.exists()
    assert not compiled_rpyc.exists()
    assert "99_vnvox_bridge.rpy" in st_removed.removed_files
    assert "99_vnvox_bridge.rpyc" in st_removed.removed_files
    # Original game files untouched!
    assert orig_script.exists()
    assert list(fake_game_dir.iterdir()) == [orig_script]


def test_injector_rejects_invalid_directory(tmp_path: Path) -> None:
    empty_dir = tmp_path / "not_a_game"
    empty_dir.mkdir()
    with pytest.raises(InjectorError):
        install_bridge(empty_dir)


def test_renpy_bridge_chains_existing_say_callback_safely(tmp_path: Path) -> None:
    """Verify the generated 99_vnvox_bridge.rpy Python block preserves an existing game callback."""
    fake_game_root = tmp_path / "ChainTestGame"
    (fake_game_root / "game").mkdir(parents=True)
    st = install_bridge(fake_game_root, sync_translate=False)

    py_code = _extract_renpy_init_python_block(st.target_file.read_text(encoding="utf-8"))

    # Simulate a game that ALREADY registered its own config.say_arguments_callback
    prev_calls: list[tuple[object, tuple[object, ...], dict[str, object]]] = []

    def existing_game_callback(who, *args, **kwargs):
        prev_calls.append((who, args, dict(kwargs)))
        kwargs = dict(kwargs)
        kwargs["game_flag"] = True
        return args, kwargs

    fake_config = SimpleNamespace(
        name="ChainTestGame",
        say_arguments_callback=existing_game_callback,
        say_menu_text_filter=None,
    )
    fake_prefs = SimpleNamespace(language="english")
    ns: dict[str, object] = {"config": fake_config, "_preferences": fake_prefs}

    exec(compile(py_code, str(st.target_file), "exec"), ns)

    # Intercept network emission so test stays 100% offline and deterministic
    emitted: list[tuple[str | None, str]] = []
    ns["_vnvox_emit_async"] = lambda speaker, text: emitted.append((speaker, text))

    alice = SimpleNamespace(name="Alice")
    out_args, out_kwargs = fake_config.say_arguments_callback(alice, "Hello from Ren'Py!", interact=True)

    # Previous callback ran and preserved its kwargs!
    assert len(prev_calls) == 1
    assert out_args == ("Hello from Ren'Py!",)
    assert out_kwargs["game_flag"] is True
    assert out_kwargs["interact"] is True
    assert emitted == [("Alice", "Hello from Ren'Py!")]


@pytest.mark.asyncio
async def test_injector_api_endpoints(tmp_path: Path) -> None:
    fake_game_root = tmp_path / "ApiGame"
    (fake_game_root / "game").mkdir(parents=True)

    store = SettingsStore(path=tmp_path / "settings.json")
    mapper = VoiceMapper(db_path=tmp_path / "vnvox.db")
    tts = TTSEngine(store, cache_dir=tmp_path / "cache", providers={"mock": MockSilentProvider()})
    player = AudioPlayer(backend=NullAudioBackend())
    app = create_app(settings_store=store, voice_mapper=mapper, tts_engine=tts, audio_player=player)

    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                r_ins = await client.post(
                    "/api/injector/install",
                    json={"game_path": str(fake_game_root), "sync_translate": True},
                )
                assert r_ins.status_code == 200
                assert r_ins.json()["bridge"]["installed"] is True
                assert r_ins.json()["bridge"]["sync_translate"] is True

                r_st = await client.post("/api/injector/status", json={"game_path": str(fake_game_root)})
                assert r_st.status_code == 200
                assert r_st.json()["bridge"]["installed"] is True

                r_un = await client.post("/api/injector/uninstall", json={"game_path": str(fake_game_root)})
                assert r_un.status_code == 200
                assert r_un.json()["bridge"]["installed"] is False
                assert not (fake_game_root / "game" / BRIDGE_FILENAME).exists()
    finally:
        mapper.close()
