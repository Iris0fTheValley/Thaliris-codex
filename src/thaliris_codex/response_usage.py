"""Stream one Codex thread's response usage. No content, identifiers or bills."""
from __future__ import annotations

import io
import json
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# Standard-equivalent credits per million uncached input, cached input, output.
# https://help.openai.com/en/articles/12642688 (2026-12-29, standard speed)
_RATES = {
    "gpt-6.3-astra": (200, 10, 1000),
    "gpt-6.2-astra": (200, 10, 1000),
    "gpt-6.2-sol": (50, 2.5, 250),
    "gpt-6.1-sol": (50, 2.5, 250),
    "gpt-6.1-terra": (25, 1.25, 125),
    "gpt-6-luna": (2.5, 0.25, 12.5),
    "gpt-6-astra": (250, 25, 1250),
    "gpt-6-sol": (50, 5, 250),
    "gpt-5.6-sol": (125, 12.5, 750),
    "gpt-5.6-terra": (50, 5, 300),
    "gpt-5.6-luna": (5, 0.5, 30),
}


def _credits(model, input_tokens, cached_input_tokens, output_tokens):
    rates = _RATES.get(model, (0, 0, 0))
    amounts = input_tokens - cached_input_tokens, cached_input_tokens, output_tokens
    return tuple(rate * n / 1_000_000 for rate, n in zip(rates, amounts))


def standard_credits(model: str, input_tokens: int, cached_input_tokens: int, output_tokens: int) -> float | None:
    if model not in _RATES:
        return None
    return round(sum(_credits(model, input_tokens, cached_input_tokens, output_tokens)), 8)


class _MissingDecoder(OSError):
    pass


def _unreadable(report, error):
    report["unreadable_files"] += 1
    if isinstance(error, _MissingDecoder):
        report["missing_decoder"] = True


@contextmanager
def _open(path):
    with path.open("rb") as stream:
        if path.suffix != ".zst":
            yield stream
            return
        try:
            from compression import zstd
        except ImportError:  # Python 3.11–3.13
            zstd = None
        if zstd is not None:
            try:
                with zstd.open(stream, "rb") as reader:
                    if not reader.peek(1):
                        raise OSError("Empty compressed history")
                    yield reader
            except (EOFError, zstd.ZstdError) as exc:
                raise OSError("Invalid compressed history") from exc
            return
        try:
            import zstandard
        except ImportError as exc:
            # A mislabeled file or a truncated header needs no decoder to reject.
            magic = int.from_bytes(stream.read(4), "little")
            if magic != 0xFD2FB528 and not 0x184D2A50 <= magic <= 0x184D2A5F:
                raise OSError("Invalid compressed history") from exc
            raise _MissingDecoder("Zstandard decoder unavailable") from exc
        try:
            with zstandard.ZstdDecompressor().stream_reader(stream, read_across_frames=True) as reader:
                stream_reader = io.BufferedReader(reader)
                if not stream_reader.peek(1):
                    raise OSError("Empty compressed history")
                yield stream_reader
        except zstandard.ZstdError as exc:
            raise OSError("Invalid compressed history") from exc


def _tail(path, budget):
    if path.suffix == ".zst":
        raise OSError("Compressed history has no bounded tail")
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        if size <= budget:
            stream.seek(0)
            return stream.read(size), budget - size
        # Read one separator byte to preserve a record exactly on the boundary.
        stream.seek(size - budget - 1)
        return stream.read(budget + 1).partition(b"\n")[2], -1


def _history_end(line, thread_id):
    """A resume can supersede old rows even when their response IDs differ."""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None  # Count malformed headers once in the main pass.
    if not isinstance(row, dict) or row.get("type") != "session_meta":
        return None
    meta = row.get("payload")
    if not isinstance(meta, dict) or (thread_id and meta.get("id") != thread_id):
        return None
    base = meta.get("history_base")
    if isinstance(base, dict) and base.get("thread_id") == meta.get("id"):
        end = base.get("end_ordinal_exclusive")
        if type(end) is int and end >= 0:
            return end


def _segments(paths, thread_id, budget, report):
    segments, stop = [], None
    for index in reversed(range(len(paths))):
        path, tail = paths[index], None
        try:
            if budget is not None:
                if budget <= 0:
                    report["truncated"] = True
                    break
                tail, budget = _tail(path, budget)
                report["truncated"] = budget < 0
            if index and (budget is None or budget > 0):
                with (_open(path) if tail is None else io.BytesIO(tail)) as stream:
                    end = _history_end(stream.readline(), thread_id)
            else:
                end = None
            segments.append((path, tail, stop))
            if end is not None:
                stop = end if stop is None else min(stop, end)
        except OSError as exc:
            _unreadable(report, exc)
    return reversed(segments)


