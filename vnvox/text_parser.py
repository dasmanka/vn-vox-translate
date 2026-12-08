"""Ren'Py markup cleaner and multi-voice dialogue segmenter (Narrator vs Character vs Actions/Thoughts)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

RoleType = Literal["narrator", "character"]
SegmentKind = Literal["narration", "action", "dialogue", "thought"]

_LBRACE_SENTINEL = "\uE000"
_RBRACE_SENTINEL = "\uE001"
_LBRACK_SENTINEL = "\uE002"
_RBRACK_SENTINEL = "\uE003"

# Ruby furigana block `{rt}...{/rt}` (drop phonetic gloss so TTS reads main text once)
_RUBY_RT_RE = re.compile(r"\{rt\}.*?\{/rt\}", flags=re.IGNORECASE | re.DOTALL)
# Line-break tag `{br}`
_BR_TAG_RE = re.compile(r"\{br\s*/?\}", flags=re.IGNORECASE)
# All standard Ren'Py text tags: {w}, {w=0.5}, {p}, {nw}, {fast}, {cps=30}, {color=#fff}, {/color}, {b}, {i}, {font=...}, {#note}, etc.
_RENPY_TAG_RE = re.compile(r"\{[^{}]*\}")
# Unresolved Ren'Py variable interpolation tags: [player_name], [hero.name!c], [var_1]
_RENPY_VAR_RE = re.compile(r"\[[A-Za-z_][A-Za-z0-9_.\[\]\"'!:,]*\]")
# Whitespace normalizer
_MULTI_WS_RE = re.compile(r"[ \t\r\n]+")
# Check whether a chunk contains at least one speakable word/alphanumeric character
_HAS_WORD_RE = re.compile(r"\w", flags=re.UNICODE)

# Inline segment matcher for *action/narration* and "direct speech" (ASCII, curly, guillemets, CJK brackets)
_INLINE_SEGMENT_RE = re.compile(
    r"(?P<action>\*(?!\s)([^*\n]+?)(?<!\s)\*)"
    r"|(?P<quote_ascii>\"([^\"\n]+?)\")"
    r"|(?P<quote_curly>“([^”\n]+?)”)"
    r"|(?P<quote_guillemet>«([^»\n]+?)»)"
    r"|(?P<quote_cjk>「([^」\n]+?)」)"
    r"|(?P<quote_cjk2>『([^』\n]+?)』)",
    flags=re.UNICODE,
)


@dataclass(frozen=True, slots=True)
class SpeechSegment:
    """A single ordered voice segment produced from a dialogue line."""

    role: RoleType
    speaker: str | None
    text: str
    kind: SegmentKind = "dialogue"

    def to_dict(self) -> dict[str, str | None]:
        return {
            "role": self.role,
            "speaker": self.speaker,
            "text": self.text,
            "kind": self.kind,
        }


def clean_renpy_text(raw: str) -> str:
    """Clean Ren'Py text tags and interpolation placeholders without breaking punctuation or meaning.

    Handles:
    - Escaped braces `{{` -> `{`, `}}` -> `}` and escaped brackets `[[` -> `[`, `]]` -> `]`
    - Timing/formatting tags `{w}`, `{w=0.5}`, `{p}`, `{nw}`, `{fast}`, `{cps=...}`,
      `{color=...}`, `{/color}`, `{size=...}`, `{b}`, `{i}`, `{font=...}`, `{#...}`
    - Ruby furigana `{rt}...{/rt}`
    - Unresolved interpolation tags `[var]` / `[hero.name!t]`
    """
    if not raw:
        return ""

    text = str(raw)

    # Preserve escaped literal braces and brackets
    text = text.replace("{{", _LBRACE_SENTINEL).replace("}}", _RBRACE_SENTINEL)
    text = text.replace("[[", _LBRACK_SENTINEL).replace("]]", _RBRACK_SENTINEL)

    # Remove ruby furigana annotations & convert {br} to space
    text = _RUBY_RT_RE.sub("", text)
    text = _BR_TAG_RE.sub(" ", text)

    # Strip all Ren'Py formatting/timing tags `{...}` (loop handles rare nested braces)
    for _ in range(4):
        cleaned = _RENPY_TAG_RE.sub("", text)
        if cleaned == text:
            break
        text = cleaned

    # Strip unresolved `[var]` interpolations
    text = _RENPY_VAR_RE.sub("", text)

    # Restore escaped literal braces/brackets
    text = (
        text.replace(_LBRACE_SENTINEL, "{")
        .replace(_RBRACE_SENTINEL, "}")
        .replace(_LBRACK_SENTINEL, "[")
        .replace(_RBRACK_SENTINEL, "]")
    )

    # Normalize whitespace cleanly
    text = _MULTI_WS_RE.sub(" ", text).strip()
    return text


def clean_speaker_name(speaker: str | None) -> str | None:
    """Clean optional Ren'Py tags inside a character's display name."""
    if speaker is None:
        return None
    cleaned = clean_renpy_text(speaker).strip()
    return cleaned or None


def _is_parenthesized_thought(text: str) -> bool:
    stripped = text.strip()
    return (
        len(stripped) >= 3
        and stripped.startswith("(")
        and stripped.endswith(")")
        and "(" not in stripped[1:-1]
        and ")" not in stripped[1:-1]
    )


def parse_dialogue(speaker: str | None, raw_text: str) -> list[SpeechSegment]:
    """Clean Ren'Py text and split into ordered `(narrator | character)` speech segments.

    Rules:
    - `speaker is None` -> plain text has role `"narrator"`.
    - `speaker == "Alice"` -> plain text has role `"character"` (`speaker="Alice"`).
    - Inline `*action/description*` -> always role `"narrator"` (`kind="action"`).
    - Inline `"direct speech"` / `«...»` / `“...”` / `「...」` -> always role `"character"` (`kind="dialogue"`).
    - Standalone parenthesized `(internal thought)` -> marked `kind="thought"`.
    """
    cleaned_speaker = clean_speaker_name(speaker)
    cleaned_text = clean_renpy_text(raw_text)
    if not cleaned_text:
        return []

    matches = list(_INLINE_SEGMENT_RE.finditer(cleaned_text))
    if not matches:
        is_thought = _is_parenthesized_thought(cleaned_text)
        final_text = cleaned_text[1:-1].strip() if is_thought else cleaned_text
        if not final_text:
            return []
        if cleaned_speaker is None:
            return [
                SpeechSegment(
                    role="narrator",
                    speaker=None,
                    text=final_text,
                    kind="thought" if is_thought else "narration",
                )
            ]
        return [
            SpeechSegment(
                role="character",
                speaker=cleaned_speaker,
                text=final_text,
                kind="thought" if is_thought else "dialogue",
            )
        ]

    segments: list[SpeechSegment] = []
    cursor = 0

    for match in matches:
        # 1. Text preceding the inline *action* or "quote"
        if match.start() > cursor:
            plain = cleaned_text[cursor : match.start()].strip()
            if plain and _HAS_WORD_RE.search(plain):
                if cleaned_speaker is None:
                    segments.append(
                        SpeechSegment(
                            role="narrator",
                            speaker=None,
                            text=plain,
                            kind="narration",
                        )
                    )
                else:
                    segments.append(
                        SpeechSegment(
                            role="character",
                            speaker=cleaned_speaker,
                            text=plain,
                            kind="dialogue",
                        )
                    )

        # 2. The matched *action* or "quoted speech"
        if match.group("action") is not None:
            action_text = match.group(2).strip()
            if action_text and _HAS_WORD_RE.search(action_text):
                segments.append(
                    SpeechSegment(
                        role="narrator",
                        speaker=None,
                        text=action_text,
                        kind="action",
                    )
                )
        else:
            # Extract whichever quote capture group matched
            quoted_text = next(
                (
                    g.strip()
                    for g in (
                        match.group(4),
                        match.group(6),
                        match.group(8),
                        match.group(10),
                        match.group(12),
                    )
                    if g is not None
                ),
                "",
            )
            if quoted_text and _HAS_WORD_RE.search(quoted_text):
                segments.append(
                    SpeechSegment(
                        role="character",
                        speaker=cleaned_speaker or "Character",
                        text=quoted_text,
                        kind="dialogue",
                    )
                )

        cursor = match.end()

    # 3. Trailing plain text after the final match
    if cursor < len(cleaned_text):
        tail = cleaned_text[cursor:].strip()
        if tail and _HAS_WORD_RE.search(tail):
            if cleaned_speaker is None:
                segments.append(
                    SpeechSegment(
                        role="narrator",
                        speaker=None,
                        text=tail,
                        kind="narration",
                    )
                )
            else:
                segments.append(
                    SpeechSegment(
                        role="character",
                        speaker=cleaned_speaker,
                        text=tail,
                        kind="dialogue",
                    )
                )

    return segments


def split_role_segments(speaker: str | None, raw_text: str) -> list[tuple[RoleType, str]]:
    """Return ordered `[('narrator' | 'character', clean_text), ...]` tuples."""
    return [(seg.role, seg.text) for seg in parse_dialogue(speaker, raw_text)]
