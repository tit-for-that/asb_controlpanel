"""Estado → Rendezvous: desactivar/activar nodos (archivo que lee el atomic_xmr) y comprobación de los desactivados."""
import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import rendezvous as RV  # noqa: E402

A = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw"
B = "12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD"
WA = f"/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/{A}"
OA = f"/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/{A}"
WB = f"/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/{B}"


class Parse(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(RV.parse_target(WA), ("discovery.eigenwallet.org", 443, "wss"))
        self.assertEqual(RV.parse_target(OA), ("3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd.onion", 8888, "onion"))
        self.assertEqual(RV.parse_target(f"/dns4/h.example/tcp/9939/p2p/{A}"), ("h.example", 9939, "tor-tcp"))
        self.assertEqual(RV.parse_target(f"/ip4/1.2.3.4/tcp/9939/p2p/{A}"), ("1.2.3.4", 9939, "direct-tcp"))
        self.assertEqual(RV.parse_target(f"/dns4/h.example/tcp/80/ws/p2p/{A}"), ("h.example", 80, "ws"))
        self.assertEqual(RV.parse_target(f"/dns4/h.example/tcp/443/tls/ws/p2p/{A}"), ("h.example", 443, "wss"))
        with self.assertRaises(RV.RendezvousError):
            RV.parse_target(f"/ip4/1.2.3.4/udp/9939/quic-v1/p2p/{A}")

    def test_peer_and_label(self):
        self.assertEqual(RV.peer_of(OA), A)
        self.assertIsNone(RV.peer_of("/dns4/x/tcp/1"))
        self.assertEqual(RV.label_of([OA, WA]), "discovery.eigenwallet.org")
        self.assertEqual(RV.label_of([OA]), "3xl2zfur4t…srl6qd.onion")


class Probe(unittest.TestCase):
    def server(self, reply):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)

        def run():
            c, _ = srv.accept()
            with c:
                c.recv(4096)
                if reply:
                    c.sendall(reply)
        threading.Thread(target=run, daemon=True).start()
        return srv.getsockname()[1]

    def test_tcp_and_websocket(self):
        port = self.server(None)
        self.assertTrue(RV.probe(f"/ip4/127.0.0.1/tcp/{port}/p2p/{A}", None)[0])
        port = self.server(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
        self.assertTrue(RV.probe(f"/ip4/127.0.0.1/tcp/{port}/ws/p2p/{A}", None)[0])
        port = self.server(b"HTTP/1.1 404 Not Found\r\n\r\n")
        ok, detail = RV.probe(f"/ip4/127.0.0.1/tcp/{port}/ws/p2p/{A}", None)
        self.assertFalse(ok)
        self.assertIn("404", detail)

    def test_closed_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertFalse(RV.probe(f"/ip4/127.0.0.1/tcp/{port}/p2p/{A}", None)[0])

    def test_onion_without_tor(self):
        self.assertEqual(RV.probe(OA, None), (None, "Tor del panel no disponible"))

    def test_onion_through_socks(self):
        with patch.object(RV.PR, "tor_up", return_value=True), \
                patch.object(RV.PR, "socks5_connect", return_value=socket.socket()) as c:
            self.assertTrue(RV.probe(OA, ("127.0.0.1", 9050))[0])
        self.assertEqual(c.call_args.args[1:3], ("3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd.onion", 8888))


class Manager(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sent = []
        self.answers = {}
        self.now = [1_000_000]
        self.rv = RV.Rendezvous(self.dir / "config.toml", self.dir / "rv-state.json", lambda: [WA, OA, WB],
                                self.sent.append, proxy=None,
                                probe=lambda a, proxy: self.answers.get(a, (False, "timed out")),
                                clock=lambda: self.now[0])
        # Sin hilos: la comprobación al desactivar se hace en el momento
        self.rv.check_async = lambda peer: self.rv.check(peer) and False

    def file(self):
        return json.loads((self.dir / RV.FILE_NAME).read_text())

    def test_disable_writes_the_file_the_asb_reads_and_checks_at_once(self):
        st = self.rv.set_enabled(B, False)
        self.assertEqual(self.file(), {"disabled": [B]})
        nb = next(n for n in st["nodes"] if n["peer_id"] == B)
        self.assertTrue(nb["disabled"])
        self.assertEqual(nb["name"], "rendezvous.atomicworld.fun")
        self.assertFalse(nb["check"]["ok"])
        self.assertEqual(nb["check"]["t"], 1_000_000)
        self.assertEqual([n["peer_id"] for n in st["nodes"]], [A, B])
        self.assertFalse(next(n for n in st["nodes"] if n["peer_id"] == A)["disabled"])

        st = self.rv.set_enabled(B, True)
        self.assertEqual(self.file(), {"disabled": []})
        self.assertIsNone(next(n for n in st["nodes"] if n["peer_id"] == B)["check"])

    def test_unknown_peer_is_refused(self):
        with self.assertRaises(RV.RendezvousError):
            self.rv.set_enabled("12D3KooWnotinconfig", False)
        self.assertFalse((self.dir / RV.FILE_NAME).exists())

    def test_hourly_check_and_notice_when_it_answers_again(self):
        self.rv.set_enabled(A, False)
        self.assertEqual(self.rv.due(), [])
        self.now[0] += RV.CHECK_EVERY - 1
        self.assertEqual(self.rv.due(), [])
        self.now[0] += 1
        self.assertEqual(self.rv.due(), [A])

        self.answers[OA] = (True, "900 ms")   # el .onion vuelve: con una dirección basta
        c = self.rv.check(A)
        self.assertTrue(c["ok"])
        self.assertEqual(c["back"], self.now[0])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("discovery.eigenwallet.org vuelve a responder; puedes activarlo", self.sent[0])

        # Se avisa una vez: sigue respondiendo y no se repite
        self.now[0] += RV.CHECK_EVERY
        self.rv.check(A)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.rv.state()["nodes"][0]["check"]["back"])

        # Ocultar el aviso del panel
        self.rv.dismiss(A)
        self.assertIsNone(self.rv.state()["nodes"][0]["check"]["back"])

        # Vuelve a fallar y luego responde: otro aviso
        self.answers.clear()
        self.rv.check(A)
        self.answers[WA] = (True, "120 ms")
        self.rv.check(A)
        self.assertEqual(len(self.sent), 2)

    def test_working_when_disabled_does_not_notify(self):
        self.answers[WB] = (True, "80 ms")
        self.rv.set_enabled(B, False)
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.rv.state()["nodes"][1]["check"]["back"])

    def test_unknown_result_is_not_a_failure(self):
        self.answers[WA] = (None, "Tor del panel no disponible")
        self.answers[OA] = (None, "Tor del panel no disponible")
        self.rv.set_enabled(A, False)
        self.assertIsNone(self.rv.state()["nodes"][0]["check"]["ok"])
        self.answers[WA] = (True, "1 ms")
        self.rv.check(A)
        self.assertEqual(self.sent, [])  # no se sabía que fallase

    def test_check_now_only_for_disabled(self):
        with self.assertRaises(RV.RendezvousError):
            self.rv.check_now(A)
        self.rv.set_enabled(A, False)
        self.rv.check_now(A)

    def test_state_survives_restart_and_bad_file(self):
        self.rv.set_enabled(B, False)
        again = RV.Rendezvous(self.dir / "config.toml", self.dir / "rv-state.json", lambda: [WA, OA, WB], self.sent.append)
        self.assertFalse(again.state()["nodes"][1]["check"]["ok"])
        (self.dir / RV.FILE_NAME).write_text("roto")
        st = again.state()
        self.assertIn("No se pudo leer", st["error"])
        self.assertEqual(again.due(), [])
        with self.assertRaises(RV.RendezvousError):
            again.set_enabled(A, False)


