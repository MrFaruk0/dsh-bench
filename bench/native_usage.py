"""Strict usage and status summarizer for isolated DSH headless NDJSON runs."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Set, Tuple

_BUCKETS: Tuple[Tuple[str, str], ...] = (
    ("inputTokens", "input_tokens"),
    ("cacheReadTokens", "cache_read_tokens"),
    ("cacheWriteTokens", "cache_write_tokens"),
    ("outputTokens", "output_tokens"),
    ("reasoningTokens", "reasoning_tokens"),
    ("totalTokens", "total_tokens"),
)
_BMAP, _REQ = dict(_BUCKETS), ("inputTokens", "outputTokens")
_TYPES = frozenset({"session", "status", "tool_call", "tool_result", "text", "thinking", "final", "error"})
_ERR_KINDS = frozenset(
    {
        "error",
        "failed",
        "failure",
        "timeout",
        "timed_out",
        "auth_error",
        "rate_limit",
        "rate_limited",
        "provider_error",
        "aborted",
        "cancelled",
        "canceled",
        "interrupted",
    }
)
_ERR_RANK = {"auth_error": 4, "rate_limit": 3, "timeout": 2, "provider_error": 1}
_ERR_RX = (
    (
        "auth_error",
        re.compile(
            r"\b(?:401|403|unauthori[sz]ed|forbidden|auth(?:entication)?[_\s-]*err(?:or)?|invalid[_\s-]*api[_\s-]*key|api[_\s-]*key|missing[_\s-]*credentials?)\b",
            re.I,
        ),
    ),
    (
        "rate_limit",
        re.compile(r"\b(?:429|rate[_\s-]*limit(?:ed)?|too many requests|quota|resource[_\s-]*exhausted)\b", re.I),
    ),
    ("timeout", re.compile(r"\b(?:time(?:d[_\s-]*)?out|deadline[_\s-]*exceeded|etimedout)\b", re.I)),
)
_SUBAGENT_RX = re.compile(
    r"(?:sub[-_]?agent|spawn[-_]?agent|invoke[-_]?agent|antigravity[-_]?agent|agent[-_]?fork|^agent$|^delegate$)",
    re.I,
)


def _nint(v: Any) -> bool:
    return type(v) is int and 0 <= v < 2**53


def _nstr(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _ratio(num: Optional[int], den: Optional[int]) -> Optional[float]:
    return None if (num is None or den is None or den <= 0) else num / den


def _classify(v: Any) -> str:
    parts = [v] if isinstance(v, str) else []
    if isinstance(v, dict):
        for k in ("kind", "code", "status", "message", "error"):
            x = v.get(k)
            if isinstance(x, (str, int)) and not isinstance(x, bool):
                parts.append(str(x))
            elif isinstance(x, dict):
                parts.extend(
                    str(x[s])
                    for s in ("kind", "code", "status", "message")
                    if isinstance(x.get(s), (str, int)) and not isinstance(x.get(s), bool)
                )
    txt = " ".join(parts)
    return next((label for label, rx in _ERR_RX if rx.search(txt)), "provider_error")


def _is_err_reason(r: Any) -> bool:
    return (
        (r.strip().lower() in _ERR_KINDS)
        if isinstance(r, str)
        else (
            isinstance(r, dict)
            and (
                r.get("error") not in (None, False)
                or (isinstance(r.get("kind"), str) and r["kind"].strip().lower() in _ERR_KINDS)
            )
        )
    )


def _pack(
    status: str,
    reason: str,
    counts: Tuple[int, ...] = (0, 0, 0, 0, 0),
    vals: Optional[Dict[str, Optional[int]]] = None,
    srcs: Optional[Dict[str, str]] = None,
    usage_src: str = "none",
    complete: bool = False,
) -> Dict[str, Any]:
    b, s = vals or {d: None for _, d in _BUCKETS}, srcs or {d: "missing" for _, d in _BUCKETS}
    inp, cr, cw, out, reas, tot = (b[d] for _, d in _BUCKETS)
    prompt = (inp + cr + cw) if (inp is not None and cr is not None and cw is not None) else None
    turns, steps, tcalls, tress, terrs = counts
    return {
        "status": status,
        "usage_complete": complete,
        "metrics": {
            "turns": turns,
            "steps": steps,
            "tool_calls": tcalls,
            "tool_results": tress,
            "tool_errors": terrs,
            "input_tokens": inp,
            "cache_read_tokens": cr,
            "cache_write_tokens": cw,
            "output_tokens": out,
            "reasoning_tokens": reas,
            "total_tokens": tot,
            "prompt_tokens": prompt,
            "cache_read_ratio": _ratio(cr, prompt),
            "cache_write_ratio": _ratio(cw, prompt),
            "reasoning_ratio": _ratio(reas, out),
            "output_to_prompt_ratio": _ratio(out, prompt),
        },
        "sources": {"events": "dsh_headless_ndjson", "usage": usage_src, **s, "status_reason": reason},
    }


def _add_usage(usage: Any, totals: Dict[str, int], present: Dict[str, int], bad: Set[str]) -> bool:
    if not isinstance(usage, dict):
        bad.update(_BMAP)
        return False
    ok, step = True, {}
    for src, _ in _BUCKETS:
        val = usage.get(src)
        if src in usage and val is not None:
            if not _nint(val):
                bad.add(src)
                ok = False
                step[src] = None
            else:
                totals[src] += val
                present[src] += 1
                step[src] = val
        else:
            step[src] = None
    inp, out, cr, cw = step["inputTokens"], step["outputTokens"], step["cacheReadTokens"], step["cacheWriteTokens"]
    reas, tot = step["reasoningTokens"], step["totalTokens"]
    if reas is not None and out is not None and reas > out:
        bad.add("reasoningTokens")
        ok = False
    if tot is not None and inp is not None and out is not None:
        base = inp + out + (cr or 0) + (cw or 0)
        if (cr is not None and cw is not None and tot != base) or tot < base:
            bad.add("totalTokens")
            ok = False
    return ok


def summarize(events: list[dict], returncode: int, timed_out: bool = False) -> dict:
    """Validate DSH headless NDJSON events and summarize status and token usage."""
    if not isinstance(events, list) or type(returncode) is not int or type(timed_out) is not bool:
        return _pack("invalid", "invalid_input")
    sid: Optional[str] = None
    in_turn = in_step = final_seen = subagent = usage_bad = False
    cur_t = cur_s = last_t = last_s = None
    turns = steps = tcalls = tress = terrs = 0
    pending: Set[str] = set()
    seen_calls: Set[str] = set()
    inv = err_kind = None
    err_src = "error_event"
    totals, present, bad = {s: 0 for s, _ in _BUCKETS}, {s: 0 for s, _ in _BUCKETS}, set()

    def flag(code: str) -> None:
        nonlocal inv
        inv = inv or code

    def note_err(kind: str, src: str) -> None:
        nonlocal err_kind, err_src
        if err_kind is None or _ERR_RANK[kind] > _ERR_RANK[err_kind]:
            err_kind, err_src = kind, src

    for ev in events:
        if not isinstance(ev, dict):
            flag("invalid_input")
            continue
        et = ev.get("type")
        if not isinstance(et, str) or et not in _TYPES:
            flag("unexpected_event")
            continue
        if ev.get("truncated") and et == "status":
            flag("truncated_status")
        if et == "error":
            note_err(_classify(ev), "error_event")
            continue
        if et != "tool_result" and ev.get("error") not in (None, False):
            note_err(_classify(ev["error"]), "nested_error")
        if final_seen:
            flag("duplicate_event" if et == "final" else "invalid_ordering")
            continue
        if et == "session":
            if sid is not None:
                flag("duplicate_event")
            elif turns or steps or in_turn or in_step:
                flag("invalid_ordering")
            elif not _nstr(ev.get("sessionId")) or not _nstr(ev.get("cwd")):
                flag("invalid_input")
            else:
                sid = ev["sessionId"]
            continue
        if sid is None:
            flag("missing_session")
            continue
        if et != "status" and ev.get("usage") is not None:
            usage_bad = True
            flag("invalid_usage")
        if et == "status":
            ph, t, st = ev.get("phase"), ev.get("turn"), ev.get("step")
            if ph != "step_end" and ev.get("usage") is not None:
                usage_bad = True
                flag("invalid_usage")
            if ph != "turn_end" and ev.get("reason") is not None:
                flag("invalid_ordering")
            if not _nint(t):
                flag("invalid_ordering")
            elif ph == "turn_start":
                if in_turn or in_step or st is not None or (last_t is not None and t <= last_t):
                    flag("duplicate_event" if (last_t is not None and t <= last_t) else "invalid_ordering")
                else:
                    in_turn, cur_t, last_t, last_s, turns = True, t, t, None, turns + 1
            elif ph == "step_start":
                if not in_turn or in_step or t != cur_t or not _nint(st):
                    flag("invalid_ordering")
                elif last_s is not None and st <= last_s:
                    flag("duplicate_event")
                else:
                    in_step, cur_s, last_s = True, st, st
            elif ph == "step_end":
                if not in_turn or not in_step or t != cur_t or st != cur_s:
                    flag("invalid_ordering")
                else:
                    in_step, cur_s, steps = False, None, steps + 1
                    if ev.get("usage") is not None and not _add_usage(ev["usage"], totals, present, bad):
                        usage_bad = True
                        flag("invalid_usage")
            elif ph == "turn_end":
                if not in_turn or in_step or t != cur_t or st is not None or pending:
                    flag("invalid_ordering")
                else:
                    if _is_err_reason(ev.get("reason")):
                        note_err(_classify(ev["reason"]), "nested_error")
                    elif ev.get("reason") != {"kind": "completed"}:
                        flag("invalid_terminal")
                    in_turn, cur_t = False, None
            else:
                flag("invalid_ordering")
        elif et == "tool_call":
            cid, tn = ev.get("callId"), ev.get("tool")
            if not in_turn or not _nstr(cid) or not _nstr(tn):
                flag("invalid_tool_call")
            elif cid in seen_calls:
                flag("duplicate_event")
            else:
                seen_calls.add(cid)
                pending.add(cid)
                tcalls += 1
                if _SUBAGENT_RX.search(tn):
                    subagent = True
                    flag("subagent_tool_call")
        elif et == "tool_result":
            cid = ev.get("callId")
            if not in_turn:
                flag("invalid_ordering")
            elif cid is not None and (not _nstr(cid) or cid not in pending):
                flag(
                    "invalid_tool_result"
                    if not _nstr(cid)
                    else ("duplicate_event" if cid in seen_calls else "invalid_ordering")
                )
            elif cid is None and tress >= tcalls:
                flag("invalid_ordering")
            else:
                if cid is not None:
                    pending.remove(cid)
                tress += 1
                if (
                    ev.get("status") == "error"
                    or ev.get("isError") is True
                    or ev.get("is_error") is True
                    or ev.get("error") not in (None, False)
                ):
                    terrs += 1
        elif et in ("text", "thinking"):
            if not in_turn:
                flag("invalid_ordering")
        elif et == "final":
            final_seen, r = True, ev.get("reason")
            if in_turn or in_step or pending or not turns or not steps:
                flag("invalid_ordering")
            elif ev.get("sessionId") != sid:
                flag("session_mismatch")
            elif not isinstance(ev.get("text"), str):
                flag("invalid_final")
            elif _is_err_reason(r):
                note_err(_classify(r), "nested_error")
            elif not isinstance(r, dict) or r.get("kind") != "completed":
                flag("invalid_final")

    vals, srcs, partial_opt = {}, {}, False
    for src, dst in _BUCKETS:
        if src in bad:
            vals[dst], srcs[dst] = None, "invalid"
        elif steps > 0 and present[src] == steps:
            vals[dst], srcs[dst] = totals[src], "reported"
        elif present[src] > 0:
            vals[dst], srcs[dst] = None, "partial"
            partial_opt = partial_opt or (src not in _REQ)
        else:
            vals[dst], srcs[dst] = None, "missing"
    all_req = steps > 0 and all(srcs[_BMAP[k]] == "reported" for k in _REQ)
    u_src = (
        "invalid"
        if usage_bad
        else (
            "status.step_end"
            if (all_req and not partial_opt)
            else ("partial" if any(present.values()) else "none")
        )
    )
    checks = (
        (timed_out, "timeout", "timed_out"),
        (subagent, "invalid", "subagent_tool_call"),
        (err_kind is not None, err_kind or "", err_src),
        (inv is not None, "invalid", inv or ""),
        (returncode != 0, "invalid", "nonzero_exit"),
        (sid is None, "invalid", "missing_session"),
        (in_turn or in_step or bool(pending) or not turns or not steps, "invalid", "incomplete_session"),
        (not final_seen, "invalid", "missing_final"),
    )
    st, sr = next(((a, b) for cond, a, b in checks if cond), ("ok", "completed"))
    return _pack(
        st,
        sr,
        (turns, steps, tcalls, tress, terrs),
        vals,
        srcs,
        u_src,
        st == "ok" and all_req and not partial_opt and not usage_bad,
    )
