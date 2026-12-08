"""Tests for Ren'Py tag cleaning and Narrator / Character / Action / Speech segmentation."""

from __future__ import annotations

from vnvox.text_parser import clean_renpy_text, parse_dialogue, split_role_segments


def test_clean_renpy_tags_and_escapes() -> None:
    raw = (
        "{color=#f00}{b}Hello{/b}{/color}{w=0.5}{fast}{nw}"
        " {font=DejaVuSans.ttf}{size=+4}[player_name]{/size}{/font}"
        " {{literal}} [[tag]] {cps=30}Welcome!{/cps}{p}"
    )
    cleaned = clean_renpy_text(raw)
    assert cleaned == "Hello {literal} [tag] Welcome!"


def test_clean_renpy_prompt_reference_example() -> None:
    raw = '{color=#f00}Hello{/color}{w=0.5} *sighs* "Wait!"'
    cleaned = clean_renpy_text(raw)
    assert cleaned == 'Hello *sighs* "Wait!"'


def test_split_mixed_action_and_speech_for_character() -> None:
    raw = '{color=#f00}Hello{/color}{w=0.5} *sighs* "Wait!"'
    segments = parse_dialogue("Alice", raw)
    assert [(s.role, s.text) for s in segments] == [
        ("character", "Hello"),
        ("narrator", "sighs"),
        ("character", "Wait!"),
    ]
    assert segments[0].speaker == "Alice"
    assert segments[1].speaker is None
    assert segments[1].kind == "action"
    assert segments[2].speaker == "Alice"
    assert segments[2].kind == "dialogue"


def test_split_mixed_action_and_speech_for_narrator() -> None:
    raw = '{i}*opens the ancient lantern*{/i}{w=0.3} "Look at the map!"'
    pairs = split_role_segments(None, raw)
    assert pairs == [
        ("narrator", "opens the ancient lantern"),
        ("character", "Look at the map!"),
    ]


def test_narrator_vs_character_plain_lines() -> None:
    narr_segs = parse_dialogue(None, "{w}The evening train arrived at Aethel Station.")
    assert len(narr_segs) == 1
    assert narr_segs[0].role == "narrator"
    assert narr_segs[0].speaker is None
    assert narr_segs[0].kind == "narration"

    char_segs = parse_dialogue("{color=#38bdf8}Captain Elena{/color}", "All aboard before sundown!")
    assert len(char_segs) == 1
    assert char_segs[0].role == "character"
    assert char_segs[0].speaker == "Captain Elena"
    assert char_segs[0].text == "All aboard before sundown!"


def test_parenthesized_thought_and_international_quotes() -> None:
    thought_segs = parse_dialogue(None, "(I should double-check the compass before crossing the bridge.)")
    assert len(thought_segs) == 1
    assert thought_segs[0].role == "narrator"
    assert thought_segs[0].kind == "thought"
    assert thought_segs[0].text == "I should double-check the compass before crossing the bridge."

    ru_segs = parse_dialogue(None, "*улыбается* «Добро пожаловать в академию!»")
    assert [(s.role, s.text) for s in ru_segs] == [
        ("narrator", "улыбается"),
        ("character", "Добро пожаловать в академию!"),
    ]

    jp_segs = parse_dialogue("Ren", "{rb}魔法{/rb}{rt}まほう{/rt} *nods* 「Ready!」")
    assert [(s.role, s.text) for s in jp_segs] == [
        ("character", "魔法"),
        ("narrator", "nods"),
        ("character", "Ready!"),
    ]