class AutoPause(unittest.TestCase):
    """Pausa automática del atomic_xmr sin XMR que ofrecer (rendezvous-pausa.json)."""
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sent = []
        self.now = [1_000_000]
        self.probed = []
        self.rv = RV.Rendezvous(self.dir / "config.toml", self.dir / "rv-state.json", lambda: [WA, OA, WB],
                                self.sent.append, proxy=None,
                                probe=lambda a, proxy: self.probed.append(a) or (False, "timed out"),
                                clock=lambda: self.now[0])
        self.rv.check_async = lambda peer: self.rv.check(peer) and False

    def write(self, **kw):
        (self.dir / RV.PAUSE_FILE).write_text(json.dumps(kw))

    def test_state_reports_the_pause_while_fresh(self):
        self.assertIsNone(self.rv.state()["pause"])
        self.write(paused=True, reason="sin_saldo", since=self.now[0] - 600, checked_at=self.now[0] - 30, max_quantity_sat=0)
        p = self.rv.state()["pause"]
        self.assertTrue(p["paused"] and p["fresh"])
        self.assertEqual(p["reason"], "sin_saldo")
        self.now[0] += RV.PAUSE_FRESH
        self.assertFalse(self.rv.state()["pause"]["fresh"])   # atomic_xmr parado: ya no vale
        (self.dir / RV.PAUSE_FILE).write_text("roto")
        self.assertIsNone(self.rv.state()["pause"])

    def test_paused_nodes_are_not_checked_nor_alarmed(self):
        self.write(paused=True, reason="sin_saldo", since=self.now[0], checked_at=self.now[0])
        for _ in range(3):
            self.now[0] += RV.CHECK_EVERY
            self.assertEqual(self.rv.due(), [])
        self.assertEqual(self.probed, [])
        self.assertEqual(self.sent, [])
        # La pausa no toca la lista de desactivados; un nodo desactivado a mano se sigue comprobando
        self.assertFalse((self.dir / RV.FILE_NAME).exists())
        self.rv.set_enabled(B, False)
        self.assertEqual(self.file_list(), [B])
        self.now[0] += RV.CHECK_EVERY
        self.assertEqual(self.rv.due(), [B])
        self.assertEqual(self.sent, [])

    def file_list(self):
        return json.loads((self.dir / RV.FILE_NAME).read_text())["disabled"]