def _records(paths, thread_id, tail_bytes, report):
    prior_end = None
    for path, tail, stop in _segments(paths, thread_id, tail_bytes, report):
        preceding, prior_end = prior_end, None
        try:
            with (_open(path) if tail is None else io.BytesIO(tail)) as stream:
                inherited = False
                for index, line in enumerate(stream):
                    try:
                        # Large messages and tool outputs can contain images. Skip
                        # known native envelopes without decoding their contents.
                        head = line[:168].partition(b'"payload":')[2]
                        if stop is None and head.startswith((b'{"type":"message"', b'{"type":"reasoning"',
                                            b'{"type":"function_call_output"', b'{"type":"custom_tool_call_output"',
                                            b'{"type":"token_count"', b'{"type":"agent_message"')):
                            continue
                        row = json.loads(line)
                        if not isinstance(row, dict):
                            raise ValueError
                        if stop is not None:
                            if type(row.get("ordinal")) is not int:
                                raise ValueError
                            if row["ordinal"] >= stop:
                                break
                            prior_end = row["ordinal"] + 1
                        kind, payload = row.get("type"), row.get("payload")
                        if kind == "event_msg" and isinstance(payload, dict) and payload.get("type") == "thread_settings_applied":
                            if thread_id and payload.get("thread_id") != thread_id:
                                continue
                            kind, payload = "turn_context", payload.get("thread_settings")
                        if kind not in ("session_meta", "turn_context", "token_usage_record", "response_item"):
                            continue
                        if not isinstance(payload, dict):
                            raise ValueError
                        if kind == "session_meta" and thread_id:
                            inherited = payload.get("id") != thread_id
                            if inherited and not index and tail is None:
                                report["invalid_records"] += 1
                                break
                            if not index and not inherited:
                                base = payload.get("history_base")
                                if isinstance(base, dict) and base.get("thread_id") == thread_id:
                                    boundary = base.get("end_ordinal_exclusive")
                                    if boundary and boundary != preceding:
                                        report["missing_history"] = True
                        if inherited:
                            # A full-history fork can include ancestor metadata
                            # inside its own file. Rejoin on the first local receipt.
                            if kind != "token_usage_record" or payload.get("thread_id") != thread_id:
                                continue
                            inherited = False
                        yield kind, payload, row.get("timestamp")
                    except (ValueError, RecursionError):
                        report["invalid_records"] += 1
        except OSError as exc:
            _unreadable(report, exc)


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Expected ISO timestamp")
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _tokens(usage):
    if not isinstance(usage, dict):
        raise ValueError
    i, c, o = (usage.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
    if any(type(n) is not int or not 0 <= n < 2**63 for n in (i, c, o)) or c > i:
        raise ValueError
    if "total_tokens" in usage and (type(usage["total_tokens"]) is not int or usage["total_tokens"] != i + o):
        raise ValueError
    return i, c, o


def read_usage(paths: Iterable[Path], *, thread_id: str | None = None, tail_bytes: int | None = None,
               start: str | None = None, end: str | None = None, model: str | None = None) -> dict:
    """Read oldest to newest, optionally in [start, end) UTC or a shared byte tail.

    Credits cover known models only. Counts are observed calls, not completed work.
    """
    lower = _timestamp(start) if start is not None else None
    upper = _timestamp(end) if end is not None else None
    by_model = {}
    report = dict(by_model=by_model, latest_model="unknown", tool_calls=0, handoff_calls=0, message_calls=0,
                  missing_history=False,
                  inferred_models=0,
                  duplicate_responses=0, invalid_records=0, unpriced_responses=0,
                  unreadable_files=0, truncated=False)
    responses, calls = set(), set()
    for kind, payload, timestamp in _records(list(paths), thread_id, tail_bytes, report):
        if kind == "session_meta":
            continue
        if kind == "response_item" and payload.get("type") not in ("function_call", "custom_tool_call"):
            continue
        try:
            if kind == "token_usage_record" and thread_id and payload.get("thread_id") != thread_id:
                raise ValueError
            if kind == "turn_context":
                if "model" in payload:
                    model = payload["model"]
                continue
            if kind == "token_usage_record":
                key = payload.get("response_id")
                if not isinstance(key, str) or not key:
                    raise ValueError
                i, c, o = _tokens(payload.get("usage"))
                if key not in responses and payload.get("model") is not None:
                    model = payload["model"]
            if lower is not None or upper is not None:
                stamp = _timestamp(timestamp)
                if (lower is not None and stamp < lower) or (upper is not None and stamp >= upper):
                    continue
            if kind == "response_item":
                key = payload.get("call_id")
                if not isinstance(key, str) or not key:
                    raise ValueError
                if key not in calls:
                    calls.add(key)
                    report["tool_calls"] += 1
                    if payload.get("namespace") in (None, "collaboration"):
                        report["handoff_calls"] += int(payload.get("name") in ("spawn_agent", "followup_task"))
                        report["message_calls"] += int(payload.get("name") == "send_message")
                continue
            if key in responses:
                report["duplicate_responses"] += 1
                continue
            responses.add(key)
            label = model if isinstance(model, str) and model in _RATES else "unknown"
            report["inferred_models"] += int(payload.get("model") is None and label != "unknown")
            report["latest_model"] = label
            report["unpriced_responses"] += int(label == "unknown")
            bucket = by_model.setdefault(label, dict(responses=0, input_tokens=0, cached_input_tokens=0, output_tokens=0))
            bucket["responses"] += 1
            bucket["input_tokens"] += i
            bucket["cached_input_tokens"] += c
            bucket["output_tokens"] += o
        except ValueError:
            report["invalid_records"] += 1

    for label, bucket in by_model.items():
        if label == "unknown":
            bucket["unpriced_responses"] = bucket["responses"]
        i, c, o = bucket["input_tokens"], bucket["cached_input_tokens"], bucket["output_tokens"]
        bucket["uncached_input_tokens"] = i - c
        uncached, cached, output = _credits(label, i, c, o)
        bucket.update(uncached_credits=uncached, cached_credits=cached, output_credits=output,
                      standard_credits=round(uncached + cached + output, 8))
    report["current_model"] = model if isinstance(model, str) and model in _RATES else "unknown"
    for key in ("responses", "input_tokens", "cached_input_tokens", "uncached_input_tokens", "output_tokens",
                "uncached_credits", "cached_credits", "output_credits", "standard_credits"):
        report[key] = round(sum(bucket[key] for bucket in by_model.values()), 8)
    return report
