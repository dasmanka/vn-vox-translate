"""Tests for offline Ed25519 VNV- license verification and Free vs Pro feature limits."""

from __future__ import annotations

import base64
import time
from pathlib import Path

import pytest

from vnvox.config import HUB_ED25519_PUBLIC_KEY_B64
from vnvox.licensing import (
    generate_keypair,
    get_license_limits,
    issue_license,
    verify_vnvox_license,
)
from vnvox.voice_mapper import NARRATOR_SPEAKER_KEY, ProRequiredError, VoiceMapper


def test_default_hub_public_key_is_valid_32_bytes() -> None:
    raw = base64.b64decode(HUB_ED25519_PUBLIC_KEY_B64, validate=True)
    assert len(raw) == 32


def test_valid_vnv_lifetime_key_verifies_offline() -> None:
    kp = generate_keypair()
    key = issue_license(
        app_id="vnvox",
        tier="pro",
        uid="tg_10042",
        private_key_b64=kp.private_key_b64,
        exp_ts=0,
    )
    assert key.startswith("VNV-")

    # Whitespace & lowercase tolerance
    messy_key = f"  {key.lower()[:12]} \n {key.lower()[12:]}  "
    res = verify_vnvox_license(messy_key, public_key_b64=kp.public_key_b64)
    assert res.valid is True
    assert bool(res) is True
    assert res.is_pro is True
    assert res.tier == "pro"
    assert res.payload is not None
    assert res.payload["app"] == "vnvox"
    assert res.payload["uid"] == "tg_10042"

    limits = get_license_limits(res)
    assert limits.is_pro is True
    assert limits.max_voices_per_game is None
    assert limits.allow_custom_character_voices is True
    assert limits.allow_bridge_auto_tts is True


def test_forged_or_tampered_vnv_key_rejected() -> None:
    kp = generate_keypair()
    other_kp = generate_keypair()
    valid_key = issue_license(
        app_id="vnvox",
        tier="pro",
        uid="user_77",
        private_key_b64=kp.private_key_b64,
        exp_ts=0,
    )

    # 1. Wrong public key
    res_wrong_pub = verify_vnvox_license(valid_key, public_key_b64=other_kp.public_key_b64)
    assert res_wrong_pub.valid is False
    assert res_wrong_pub.is_pro is False
    assert "signature" in (res_wrong_pub.reason or "").lower()

    # 2. Tamper one character in signature
    prefix, body = valid_key.split("-", 1)
    payload_b32, sig_b32 = body.split(".", 1)
    flipped_char = "A" if sig_b32[0] != "A" else "B"
    tampered_key = f"{prefix}-{payload_b32}.{flipped_char}{sig_b32[1:]}"
    res_tampered = verify_vnvox_license(tampered_key, public_key_b64=kp.public_key_b64)
    assert res_tampered.valid is False
    assert res_tampered.is_pro is False


def test_foreign_prefixes_v2o_and_midi_are_rejected() -> None:
    kp = generate_keypair()
    v2o_key = issue_license(app_id="v2o", tier="pro", uid="u1", private_key_b64=kp.private_key_b64)
    midi_key = issue_license(app_id="midi", tier="pro", uid="u1", private_key_b64=kp.private_key_b64)

    res_v2o = verify_vnvox_license(v2o_key, public_key_b64=kp.public_key_b64)
    assert res_v2o.valid is False
    assert "prefix mismatch" in (res_v2o.reason or "").lower()

    res_midi = verify_vnvox_license(midi_key, public_key_b64=kp.public_key_b64)
    assert res_midi.valid is False
    assert "prefix mismatch" in (res_midi.reason or "").lower()

    # Swap prefix V2O- -> VNV- on a validly signed v2o payload: must STILL fail app check!
    spoofed_prefix_key = "VNV-" + v2o_key.split("-", 1)[1]
    res_spoof = verify_vnvox_license(spoofed_prefix_key, public_key_b64=kp.public_key_b64)
    assert res_spoof.valid is False
    assert "app mismatch" in (res_spoof.reason or "").lower()


def test_expired_vs_active_time_limited_license() -> None:
    kp = generate_keypair()
    now = int(time.time())

    expired_key = issue_license(
        app_id="vnvox",
        tier="pro",
        uid="u_exp",
        private_key_b64=kp.private_key_b64,
        exp_ts=now - 60,
        iat_ts=now - 3600,
    )
    res_expired = verify_vnvox_license(expired_key, public_key_b64=kp.public_key_b64, now_ts=now)
    assert res_expired.valid is False
    assert res_expired.is_pro is False
    assert "expired" in (res_expired.reason or "").lower()

    active_key = issue_license(
        app_id="vnvox",
        tier="pro",
        uid="u_ok",
        private_key_b64=kp.private_key_b64,
        exp_ts=now + 86400,
        iat_ts=now,
    )
    res_active = verify_vnvox_license(active_key, public_key_b64=kp.public_key_b64, now_ts=now)
    assert res_active.valid is True
    assert res_active.is_pro is True


def test_free_vs_pro_voice_mapper_limits(tmp_path: Path) -> None:
    mapper = VoiceMapper(db_path=tmp_path / "voices.db")
    try:
        # Free mode: 1 base voice shared by narrator and every character
        v_narr_free = mapper.resolve_voice(
            game_id="starlight",
            speaker=None,
            role="narrator",
            provider="mock",
            is_pro=False,
        )
        v_alice_free = mapper.resolve_voice(
            game_id="starlight",
            speaker="Alice",
            role="character",
            provider="mock",
            is_pro=False,
        )
        v_bob_free = mapper.resolve_voice(
            game_id="starlight",
            speaker="Bob",
            role="character",
            provider="mock",
            is_pro=False,
        )
        assert v_narr_free.voice_id == v_alice_free.voice_id == v_bob_free.voice_id
        assert v_alice_free.is_free_limited is True

        # Free mode blocks per-character customization
        with pytest.raises(ProRequiredError):
            mapper.set_character_voice(
                game_id="starlight",
                speaker_key="alice",
                display_name="Alice",
                provider="mock",
                voice_id="mock_voice_3",
                is_pro=False,
            )

        # Upgrade to Pro: Narrator, Alice, Bob automatically receive unique distinct voices!
        v_narr_pro = mapper.resolve_voice(
            game_id="starlight",
            speaker=None,
            role="narrator",
            provider="mock",
            is_pro=True,
        )
        v_alice_pro = mapper.resolve_voice(
            game_id="starlight",
            speaker="Alice",
            role="character",
            provider="mock",
            is_pro=True,
        )
        v_bob_pro = mapper.resolve_voice(
            game_id="starlight",
            speaker="Bob",
            role="character",
            provider="mock",
            is_pro=True,
        )
        assert len({v_narr_pro.voice_id, v_alice_pro.voice_id, v_bob_pro.voice_id}) == 3
        assert v_narr_pro.speaker_key == NARRATOR_SPEAKER_KEY

        # Pro allows custom voice selection and persists across calls
        mapper.set_character_voice(
            game_id="starlight",
            speaker_key="alice",
            display_name="Alice",
            provider="mock",
            voice_id="mock_voice_5",
            speed=1.15,
            is_pro=True,
        )
        v_alice_again = mapper.resolve_voice(
            game_id="starlight",
            speaker="Alice",
            role="character",
            provider="mock",
            is_pro=True,
        )
        assert v_alice_again.voice_id == "mock_voice_5"
        assert v_alice_again.speed == pytest.approx(1.15)
    finally:
        mapper.close()