class OnlyOnion(unittest.TestCase):
    """«Sólo rendezvous .onion»: B solo tiene dirección web, A tiene las dos."""
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.on, self.points, self.probed, self.sent = [False], [WA, OA, WB], [], []

        def probe(a, proxy):
            self.probed.append(a)
            return False, "timed out"
        self.rv = RV.Rendezvous(self.dir / "config.toml", self.dir / "rv-state.json", lambda: self.points, self.sent.append,
                                proxy=None, probe=probe, clock=lambda: 1_000_000, only_onion=lambda: self.on[0])
        self.rv.check_async = lambda peer: self.rv.check(peer) and False

    def test_the_file_follows_the_setting(self):
        f = self.dir / RV.ONION_FILE
        self.rv.sync_only_onion()
        self.assertFalse(f.exists())   # sin marcar nunca, no se crea
        for on in (True, False, True):
            self.on[0] = on
            self.rv.sync_only_onion()
            self.assertEqual(json.loads(f.read_text()), {"only_onion": on})
        f.write_text("roto")
        self.rv.sync_only_onion()
        self.assertEqual(json.loads(f.read_text()), {"only_onion": True})

    def test_ignored_nodes_are_shown_and_not_checked(self):
        self.on[0] = True
        self.rv.set_enabled(B, False)
        self.rv.set_enabled(A, False)
        self.assertEqual(self.probed, [OA])   # B no se prueba, y de A solo la .onion
        st = self.rv.state()
        self.assertTrue(st["only_onion"])
        self.assertEqual({n["peer_id"]: (n["ignored"], n["check"] is None) for n in st["nodes"]}, {A: (False, False), B: (True, True)})
        self.rv.checks.clear()
        self.assertEqual(self.rv.due(), [A])
        self.on[0] = False   # al desmarcar vuelven, con su desactivación a mano
        self.assertEqual(sorted(self.rv.due()), sorted([A, B]))
        self.assertEqual([(n["ignored"], n["disabled"]) for n in self.rv.state()["nodes"]], [(False, True)] * 2)
        self.assertEqual(self.sent, [])

    def test_needs_an_onion_point(self):
        self.rv.check_only_onion()
        for points in ([WA, WB], []):
            with self.assertRaises(RV.RendezvousError):
                self.rv.check_only_onion(points)


