"""Remove decoded instruction spans without reserializing neighboring JSON bytes."""
from __future__ import annotations

import codecs
import json
import re


# The caller has already validated the JSON. String tokens appear in the same
# order as object keys and string leaves in the decoded document.
_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
_CHAR = re.compile(r'\\u[dD][89aAbB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.|[^\\]')


def _strings(node, path=()):
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _strings(item, (*path, index))
    elif isinstance(node, dict):
        for key, value in node.items():
            yield None, key
            yield from _strings(value, (*path, key))


def remove_spans(raw, catalog, edits):
    """Map deletions in selected strings to their original encoded characters."""
    encoding = json.detect_encoding(raw)
    bom = b""
    for marker, codec in ((codecs.BOM_UTF32_BE, "utf-32-be"), (codecs.BOM_UTF32_LE, "utf-32-le"),
                          (codecs.BOM_UTF16_BE, "utf-16-be"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                          (codecs.BOM_UTF8, "utf-8")):
        if raw.startswith(marker):
            bom, encoding = marker, codec
            break
    source = raw[len(bom):].decode(encoding)
    kept = []
    start = 0
    for token, (path, value) in zip(_STRING.finditer(source), _strings(catalog), strict=True):
        if json.loads(token.group()) != value:
            raise ValueError("JSON member order is ambiguous")
        if path in edits:
            offsets = [token.start() + 1]
            offsets.extend(char.end() for char in _CHAR.finditer(source, offsets[0], token.end() - 1))
            if len(offsets) != len(value) + 1:
                raise ValueError("JSON string offsets are ambiguous")
            for left, right in edits[path]:
                kept.append(source[start:offsets[left]])
                start = offsets[right]
    kept.append(source[start:])
    return bom + "".join(kept).encode(encoding)
