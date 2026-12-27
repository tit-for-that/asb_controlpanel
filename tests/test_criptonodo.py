"""Cripto-nodo (panel/criptonodo.py): lectura del JSON, conversión, avisos, aplicación en el panel y asistente de alta.
Todo contra un servidor local de mentira: las IP del JSON de ejemplo no se tocan."""
import copy
import json
import re
import socket
import sys
import tempfile
import threading
import time
import tomllib
import types
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "panel"), str(ROOT / "deploy")]
try:
    import tomlkit  # noqa: F401
    HAVE_TOMLKIT = True
except ImportError:
    HAVE_TOMLKIT = False
    stub = types.ModuleType("tomlkit")
    stub.exceptions = types.SimpleNamespace(TOMLKitError=type("TOMLKitError", (Exception,), {}))
    sys.modules["tomlkit"] = stub
import criptonodo as CN  # noqa: E402
import exploradores as EX  # noqa: E402
import firstboot as FB  # noqa: E402
import panel as app  # noqa: E402

DOC = json.loads((ROOT / "tests/fixtures/cripto_nodos.json").read_text())
MAIN = {"btc": "Mainnet", "xmr": "Mainnet"}


def doc(**paths):
    """El JSON de ejemplo con cambios: doc(monero__rpc__url=None)."""
    d = copy.deepcopy(DOC)
    for path, value in paths.items():
        *parents, last = path.split("__")
        cur = d
        for p in parents:
            cur = cur[p]
        cur[last] = value
    return d


def codes(v):
    return [(w["code"], w["coin"]) for w in v["warnings"]]


class FakeNode:
    """Servidor local; body/status/headers se cambian en cada prueba."""

    def __init__(self, case):
        node = self
        self.body, self.status, self.headers, self.paths, self.drip = json.dumps(DOC).encode(), 200, {}, [], False

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                node.paths.append(self.path)
                self.send_response(node.status)
                for k, v in node.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    for _ in range(200 if node.drip else 1):
                        self.wfile.write(node.body)
                        if node.drip:
                            self.wfile.flush()
                            time.sleep(0.05)
                except OSError:
                    pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.host = f"127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        case.addCleanup(self.srv.server_close)
        case.addCleanup(self.srv.shutdown)


class Address(unittest.TestCase):
    def test_ip_host_or_url(self):
        for value, url in {
            "192.168.10.11": "http://192.168.10.11:8090/api/nodos.json",
            " nodo-cripto.lan ": "http://nodo-cripto.lan:8090/api/nodos.json",
            "192.168.10.11:9000": "http://192.168.10.11:9000/api/nodos.json",
            "fd00::5": "http://[fd00::5]:8090/api/nodos.json",
            "http://192.168.10.11:8090": "http://192.168.10.11:8090/api/nodos.json",
            "http://192.168.10.11:8090/api/nodos.json": "http://192.168.10.11:8090/api/nodos.json",
            "https://nodo.lan/otra/ruta.json?x=1": "https://nodo.lan/otra/ruta.json?x=1",
        }.items():
            with self.subTest(value=value):
                self.assertEqual(CN.address(value), url)

    def test_rejected(self):
        for bad in ("", None, "a b", "ftp://x/y", "file:///etc/passwd", "http://u:p@x/", "http://", "1.2.3.4:99999", "x\ny", "http://x/#a", "a" * 400):
            with self.subTest(bad=bad), self.assertRaises(CN.CriptoError):
                CN.address(bad)


