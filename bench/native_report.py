"""Build and render safe static HTML reports for sanitized bench rows."""

from __future__ import annotations

import html
import math
from typing import Any, Dict, Iterable, List, Optional

_RAW = frozenset({"events", "raw_events", "raw_event", "raw"})
_CSS = (
    "body{font-family:sans-serif;margin:16px}table{border-collapse:collapse;width:100%;"
    "margin-bottom:16px}th,td{border:1px solid #ccc;padding:6px;text-align:left;vertical-align:top}"
)


def _esc(val: Any) -> str:
    return html.escape("N/A" if val is None else str(val), quote=True)


def _pct(val: Optional[float]) -> str:
    return "N/A" if val is None else f"{val * 100:.1f}%"


def _fmt_map(mapping: Optional[Dict[str, Any]]) -> str:
    return "; ".join(f"{_esc(k)}: {_esc(v)}" for k, v in sorted(mapping.items())) if mapping else "N/A"


def _num_or_none(val: Any) -> bool:
    return val is None or (not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val))


def _clean(row: Any) -> Dict[str, Any]:
    if not isinstance(row, dict) or (_RAW & row.keys()):
        raise ValueError("row must be a sanitized dict without raw events")
    exp, task, status = row.get("experiment_id"), row.get("task_id"), row.get("status")
    passed, usage = row.get("passed"), row.get("usage_complete")
    metrics, sources = row.get("metrics", {}), row.get("sources", {})
    if not all(isinstance(x, str) and x for x in (exp, task, status)):
        raise ValueError("experiment_id, task_id, status must be non-empty strings")
    if (passed is not None and not isinstance(passed, bool)) or not isinstance(usage, bool):
        raise ValueError("passed must be bool/None and usage_complete must be bool")
    if not isinstance(metrics, dict) or not isinstance(sources, dict):
        raise ValueError("metrics and sources must be dicts")
    if any(not isinstance(k, str) or not _num_or_none(v) for k, v in metrics.items()):
        raise ValueError("invalid metric entry")
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in sources.items()):
        raise ValueError("invalid source entry")
    return {
        "experiment_id": exp,
        "task_id": task,
        "status": status,
        "passed": passed,
        "usage_complete": usage,
        "metrics": dict(metrics),
        "sources": dict(sources),
    }


def build(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    attempts: List[Dict[str, Any]] = [_clean(r) for r in rows]
    exp_ids = {a["experiment_id"] for a in attempts}
    if len(exp_ids) > 1:
        raise ValueError("mixed experiment_id values")
    n = len(attempts)
    ok = sum(1 for a in attempts if a["status"] == "ok" and a["passed"] is True)
    cov = sum(1 for a in attempts if a["usage_complete"])
    return {
        "experiment_id": next(iter(exp_ids), None),
        "attempted": n,
        "successful": ok,
        "failed": n - ok,
        "success_rate": (ok / n) if n else None,
        "token_coverage": (cov / n) if n else None,
        "cost": None,
        "attempts": attempts,
    }


def render(report: Dict[str, Any]) -> str:
    body = (
        "".join(
            f"<tr><td>{_esc(a.get('task_id'))}</td><td>{_esc(a.get('status'))}</td>"
            f"<td>{_esc(a.get('passed'))}</td><td>{_esc(a.get('usage_complete'))}</td>"
            f"<td>{_fmt_map(a.get('metrics'))}</td><td>{_fmt_map(a.get('sources'))}</td></tr>"
            for a in report.get("attempts", [])
        )
        or '<tr><td colspan="6">N/A</td></tr>'
    )
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Native Report - '
        f"{_esc(report.get('experiment_id'))}</title><style>{_CSS}</style></head><body>"
        f"<h1>Native Report: {_esc(report.get('experiment_id'))}</h1>"
        "<table><tr><th>Attempted</th><th>Successful</th><th>Failed</th><th>Success rate</th>"
        "<th>Token coverage</th><th>Cost</th></tr>"
        f"<tr><td>{_esc(report.get('attempted'))}</td><td>{_esc(report.get('successful'))}</td>"
        f"<td>{_esc(report.get('failed'))}</td><td>{_pct(report.get('success_rate'))}</td>"
        f"<td>{_pct(report.get('token_coverage'))}</td><td>{_esc(report.get('cost'))}</td></tr></table>"
        "<table><tr><th>Task</th><th>Status</th><th>Passed</th><th>Usage complete</th>"
        f"<th>Metrics</th><th>Sources</th></tr>{body}</table></body></html>"
    )
