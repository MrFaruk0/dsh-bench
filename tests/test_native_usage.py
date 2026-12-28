"""Tests for native_usage.summarize."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import native_usage  # noqa: E402


def _valid_stream(
    usage_steps=None,
    tools=None,
    sid="sess-secret-123",
    final_reason=None,
    final_text="RAW_ANSWER_TEXT",
    extra=None,
):
    if usage_steps is None:
        usage_steps = [
            {
                "inputTokens": 100,
                "cacheReadTokens": 400,
                "cacheWriteTokens": 50,
                "outputTokens": 80,
                "reasoningTokens": 20,
                "totalTokens": 630,
            }
        ]
    events = [
        {"type": "session", "sessionId": sid, "cwd": "/secret/path"},
        {"type": "status", "phase": "turn_start", "turn": 1},
    ]
    for idx, usage in enumerate(usage_steps, 1):
        events.append({"type": "status", "phase": "step_start", "turn": 1, "step": idx})
        events.append({"type": "thinking", "text": "RAW_THINKING"})
        events.append({"type": "text", "text": "RAW_ASSISTANT_TEXT"})
        if idx == 1 and tools:
            for cid, tname, is_err in tools:
                events.append({"type": "tool_call", "callId": cid, "tool": tname, "input": {"secret": "x"}})
                events.append({"type": "tool_result", "callId": cid, "isError": is_err, "content": "RAW_TOOL"})
        step_end = {"type": "status", "phase": "step_end", "turn": 1, "step": idx}
        if usage is not None:
            step_end["usage"] = usage
        events.append(step_end)
    events.append({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}})
    if extra:
        events.extend(extra)
    events.append(
        {
            "type": "final",
            "sessionId": sid,
            "reason": final_reason if final_reason is not None else {"kind": "completed"},
            "text": final_text,
        }
    )
    return events


def _collect_strings(obj):
    out = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.append(k)
            out.extend(_collect_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_strings(item))
    return out


def test_ok_full_usage_and_no_raw_passthrough():
    events = _valid_stream(
        usage_steps=[
            {
                "inputTokens": 100,
                "cacheReadTokens": 300,
                "cacheWriteTokens": 100,
                "outputTokens": 60,
                "reasoningTokens": 15,
                "totalTokens": 560,
            },
            {
                "inputTokens": 50,
                "cacheReadTokens": 100,
                "cacheWriteTokens": 0,
                "outputTokens": 40,
                "reasoningTokens": 5,
                "totalTokens": 190,
            },
        ],
        tools=[("c1", "read", False), ("c2", "bash", True)],
    )
    res = native_usage.summarize(events, 0)
    assert set(res.keys()) == {"status", "usage_complete", "metrics", "sources"}
    assert res["status"] == "ok"
    assert res["usage_complete"] is True
    m = res["metrics"]
    assert m["turns"] == 1
    assert m["steps"] == 2
    assert m["tool_calls"] == 2
    assert m["tool_results"] == 2
    assert m["tool_errors"] == 1
    assert m["input_tokens"] == 150
    assert m["cache_read_tokens"] == 400
    assert m["cache_write_tokens"] == 100
    assert m["output_tokens"] == 100
    assert m["reasoning_tokens"] == 20
    assert m["total_tokens"] == 750
    assert m["prompt_tokens"] == 650
    assert m["cache_read_ratio"] == pytest.approx(400 / 650)
    assert m["cache_write_ratio"] == pytest.approx(100 / 650)
    assert m["reasoning_ratio"] == pytest.approx(0.2)
    assert m["output_to_prompt_ratio"] == pytest.approx(100 / 650)
    joined = " ".join(_collect_strings(res))
    for secret in (
        "sess-secret-123",
        "/secret/path",
        "RAW_THINKING",
        "RAW_ASSISTANT_TEXT",
        "RAW_TOOL",
        "RAW_ANSWER_TEXT",
        "cost",
        "usd",
        "price",
        "billing",
    ):
        assert secret not in joined


def test_preserves_zeros_and_never_synthesizes_missing_buckets():
    events = _valid_stream(
        usage_steps=[
            {
                "inputTokens": 0,
                "cacheReadTokens": 0,
                "cacheWriteTokens": 0,
                "outputTokens": 0,
                "reasoningTokens": 0,
                "totalTokens": 0,
            }
        ]
    )
    res = native_usage.summarize(events, 0)
    assert res["status"] == "ok"
    assert res["usage_complete"] is True
    m = res["metrics"]
    assert m["input_tokens"] == 0
    assert m["cache_read_tokens"] == 0
    assert m["cache_write_tokens"] == 0
    assert m["output_tokens"] == 0
    assert m["reasoning_tokens"] == 0
    assert m["total_tokens"] == 0
    assert m["prompt_tokens"] == 0
    assert m["cache_read_ratio"] is None
    assert m["reasoning_ratio"] is None

    minimal = _valid_stream(usage_steps=[{"inputTokens": 120, "outputTokens": 30}])
    res2 = native_usage.summarize(minimal, 0)
    assert res2["status"] == "ok"
    assert res2["usage_complete"] is True
    m2 = res2["metrics"]
    assert m2["input_tokens"] == 120
    assert m2["output_tokens"] == 30
    assert m2["cache_read_tokens"] is None
    assert m2["cache_write_tokens"] is None
    assert m2["reasoning_tokens"] is None
    assert m2["total_tokens"] is None
    assert m2["prompt_tokens"] is None
    assert m2["cache_read_ratio"] is None
    assert res2["sources"]["cache_read_tokens"] == "missing"

    partial = _valid_stream(
        usage_steps=[
            {"inputTokens": 100, "cacheReadTokens": 20, "outputTokens": 10},
            {"inputTokens": 50, "outputTokens": 5},
        ]
    )
    res3 = native_usage.summarize(partial, 0)
    assert res3["status"] == "ok"
    assert res3["usage_complete"] is False
    assert res3["metrics"]["cache_read_tokens"] is None
    assert res3["sources"]["cache_read_tokens"] == "partial"


def test_multi_turn_and_post_final_error():
    events = [
        {"type": "session", "sessionId": "s1", "cwd": "/w"},
        {"type": "status", "phase": "turn_start", "turn": 1},
        {"type": "status", "phase": "step_start", "turn": 1, "step": 1},
        {
            "type": "status",
            "phase": "step_end",
            "turn": 1,
            "step": 1,
            "usage": {"inputTokens": 10, "outputTokens": 5},
        },
        {"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}},
        {"type": "status", "phase": "turn_start", "turn": 2},
        {"type": "status", "phase": "step_start", "turn": 2, "step": 1},
        {
            "type": "status",
            "phase": "step_end",
            "turn": 2,
            "step": 1,
            "usage": {"inputTokens": 20, "outputTokens": 15},
        },
        {"type": "status", "phase": "turn_end", "turn": 2, "reason": {"kind": "completed"}},
        {"type": "final", "sessionId": "s1", "reason": {"kind": "completed"}, "text": "done"},
    ]
    res = native_usage.summarize(events, 0)
    assert res["status"] == "ok"
    assert res["metrics"]["turns"] == 2
    assert res["metrics"]["steps"] == 2
    assert res["metrics"]["input_tokens"] == 30
    assert res["metrics"]["output_tokens"] == 20

    after_err = events + [{"type": "error", "message": "503 overloaded"}]
    assert native_usage.summarize(after_err, 0)["status"] == "provider_error"


def test_nonzero_rc_and_timeout():
    events = _valid_stream()
    assert native_usage.summarize(events, 1)["status"] == "invalid"
    assert native_usage.summarize(events, 0, timed_out=True)["status"] == "timeout"
    assert native_usage.summarize(events, 0, timed_out=True)["usage_complete"] is False


@pytest.mark.parametrize(
    "message,expected",
    [
        ("HTTP 401 Unauthorized: SECRET_TOKEN", "auth_error"),
        ("429 Too Many Requests: quota exceeded", "rate_limit"),
        ("503 provider overloaded", "provider_error"),
        ("Request timed out after 30s", "timeout"),
    ],
)
def test_error_classification_and_no_leak(message, expected):
    events = [
        {"type": "session", "sessionId": "s1", "cwd": "/w"},
        {"type": "status", "phase": "turn_start", "turn": 1},
        {"type": "status", "phase": "step_start", "turn": 1, "step": 1},
        {"type": "error", "message": message},
    ]
    res = native_usage.summarize(events, 1)
    assert res["status"] == expected
    assert res["usage_complete"] is False
    assert message not in " ".join(_collect_strings(res))


def test_nested_errors_and_final_reason_invalidate():
    events = _valid_stream(final_reason={"kind": "error", "message": "HTTP 429 rate limit SECRET"})
    res = native_usage.summarize(events, 0)
    assert res["status"] == "rate_limit"
    assert res["usage_complete"] is False
    assert "SECRET" not in " ".join(_collect_strings(res))

    completed_with_err = _valid_stream(final_reason={"kind": "completed", "error": "403 forbidden"})
    assert native_usage.summarize(completed_with_err, 0)["status"] == "auth_error"

    events2 = _valid_stream()
    events2[2]["error"] = {"message": "401 invalid_api_key"}
    assert native_usage.summarize(events2, 0)["status"] == "auth_error"


@pytest.mark.parametrize(
    "tool_name", ["subagent", "subagent_fork", "tool-subagent-codex", "invoke_subagent", "antigravity_agent"]
)
def test_subagent_tool_calls_invalidate(tool_name):
    events = _valid_stream(tools=[("c1", tool_name, False)])
    res = native_usage.summarize(events, 0)
    assert res["status"] == "invalid"
    assert res["sources"]["status_reason"] == "subagent_tool_call"
    assert res["usage_complete"] is False


def test_ordering_duplicates_and_usage_placement():
    bad_usage_pos = _valid_stream()
    bad_usage_pos[1]["usage"] = {"inputTokens": 1, "outputTokens": 1}
    assert native_usage.summarize(bad_usage_pos, 0)["status"] == "invalid"

    dup_session = [{"type": "session", "sessionId": "s1", "cwd": "/w"}] + _valid_stream(sid="s1")
    assert native_usage.summarize(dup_session, 0)["status"] == "invalid"

    dup_final = _valid_stream()
    dup_final.append(dict(dup_final[-1]))
    assert native_usage.summarize(dup_final, 0)["status"] == "invalid"

    bad_order = [
        {"type": "session", "sessionId": "s1", "cwd": "/w"},
        {"type": "status", "phase": "step_start", "turn": 1, "step": 1},
        {"type": "final", "sessionId": "s1", "reason": {"kind": "completed"}, "text": "ok"},
    ]
    assert native_usage.summarize(bad_order, 0)["status"] == "invalid"

    dup_call = _valid_stream(tools=[("c1", "read", False), ("c1", "grep", False)])
    assert native_usage.summarize(dup_call, 0)["status"] == "invalid"

    bad_reas = _valid_stream(usage_steps=[{"inputTokens": 10, "outputTokens": 5, "reasoningTokens": 6}])
    r = native_usage.summarize(bad_reas, 0)
    assert r["status"] == "invalid"
    assert r["metrics"]["reasoning_tokens"] is None

    bad_tot = _valid_stream(
        usage_steps=[
            {
                "inputTokens": 10,
                "cacheReadTokens": 2,
                "cacheWriteTokens": 0,
                "outputTokens": 5,
                "reasoningTokens": 3,
                "totalTokens": 20,
            }
        ]
    )
    assert native_usage.summarize(bad_tot, 0)["status"] == "invalid"
    assert native_usage.summarize(bad_tot, 0)["metrics"]["total_tokens"] is None

    bool_usage = _valid_stream(usage_steps=[{"inputTokens": True, "outputTokens": 1}])
    assert native_usage.summarize(bool_usage, 0)["status"] == "invalid"

    no_usage = _valid_stream(usage_steps=[None])
    r_nu = native_usage.summarize(no_usage, 0)
    assert r_nu["status"] == "ok"
    assert r_nu["usage_complete"] is False
    assert r_nu["metrics"]["input_tokens"] is None

    unhashable_cid = _valid_stream(tools=[("c1", "read", False)])
    unhashable_cid[5]["callId"] = {"bad": 1}
    assert native_usage.summarize(unhashable_cid, 0)["status"] == "invalid"
