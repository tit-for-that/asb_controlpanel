import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app

# Lo que escribió el atomic_xmr el 2026-12-06 al rechazar un cliente su comisión de red.
REJECTED = ("Peer sent an error instead of message2\n\nCaused by:\n    Invalid swap fee proposal: Proposed swap fee rate "
            "1000 sat/kvB is outside local limits 2090..=25080 sat/kvB")


class LogHintTests(unittest.TestCase):
    def test_fee_below_the_takers_window_suggests_raising_the_floor(self):
        hint = app.log_hint(REJECTED)
        self.assertIn("propuso 1 sat/vB", hint)
        self.assertIn("entre 2,09 y 25,08 sat/vB", hint)
        self.assertIn("Sube maker.btc_swap_fee_rate_floor_sat_per_vb", hint)

    def test_fee_above_the_takers_window_suggests_lowering_the_multiplier(self):
        hint = app.log_hint("Proposed swap fee rate 9000 sat/kvB is outside local limits 1000..=3000 sat/kvB")
        self.assertIn("propuso 9 sat/vB", hint)
        self.assertIn("Baja maker.btc_swap_fee_rate_multiplier", hint)

    def test_other_messages_have_no_hint(self):
        self.assertIsNone(app.log_hint("Swap setup failed: connection closed"))
        self.assertIsNone(app.log_hint(""))

    def test_dashboard_and_logs_page_carry_the_hint(self):
        lines = [
            {"timestamp": "2026-12-06T04:04:00Z", "level": "WARN",
             "fields": {"message": "Communication error", "error": REJECTED, "peer": "12D3KooW"}},
            {"timestamp": "2026-12-06T04:04:01Z", "level": "WARN",
             "fields": {"message": "Swap setup failed", "error": "other"}},
        ]
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "asb.log"
            log.write_text("".join(json.dumps(x) + "\n" for x in lines))
            with patch.object(app, "LOG_FILE", log):
                recent = app.log_summary()["recent"]
                entries = app.logs_data({})["entries"]
        self.assertIsNone(recent[0]["hint"])
        self.assertIn("comisión de red BTC", recent[1]["hint"])
        self.assertIsNone(entries[0]["hint"])
        self.assertIn("comisión de red BTC", entries[1]["hint"])

    def test_client_hangups_are_not_errors(self):
        """Un cliente que cierra a media petición (normal en Tor) no cuenta como ERROR; un ERROR de verdad sí."""
        gone = "Failed to receive request-response request from peer"
        lines = [
            {"timestamp": "2026-12-15T13:58:22Z", "level": "ERROR",
             "fields": {"message": gone, "error": "ConnectionClosed", "peer": "12D3KooW", "protocol": "/comit/xmr/btc/bid-quote/1.0.0"}},
            {"timestamp": "2026-12-15T13:58:30Z", "level": "ERROR",
             "fields": {"message": gone, "error": "Io(Custom { kind: Other, error: EndReceived(MISC) })", "peer": "12D3KooW"}},
            {"timestamp": "2026-12-15T13:58:40Z", "level": "ERROR",
             "fields": {"message": gone, "error": "Timeout", "peer": "12D3KooW"}},
        ]
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "asb.log"
            log.write_text("".join(json.dumps(x) + "\n" for x in lines))
            with patch.object(app, "LOG_FILE", log):
                s = app.log_summary()
            self.assertEqual(s["counts_in_window"], {"WARN": 0, "ERROR": 0})
            self.assertEqual((s["recent"], s["client_gone"]), ([], 3))
            lines.append({"timestamp": "2026-12-15T13:59:00Z", "level": "ERROR",
                          "fields": {"message": gone, "error": "ResponseOmission", "peer": "12D3KooW"}})
            lines.append({"timestamp": "2026-12-15T13:59:01Z", "level": "ERROR",
                          "fields": {"message": "Failed to persist or start the new swap", "error": "db"}})
            log.write_text("".join(json.dumps(x) + "\n" for x in lines))
            with patch.object(app, "LOG_FILE", log):
                s = app.log_summary()
        self.assertEqual(s["counts_in_window"]["ERROR"], 2)
        self.assertEqual(len(s["recent"]), 2)

    def test_floor_is_editable_between_one_and_three(self):
        specs = app.edit_specs({"maker": {"btc_swap_fee_rate_floor_sat_per_vb": 3}}, {})
        self.assertEqual(specs["maker.btc_swap_fee_rate_floor_sat_per_vb"], ("float", 1, 3))


if __name__ == "__main__":
    unittest.main()