class OnlyOnionSetting(unittest.TestCase):
    """La casilla en el panel: contraseña, ajuste (que va en los backups), archivo y validación de config.toml."""
    def setUp(self):
        import panel as app
        self.app, self.dir = app, Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conf = self.dir / "config.toml"
        self.write([WA, OA])
        ps = app.AJ.Settings(self.dir)
        rv = RV.Rendezvous(self.conf, self.dir / "rv-state.json", app._rendezvous_points, lambda t: None, proxy=None,
                           only_onion=lambda: app.PS.get()["rendezvous_only_onion"])
        for p in (patch.object(app, "RENDEZVOUS", rv), patch.object(app, "CONFIG_FILE", self.conf), patch.object(app, "PS", ps),
                  patch.object(app, "_log_change"), patch.object(app, "asb_validate"),
                  patch.object(app, "effective_config", return_value=None)):
            self.enterContext(p)

    def write(self, points):
        self.conf.write_text("[network]\nrendezvous_point = " + json.dumps(points) + "\n")

    def only_onion_file(self):
        return json.loads((self.dir / RV.ONION_FILE).read_text())["only_onion"]

    def test_check_and_uncheck(self):
        before = self.conf.read_text()
        self.assertFalse(self.app.PS.get()["rendezvous_only_onion"])   # de fábrica, sin marcar
        for on in (True, False):
            st = self.app.rendezvous_action({"action": "only_onion", "on": on})
            self.assertEqual((st["only_onion"], self.app.PS.get()["rendezvous_only_onion"], self.only_onion_file()), (on, on, on))
        self.assertEqual(self.conf.read_text(), before)   # config.toml no se toca
        for bad in (None, "true", 1):
            with self.assertRaises(self.app.EditError):
                self.app.rendezvous_action({"action": "only_onion", "on": bad})

    def test_refused_without_an_onion_point(self):
        self.write([WA, WB])
        with self.assertRaises(self.app.EditError) as cm:
            self.app.rendezvous_action({"action": "only_onion", "on": True})
        self.assertIn(".onion", str(cm.exception))
        self.assertFalse(self.app.PS.get()["rendezvous_only_onion"])
        self.assertFalse((self.dir / RV.ONION_FILE).exists())

    def test_the_setting_goes_back_if_the_file_cannot_be_written(self):
        with patch.object(self.app.RENDEZVOUS, "_write", side_effect=PermissionError("no")), self.assertRaises(self.app.EditError):
            self.app.rendezvous_action({"action": "only_onion", "on": True})
        self.assertFalse(self.app.PS.get()["rendezvous_only_onion"])

    def test_the_config_editors_keep_one_onion_point(self):
        text = "[network]\nrendezvous_point = " + json.dumps([WA]) + "\n"
        self.app.check_only_onion_config(text)   # sin marcar, vale
        self.app.rendezvous_action({"action": "only_onion", "on": True})
        with self.assertRaises(self.app.EditError):
            self.app.check_only_onion_config(text)
        self.app.check_only_onion_config("[network]\n")   # sin la clave, los de fábrica
        before = self.conf.read_text()
        with self.assertRaises(self.app.EditError) as cm:
            self.app.save_config({"network.rendezvous_point": [WA]})
        self.assertIn(".onion", str(cm.exception))
        self.assertEqual(self.conf.read_text(), before)

    def test_it_goes_in_the_backups(self):
        import backup
        self.app.rendezvous_action({"action": "only_onion", "on": True})
        self.assertIn("ajustes.json", backup.PANEL_FILES)
        self.assertIs(json.loads((self.dir / "ajustes.json").read_text())["rendezvous_only_onion"], True)


class Routes(unittest.TestCase):
    def test_password_rule_and_avisos_event(self):
        import avisos as AV
        import panel as app
        self.assertIn("rendezvous", AV.EVENTS)
        for a in ("disable", "enable", "check", "dismiss"):  # basta con la sesión del panel
            self.assertFalse(app.needs_panel_password("/api/rendezvous", {"action": a, "peer_id": A}), a)
        for on in (True, False):   # «Sólo rendezvous .onion» sí la pide
            self.assertTrue(app.needs_panel_password("/api/rendezvous", {"action": "only_onion", "on": on}))
        with self.assertRaises(app.EditError):
            app.rendezvous_action({"action": "borrar", "peer_id": A})


if __name__ == "__main__":
    unittest.main()
