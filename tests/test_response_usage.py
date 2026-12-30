from __future__ import annotations

import json
import sys

import pytest

from thaliris_codex.response_usage import read_usage, standard_credits


ASTRA = "gpt-6.3-astra"


def row(kind, *, stamp="2026-12-01T00:00:00Z", **payload):
    return {"type": kind, "timestamp": stamp, "payload": payload}


def response(key, **changes):
    usage = dict(input_tokens=1000, cached_input_tokens=900, output_tokens=40,
                 reasoning_output_tokens=30, total_tokens=1040)
    return row("token_usage_record", thread_id="private-thread", response_id=key,
               usage=usage | changes, thread_token_usage={"input_tokens": 5_000_000_000},
               turn_token_usage={"input_tokens": 500_000})


def write(path, *rows, first=0):
    path.write_bytes(b"".join(json.dumps(dict(item, ordinal=n)).encode() + b"\n"
                              for n, item in enumerate(rows, first)))
    return path


def test_counts_unique_response_deltas_and_native_calls_only(tmp_path):
    call = row("response_item", type="function_call", call_id="private-call",
               name="spawn_agent", namespace="collaboration", arguments="private-data")
    usage = response("private-response")
    log = write(tmp_path / "private-path", row("turn_context", model=ASTRA),
                row("event_msg", type="token_count", info={"last_token_usage": usage["payload"]["usage"]}),
                call, call, row("response_item", type="function_call_output", call_id="private-call"),
                row("response_item", type="custom_tool_call", name="exec", call_id="private-2",
                    input="spawn_agent"), usage, usage)
    report = read_usage([log], thread_id="private-thread")
    assert report["responses"] == report["duplicate_responses"] == report["handoff_calls"] == 1
    assert report["invalid_records"] == 0
    assert report["tool_calls"] == 2
    assert report["by_model"][ASTRA] == dict(
        responses=1, input_tokens=1000, cached_input_tokens=900, uncached_input_tokens=100,
        output_tokens=40, standard_credits=0.069, cached_credits=0.009, uncached_credits=0.02,
        output_credits=0.04)
    assert report["standard_credits"] == 0.069
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize("model,expected", [
    (ASTRA, 1210), ("gpt-6.2-astra", 1210), ("gpt-6.2-sol", 302.5),
    ("gpt-6.1-sol", 302.5), ("gpt-6.1-terra", 151.25), ("gpt-6-luna", 15.25),
    ("private-model", None),
])
def test_standard_equivalents(model, expected):
    assert standard_credits(model, 2_000_000, 1_000_000, 1_000_000) == expected


def test_resume_clips_superseded_ordinals_and_preserves_model_and_ids(tmp_path):
    old = response("old")
    old["payload"]["model"] = ASTRA
    previous = write(tmp_path / "old", old, response("superseded"))
    current = write(tmp_path / "new", row("session_meta", id="private-thread",
                    history_base=dict(thread_id="private-thread", end_ordinal_exclusive=1)),
                    old, response("new"), first=1)
    for cap in (None, 10_000):
        report = read_usage([previous, current], thread_id="private-thread", tail_bytes=cap)
        assert report["responses"] == 2
        assert report["duplicate_responses"] == 1
        assert report["standard_credits"] == 0.138
        assert not report["truncated"]


def test_tail_is_shared_and_discards_only_incomplete_leading_line(tmp_path):
    old = write(tmp_path / "old", row("response_item", type="message", content="x" * 20_000), response("old"))
    new = write(tmp_path / "new", response("new"))
    budget = new.stat().st_size + len(old.read_bytes().splitlines(keepends=True)[-1])
    for delta, count in ((-1, 1), (0, 2), (20, 2)):
        report = read_usage([old, new], tail_bytes=budget + delta, model=ASTRA)
        assert report["truncated"]
        assert report["invalid_records"] == 0
        assert report["responses"] == count
        assert report["latest_model"] == ASTRA
    assert read_usage([old, new], tail_bytes=0)["responses"] == 0


def test_time_bounds_and_unknown_model_do_not_inherit_an_old_rate(tmp_path):
    before = row("turn_context", model=ASTRA, stamp="2026-11-30T23:59:59Z")
    unknown = response("private-unknown")
    unknown["payload"]["model"] = "private-model"
    after = response("end")
    after["timestamp"] = "2026-12-01T01:01:00+01:00"
    log = write(tmp_path / "log", before, response("first"), unknown, response("second"), after)
    report = read_usage([log], start="2026-12-01T00:00:00Z", end="2026-12-01T00:01:00Z")
    assert report["responses"] == 3
    assert report["unpriced_responses"] == report["by_model"]["unknown"]["responses"] == 2
    assert report["latest_model"] == "unknown"
    assert report["standard_credits"] == 0.069
    assert "private" not in json.dumps(report)


def test_invalid_partial_and_unavailable_are_disclosed(tmp_path, monkeypatch):
    wrong = response("mismatched")
    wrong["payload"]["thread_id"] = "private-other"
    log = write(tmp_path / "log", response("good"), response("negative", output_tokens=-1),
                response("invalid", input_tokens=True), response("over", cached_input_tokens=1001),
                wrong, response(None), row("token_usage_record", thread_id="private-thread",
                                          thread_token_usage={"input_tokens": 999999}))
    with log.open("ab") as stream:
        stream.write(b'{"type":"token_usage_record","pay')
    compressed = tmp_path / "data.zst"
    compressed.touch()
    monkeypatch.setitem(sys.modules, "zstandard", None)
    report = read_usage([tmp_path / "absent", log, compressed], thread_id="private-thread")
    assert report["responses"] == report["unpriced_responses"] == 1
    assert report["invalid_records"] == 7
    assert report["unreadable_files"] == 2
    assert "private" not in json.dumps(report)


def test_optional_compressed_history(tmp_path):
    try:
        from compression import zstd
        compress = zstd.compress
    except ImportError:
        compress = pytest.importorskip("zstandard").ZstdCompressor().compress
    plain = write(tmp_path / "log", response("a"))
    compressed = tmp_path / "data.jsonl.zst"
    compressed.write_bytes(compress(plain.read_bytes()))
    assert read_usage([compressed]) == read_usage([plain])
    assert read_usage([compressed], tail_bytes=100)["unreadable_files"] == 1
    compressed.write_bytes(b"bad input")
    assert read_usage([compressed])["unreadable_files"] == 1
    compressed.write_bytes(compress(plain.read_bytes())[:-1])
    damaged = read_usage([compressed])
    assert damaged["unreadable_files"] == 1
    assert "missing_decoder" not in damaged
