"""Avisos del panel (campana del navegador): búfer de 50, casillas propias, sonido y reparto desde avisos.Avisos.emit."""
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import avisos as AV  # noqa: E402
import avisos_panel as APN  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class Feed(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.feed = APN.PanelFeed(self.dir, AV.EVENTS)

    def test_ring_buffer_and_ids(self):
        for n in range(60):
            self.feed.push(f"aviso {n}", "swap_new")
        d = self.feed.feed(0, full=True)
        self.assertEqual(len(d["items"]), 50)
        self.assertEqual(d["last_id"], 60)
        self.assertEqual(d["items"][0]["text"], "aviso 59")       # el más nuevo primero
        self.assertEqual(d["items"][-1]["id"], 11)
        self.assertEqual(d["unread"], 50)
        self.assertEqual(d["items"][0]["label"], AV.EVENTS["swap_new"][0])
        # Solo los que pasan del último conocido
        self.assertEqual([i["id"] for i in self.feed.feed(58)["items"]], [60, 59])
        self.assertEqual(self.feed.feed(60)["items"], [])
        # Persiste (0600) y sigue numerando tras reiniciar el panel
        self.assertEqual(stat.S_IMODE(os.stat(self.dir / "avisos-panel-state.json").st_mode), 0o600)
        again = APN.PanelFeed(self.dir, AV.EVENTS)
        self.assertEqual(again.push("otro")["id"], 61)

    def test_mark_read(self):
        a, b, _ = (self.feed.push(t) for t in "abc")
        self.assertEqual(self.feed.mark_read([a["id"], str(b["id"]), "x"]), 2)
        self.assertEqual(self.feed.feed()["unread"], 1)
        self.assertEqual(self.feed.mark_read(None), 1)
        self.assertEqual(self.feed.feed()["unread"], 0)

    def test_own_checkboxes_and_sound(self):
        self.feed.save_settings({"events": {"swap_new": False, "nope": True}, "sound": False, "volume": 35, "tone": "suave"})
        s = self.feed.settings()
        self.assertFalse(s["events"]["swap_new"])
        self.assertNotIn("nope", s["events"])
        self.assertEqual((s["sound"], s["volume"], s["tone"]), (False, 35, "suave"))
        self.assertEqual(self.feed.feed()["sound"], {"on": False, "volume": 35, "tone": "suave"})
        for bad in ({"volume": 101}, {"volume": "x"}, {"tone": "sirena"}):
            with self.assertRaises(ValueError):
                self.feed.save_settings(bad)
        self.assertFalse(self.feed.deliver("swap_new", "no"))
        self.assertTrue(self.feed.deliver("swap_end", "sí"))
        self.assertTrue(self.feed.deliver(None, "seguridad: siempre"))
        self.assertEqual([i["text"] for i in self.feed.feed(full=True)["items"]], ["seguridad: siempre", "sí"])
        # Archivo separado del de SimpleX
        self.assertTrue((self.dir / "avisos-panel.json").exists())
        self.assertFalse((self.dir / "avisos.json").exists())


class Emit(unittest.TestCase):
    """Cada canal con sus casillas: SimpleX apagado no deja sin aviso a la campana, y al revés."""

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.swaps = []
        self.bot = AV.Avisos(self.dir, {"swaps": lambda: {"swaps": list(self.swaps)}})
        self.sent = []
        self.enterContext(patch.object(self.bot, "send", side_effect=lambda t, **k: self.sent.append(t)))
        self.feed = APN.PanelFeed(self.dir, AV.EVENTS)
        self.bot.channels.append(self.feed)

    def texts(self):
        return [i["text"] for i in self.feed.feed(full=True)["items"]]

    def test_swaps_fan_out(self):
        sw = {"swap_id": "a1b2c3d4-x", "state": "btc is locked", "btc_amount": 1000, "xmr_amount": 10 ** 12, "start_date": "2026-12-03 9:05:03"}
        self.bot.check_swaps()                       # primera vez: se apunta sin avisar
        self.bot.save_settings({"events": {"swap_new": False}})   # SimpleX sin «Swap nuevo»
        self.swaps = [sw]
        self.bot.check_swaps()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.texts()), 1)
        self.assertIn("a1b2c3d4", self.texts()[0])
        # Al revés: la campana sin «cada cambio de estado», SimpleX con él
        self.feed.save_settings({"events": {"swap_step": False}})
        self.swaps = [dict(sw, state="xmr lock transaction sent")]
        self.bot.check_swaps()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.texts()), 1)

    def test_flags_and_unconditional(self):
        self.bot.save_settings({"events": {"disk": False}})
        self.bot._flag("disk", True, 1, "disco lleno", "disco bien", "disk")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.texts(), ["disco lleno"])
        self.bot.emit(None, "contraseña cambiada")
        self.assertEqual(self.sent, ["contraseña cambiada"])
        self.assertEqual(self.texts()[0], "contraseña cambiada")
        self.bot.notify("rendezvous", "rv")
        self.assertEqual(self.sent[-1], "rv")

    def test_broken_channel(self):
        class Broken:
            def deliver(self, e, t):
                raise RuntimeError("roto")
        self.bot.channels.insert(0, Broken())
        self.bot.emit("asb", "parado")
        self.assertEqual(self.sent, ["parado"])
        self.assertEqual(self.texts(), ["parado"])


class FechaCorta(unittest.TestCase):
    def test_formats(self):
        os.environ["TZ"] = "Europe/Madrid"
        time.tzset()
        try:
            now = 1797557400   # 2026-12-18 01:10 UTC → 02:10 en Madrid
            self.assertEqual(AV.fecha_corta("2026-12-18 0:42:13.5 +00:00:00", now), "hoy 01:42")
            self.assertEqual(AV.fecha_corta("2026-12-17 22:10:00", now), "ayer 23:10")
            self.assertEqual(AV.fecha_corta("2026-03-02 9:05:03", now), "2 mar 2026, 10:05")
            self.assertEqual(AV.fecha_corta("cualquier cosa", now), "cualquier cosa")
            self.assertEqual(AV.fecha_corta(None, now), "—")
        finally:
            os.environ.pop("TZ", None)
            time.tzset()


class Pages(unittest.TestCase):
    def test_routes_and_nav(self):
        src = (ROOT / "panel/panel.py").read_text()
        self.assertIn('"/avisos/panel": "avisos-panel.html"', src)
        self.assertNotIn("session.html", src)
        self.assertIn('"/api/avisos/feed"', src)
        nav = (ROOT / "panel/nav.js").read_text()
        for t in ('["/avisos", n("avisos_simplex", "Avisos SimpleX")]', '["/avisos/panel", n("avisos_panel", "Avisos del panel")]'):
            self.assertIn(t, nav)
        for page in ("avisos.html", "avisos-panel.html"):
            html = (ROOT / "panel" / page).read_text()
            self.assertIn('class="dirtabs"', html)
            self.assertNotIn("/avisos/session", html)
        self.assertIn('>Avisos SimpleX · Panel atomic_xmr</title>', (ROOT / "panel/avisos.html").read_text())
        # Sin sonidos externos: todo con WebAudio
        self.assertNotRegex(nav + (ROOT / "panel/avisos-panel.html").read_text(), r"\.(mp3|ogg|wav)\b")


if __name__ == "__main__":
    unittest.main()
