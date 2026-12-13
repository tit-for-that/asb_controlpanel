import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app

# Lo que escribía el atomic_xmr (hasta la v1.0.30) en cada cotización con la wallet XMR vacía.
RESERVE = {"message": "Failed to generate reserve proof for quote",
           "err": "Timeout while generating reserve proof\n\nCaused by:\n    0: Failed to construct reserve proof\n"
                  "    1: Experienced wallet error (error): `Zero balance`"}


def line(ts, level, **fields):
    return json.dumps({"timestamp": ts, "level": level, "fields": fields}) + "\n"


class LogRepeatTests(unittest.TestCase):
    def run_with(self, lines, fn):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "asb.log"
            log.write_text("".join(lines))
            with patch.object(app, "LOG_FILE", log):
                return fn()

    def lines(self):
        out = []
        for i in range(5):
            out.append(line(f"2026-12-08T10:0{i}:00Z", "WARN", **RESERVE))
            out.append(line(f"2026-12-08T10:0{i}:30Z", "INFO", message="Computed quote", ask_price="0.006 BTC"))
        out.append(line("2026-12-08T10:06:00Z", "WARN", message="Swap setup failed", error="other"))
        return out

    def test_logs_page_collapses_identical_warnings_into_one_row(self):
        entries = self.run_with(self.lines(), lambda: app.logs_data({})["entries"])
        self.assertEqual([e["message"] for e in entries], ["Swap setup failed", RESERVE["message"]])
        rep = entries[1]
        self.assertEqual(rep["count"], 5)
        self.assertEqual(rep["timestamp"], "2026-12-08T10:04:00Z")
        self.assertEqual(rep["first"], "2026-12-08T10:00:00Z")
        self.assertEqual(entries[0]["count"], 1)
        self.assertIn("wallet XMR del atomic_xmr no tiene saldo desbloqueado", rep["hint"])
        self.assertIn("No es un fallo del nodo Monero", rep["hint"])

    def test_different_fields_stay_separate_rows(self):
        lines = [line("2026-12-08T10:00:00Z", "WARN", message="Swap setup failed", error="a"),
                 line("2026-12-08T10:01:00Z", "WARN", message="Swap setup failed", error="b")]
        entries = self.run_with(lines, lambda: app.logs_data({})["entries"])
        self.assertEqual([e["count"] for e in entries], [1, 1])

    def test_limit_counts_rows_and_keeps_counting_their_repeats(self):
        lines = [line(f"2026-12-08T10:{i:02d}:00Z", "WARN", message=f"m{i % 12}") for i in range(48)]
        entries = self.run_with(lines, lambda: app.logs_data({"limit": ["10"]})["entries"])
        self.assertEqual(len(entries), 10)
        self.assertEqual(entries[0]["message"], "m11")
        self.assertEqual(entries[0]["count"], 4)

    def test_reverse_reader_handles_long_utf8_records_and_window_boundary(self):
        lines = ["inicio", "é" * 100000, "final"]
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "asb.log"
            log.write_bytes("\r\n".join(lines).encode())
            self.assertEqual(list(app.newest_log_lines(log)), lines[::-1])
            self.assertEqual(list(app.newest_log_lines(log, 100000)), ["final"])

    def test_latest_quote_matches_summary_with_incomplete_tail(self):
        lines = self.lines() + [line("latest", "INFO", message="Computed quote", extra=3), '{"fields":']
        quote, summary = self.run_with(lines, lambda: (app.latest_log_quote(), app.log_summary()))
        self.assertEqual(quote, {"timestamp": "latest", "extra": 3})
        self.assertEqual(quote, summary["last_quote"])

    def test_search_masks_credentials_and_groups_fields_independent_of_order(self):
        url = "https://user:password@example.org"
        lines = [line("1", "WARN", message="url", a=url, b="x"), line("2", "WARN", message="url", b="x", a=url)]
        def search(q):
            return self.run_with(lines, lambda: app.logs_data({"q": [q]})["entries"])
        self.assertEqual(search("password"), [])
        self.assertEqual(search("example.org")[0]["count"], 2)

    def test_dashboard_recent_collapses_too(self):
        summary = self.run_with(self.lines(), app.log_summary)
        self.assertEqual(summary["counts_in_window"]["WARN"], 6)
        recent = summary["recent"]
        self.assertEqual(len(recent), 2)
        self.assertEqual(recent[1]["count"], 5)
        self.assertEqual(recent[1]["first"], "2026-12-08T10:00:00Z")


if __name__ == "__main__":
    unittest.main()
