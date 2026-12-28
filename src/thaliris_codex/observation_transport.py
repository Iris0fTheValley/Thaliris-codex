"""Lossless inline task data across native shell/argv boundaries.

This is transport within the existing operation, never an authority source.
Only literal data operands are encoded; executable shell syntax stays visible.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import Collection
import json
import re

PREFIX = "utf8-base64:"
OBSERVATION_OPTION = "--observation-json"
_TEXT_OPTIONS = {"--text", "--source-path", "--source-command", "--uncertainty"}
# The one inline-JSON option each direct operation accepts. Controller writes
# use the generic --json; a readonly child keeps --observation-json.
INLINE_OPTIONS = {
    "task-start": "--authority-json",
    "task-observe": OBSERVATION_OPTION,
    "task-judge": "--json",
    "task-check": "--json",
    "task-evidence-register": "--json",
    "consult": "--json",
    "task-update": "--json",
    "task-fulfillment": "--json",
    "identity-note": "--json",
}


class UnsupportedShellQuote(ValueError):
    """The original shell syntax cannot safely be normalized."""


def reject_unsafe_powershell_quotes(command: str, options: Collection[str] = frozenset(INLINE_OPTIONS.values()) | _TEXT_OPTIONS) -> None:
    """Keep the inline diagnostic ahead of standalone command recognition."""
    if any("\u2018" <= char <= "\u201f" for char in command) and any(option in command for option in options):
        raise UnsupportedShellQuote("use JSON Unicode escapes for PowerShell smart quotes")


def decode_text(value: str) -> str:
    if value.startswith(PREFIX):
        try:
            return base64.b64decode(value[len(PREFIX):], altchars=b"-_", validate=True).decode("utf-8")
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise ValueError("invalid task-observe inline UTF-8 transport") from exc
    return value


def decode(value: str) -> object:
    return json.loads(decode_text(value))


def _encode(value: str) -> str:
    return PREFIX + base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii")


def _literal_words(command: str, powershell: bool, options: set[str]) -> list[tuple[str, int, int]] | None:
    """Read literal shell words with their raw spans, preserving shell expansions."""
    # PowerShell treats smart quotes as delimiters, including inside an ASCII
    # quoted string. Our deliberately small reader only understands ASCII
    # quotes. Refuse the whole inline command rather than hide syntax that the
    # original shell would execute. POSIX keeps these characters as data.
    if powershell:
        reject_unsafe_powershell_quotes(command, options)
    words: list[tuple[str, int, int]] = []
    index = 0
    while index < len(command):
        if command[index].isspace():
            index += 1
            continue
        start = index
        value = []
        while index < len(command) and not command[index].isspace():
            char = command[index]
            if char in "'\"":
                quote = char
                index += 1
                while index < len(command):
                    char = command[index]
                    if char == quote:
                        if powershell and quote == "'" and command[index:index + 2] == "''":
                            value.append("'")
                            index += 2
                            continue
                        index += 1
                        break
                    if quote == '"' and (char in "$`" or char == "\\" and command[index:index + 2] == '\\"'):
                        return None
                    value.append(char)
                    index += 1
                else:
                    return None
            else:
                if char in "$`;&|<>()" or char == "\\" and not powershell:
                    return None
                value.append(char)
                index += 1
        words.append(("".join(value), start, index))
    return words


def literal_object_argument(command: str, *, powershell: bool, option: str = OBSERVATION_OPTION) -> str | None:
    """Replace one literal JSON object operand of a proven standalone invocation."""
    words = _literal_words(command, powershell, {option})
    if words is None:
        return None
    options = [i for i, (word, _, _) in enumerate(words) if word.partition("=")[0] == option]
    if len(options) != 1:
        return None
    index = options[0]
    word, start, end = words[index]
    if command.startswith(option + "=", start):
        value = word[len(option) + 1:]
        start += len(option) + 1
    elif command[start:end] == option and index + 1 < len(words):
        value, start, end = words[index + 1]
    else:
        return None
    if start >= end or command[start] != "'":
        return None
    # PowerShell has no POSIX-style concatenation of quoted segments. Only
    # doubled apostrophes are escapes within its single-quoted literal.
    if powershell and re.fullmatch(r"'(?:[^']|'')*'", command[start:end]) is None:
        return None
    try:
        body = json.loads(value)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    try:
        encoded = _encode(value)
    except UnicodeError:
        return None
    return command[:start] + encoded + command[end:]


def literal_text_arguments(command: str, *, powershell: bool) -> str | None:
    """Encode quoted shorthand values within a proven standalone observation call."""
    words = _literal_words(command, powershell, _TEXT_OPTIONS)
    if words is None:
        return None
    replacements = []
    for index, (word, start, end) in enumerate(words):
        option, equals, inline = word.partition("=")
        if option not in _TEXT_OPTIONS or not command.startswith(option, start):
            continue
        if equals:
            if not command.startswith(option + "=", start):
                continue
            start += len(option) + 1
            value = inline
        elif index + 1 < len(words) and command[start:end] == option:
            value, start, end = words[index + 1]
        else:
            continue
        raw = command[start:end]
        if raw[:1] not in {"'", '"'}:
            continue
        if powershell and re.fullmatch(r"'(?:[^']|'')*'|\"[^\"]*\"", raw) is None:
            return None
        try:
            replacements.append((start, end, _encode(value)))
        except UnicodeError:
            return None
    if not replacements:
        return None
    for start, end, encoded in reversed(replacements):
        command = command[:start] + encoded + command[end:]
    return command