class Fetch(unittest.TestCase):
    def setUp(self):
        self.node = FakeNode(self)

    def fails(self, key, value=None):
        with self.assertRaises(CN.CriptoError) as e:
            CN.fetch(value or self.node.host)
        self.assertEqual(e.exception.key, key)

    def test_reads_it(self):
        self.assertEqual(CN.fetch(self.node.host), DOC)
        self.assertEqual(self.node.paths, ["/api/nodos.json"])

    def test_http_errors(self):
        for status, key in ((404, "no_404"), (500, "http"), (401, "http")):
            self.node.status = status
            self.fails(key)

    def test_redirects_are_not_followed(self):
        other = FakeNode(self)
        self.node.status, self.node.headers = 302, {"Location": f"http://{other.host}/api/nodos.json"}
        self.fails("redirige")
        self.assertEqual(other.paths, [])

    def test_bad_bodies(self):
        for body, key in ((b"<html>", "no_json"), (b"\xff\xfe", "no_json"), (b"[" * 50000, "no_json"), (b"[]", "no_cripto"), (b"{}", "no_cripto"),
                          (b'{"version": 1}', "no_cripto"), (json.dumps(doc(version=2)).encode(), "version"),
                          (json.dumps(doc(version=None)).encode(), "version"), (b" " * (CN.MAX_BYTES + 1), "grande")):
            with self.subTest(body=body[:20]):
                self.node.body = body
                self.fails(key)

    def test_does_not_answer(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.addCleanup(s.close)
        self.fails("rechazada", f"127.0.0.1:{s.getsockname()[1]}")   # nadie escucha
        s.listen()
        with patch.object(CN, "TIMEOUT", 0.3):
            self.fails("tiempo", f"127.0.0.1:{s.getsockname()[1]}")
        self.node.body, self.node.drip = b" ", True   # gotea sin parar: corta el tiempo total
        with patch.object(CN, "DEADLINE", 0.4):
            self.fails("tiempo")


class View(unittest.TestCase):
    def test_example(self):
        v = CN.view(DOC, MAIN)
        self.assertEqual(v["explorers"]["https"], {
            "btc": {"root": "https://192.168.10.11/btc", "tx": "tx", "address": "address"},
            "xmr": {"root": "https://192.168.10.11/xmr", "tx": "tx"}})
        self.assertEqual(v["explorers"]["http"]["btc"]["root"], "http://192.168.10.11/btc")
        self.assertEqual((v["scheme"], v["electrum"], v["monero"]), ("https", "tcp://192.168.10.11:50001", "http://192.168.10.11:18089"))
        self.assertEqual((v["warnings"], v["blocked"], v["name"]), ([], [], "nodo-cripto.lan"))
        self.assertEqual(list(v["chains"]), ["bitcoin", "monero", "knots", "ethereum"])

    def test_scheme_is_http_without_tls(self):
        self.assertEqual(CN.view(doc(tls=None), MAIN)["scheme"], "http")

    def test_other_network_blocks_only_that_coin(self):
        v = CN.view(doc(bitcoin__red="testnet"), MAIN)
        self.assertEqual((codes(v), v["electrum"], v["blocked"]), ([("otra_red", "btc")], None, ["btc"]))
        self.assertEqual(list(v["explorers"]["https"]), ["xmr"])
        self.assertEqual(v["monero"], "http://192.168.10.11:18089")
        self.assertEqual(CN.view(doc(bitcoin__red="testnet"), {"btc": "Testnet", "xmr": "Mainnet"})["blocked"], [])

    def test_stopped_or_syncing(self):
        v = CN.view(doc(bitcoin__activo=False, monero__sincronizado=False), MAIN)
        self.assertEqual(codes(v), [("inactivo", "btc"), ("no_sync", "xmr")])
        self.assertFalse(CN.usable(v, "btc") or CN.usable(v, "xmr"))

    def test_missing_and_null_fields(self):
        for d in ({"version": 1, "bitcoin": {}}, {"version": 1, "monero": {}},
                  {"version": 1, **dict.fromkeys(("nodo", "tls", "monero", "knots", "ethereum")), "bitcoin": dict.fromkeys(DOC["bitcoin"])},
                  {"version": 1, "nodo": [], "tls": "x", "bitcoin": {"electrum": 5, "explorador": [], "red": 7, "bloques": "x"},
                   "monero": {"rpc": {"url": 5}, "explorador": {"https": {"web": 3, "tx": 4}}}}):
            v = CN.view(CN.check(d), MAIN)
            self.assertEqual((v["explorers"], v["scheme"], v["electrum"], v["monero"], v["tls"]), ({}, None, None, None, None))
        self.assertEqual(CN.view(doc(bitcoin__electrum={"host": "10.0.0.2", "puerto_ssl": 50002}), MAIN)["electrum"], "ssl://10.0.0.2:50002")

    def test_password_node_is_not_proposed(self):
        v = CN.view(doc(monero__rpc__requiere_password=True), MAIN)
        self.assertEqual((v["monero"], codes(v)), (None, [("clave", "xmr")]))

    def test_malicious_links_are_dropped(self):
        for tx in ("javascript:alert(1)//{txid}", 'https://x/"><script>/{txid}', "https://u:p@x/tx/{txid}", "https://x/tx/{txid}?a", "https://x/../{txid}"):
            with self.subTest(tx=tx):
                self.assertIsNone(CN.explorer({"tx": tx}, "btc"))
        for url in ("http://a b", "file:///x", "http://u:p@h:1", "http://h:1/x"):
            self.assertIsNone(CN.view(doc(monero__rpc__url=url), MAIN)["monero"])
        self.assertIsNone(CN.view(doc(bitcoin__electrum__host='x"]\n'), MAIN)["electrum"])

    def test_no_web_and_every_scheme_passes_the_panel_validation(self):
        self.assertEqual(CN.explorer({"tx": "http://h:8080/tx/{txid}"}, "btc"), {"root": "http://h:8080", "tx": "tx", "address": "address"})
        with tempfile.TemporaryDirectory() as d:
            ex = EX.Explorers(Path(d) / "e.json")
            for item in CN.view(DOC, MAIN)["explorers"].values():
                got = ex.set(item)
                self.assertEqual({c: {k: v for k, v in got[c].items() if k != "custom"} for c in got}, item)

    def test_changes(self):
        self.assertEqual(CN.changes(DOC, doc(generado="x", bitcoin__bloques=1, ethereum=None)), [])
        self.assertEqual(CN.changes(DOC, doc(bitcoin__electrum__puerto_tcp=60001, monero__sincronizado=False)),
                         [{"key": "bitcoin.electrum.puerto_tcp", "old": "50001", "new": "60001"},
                          {"key": "monero.sincronizado", "old": "true", "new": "false"}])


CONFIG = '''# mi configuración
[bitcoin]
electrum_rpc_urls = ["ssl://respaldo.example:50002", "tcp://192.168.10.11:50001"]
target_block = 3  # comentario
network = "Mainnet"

[monero]
daemon_url = "http://yo:secreto@10.0.0.9:18081"
network = "Mainnet"
'''


class Panel(unittest.TestCase):
    def setUp(self):
        self.node = FakeNode(self)
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.d / "config.toml"
        self.config.write_text(CONFIG)
        self.nets = dict(MAIN)
        self.probe = {"ok": True, "synced": True}
        for k, v in {"HERE": self.d, "CONFIG_FILE": self.config, "NODE_FILE": self.d / "node.json", "CRIPTO_FILE": self.d / "cripto-nodo.json",
                     "EXPLORERS": EX.Explorers(self.d / "e.json"), "asb_validate": lambda t: None, "probe_node": lambda u: self.probe,
                     "effective_config": lambda: tomllib.loads(self.config.read_text()), "_log_change": lambda c: None,
                     "btc_network": lambda: self.nets["btc"].lower(), "xmr_network": lambda: self.nets["xmr"].lower(),
                     "ajustes_data": lambda: {"cripto": app.cripto_data(), "explorers": app.EXPLORERS.get()}}.items():
            self.enterContext(patch.object(app, k, v))

    def act(self, action, **data):
        return app.ajustes_action({"action": "cripto_" + action, **data})

    def read(self):
        return self.act("read", url=self.node.host)

    def test_read_saves_and_changes_nothing(self):
        r = self.read()
        self.assertIsNone(r["diff"])
        saved = json.loads(app.CRIPTO_FILE.read_text())
        self.assertEqual((saved["url"], saved["datos"]), (self.node.host, DOC))
        self.assertAlmostEqual(saved["leido"], time.time(), delta=5)
        self.assertEqual(app.CRIPTO_FILE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.config.read_text(), CONFIG)
        self.assertFalse(r["explorers"]["btc"]["custom"])
        self.assertNotIn("secreto", json.dumps(r))   # la clave del nodo actual no sale hacia el navegador
        self.assertIn(app.CRIPTO_FILE.name, app.BK.PANEL_FILES)

    def test_read_again_tells_the_differences(self):
        self.read()
        self.assertEqual(self.read()["diff"], [])
        self.node.body = json.dumps(doc(monero__rpc__url="http://192.168.10.12:18089")).encode()
        self.assertEqual([d["key"] for d in self.read()["diff"]], ["monero.rpc.url"])

    def test_failed_read_keeps_the_previous_one(self):
        self.read()
        self.node.status = 404
        with self.assertRaisesRegex(app.EditError, "404"):
            self.read()
        self.assertEqual(app.cripto_data()["url"], self.node.host)

    def apply(self, c, keys=(), scheme="http"):
        return self.act("apply", scheme=scheme, keys=list(keys), id=c["id"])

    def test_explorers(self):
        r = self.apply(self.read()["cripto"])
        self.assertEqual(self.config.read_text(), CONFIG)
        self.assertEqual(r["explorers"]["btc"]["root"], "http://192.168.10.11/btc")
        self.assertEqual(r["explorers"]["xmr"]["root"], "http://192.168.10.11/xmr")
        for bad in (None, "ftp", ["http"]):
            with self.assertRaises(app.EditError):
                self.apply(r["cripto"], scheme=bad)
        self.assertEqual((r["cripto"]["using"], r["cripto"]["applied"]), ("http", True))

    def test_config_keeps_everything_else(self):
        c = self.read()["cripto"]
        self.assertEqual([x["key"] for x in c["config"]], ["bitcoin.electrum_rpc_urls", "monero.daemon_url"])
        r = self.apply(c, [x["key"] for x in c["config"]])
        text = self.config.read_text()
        self.assertEqual(text, CONFIG.replace('["ssl://respaldo.example:50002", "tcp://192.168.10.11:50001"]',
                                              '["tcp://192.168.10.11:50001", "ssl://respaldo.example:50002"]')
                         .replace("http://yo:secreto@10.0.0.9:18081", "http://192.168.10.11:18089"))
        self.assertEqual((self.d / r["config_backup"]).read_text(), CONFIG)
        self.assertEqual(r["cripto"]["config"], [])   # ya está puesto: no hay nada que proponer

    def test_without_a_monero_node_of_its_own(self):
        self.config.write_text(CONFIG.replace('daemon_url = "http://yo:secreto@10.0.0.9:18081"\n', ""))
        c = self.read()["cripto"]
        self.assertIsNone(c["config"][1]["old"])   # ahora usa los nodos públicos
        self.apply(c, ["monero.daemon_url"])
        self.assertEqual(tomllib.loads(self.config.read_text())["monero"]["daemon_url"], "http://192.168.10.11:18089")

    def test_only_the_chosen_key(self):
        c = self.read()["cripto"]
        self.apply(c, ["monero.daemon_url", "maker.ask_spread"])
        self.assertIn('electrum_rpc_urls = ["ssl://respaldo.example:50002"', self.config.read_text())

    def test_same_node_with_credentials_is_left_alone(self):
        self.config.write_text(CONFIG.replace("http://yo:secreto@10.0.0.9:18081", "http://yo:secreto@192.168.10.11:18089"))
        self.assertEqual([x["key"] for x in self.read()["cripto"]["config"]], ["bitcoin.electrum_rpc_urls"])

    def test_what_was_seen_is_what_is_applied(self):
        c = self.read()["cripto"]
        self.config.write_text(CONFIG.replace("respaldo.example", "nuevo.example"))
        with self.assertRaises(app.EditError):
            self.apply(c, ["bitcoin.electrum_rpc_urls"])
        self.assertIn("nuevo.example", self.config.read_text())

    def test_other_network_or_not_synced_is_not_applied(self):
        self.nets["btc"] = "Testnet"
        self.node.body = json.dumps(doc(monero__sincronizado=False)).encode()
        c = self.read()["cripto"]
        self.assertEqual([(x["key"], x["ok"]) for x in c["config"]], [("monero.daemon_url", False)])
        self.assertEqual(self.apply(c, ["monero.daemon_url", "bitcoin.electrum_rpc_urls"], scheme=c["scheme"])["applied"], [])
        self.assertEqual(self.config.read_text(), CONFIG)

    def test_config_needs_the_password_and_the_rest_only_the_session(self):
        need = {a: app.needs_panel_password("/api/ajustes", {"action": "cripto_" + a}) for a in ("read", "apply")}
        self.assertEqual(need, {"read": False, "apply": True})

    def test_prices_only_after_applying(self):
        c = self.read()["cripto"]
        self.assertFalse(c["applied"])
        self.assertIsNone(app.cripto_prices_url())
        self.assertIn("error", c["price"])        # el nodo de mentira no da precios: se dice y no impide aplicar
        self.apply(c)
        self.assertEqual(app.cripto_prices_url(), f"http://{self.node.host}/api/prices.json")
        self.assertTrue(self.read()["cripto"]["applied"])
        # Otro nodo leído pero sin aplicar: se sigue usando el anterior.
        app.CRIPTO_FILE.write_text(json.dumps({**json.loads(app.CRIPTO_FILE.read_text()), "url": "10.0.0.1"}))
        self.assertFalse(app.cripto_data()["applied"])
        self.assertEqual(app.cripto_prices_url(), f"http://{self.node.host}/api/prices.json")
        # Lo guardado por el asistente de alta y las versiones anteriores ya estaba aplicado.
        app.CRIPTO_FILE.write_text(json.dumps(CN.record("10.0.0.1", DOC)))
        self.assertEqual(app.cripto_prices_url(), "http://10.0.0.1:8090/api/prices.json")

    def test_a_config_that_fails_leaves_everything_as_it_was(self):
        c = self.read()["cripto"]
        with patch.object(app, "save_config", side_effect=app.EditError("no vale")), self.assertRaises(app.EditError):
            self.apply(c, ["monero.daemon_url"])
        self.assertFalse(app.cripto_data()["applied"])
        self.assertFalse(app.EXPLORERS.get()["btc"]["custom"])

    def test_refresh_updates_explorers_and_only_warns_about_the_nodes(self):
        with patch.object(app.AVISOS, "emit") as emit:
            c = self.read()["cripto"]
            app.cripto_refresh()                  # sin aplicar no se relee
            self.assertEqual(len([p for p in self.node.paths if p.endswith("nodos.json")]), 1)
            self.apply(c, [x["key"] for x in c["config"]])
            config = self.config.read_text()
            app.cripto_refresh()
            emit.assert_not_called()
            text = json.dumps(DOC).replace("192.168.10.11", "192.168.10.77")
            self.node.body = text.encode()
            app.cripto_refresh()
            self.assertEqual(app.EXPLORERS.get()["btc"]["root"], "http://192.168.10.77/btc")
            self.assertEqual(self.config.read_text(), config)
            self.assertEqual([x.args[0] for x in emit.call_args_list], ["price_node"])
            self.assertEqual(len(app.cripto_data()["config"]), 2)
            app.cripto_refresh()                  # se avisa una vez
            self.assertEqual(emit.call_count, 1)
            app.EXPLORERS.set({"btc": {"root": "https://mio.example"}})   # puesto a mano: ya no se toca
            self.node.body = json.dumps(DOC).encode()
            app.cripto_refresh()
            self.assertEqual(app.EXPLORERS.get()["btc"]["root"], "https://mio.example")

    def test_notices(self):
        now = time.time()
        st = {"since": now - 90, "sent": [], "age": 1000, "hold": None, "error": "apagado.", "from": "Kraken", "expires": now + 2600, "expired": False}
        with patch.object(app.PANEL_AVISOS, "deliver") as bell, patch.object(app.AVISOS, "send") as simplex:
            app.price_node_notice(False, {**st, "since": now})
            bell.assert_not_called()              # al arrancar el panel hay un minuto de margen
            app.price_node_notice(False, st)
            app.price_node_notice(False, st)
            self.assertEqual((bell.call_count, simplex.call_count), (1, 0))
            hour = time.strftime("%H:%M", time.localtime(st["expires"]))
            self.assertIn(f"apagado. El atomic_xmr dejará de ofertar a las {hour}", bell.call_args.args[1])
            st["since"] -= 600
            app.price_node_notice(False, st)
            self.assertEqual((bell.call_count, simplex.call_count), (1, 1))
            app.price_node_notice(True, st)
            self.assertEqual((bell.call_count, simplex.call_count), (2, 2))
            # Al precio le queda poco: también por SimpleX sin esperar. Y si ya ha caducado, se dice.
            app.price_node_notice(False, {**st, "since": now - 90, "sent": [], "expires": now + 300})
            app.price_node_notice(False, {**st, "since": now - 90, "sent": [], "expires": now - 5, "expired": True})
            self.assertEqual((bell.call_count, simplex.call_count), (4, 4))
            self.assertIn("caducó", simplex.call_args.args[0])

    def test_link_to_the_node_administration(self):
        c = self.read()["cripto"]
        self.apply(c)
        self.assertEqual(app.cripto_admin(), "http://192.168.10.11:8090/admin#precios")
        d = json.loads(app.CRIPTO_FILE.read_text())
        d["datos"]["nodo"]["panel"] = "javascript:alert(1)"
        app.CRIPTO_FILE.write_text(json.dumps(d))
        self.assertEqual(app.cripto_admin(), f"http://{self.node.host}/admin#precios")

    def test_choose_the_source_from_the_page(self):
        self.apply(self.read()["cripto"])
        prices = json.loads((ROOT / "tests/fixtures/cripto_precios.json").read_text())
        for x in prices["sources"]:
            x["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 30))
        with tempfile.TemporaryDirectory() as tmp:
            p = app.PR.Prices(app.DB.Store(Path(tmp) / "h.sqlite3"), lambda: None, node_url=lambda: app.cripto_prices_url(),
                              fetch_node=lambda url, now: app.PR.parse_node(prices, int(now)), fetch_extremes=lambda u, r: {}, fetch_history=lambda *a: {})
            with patch.object(app, "PRECIOS", p), patch.object(app, "live_quote", return_value=None), patch.object(app, "_log_change") as log:
                p.node_round()
                d = app.precio_fuentes_data()
                self.assertEqual((d["offer"]["label"], d["offer"]["market_sats"]), ("Kraken (nodo-cripto)", 660000))
                r = app.price_sources_action({"node": {"order": ["wagyu", "kraken", "coingecko", "nonkyc", "changenow"], "off": ["nonkyc"], "every": 180}})
                self.assertIn("Wagyu", r["message"])
                self.assertEqual((r["offer"]["market_sats"], r["intervals"]["nodo"]["every"], log.call_count), (655000, 180, 2))
                r = app.price_sources_action({"node": {"order": ["wagyu", "kraken", "coingecko", "nonkyc", "changenow"], "off": [], "swap": "buy"}})
                self.assertEqual((r["offer"]["market_sats"], r["node_sources"]["swap_dir"]), (666223, "buy"))
                self.assertIn("Wagyu · 1 BTC → XMR", r["message"])
                self.assertIn("1 BTC → XMR", r["offer"]["label"])
                self.assertIn({"precio_nodo_swap": {"antes": "1 XMR → BTC", "ahora": "1 BTC → XMR"}}, [c.args[0] for c in log.call_args_list])
                self.assertEqual(app.price_sources_action({"node": {"swap": "sell"}})["offer"]["market_sats"], 655000)
                self.assertFalse(app.price_sources_action({"node": {"reset": True}})["node_sources"]["saved"])
                for bad in ({"order": ["x"], "off": []}, {"every": 5}, {"order": ["kraken"], "off": ["kraken"]}, {"swap": "x"}, {"swap": []}, "x"):
                    with self.subTest(bad=bad), self.assertRaises(app.EditError):
                        app.price_sources_action({"node": bad})
                r = app.price_sources_action({"node": {"use": False}})
                self.assertEqual((r["node"], r["node_configured"], len(r["sources"])), (None, True, 5))
                with self.assertRaises(app.EditError):
                    app.price_sources_action({"node": {"order": ["kraken"], "off": []}})
                self.assertTrue(app.price_sources_action({"node": {"use": True}})["node"]["ok"])

    def test_old_routes(self):
        self.assertEqual({k: app.PAGES[app.MOVED[k]] for k in ("/config", "/panel")}, {"/config": "config.html", "/panel": "panel.html"})
        self.assertEqual(app.PAGES["/config/nodo-cripto"], "nodo-cripto.html")

    def test_damaged_file_is_ignored(self):
        for text in ("{", "[]", '{"url": 5, "leido": 1, "datos": {}}', '{"datos": null}'):
            app.CRIPTO_FILE.write_text(text)
            self.assertIsNone(app.cripto_data())


class Setup(unittest.TestCase):
    def setUp(self):
        self.node = FakeNode(self)
        self.srv = FB.Server(("127.0.0.1", 0), token="t")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, url, lang="es", token="t"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_port}/cripto", json.dumps({"url": url}).encode(),
                                     {"X-Setup": token, "X-Setup-Lang": lang})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_reads_for_the_form(self):
        status, r = self.post(self.node.host)
        self.assertEqual((status, r["electrum"], r["monero"], r["scheme"], r["warnings"]),
                         (200, "tcp://192.168.10.11:50001", "http://192.168.10.11:18089", "https", []))
        self.assertIn("nodo-cripto.lan", r["text"])

    def test_errors_and_warnings_in_the_chosen_language(self):
        self.node.body = json.dumps(doc(bitcoin__red="testnet")).encode()
        r = self.post(self.node.host, "en")[1]
        self.assertIsNone(r["electrum"])
        self.assertEqual(r["warnings"], ["Bitcoin: it is on testnet and atomic_xmr uses mainnet. Nothing from it is applied."])
        self.node.status = 404
        self.assertRegex(self.post(self.node.host, "en")[1], "does not exist")
        self.assertRegex(self.post(self.node.host)[1], "no existe")
        self.assertEqual(self.post(self.node.host, token="otro")[0], 403)

    def test_every_error_has_its_text(self):
        flat = app.I18N.flatten(json.loads((ROOT / "panel/i18n/es.json").read_text()))
        src = (ROOT / "panel/criptonodo.py").read_text()
        used = {"err." + k for k in re.findall(r'CriptoError\("(\w+)"', src)} | {"warn." + k for k in re.findall(r'"code": "(\w+)"', src)}
        used |= {"err." + k for k in ("no_404", "redirige", "http", "tiempo", "dns", "rechazada", "sin_respuesta")}
        self.assertGreater(len(used), 14)
        self.assertEqual([k for k in sorted(used) if "panelcfg.cn." + k not in flat], [])

    @unittest.skipUnless(HAVE_TOMLKIT, "sin tomlkit")
    def test_saved_with_the_setup(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "asb").mkdir()
        for k, v in {"APP": d, "ASB": d / "asb", "READY": d / "configured"}.items():
            self.enterContext(patch.object(FB, k, v))
        self.enterContext(patch.object(FB.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0)))
        form = {"password": "Panel-Password-1", "minimum": "0.001", "maximum": "0.01", "spread": "1",
                "electrum": "tcp://192.168.10.11:50001", "daemon": "http://192.168.10.11:18089"}
        for bad in ({"url": "x"}, {"url": "x", "datos": {}}, "x", {"url": "a b", "datos": DOC}):
            with self.assertRaises(FB.SetupError):
                FB.configure({**form, "cripto": bad})
        self.assertFalse((d / "configured").exists())
        FB.configure({**form, "cripto": {"url": "192.168.10.11", "scheme": "https", "datos": DOC}})
        ex = EX.Explorers(d / "exploradores.json").get()
        self.assertEqual((ex["btc"]["root"], ex["xmr"]["root"]), ("https://192.168.10.11/btc", "https://192.168.10.11/xmr"))
        self.assertEqual((d / "cripto-nodo.json").stat().st_mode & 0o777, 0o600)
        with patch.object(app, "CRIPTO_FILE", d / "cripto-nodo.json"):   # el panel lo encuentra ya leído
            self.assertEqual(app.cripto_saved()["url"], "192.168.10.11")
        conf = tomllib.loads((d / "asb/config.toml").read_text())
        self.assertEqual(conf["monero"]["daemon_url"], "http://192.168.10.11:18089")
        # Sin exploradores elegidos no se toca ese archivo.
        (d / "exploradores.json").unlink()
        FB.configure({**form, "cripto": {"url": "192.168.10.11", "scheme": "", "datos": DOC}})
        self.assertFalse((d / "exploradores.json").exists())


if __name__ == "__main__":
    unittest.main()
