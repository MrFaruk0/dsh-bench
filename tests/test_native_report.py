"""Unit tests for staged native_report module."""

from __future__ import annotations

import html.parser
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "bench"))
import native_report as nr


class _TagCheck(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.attrs = [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag.lower())
        self.attrs.extend(k.lower() for k, _ in attrs)


def _row(task: str, status: str = "ok", passed=True, usage: bool = True, exp: str = "exp-1", **extra):
    base = {
        "experiment_id": exp,
        "task_id": task,
        "status": status,
        "passed": passed,
        "usage_complete": usage,
        "metrics": {"tokens": 100},
        "sources": {"tokens": "meter"},
    }
    base.update(extra)
    return base


class NativeReportTest(unittest.TestCase):
    def test_empty(self):
        rep = nr.build([])
        self.assertEqual((rep["attempted"], rep["successful"], rep["failed"]), (0, 0, 0))
        self.assertIsNone(rep["success_rate"])
        self.assertIsNone(rep["token_coverage"])
        self.assertIsNone(rep["cost"])
        self.assertEqual(rep["attempts"], [])
        self.assertIn("N/A", nr.render(rep))

    def test_aggregates_and_copy(self):
        rows = [
            _row("t1", "ok", True, True, metrics={"tokens": 10, "sec": 1.5}),
            _row("t2", "ok", False, False, metrics={"tokens": None}, sources={"tokens": "missing"}),
            _row("t3", "ok", None, True, metrics={}, sources={}),
            _row("t4", "error", True, False, metrics={"tokens": 5}),
        ]
        rep = nr.build(rows)
        rows[0]["metrics"]["tokens"] = 999
        self.assertEqual(rep["attempts"][0]["metrics"]["tokens"], 10)
        self.assertEqual((rep["attempted"], rep["successful"], rep["failed"]), (4, 1, 3))
        self.assertEqual((rep["success_rate"], rep["token_coverage"], rep["cost"]), (0.25, 0.5, None))

    def test_rejects_invalid_inputs(self):
        for bad in (
            [_row("t1", exp="a"), _row("t2", exp="b")],
            *([_row("t1", **{k: []})] for k in ("events", "raw_events", "raw_event", "raw")),
            ["bad"],
            [_row("t1", passed="yes")],
            [_row("t1", usage=1)],
            [_row("t1", metrics={"t": True})],
            [_row("t1", metrics={"t": float("nan")})],
            [_row("t1", metrics={"t": float("inf")})],
            [_row("t1", sources={"t": 123})],
        ):
            with self.assertRaises(ValueError):
                nr.build(bad)

    def test_render_safe_html_and_sources(self):
        page = nr.render(
            nr.build(
                [
                    _row(
                        "<script>alert(1)</script>",
                        exp='exp" onclick="x()',
                        passed=None,
                        metrics={"lat": None, "k<1>": 2.0},
                        sources={"lat": "src<img>"},
                    )
                ]
            )
        )
        parser = _TagCheck()
        parser.feed(page)
        self.assertNotIn("script", parser.tags)
        self.assertNotIn("img", parser.tags)
        self.assertFalse(any(a.startswith("on") for a in parser.attrs))
        for expected in ("&lt;script&gt;", "src&lt;img&gt;", "k&lt;1&gt;: 2.0", "lat: N/A", "<td>N/A</td>"):
            self.assertIn(expected, page)

    def test_no_conclusions(self):
        page = nr.render(nr.build([_row("t1")])).lower()
        for word in ("winner", "better", "worse", "faster", "regression"):
            self.assertNotIn(word, page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
