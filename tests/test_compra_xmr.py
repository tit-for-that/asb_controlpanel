"""Comprar XMR con la herramienta atomic_btc (antes swap-compra; panel/compra_xmr.py), con un binario falso."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import compra_xmr as CX  # noqa: E402

PEER = "12D3KooWQQeUXdvmB9nNjUzUqtyfdZzBJMhKXMt2NSWJ9e4P1JpN"
XMR = "4" + "A" * 94
SID = "ea030832-3be9-454f-bb98-5ea9a788406b"

# Guarda sus argumentos y contesta según el subcomando, como la herramienta de verdad (JSON en stdout, registros en stderr).
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_ARGS"], "a") as f:
    f.write(json.dumps(args) + "\n")
with open(os.environ["FAKE_ARGS"] + ".login", "a") as f:     # la contraseña del nodo, solo por el entorno
    f.write(json.dumps(os.environ.get("MONERO_DAEMON_LOGIN")) + "\n")
with open(os.environ["FAKE_ARGS"] + ".env", "a") as f:
    f.write(json.dumps({k: v for k, v in os.environ.items() if k.startswith("ATOMIC_BTC_")}) + "\n")
cmd = next(a for a in args if a in ("deposit-address", "new-address", "list-addresses", "balance", "list-sellers", "buy-xmr", "resume",
                                    "cancel-and-refund", "withdraw-btc"))
d = args[args.index("-d") + 1]
os.makedirs(d, exist_ok=True)
if os.environ.get("FAKE_LOCK"):     # como wallet2: la cartera Monero de vigilancia, de uno en uno
    import fcntl
    keys = open(os.path.join(d, "monitoring-wallet.keys"), "a")
    try:
        fcntl.flock(keys, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Error: Failed to create wallet\n\nCaused by:\n    5: Experienced wallet error (critical): "
              '`internal error: "' + keys.name + '" is opened by another wallet program`', file=sys.stderr, flush=True)
        sys.exit(1)
n_file = os.path.join(d, "fake-addresses")
log = lambda msg, **kw: print(json.dumps({"timestamp": "2026-12-03T20:00:00Z", "level": kw.pop("level", "INFO"), "fields": {"message": msg, **kw}}), file=sys.stderr, flush=True)
if cmd == "deposit-address":
    print(json.dumps({"address": "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j"}), flush=True)
    time.sleep(600)   # como la 5.1.0: se cuelga al cerrar la cartera Monero
elif cmd == "new-address":
    n = len(open(n_file).read().split()) if os.path.exists(n_file) else 0
    with open(n_file, "a") as f:
        f.write("tb1qfake{:03d}\n".format(n))
    print(json.dumps({"index": n, "address": "tb1qfake{:03d}".format(n)}), flush=True)
    time.sleep(600)
elif cmd == "list-addresses":
    addrs = open(n_file).read().split() if os.path.exists(n_file) else []
    print(json.dumps([{"index": i, "address": a, "used": i == 0, "balance_sat": 5000 if i == 0 else 0} for i, a in enumerate(addrs)]
                     + [{"index": 99, "address": "tb1qtoolmade", "used": True, "balance_sat": 0}]), flush=True)
    time.sleep(600)
elif cmd == "list-sellers" and "--watch" in args:
    if os.environ.get("FAKE_WATCH_FAIL"):
        log("Failed to create Tor client", level="ERROR")
        sys.exit(1)
    for tor in json.loads(os.environ.get("FAKE_TOR", "[]")):
        print(json.dumps({"t": int(time.time()), "tor": tor}), flush=True)
    snaps = json.loads(os.environ.get("FAKE_SNAPS", "[]"))
    rv = json.loads(os.environ["FAKE_RV"]) if os.environ.get("FAKE_RV") else None
    for sn in snaps:
        print(json.dumps({"t": int(time.time()), "sellers": sn, "hidden_makers": int(os.environ.get("FAKE_HIDDEN", "0")), **({"rendezvous": rv} if rv is not None else {})}), flush=True)
        time.sleep(0.2)
    time.sleep(600)
elif cmd == "balance":
    log("Checked Bitcoin balance", balance="BalanceSplit { total: 1300000 SAT, spendable: 1234567 SAT, reserved: 0 SAT }")
elif cmd == "list-sellers":
    print(json.dumps([{"peer_id": "%(peer)s", "multiaddr": "/onion3/abc:9939/p2p/%(peer)s", "version": "5.1.0",
                       "price": "0.00690000 BTC", "price_sat": 690000, "min_quantity_sat": 100000, "max_quantity_sat": 2000000},
                      {"peer_id": "12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "multiaddr": "/dns4/x/tcp/1/p2p/12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                       "price_sat": 680000, "min_quantity_sat": 0, "max_quantity_sat": 0}]))
elif cmd in ("buy-xmr", "resume"):
    log("Starting buy_xmr", swap_id="%(sid)s")
if cmd in ("buy-xmr", "resume", "withdraw-btc"):
    if os.environ.get("FAKE_SLEEP"):
        time.sleep(float(os.environ["FAKE_SLEEP"]))
    if os.environ.get("FAKE_PROOF"):
        log("No swap was started: x [reserve_proof:" + os.environ["FAKE_PROOF"] + "]", level="ERROR")
        sys.exit(1)
    if os.environ.get("FAKE_FAIL"):
        log("Network error", level="ERROR")
        sys.exit(1)
''' % {"peer": PEER, "sid": SID}


class CompraTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        b = self.tmp / "bin" / "atomic_btc"
        b.parent.mkdir()
        b.write_text(FAKE)
        b.chmod(0o755)
        self.args = self.tmp / "args.jsonl"
        self.env = {CX.BIN_ENV: str(b), "FAKE_ARGS": str(self.args)}
        self.old = {k: os.environ.get(k) for k in list(self.env) + ["FAKE_SLEEP", "FAKE_FAIL", "FAKE_PROOF", "FAKE_SNAPS", "FAKE_WATCH_FAIL", "FAKE_RV", "FAKE_LOCK", "FAKE_HIDDEN", "FAKE_TOR"]}
        os.environ.update(self.env)
        self.addCleanup(self._restore)
        self.checked, self.recorded, self.enabled, self.net, self.reserved, self.book = [], [], True, "testnet", {}, []
        self.c = self.new()
        self.addCleanup(lambda: [c._watch_kill() for c in self.made])

    def _restore(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    made = []

    electrum = ["ssl://electrum.example:50002"]
    tor = None       # SOCKS del Tor del panel
    node = None
    off = None       # asb_off(): None = atomic_xmr en marcha; si no, el texto de por qué no
    pause = False

    def new(self, xmr=XMR):
        c = CX.Compra(self.tmp / "compra", self.tmp / "panel", network=lambda: self.net,
                         electrum_urls=lambda: self.electrum, tor_proxy=lambda: self.tor, monero_node=lambda: self.node,
                         xmr_address=lambda: xmr, check_withdraw=lambda a, s: self.checked.append((a, s)),
                         withdraw_enabled=lambda: self.enabled, record=self.recorded.append,
                         reserve=self.reserved.__setitem__, release=lambda k: self.reserved.pop(k, None),
                         on_deposit=self.book.append, asb_off=lambda: self.off, asb_pause=lambda: self.pause)
        self.made = self.made + [c]
        return c

    def wait(self, c=None):
        c = c or self.c
        for _ in range(300):
            if not c.state()["job"]:
                return c.state()
            time.sleep(0.05)
        self.fail("la orden no terminó")

    def last_args(self):
        return json.loads(self.args.read_text().splitlines()[-1])

    def test_deposit_address_and_balance(self):
        self.c.act({"action": "direccion"})
        st = self.wait()
        self.assertEqual(st["deposit"], "tb1qfake000")
        a = self.last_args()
        self.assertEqual(a[:4], ["--testnet", "-d", str(self.tmp / "compra" / "datos"), "--json"])
        self.c.act({"action": "saldo"})
        st = self.wait()
        self.assertEqual((st["balance"], st["balance_total"]), (1234567, 1300000))
        # el estado se guarda: otro arranque del panel lo ve
        self.assertEqual(self.new().state()["deposit"], st["deposit"])

    def until(self, cond, c=None, n=300):
        for _ in range(n):
            if cond():
                return
            time.sleep(0.05)
        self.fail("no pasó")

    def test_first_address_created_when_the_page_is_opened(self):
        st = self.c.state(view=True)
        self.assertEqual(st["job"]["kind"], "direccion")
        st = self.wait()
        self.assertEqual((st["deposit"], [a["address"] for a in st["addresses"]]), ("tb1qfake000", ["tb1qfake000"]))
        self.assertEqual(st["addresses"][0]["index"], 0)
        self.assertEqual(self.book, ["tb1qfake000"])                      # a la libreta
        self.assertIn("new-address", self.args.read_text())
        self.assertEqual(st["history"], [])                                # la automática no llena el historial
        self.c.watch_stop()
        self.c.state(view=True)                                            # ya hay dirección: no se crea otra
        self.c.watch_stop()
        self.assertEqual(len(self.wait()["addresses"]), 1)

    def test_new_and_choose_address(self):
        self.c.act({"action": "nueva_direccion"})
        self.wait()
        self.c.act({"action": "nueva_direccion"})
        st = self.wait()
        self.assertEqual(st["deposit"], "tb1qfake001")                    # la nueva pasa a ser la de depósito
        self.assertEqual([a["address"] for a in st["addresses"]], ["tb1qfake000", "tb1qfake001"])
        self.c.act({"action": "elegir_direccion", "address": "tb1qfake000"})
        self.assertEqual(self.c.state()["deposit"], "tb1qfake000")
        self.assertEqual(self.book[-1], "tb1qfake000")
        with self.assertRaises(CX.CompraError):                           # solo las de la herramienta
            self.c.act({"action": "elegir_direccion", "address": "tb1qotra"})
        self.assertEqual(self.new().state()["deposit"], "tb1qfake000")      # se guarda

    def test_address_balances(self):
        for _ in range(2):
            self.c.act({"action": "nueva_direccion"})
            self.wait()
        self.c.act({"action": "saldos"})
        st = self.wait()
        self.assertTrue(st["last"]["ok"])
        self.assertIn("list-addresses", self.last_args())
        a = {x["address"]: x for x in st["addresses"]}
        self.assertEqual((a["tb1qfake000"]["balance_sat"], a["tb1qfake000"]["used"]), (5000, True))
        self.assertEqual((a["tb1qfake001"]["balance_sat"], a["tb1qfake001"]["used"]), (0, False))
        self.assertIn("tb1qtoolmade", a)                                    # las que creó la herramienta también salen
        self.assertEqual(st["deposit"], "tb1qfake001")                     # leer saldos no cambia la elegida
        self.assertTrue(st["addr_at"])

    def test_old_single_address_is_migrated(self):
        d = self.tmp / "compra"
        d.mkdir(parents=True, exist_ok=True)
        (d / "estado.json").write_text(json.dumps({"deposit": "tb1qvieja", "deposit_at": 100, "net": "testnet",
                                                   "settings": {"sellers_wait": 120, "margin_pct": 1}}))
        st = self.new().state()
        self.assertEqual((st["deposit"], st["addresses"]), ("tb1qvieja", [{"index": None, "address": "tb1qvieja", "created_at": 100}]))
        self.assertEqual({k: st["settings"][k] for k in ("auto_resume", "margin_pct")}, {"auto_resume": True, "margin_pct": 1})
        self.assertEqual(set(st["settings"]), {*CX.SETTINGS, "rendezvous_default", "monero_login"})   # el ajuste de la búsqueda suelta ya no existe

    def seller(self, peer, price, mx=2000000):
        return {"peer_id": peer, "multiaddr": f"/onion3/abc:9939/p2p/{peer}", "version": "5.1.0", "price_sat": price,
                "min_quantity_sat": 100000, "max_quantity_sat": mx}

    def test_watcher_merges_snapshots(self):
        P2 = "12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        os.environ["FAKE_SNAPS"] = json.dumps([[self.seller(PEER, 690000)], [self.seller(PEER, 691000), self.seller(P2, 680000, 0)]])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]   # ya hay dirección
        self.c.state(view=True)
        st = self.c.state()
        self.assertTrue(st["watch"]["running"])
        self.until(self.args.exists)
        a = self.last_args()
        self.assertEqual(a[4:7], ["list-sellers", "--watch", "--enable-tor"])
        self.until(lambda: len(self.c.state()["sellers"] or []) == 2)
        st = self.c.state()
        s = {x["peer_id"]: x for x in st["sellers"]}
        self.assertEqual((s[PEER]["price"], s[PEER]["min"], s[PEER]["max"]), (691000, 100000, 2000000))   # la última foto manda
        self.assertFalse(s[PEER]["stale"])
        self.assertEqual(st["watch"]["count"], 2)
        self.c.watch_stop()
        self.assertFalse(self.c.state()["watch"]["running"])
        self.assertIsNone(self.c.state()["watch"]["error"])                 # parada a propósito: no es un error

    def test_watcher_follows_after_prune_empties_its_output(self):
        """prune_logs vacía la salida de la búsqueda si crece mucho: el lector vuelve al principio y sigue."""
        P2 = "12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        os.environ["FAKE_SNAPS"] = json.dumps([[self.seller(PEER, 690000)]])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(lambda: len(self.c.state()["sellers"] or []) == 1)
        out = Path(self.c.st["watch"]["out_file"])
        with open(out, "ab") as f:          # crece por encima del límite
            f.truncate(CX.JOB_LOG_MAX_BYTES + 1)
        self.c.prune_logs()
        self.assertEqual(out.stat().st_size, 0)
        time.sleep(1.5)                     # el lector ve que ha encogido
        with open(out, "a") as f:
            f.write(json.dumps({"t": int(time.time()), "sellers": [self.seller(PEER, 690000), self.seller(P2, 680000)]}) + "\n")
        self.until(lambda: len(self.c.state()["sellers"] or []) == 2)
        self.c.watch_stop()

    def test_merge_stale_and_expiry(self):
        P2 = "12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        now = time.time()
        self.c.merge_sellers([self.seller(PEER, 690000), self.seller(P2, 680000)], now - CX.SELLERS_KEEP + 60)
        self.c.merge_sellers([self.seller(PEER, 690000)], now - 600)
        self.c.merge_sellers([{"peer_id": "malo"}], now)
        st = self.c.state()
        s = {x["peer_id"]: x for x in st["sellers"]}
        self.assertEqual(set(s), {PEER, P2})
        self.assertTrue(s[PEER]["stale"] and s[P2]["stale"])               # sin contestar desde hace más de 5 min
        self.assertEqual(s[PEER]["first_seen"], int(now - CX.SELLERS_KEEP + 60))
        self.c.merge_sellers([self.seller(PEER, 700000)], now + 120)        # P2 pasa de las 24 h: se olvida
        s = {x["peer_id"]: x for x in self.c.state()["sellers"]}
        self.assertEqual(set(s), {PEER})
        self.assertFalse(s[PEER]["stale"])

    def test_watcher_paused_during_an_order_and_restarted(self):
        os.environ["FAKE_SNAPS"] = json.dumps([[self.seller(PEER, 690000)]])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(lambda: self.c.state()["sellers"])
        first = self.c.wproc.pid
        os.environ["FAKE_SLEEP"] = "1"
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.assertFalse(CX._pid_alive(first))                             # un solo proceso de la herramienta
        st = self.c.state()
        self.assertTrue(st["watch"]["paused"] and not st["watch"]["running"])
        with self.assertRaises(CX.CompraError):                           # buscar de nuevo, no mientras hay orden
            self.c.act({"action": "buscar"})
        self.wait()
        self.until(lambda: self.c.state()["watch"]["running"])               # vuelve sola al terminar la orden
        self.assertNotEqual(self.c.wproc.pid, first)
        self.assertEqual(self.c.state()["history"][0]["kind"], "compra")

    def test_watcher_stops_when_nobody_looks_and_reports_errors(self):
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.assertTrue(self.c.state()["watch"]["running"])
        self.c.wanted_until = time.time() - 1                              # 30 min sin mirar la página
        self.c.watch_tick()
        self.assertFalse(self.c.state()["watch"]["running"])
        os.environ["FAKE_WATCH_FAIL"] = "1"
        self.c.act({"action": "buscar"})
        self.until(lambda: not self.c.state()["watch"]["running"] and self.c.state()["watch"]["error"])
        self.assertIn("Tor", self.c.state()["watch"]["error"])
        self.c.watch_tick()                                                 # no se relanza enseguida
        self.assertFalse(self.c.state()["watch"]["running"])

    def test_buy_always_to_the_asb_address(self):
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": f"/onion3/abc:9939/p2p/{PEER}", "max_price": "0.0069",
                    "receive_address": "otra"})
        st = self.wait()
        a = self.last_args()
        self.assertEqual(a[a.index("--receive-address") + 1], XMR)
        self.assertEqual(a[a.index("--max-price") + 1], "0.00690000")
        self.assertIn("--no-apollo", a)
        self.assertEqual(a[a.index("--seller") + 1], f"/onion3/abc:9939/p2p/{PEER}")
        self.assertEqual(st["last"]["swap_id"], SID)
        self.assertTrue(st["last"]["ok"])

    def logins(self):
        return [json.loads(x) for x in Path(str(self.args) + ".login").read_text().splitlines()]

    def test_asb_node_with_login_goes_through_the_environment(self):
        """El nodo del asb con usuario y contraseña: la url sin credenciales en la orden y el login en
        MONERO_DAEMON_LOGIN (no se ve en ps); el estado nunca lleva la contraseña."""
        self.node = ("http://node.example:18089", "alice:s3cr:et")
        os.environ[CX.LOGIN_ENV] = "heredado:no"
        self.addCleanup(os.environ.pop, CX.LOGIN_ENV, None)
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": f"/onion3/abc:9939/p2p/{PEER}", "max_price": "0.0069"})
        self.wait()
        a = self.last_args()
        self.assertEqual(a[a.index("--monero-node-address") + 1], "http://node.example:18089")
        self.assertFalse(any("s3cr" in x for x in a))
        self.assertEqual(self.logins()[-1], "alice:s3cr:et")
        st = self.c.state()
        self.assertEqual((st["monero_node"], st["monero_login"]), ("http://node.example:18089", True))
        self.assertNotIn("s3cr", json.dumps(st))

    def test_node_without_login_and_no_node(self):
        os.environ[CX.LOGIN_ENV] = "heredado:no"            # nunca se pasa un login que no sea del nodo elegido
        self.addCleanup(os.environ.pop, CX.LOGIN_ENV, None)
        for node, want in [("http://127.0.0.1:18081", ["--monero-node-address", "http://127.0.0.1:18081"]),
                           (("https://node.example:443/", None), ["--monero-node-address", "https://node.example:443/"]),
                           (None, []), (("http://user:pw@node.example:18089", "user:pw"), []),
                           ("node.example:18089", [])]:
            self.node = node
            self.assertEqual(self.c._xmr_opts(), want, node)
            self.assertNotIn(CX.LOGIN_ENV, self.c._env("saldo"))
            self.assertEqual(self.c.state()["monero_login"], False)
        self.node = "http://127.0.0.1:18081"
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        self.assertIsNone(self.logins()[-1])

    def test_buy_validation(self):
        bad = [{"peer_id": "nope", "max_price": "0.0069"},
               {"peer_id": PEER, "multiaddr": "/onion3/abc:9939/p2p/12D3KooWotroAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "max_price": "0.0069"},
               {"peer_id": PEER, "max_price": "abc"}, {"peer_id": PEER, "max_price": "2"}, {"peer_id": PEER, "max_price": "0"}]
        for d in bad:
            with self.subTest(d=d), self.assertRaises(CX.CompraError):
                self.c.act({"action": "compra", **d})
        with self.assertRaises(CX.CompraError):
            self.new(xmr=None).act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.assertFalse(self.args.exists())

    def test_one_order_at_a_time_and_stop(self):
        os.environ["FAKE_SLEEP"] = "30"
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        with self.assertRaises(CX.CompraError):
            self.c.act({"action": "saldo"})
        for _ in range(200):                                              # el swap_id se lee del registro en cuanto sale
            if (self.c.state()["job"] or {}).get("swap_id"):
                break
            time.sleep(0.05)
        self.assertEqual(self.c.state()["job"]["swap_id"], SID)
        self.c.act({"action": "detener"})
        st = self.wait()
        self.assertTrue(st["last"]["stopped"])
        self.assertFalse(st["last"]["ok"])
        self._db({"Bob": {"BtcLocked": {}}})
        self.assertIsNone(self.c.resume_pending(time.time() + 9999))   # detenida a propósito: no se reanuda sola
        self.assertTrue(self.c.state()["swaps"][0]["paused"])
        os.environ.pop("FAKE_SLEEP")
        self.c.act({"action": "reanudar", "swap_id": SID})                # reanudar a mano quita la marca
        self.wait()
        self.assertFalse(self.c.state()["swaps"][0]["paused"])

    def _db(self, state):
        d = self.tmp / "compra" / "datos" / "testnet"
        d.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(d / "sqlite")
        c.execute("create table if not exists swap_states (id integer primary key, swap_id text, entered_at text, state text)")
        c.execute("insert into swap_states (swap_id, entered_at, state) values (?, ?, ?)", (SID, "2026-12-03 20:00:00", json.dumps(state)))
        c.commit()
        c.close()

    def stray(self, *cmd):
        """Un proceso de la herramienta que el panel no conoce, con la cartera Monero abierta."""
        d = self.tmp / "compra" / "datos"
        p = subprocess.Popen([os.environ[CX.BIN_ENV], "--testnet", "-d", str(d), "--json", *cmd], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        for _ in range(100):
            if (d / "monitoring-wallet.keys").exists():
                break
            time.sleep(0.05)
        time.sleep(0.1)
        return p

    def test_page_refresh_does_not_restart_the_search_under_an_order(self):
        """v1.0.89: con la página refrescándose, la búsqueda volvía a arrancar mientras se preparaba la orden."""
        os.environ["FAKE_LOCK"] = "1"
        self.c.act({"action": "nueva_direccion"})
        self.wait()
        done = threading.Event()

        def refresh():
            while not done.is_set():
                self.c.state(view=True)
                time.sleep(0.01)
        pages = [threading.Thread(target=refresh, daemon=True) for _ in range(3)]
        for t in pages:
            t.start()
        try:
            for _ in range(3):
                for _ in range(100):
                    if self.c.state()["watch"]["running"]:
                        break
                    time.sleep(0.05)
                time.sleep(0.2)
                self.c.act({"action": "nueva_direccion"})
                st = self.wait()
                self.assertTrue(st["last"]["ok"], st["last"])
        finally:
            done.set()
            for t in pages:
                t.join()
        self.assertEqual(len(self.c.state()["addresses"]), 4)

    def test_two_orders_at_the_same_time_only_one_starts(self):
        os.environ["FAKE_LOCK"] = "1"
        res, gate = [], threading.Barrier(2)

        def go():
            gate.wait()
            try:
                res.append(self.c.act({"action": "nueva_direccion"})["ok"])
            except CX.CompraError as e:
                res.append(str(e))
        ts = [threading.Thread(target=go) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(res.count(True), 1, res)
        self.assertTrue(self.wait()["last"]["ok"])

    def test_stray_search_is_closed_before_an_order(self):
        os.environ["FAKE_LOCK"] = "1"
        p = self.stray("list-sellers", "--watch")
        self.c.act({"action": "nueva_direccion"})
        self.assertTrue(self.wait()["last"]["ok"])
        self.assertIsNotNone(p.poll())

    def test_stray_swap_is_never_killed(self):
        os.environ.update(FAKE_LOCK="1", FAKE_SLEEP="60")
        p = self.stray("resume", "--swap-id", SID)
        with patch.object(CX, "BUSY_WAIT", 0.5):
            for a in ({"action": "nueva_direccion"}, {"action": "reanudar", "swap_id": SID}):
                with self.assertRaisesRegex(CX.CompraError, CX.i18n.tr("compra.err.cartera_ocupada")[:40]):
                    self.c.act(a)
        self.c.view()
        self.assertFalse(self.c.state()["watch"]["running"])
        self.assertIsNone(p.poll())
        self.assertIsNone(self.c.launching)      # tras el rechazo se puede volver a pedir

    def test_busy_wallet_gives_a_clear_message_and_no_dump(self):
        os.environ.update(FAKE_LOCK="1", FAKE_SLEEP="60")
        self.stray("resume", "--swap-id", SID)
        with patch.object(CX, "_tool_procs", lambda d: []):     # p. ej. sin /proc: choca de verdad
            self.c.act({"action": "nueva_direccion"})
            last = self.wait()["last"]
        self.assertFalse(last["ok"])
        self.assertEqual(last["error"], CX.i18n.tr("compra.err.cartera_ocupada"))
        self.assertFalse(last.get("log"))

    def test_swaps_from_the_tool_database(self):
        self._db({"Bob": {"Started": {"btc_amount": 1}}})
        self._db({"Bob": {"BtcLocked": {"state3": {}}}})
        s = self.c.swaps()
        self.assertEqual((s[0]["swap_id"], s[0]["state"], s[0]["done"]), (SID, "BtcLocked", False))
        self._db({"Bob": {"Done": {"XmrRedeemed": {"tx_lock_id": "x"}}}})
        s = self.c.swaps()
        self.assertEqual((s[0]["state"], s[0]["done"]), ("XmrRedeemed", True))
        tl = s[0]["timeline"]   # los pasos con la hora de la base de datos (UTC) y el texto del estado
        self.assertEqual([(x["state"], x["status"], x["at"]) for x in tl["steps"]],
                         [("Started", "done", 1796328000), ("BtcLocked", "done", 1796328000), ("XmrRedeemed", "done", 1796328000)])
        self.assertEqual((tl["outcome"], s[0]["label"]), ("Completado", "XMR recibido: compra terminada"))
        self.assertNotIn("history", s[0])

    def test_resume_after_panel_restart(self):
        os.environ["FAKE_FAIL"] = "1"
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        os.environ.pop("FAKE_FAIL")
        again = self.new()
        self.assertIsNone(again.resume_pending())                         # acaba de fallar: espera antes de reintentar
        self.assertTrue(again.resume_pending(time.time() + 61))
        self.wait(again)
        a = self.last_args()
        self.assertEqual(a[a.index("--swap-id") + 1], SID)
        self.assertIn("resume", a)
        self.assertNotIn(SID, again.st["retries"])                         # salió bien: sin reintentos pendientes
        os.environ["FAKE_FAIL"] = "1"
        for n in (1, 2):                                                   # cada fallo alarga la espera
            again.resume_pending(time.time() + 99999)
            self.wait(again)
            self.assertEqual(again.st["retries"][SID][0], n)
        self.assertIsNone(again.resume_pending(time.time() + 299))
        self.assertTrue(again.resume_pending(time.time() + 301))
        self.wait(again)
        self._db({"Bob": {"Done": {"XmrRedeemed": {}}}})
        self.assertIsNone(again.resume_pending(time.time() + 99999))     # ya terminado: nada que reanudar

    def test_withdraw_follows_panel_rules(self):
        A = "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j"
        self.c.st["balance_sat"] = 5000
        os.environ["FAKE_SLEEP"] = "0.5"
        self.c.act({"action": "retirar", "address": A, "amount": "0.00001"})
        self.assertEqual(list(self.reserved.values()), [1000])           # mientras dura, cuenta ya para el límite
        self.wait()
        os.environ.pop("FAKE_SLEEP")
        self.assertEqual(self.reserved, {})
        self.assertIsNone(self.c.state()["balance"])                       # el saldo ha cambiado: hay que leerlo otra vez
        self.assertEqual(self.checked[-1], (A, 1000))
        a = self.last_args()
        self.assertEqual(a[a.index("--amount") + 1], "0.00001000 BTC")
        self.assertEqual(self.recorded[-1] | {"t": 0}, {"kind": "btc", "ok": True, "from": "compra-xmr", "address": A, "sats": 1000, "t": 0})
        with self.assertRaises(CX.CompraError) as e:                      # todo: hace falta un saldo reciente
            self.c.act({"action": "retirar", "address": A})
        self.assertIn("saldo", str(e.exception))
        self.c.act({"action": "saldo"})
        self.wait()
        self.c.act({"action": "retirar", "address": A})
        self.wait()
        self.assertEqual(self.checked[-1], (A, 1300000))
        self.assertNotIn("--amount", self.last_args())
        self.enabled = False
        with self.assertRaises(CX.CompraError) as e:
            self.c.act({"action": "retirar", "address": A, "amount": "0.00001"})
        self.assertIn("desactivadas", str(e.exception))
        self.enabled = True
        self.c.check_withdraw = lambda a, s: (_ for _ in ()).throw(ValueError("Solo direcciones de la libreta"))
        with self.assertRaises(CX.CompraError) as e:
            self.c.act({"action": "retirar", "address": "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j", "amount": "0.00001"})
        self.assertIn("libreta", str(e.exception))

    def test_missing_tool(self):
        os.environ[CX.BIN_ENV] = str(self.tmp / "no-existe")
        c = self.new()
        c.here = self.tmp / "x" / "panel"
        self.assertFalse(c.state()["available"])
        with self.assertRaises(CX.CompraError):
            c.act({"action": "saldo"})


    def test_buy_cut_before_the_swap_is_relaunched(self):
        os.environ["FAKE_FAIL"] = "1"            # se corta esperando al precio: el swap aún no está en la base de datos
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": f"/onion3/abc:9939/p2p/{PEER}", "max_price": "0.0069"})
        st = self.wait()
        self.assertEqual(st["order"]["fails"], 1)
        self.assertNotIn(SID, self.c.st["retries"])
        self.assertIsNone(self.c.resume_pending())                         # espera antes de volver a lanzarla
        n = len(self.args.read_text().splitlines())
        c2 = self.new()
        self.assertTrue(c2.resume_pending(time.time() + 61))              # también tras reiniciar el panel
        self.wait(c2)
        a = self.last_args()
        self.assertEqual(len(self.args.read_text().splitlines()), n + 1)
        self.assertIn("buy-xmr", a)
        self.assertEqual((a[a.index("--max-price") + 1], a[a.index("--seller") + 1]), ("0.00690000", f"/onion3/abc:9939/p2p/{PEER}"))
        c = self.new()
        self.assertEqual(c.state()["order"]["fails"], 2)
        c.act({"action": "detener"})                                      # sin orden en marcha: cancela la pendiente
        self.assertIsNone(c.state()["order"])
        self.assertIsNone(c.resume_pending(time.time() + 99999))
        os.environ.pop("FAKE_FAIL")
        c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.assertIsNone(self.wait(c)["order"])                           # salió bien: nada pendiente

    BUY = {"action": "compra", "peer_id": PEER, "multiaddr": f"/onion3/abc:9939/p2p/{PEER}", "max_price": "0.0069"}

    def proven(self, status, **kw):
        return {**self.seller(PEER, 690000), "reserve_proof": {"status": status, "reason": None, "unspent_pico": None, **kw}}

    def test_reserve_proof_of_each_maker(self):
        self.c.merge_sellers([self.seller(PEER, 690000)])
        self.assertIsNone(self.c.state()["sellers"][0]["proof"])              # la herramienta de antes no la da
        self.c.merge_sellers([self.proven("valid", unspent_pico=3 * 10**12)])
        self.assertEqual(self.c.state()["sellers"][0]["proof"], {"status": "valid", "reason": None, "unspent": 3 * 10**12})
        self.c.merge_sellers([self.proven("<b>")])
        self.assertIsNone(self.c.state()["sellers"][0]["proof"])

    def test_a_maker_without_a_valid_proof_cannot_be_bought_from(self):
        for bad in CX.PROOF_BAD:
            self.c.merge_sellers([self.proven(bad)])
            with self.assertRaises(CX.CompraError) as e:
                self.c.act(self.BUY)
            self.assertEqual(str(e.exception), CX.i18n.tr("compra.err.prueba_" + bad))
        self.assertFalse(self.args.exists())
        self.c.merge_sellers([self.proven("unchecked")])                       # la herramienta la comprueba antes de bloquear BTC
        self.c.act(self.BUY)
        self.assertTrue(self.wait()["last"]["ok"])

    def test_a_purchase_stopped_by_the_proof_is_not_relaunched(self):
        sent = []
        self.c.notify = sent.append
        for code in CX.PROOF_BAD:
            self.c.merge_sellers([self.proven("valid")])
            os.environ["FAKE_PROOF"] = code
            self.c.act(self.BUY)
            st = self.wait()
            why = CX.i18n.tr("compra.err.prueba_" + code)
            self.assertEqual((st["last"]["ok"], st["last"]["error"], st["order"]), (False, why, None))
            self.assertEqual(st["sellers"][0]["proof"]["status"], code)
            self.assertIn(why, sent[-1])
        self.assertIsNone(self.c.resume_pending(time.time() + 99999))

    def test_a_node_that_does_not_answer_is_not_the_fault_of_the_maker(self):
        self.c.merge_sellers([self.proven("valid")])
        os.environ["FAKE_PROOF"] = "node_unreachable"
        self.c.act(self.BUY)
        st = self.wait()
        self.assertEqual((st["order"]["fails"], st["sellers"][0]["proof"]["status"]), (1, "unchecked"))
        self.assertIn("nodo Monero", st["last"]["error"])
        n = len(self.args.read_text().splitlines())
        sent = []
        self.c.notify = sent.append
        self.c.merge_sellers([self.proven("invalid")])                          # la búsqueda la comprueba entretanto: se deja
        self.assertIsNone(self.c.resume_pending(time.time() + 99999))
        self.assertIsNone(self.c.state()["order"])
        self.assertEqual((len(self.args.read_text().splitlines()), len(sent)), (n, 1))

    def test_a_swap_already_started_is_resumed_whatever_the_proof(self):
        self.c.merge_sellers([self.proven("invalid")])
        self.c.act({"action": "reanudar", "swap_id": SID})
        self.assertTrue(self.wait()["last"]["ok"])
        self.assertIn("resume", self.last_args())

    def test_the_search_gets_the_monero_node_to_check_the_proofs(self):
        self.node = ("http://node.example:18089", "alice:s3cret")
        self.c.act({"action": "buscar"})
        self.until(self.args.exists)
        a = self.last_args()
        self.assertEqual(a[a.index("--monero-node-address") + 1], "http://node.example:18089")
        self.assertFalse(any("s3cret" in x for x in a))
        self.assertEqual(self.logins()[-1], "alice:s3cret")

    def test_an_onion_monero_node_without_tor_does_not_stop_the_search(self):
        self.node = "http://" + "a" * 56 + ".onion:18089"
        self.assertIsNone(self.c.nodes_problem("makers"))
        self.assertIsNotNone(self.c.nodes_problem("compra"))
        self.assertTrue(self.c._needs_tor("makers", with_checks=True))

    def test_gives_up_after_many_failures(self):
        os.environ["FAKE_FAIL"] = "1"
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        for _ in range(CX.ORDER_MAX_FAILS - 1):
            self.c.resume_pending(time.time() + 99999)
            self.wait()
        self.assertIsNone(self.c.state()["order"])

    def test_network_switch(self):
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "direccion"})
        self.wait()
        self.assertEqual(len(self.c.state()["swaps"]), 1)
        self.net = "mainnet"                                              # otra red: ni sus swaps ni su dirección
        st = self.c.state()
        self.assertEqual((st["swaps"], st["deposit"]), ([], None))
        self.assertIsNone(self.c.resume_pending(time.time() + 99999))


    def test_settings_and_history(self):
        self.assertEqual(self.c.state()["settings"], {**CX.SETTINGS, "rendezvous_default": True, "monero_login": []})
        for bad in ({"margin_pct": "50"}, {"margin_pct": "x"}):
            with self.subTest(bad=bad), self.assertRaises(CX.CompraError):
                self.c.act({"action": "ajustes", **bad})
        self.c.act({"action": "ajustes", "auto_resume": False, "margin_pct": "1,5"})
        self.assertEqual(self.new().state()["settings"], {**CX.SETTINGS, "auto_resume": False, "margin_pct": 1.5,
                                                          "rendezvous": list(CX.DEFAULT_RENDEZVOUS), "rendezvous_default": True, "monero_login": []})
        self.c.act({"action": "saldo"})
        self.wait()
        os.environ["FAKE_FAIL"] = "1"
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        self.assertIsNone(self.c.resume_pending(time.time() + 99999))     # reanudar solo: desactivado
        h = self.c.state()["history"]
        self.assertEqual([x["kind"] for x in h], ["compra", "saldo"])      # lo más reciente primero
        self.assertEqual((h[0]["ok"], h[0]["peer_id"], h[0]["max_price"]), (False, PEER, 690000))


    # ------------------------------------------------------- rendezvous ---
    RV1 = "/dns4/rv.example.org/tcp/443/wss/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw"
    RV2 = "/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE"

    def rv_args(self, a):
        return [a[i + 1] for i, x in enumerate(a) if x == "--rendezvous-point"]

    def test_rendezvous_default_validation_and_restore(self):
        s = self.c.settings()
        self.assertEqual(s["rendezvous"], list(CX.DEFAULT_RENDEZVOUS))
        self.assertEqual(len(CX.DEFAULT_RENDEZVOUS), 9)
        self.assertTrue(s["rendezvous_default"])
        for bad in ("", "   \n\n", "http://rv.example.org", "/dns4/rv.example.org/tcp/443/wss",            # vacía / sin /p2p/
                    "/dns4/rv example/tcp/443/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",   # espacios
                    "/tcp/443/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",                   # sin máquina
                    self.RV1 + "/../x", "\n".join(f"/ip4/10.0.0.{i}/tcp/1/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw" for i in range(31))):
            with self.subTest(bad=bad[:40]), self.assertRaises(CX.CompraError):
                self.c.act({"action": "ajustes", "rendezvous": bad})
        self.assertEqual(self.c.settings()["rendezvous"], list(CX.DEFAULT_RENDEZVOUS))   # nada se guardó
        r = self.c.act({"action": "ajustes", "rendezvous": f"  {self.RV1}\n\n# comentario\n{self.RV2}\n{self.RV1}\n"})
        self.assertEqual(r["settings"]["rendezvous"], [self.RV1, self.RV2])   # sin vacías, comentarios ni repetidas
        self.assertFalse(r["settings"]["rendezvous_default"])
        self.assertEqual(self.new().settings()["rendezvous"], [self.RV1, self.RV2])   # queda guardado
        self.c.act({"action": "ajustes", "auto_resume": False})              # otros ajustes: la lista no cambia
        self.assertEqual(self.c.settings()["rendezvous"], [self.RV1, self.RV2])
        r = self.c.act({"action": "ajustes", "rendezvous_restore": True, "rendezvous": "basura"})
        self.assertEqual(r["settings"]["rendezvous"], list(CX.DEFAULT_RENDEZVOUS))
        self.assertTrue(r["settings"]["rendezvous_default"])
        self.c.st["settings"]["rendezvous"] = ["roto"]                        # estado.json tocado a mano
        self.assertEqual(self.c.settings()["rendezvous"], list(CX.DEFAULT_RENDEZVOUS))

    def test_rendezvous_passed_to_watch_and_buy(self):
        self.c.act({"action": "ajustes", "rendezvous": f"{self.RV1}\n{self.RV2}"})
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(self.args.exists)
        a = self.last_args()
        self.assertEqual(a[4:7], ["list-sellers", "--watch", "--enable-tor"])
        self.assertEqual(self.rv_args(a), [self.RV1, self.RV2])
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        a = next(json.loads(x) for x in reversed(self.args.read_text().splitlines()) if "buy-xmr" in x)
        self.assertEqual(self.rv_args(a), [self.RV1, self.RV2])

    def test_watcher_restarted_when_rendezvous_change(self):
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(lambda: self.c.state()["watch"]["running"] and self.args.exists())
        first = self.c.wproc.pid
        self.c.act({"action": "ajustes", "margin_pct": "1"})                 # sin cambiar la lista: sigue la misma
        self.assertEqual(self.c.wproc.pid, first)
        self.c.act({"action": "ajustes", "rendezvous": self.RV1})
        self.assertFalse(CX._pid_alive(first))
        self.until(lambda: self.c.state()["watch"]["running"])
        self.assertNotEqual(self.c.wproc.pid, first)
        self.assertIsNone(self.c.state()["watch"]["error"])                  # parada a propósito
        ls = lambda: [json.loads(x) for x in self.args.read_text().splitlines() if "list-sellers" in x] if self.args.exists() else []  # noqa: E731
        self.until(lambda: len(ls()) == 2)
        lines = ls()
        self.assertEqual(self.rv_args(lines[-1]), [self.RV1])
        self.c.watch_stop()                                                   # sin búsqueda en marcha: no arranca sola
        self.c.wanted_until = 0
        self.c.act({"action": "ajustes", "rendezvous_restore": True})
        self.assertFalse(self.c.state()["watch"]["running"])

    def test_rendezvous_status_from_the_watch(self):
        P_RV = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw"
        os.environ["FAKE_SNAPS"] = json.dumps([[self.seller(PEER, 690000)]])
        os.environ["FAKE_RV"] = json.dumps([
            {"peer_id": P_RV, "addr": self.RV1, "addrs": [self.RV1, self.RV2], "state": "connected", "makers": 7, "last_discover": 1764800000,
             "error": None},
            {"peer_id": "12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE", "addr": self.RV2, "state": "failed", "makers": None,
             "error": "Dial error: timeout"},
            {"peer_id": "12D3KooWQQeUXdMkwJo8zESkKo7xek7NtVgqh1Q4RPnJCTmESX1Z", "state": "raro", "makers": "x", "last_discover": True},
            {"peer_id": "malo", "state": "connected"}, "nada"])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(lambda: self.c.state()["watch"]["rendezvous"])
        rv = self.c.state()["watch"]["rendezvous"]
        self.assertEqual(len(rv), 3)                                         # «malo» y «nada» fuera
        self.assertEqual((rv[0]["state"], rv[0]["makers"], rv[0]["last_discover"], rv[0]["addrs"]), ("connected", 7, 1764800000, [self.RV1, self.RV2]))
        self.assertEqual((rv[1]["state"], rv[1]["makers"], rv[1]["error"], rv[1]["addr"]), ("failed", None, "Dial error: timeout", self.RV2))
        self.assertEqual((rv[2]["state"], rv[2]["makers"], rv[2]["last_discover"]), ("connecting", None, None))
        self.c.watch_stop()
        self.assertIsNone(self.c.state()["watch"]["rendezvous"])             # solo con la búsqueda en marcha

    def test_rendezvous_retry_keeps_the_last_error(self):
        """Mientras se reintenta, la fila lleva los fallos seguidos y el último error, sin las direcciones que lo envuelven."""
        peer = self.RV2.rsplit("/", 1)[1]
        row = {"peer_id": peer, "addr": self.RV2, "addrs": [self.RV2], "state": "connecting", "failed_dials": 2,
               "error": f"Failed to negotiate transport protocol(s): [({self.RV2}: : No answer in 90 s)]"}
        self.assertEqual({k: CX._rendezvous_row(row)[k] for k in ("state", "failed_dials", "error")},
                         {"state": "connecting", "failed_dials": 2, "error": "No answer in 90 s"})
        for bad in (True, -1, "2", None):
            self.assertEqual(CX._rendezvous_row({**row, "failed_dials": bad})["failed_dials"], 0)
        two = "Failed to negotiate transport protocol(s): [(/dns4/a/tcp/1/p2p/x: : Timeout has been reached), (/onion3/b:1/p2p/x: : tor: x (y))]"
        self.assertEqual(CX._dial_error(two), "Timeout has been reached; tor: x (y)")
        self.assertEqual(CX._dial_error(f"Failed to negotiate transport protocol(s): [({self.RV2}: : tor: operation timed out at ex"),
                         "tor: operation timed out at ex")                   # cortado por la herramienta

    def test_tor_bootstrap_shown_while_it_starts(self):
        os.environ["FAKE_TOR"] = json.dumps(["nada", {"percent": 15, "ready": False, "blocked": None}, {"percent": 45, "ready": False, "blocked": "sin red"}])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(lambda: self.c.state()["watch"]["tor"])
        self.assertEqual(self.c.state()["watch"]["tor"], {"percent": 45, "ready": False, "blocked": "sin red"})
        self.assertIsNone(self.c.state()["watch"]["rendezvous"])
        self.assertEqual(CX._tor_status({"percent": 400, "ready": 1}), {"percent": 100, "ready": False, "blocked": None})
        self.c.watch_stop()
        self.assertIsNone(self.c.state()["watch"]["tor"])                    # solo con la búsqueda en marcha

    def test_rendezvous_row_keeps_each_address(self):
        peer = self.RV2.rsplit("/", 1)[1]
        row = {"peer_id": peer, "addr": self.RV2, "addrs": [self.RV2], "state": "connecting"}
        self.assertEqual(CX._rendezvous_row(row)["addresses"], [])          # herramienta anterior a la v1.0.95
        got = CX._rendezvous_row({**row, "addresses": [{"addr": self.RV2, "dialing": True, "failed_dials": 3, "error": "No answer in 60 s (tls)"}, "nada",
                                                       {"addr": "x", "dialing": 1, "failed_dials": -1, "error": None}]})["addresses"]
        self.assertEqual(got, [{"addr": self.RV2, "dialing": True, "failed_dials": 3, "error": "No answer in 60 s (tls)"},
                               {"addr": "x", "dialing": False, "failed_dials": 0, "error": None}])

    def _watching(self):
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.assertTrue(self.c.state()["watch"]["running"])

    def test_stop_lasts_until_search_is_pressed(self):
        self._watching()
        self.c.act({"action": "parar"})
        for c in (self.c, self.new()):                                       # la página abierta, y el panel reiniciado
            for _ in range(3):
                w = c.state(view=True)["watch"]
                self.assertFalse(w["running"])
                self.assertTrue(w["stopped"] and not w["wanted"])
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})     # tampoco tras una compra
        self.wait()
        self.c.state(view=True)
        time.sleep(0.3)
        self.assertFalse(self.c.state()["watch"]["running"])
        self.c.act({"action": "buscar"})
        w = self.c.state()["watch"]
        self.assertTrue(w["running"])
        self.assertIsNone(w["stopped"])
        self.assertIsNone(json.loads((self.tmp / "compra" / "estado.json").read_text())["watch_stopped"])

    def _tor_dir(self):
        tor = self.tmp / "compra" / "datos" / "testnet" / "tor"
        tor.mkdir(parents=True)
        (tor / "dir.sqlite3").write_text("viejo")
        (tor.parent / "cartera").write_text("fondos")
        return tor

    def test_damaged_tor_state_is_set_aside_once(self):
        tor = self._tor_dir()
        self.assertFalse(self.c._tor_damaged(["Error code 11: The database disk image is malformed"]))     # podría ser la cartera
        self.assertTrue(self.c._tor_damaged(["0: tor: corrupted data in cache: Error setting up the directory manager"]))
        self._watching()
        self.assertFalse(tor.exists())
        self.assertEqual((tor.parent / "tor.apartado" / "dir.sqlite3").read_text(), "viejo")
        self.assertEqual((tor.parent / "cartera").read_text(), "fondos")
        self.assertTrue(self.c.state()["watch"]["tor_reset"])
        self.assertFalse(self.c._tor_damaged(["tor: corrupted data in cache"]))      # como mucho una vez por hora

    def test_stuck_tor_starts_from_scratch(self):
        tor = self._tor_dir()
        os.environ["FAKE_TOR"] = json.dumps([{"percent": 15, "ready": False, "blocked": None}])
        with patch.object(CX, "TOR_STUCK", 1):
            self._watching()
            first = self.c.wproc.pid
            self.until(lambda: not CX._pid_alive(first))
            self.until(lambda: self.c.wproc is None)
            self.assertIsNone(self.c.state()["watch"]["error"])
            os.environ["FAKE_TOR"] = json.dumps([{"percent": 100, "ready": True, "blocked": None}])
            self.c.watch_tick()
            self.assertTrue((tor.parent / "tor.apartado").is_dir() and not tor.exists())
            pid = self.c.wproc.pid
            time.sleep(2.5)
            self.assertEqual(self.c.wproc.pid, pid)                             # listo: ya no se toca

    def test_a_leftover_search_is_closed_before_starting_another(self):
        self._watching()
        old, self.c.wproc = self.c.wproc, None                                  # nadie lo sigue ya
        self.addCleanup(old.kill)
        self.c.w_started = 0
        self.c.watch_tick()
        self.assertIsNone(self.c.wproc)
        old.wait(10)
        self.c.watch_tick()
        self.assertTrue(self.c.state()["watch"]["running"])

    def test_diagnosis_respects_the_tor_boxes_and_runs_in_the_background(self):
        seen = []
        with patch.object(CX.DR, "run", side_effect=lambda addrs, direct, proxy: seen.append((len(addrs), direct)) or {"rows": [], "verdict": "bien"}):
            for box in (None, "tor_all", "only_onion_rendezvous"):
                self.c.st["settings"] = {box: True} if box else {}
                self.c.act({"action": "diagnostico"})
                self.until(lambda: not self.c.state()["diag"]["running"])
        self.assertEqual([d for _, d in seen], [True, False, False])
        self.assertEqual(self.c.state()["diag"]["verdict"], "bien")

    def test_load_and_cpu_of_the_search(self):
        self.assertIsNone(self.c.state()["load"])
        self.c.load = lambda: {"load1": 9.0, "cpus": 4, "busy": True}
        self._watching()
        self.c.cpu_at = (self.c.wproc.pid, time.monotonic() - 10, 0.0, None)
        v = self.c.state()["load"]
        self.assertTrue(v["busy"] and 0 <= v["btc_cpu"] < 100)

    def test_the_tool_does_not_solve_proof_of_work(self):
        """Con hs-pow-full, su Tor gastaba varios núcleos resolviendo la prueba de trabajo de makers que no contestan (v1.0.94)."""
        src = Path(__file__).resolve().parents[2] / "swap-compra" / "src"
        if not src.exists():
            self.skipTest("sin el código de la herramienta")
        for f in src.glob("*/Cargo.toml"):
            for line in f.read_text().splitlines():
                self.assertFalse("hs-pow" in line and not line.lstrip().startswith("#"), f)

    def test_rendezvous_matches_the_tool_defaults(self):
        src = Path(__file__).resolve().parents[2] / "swap-compra" / "src" / "swap" / "src" / "cli" / "command.rs"
        if not src.exists():
            self.skipTest("sin el código de la herramienta")
        import re
        body = src.read_text().split("DEFAULT_RENDEZVOUS_POINTS: &[&str] = &[", 1)[1].split("];", 1)[0]
        self.assertEqual(re.findall(r'"([^"]+)"', body), list(CX.DEFAULT_RENDEZVOUS))


    # ------------------------------------------------- junto con el atomic_xmr ---
    OFF = "El atomic_xmr está apagado"

    def _running_buy(self):
        os.environ["FAKE_SLEEP"] = "30"
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.until(lambda: (self.c.state()["job"] or {}).get("swap_id"))

    def test_off_blocks_buy_resume_and_search_but_not_the_wallet(self):
        self.off = self.OFF
        for body in ({"action": "compra", "peer_id": PEER, "max_price": "0.0069"}, {"action": "buscar"},
                     {"action": "reanudar", "swap_id": SID}):
            with self.assertRaises(CX.CompraError) as e:
                self.c.act(body)
            self.assertEqual(str(e.exception), self.OFF, body)
        self.assertFalse(self.args.exists())                                  # la herramienta no se ha lanzado
        self.c.act({"action": "saldo"})                                        # el monedero, sí
        self.assertTrue(self.wait()["last"]["ok"])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        st = self.c.state(view=True)                                           # mirar la página no arranca la búsqueda
        self.assertEqual(st["asb_off"], self.OFF)
        self.assertFalse(st["watch"]["running"])
        self.assertIsNone(self.c.wproc)
        self._db({"Bob": {"BtcLocked": {}}})
        self.assertIsNone(self.c.resume_pending(time.time() + 9999))          # ni se reanuda solo
        self.c.act({"action": "reembolso", "swap_id": SID})                    # el reembolso, salida de emergencia
        self.wait()
        self.assertIn("cancel-and-refund", self.last_args())
        self.off = None
        self.assertIsNone(self.c.state()["asb_off"])
        self.c.state(view=True)
        self.assertTrue(self.c.state()["watch"]["running"])                    # encendido: vuelve a buscar

    def test_pause_all_stops_the_buy_without_marking_it_and_it_resumes_when_back_on(self):
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self._running_buy()
        self.assertEqual([x["swap_id"] for x in self.c.at_risk()], [SID])
        self.c.wanted_until = time.time() + 999
        self.off = self.OFF
        r = self.c.pause_all()
        self.assertEqual(r["job"], "compra")
        st = self.c.state()
        self.assertIsNone(st["job"])
        self.assertTrue(st["last"]["stopped"] and st["last"]["paused"])
        self.assertNotIn(SID, self.c.st["stopped"])                           # no queda «detenido a mano»
        self.assertFalse(st["swaps"][0]["paused"])
        self.assertTrue(self.c.state()["history"][-1]["paused"])
        self.assertEqual([x["swap_id"] for x in self.c.at_risk()], [SID])     # sigue pendiente: se avisa al detener
        self.assertIsNone(self.c.resume_pending(time.time() + 9999))          # apagado: no se reanuda
        os.environ.pop("FAKE_SLEEP")
        self.off = None
        self.assertTrue(self.c.resume_pending(time.time() + 1))               # encendido: se reanuda solo, sin esperas
        self.wait()
        a = self.last_args()
        self.assertEqual((a[a.index("resume")], a[a.index("--swap-id") + 1]), ("resume", SID))

    def test_pause_all_leaves_wallet_orders_alone_and_kills_the_search(self):
        os.environ["FAKE_SNAPS"] = json.dumps([[self.seller(PEER, 690000)]])
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]
        self.c.state(view=True)
        self.until(lambda: self.c.wproc is not None and self.c.state()["watch"]["running"])
        w = self.c.wproc.pid
        self.assertEqual(self.c.pause_all(), {"watch": True, "job": None})
        self.assertFalse(CX._pid_alive(w))
        self.assertFalse(self.c.state()["watch"]["error"])                    # parada a propósito, no «se cortó»
        os.environ["FAKE_SLEEP"] = "2"
        self.c.act({"action": "retirar", "address": "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j", "amount": "0.0001"})
        self.assertEqual(self.c.pause_all()["job"], None)                     # una retirada se deja terminar
        self.assertEqual(self.c.state()["job"]["kind"], "retirar")
        self.assertTrue(self.wait()["last"]["ok"])

    def test_supervisor_stops_atomic_btc_when_atomic_xmr_goes_down(self):
        self._running_buy()
        self.pause = True
        threading.Thread(target=self.c.supervise, kwargs={"every": 3600, "check": 0.05}, daemon=True).start()
        self.until(lambda: not self.c.state()["job"])
        self.assertTrue(self.c.state()["last"]["paused"])
        self.assertNotIn(SID, self.c.st["stopped"])
        self.pause = False
        self.off = self.OFF        # que el hilo no relance nada mientras se borra la carpeta de la prueba


H = "a" * 56 + ".onion"
E_ONION, X_ONION, E_CLEAR = f"tcp://{H}:50001", f"http://{H}:18081", "ssl://electrum.example:50002"
RV_ONION = [a for a in CX.DEFAULT_RENDEZVOUS if a.startswith("/onion3/")]
M_ONION, M_CLEAR = "/onion3/" + "b" * 56 + ":9939/p2p/" + PEER, "/dns4/m.example/tcp/9939/p2p/" + PEER


class OnionTest(CompraTest):
    """Listas propias de nodos, «Sólo rendezvous .onion», «Usar Tor para todo» y «Sólo makers .onion»."""
    def setUp(self):
        super().setUp()
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)
        self.tor = srv.getsockname()
        self.srv = srv
        self.c.st["addresses"] = [{"index": 0, "address": "tb1qfake000", "created_at": 1}]

    def last_env(self):
        return json.loads(Path(str(self.args) + ".env").read_text().splitlines()[-1])

    def opts(self, name):
        a = self.last_args()
        return [a[i + 1] for i, x in enumerate(a) if x == name]

    def save(self, **kw):
        return self.c.act({"action": "ajustes", **kw})["settings"]

    def test_defaults_are_off_and_use_the_asb_nodes(self):
        s = self.c.settings()
        self.assertEqual((s["only_onion_rendezvous"], s["tor_all"], s["only_onion_makers"], s["electrum"], s["monero"]), (False, False, False, [], []))
        self.electrum = [E_ONION, E_CLEAR]
        self.assertEqual(self.c.electrum(), [E_CLEAR])         # como antes: los .onion, solo si no hay otros
        self.electrum = [E_ONION]
        self.assertEqual(self.c.electrum(), [E_ONION])
        self.c.act({"action": "saldo"})
        self.wait()
        self.assertEqual(self.last_env(), {CX.SOCKS_ENV: "%s:%s" % self.tor})

    def test_own_lists_replace_the_asb_ones_and_survive_a_restart(self):
        self.node = ("http://asb.example:18081", None)
        self.save(electrum=["tcp://mio.example:50001/", "tcp://mio.example:50001"], monero=["http://mio.example:18089"])
        c = self.new()
        self.assertEqual(c.electrum(), ["tcp://mio.example:50001"])
        self.assertEqual(c._node(), ("http://mio.example:18089", None))
        c.act({"action": "ajustes", "electrum": [], "monero": []})
        self.assertEqual((c.electrum(), c._node()[0]), ([E_CLEAR], "http://asb.example:18081"))

    def test_node_validation(self):
        for k, bad in (("electrum", "http://x:1"), ("electrum", "tcp://x"), ("electrum", "tcp://x:0"), ("electrum", "ssl://x:70000"), ("electrum", "tcp://corta.onion:1"),
                       ("monero", "tcp://x:1"), ("monero", "http://x"), ("monero", "http://solo@x:1"), ("monero", f"https://{H}:18081"), ("monero", "http://a b:1")):
            with self.assertRaises(CX.CompraError, msg=bad):
                self.save(**{k: [bad]})
        for v in ("tcp://x:1", None, {"a": 1}):
            with self.assertRaises(CX.CompraError):
                self.save(electrum=v)
        with self.assertRaises(CX.CompraError):
            self.save(electrum=[f"tcp://h{i}:1" for i in range(21)])
        with self.assertRaises(CX.CompraError) as e:
            self.save(monero=["http://yo:secreta@x"])
        self.assertNotIn("secreta", str(e.exception))
        self.assertEqual(self.c.settings()["electrum"], [])

    def test_node_password_never_leaves_the_server_and_is_kept(self):
        log = []
        self.c.log_change = log.append
        s = self.save(monero=["http://yo:p%40ss@mio.example:18089"])
        self.assertEqual((s["monero"], s["monero_login"]), (["http://mio.example:18089"], ["http://mio.example:18089"]))
        self.save(monero=s["monero"])                                       # la página la devuelve sin contraseña
        self.assertEqual(self.c._node(), ("http://mio.example:18089", "yo:p@ss"))
        self.assertNotIn("p%40ss", json.dumps(self.c.state()) + json.dumps(log))
        self.node = ("http://asb.example:18081", "asb:cl:ave")               # copiar el del atomic_xmr conserva la suya
        self.save(monero=["http://asb.example:18081"])
        self.assertEqual(self.c._node(), ("http://asb.example:18081", "asb:cl:ave"))

    LAN = {"electrum": ["tcp://192.168.10.11:50001"], "monero": ["http://192.168.10.11:18081"]}

    def buy(self, maker=M_CLEAR):
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": maker, "max_price": "0.0069"})
        self.wait()

    def test_only_onion_rendezvous_leaves_the_other_nodes_alone(self):
        self.tor = None                                       # el Tor del panel no hace falta: a los rendezvous va el de la herramienta
        for own in (self.LAN, {"electrum": [E_CLEAR], "monero": ["http://node.example:18081"]}):
            self.save(only_onion_rendezvous=True, **own)
            self.assertIsNone(self.c.state()["nodes_problem"])
            self.c.st["order"] = None
            self.buy()
            self.assertEqual((self.opts("--electrum-rpc"), self.opts("--monero-node-address")), (own["electrum"], own["monero"]))
            self.assertEqual(self.opts("--rendezvous-point"), RV_ONION)
            self.assertEqual(self.last_env(), {CX.ONLY_RV_ENV: "1"})

    def test_only_onion_rendezvous_needs_one(self):
        with self.assertRaises(CX.CompraError) as e:
            self.save(only_onion_rendezvous=True, rendezvous=[CX.DEFAULT_RENDEZVOUS[0]])
        self.assertEqual(str(e.exception), CX.i18n.tr("compra.err.sin_rv_onion"))
        self.assertFalse(self.c.settings()["only_onion_rendezvous"])
        self.save(only_onion_rendezvous=True)
        with self.assertRaises(CX.CompraError):
            self.save(rendezvous=[CX.DEFAULT_RENDEZVOUS[0]])

    def test_the_setting_of_v1_0_90_is_migrated(self):
        for old in (True, False):
            self.c.st["settings"] = {"only_onion": old, "only_onion_makers": True, "margin_pct": 2}
            self.c._save()
            c = self.new()
            s = c.settings()
            self.assertEqual((s["only_onion_rendezvous"], s["tor_all"], s["only_onion_makers"], s["margin_pct"]), (old, False, True, 2))
            self.assertNotIn("only_onion", s)
            c.act({"action": "ajustes", "margin_pct": "3"})
            saved = json.loads((self.tmp / "compra" / "estado.json").read_text())["settings"]
            self.assertEqual((saved["only_onion_rendezvous"], "only_onion" in saved), (old, False))
            self.assertEqual(self.new().settings()["only_onion_rendezvous"], old)

    def test_local_network(self):
        for h in ("10.0.0.1", "172.16.0.1", "172.31.9.9", "192.168.10.11", "127.0.0.1", "[::1]", "[fd00::1]", "[fe80::1]", "[::ffff:10.0.0.1]",
                  "localhost", "nodo.lan", "Nodo.LOCAL", "a.home.arpa", "x.m4k"):
            self.assertTrue(CX.is_local(f"http://u:p@{h}:1"), h)
        for h in ("8.8.8.8", "172.32.0.1", "192.169.0.1", "169.254.1.1", "[2001:db8::1]", "[::ffff:8.8.8.8]", "milan", "nodo.lan.example", H):
            self.assertFalse(CX.is_local(f"tcp://{h}:1"), h)

    def test_tor_for_everything_with_local_nodes(self):
        self.save(tor_all=True, **self.LAN)
        self.buy()
        self.assertEqual((self.opts("--electrum-rpc"), self.opts("--monero-node-address")), (self.LAN["electrum"], self.LAN["monero"]))
        self.assertEqual(self.opts("--rendezvous-point"), list(CX.DEFAULT_RENDEZVOUS))
        self.assertIn("--enable-tor", self.last_args())
        self.assertEqual(self.last_env(), {CX.TOR_ALL_ENV: "1", CX.SOCKS_ENV: "%s:%s" % self.tor})
        self.assertTrue(self.new().settings()["tor_all"])
        self.srv.close()                                      # sin el Tor del panel, los locales siguen valiendo
        self.assertIsNone(self.c.state()["nodes_problem"])

    def test_network_settings_restart_the_search(self):
        """La búsqueda en marcha no sigue con los puntos de encuentro ni el Tor de antes; los demás ajustes no la tocan."""
        self.save(**self.LAN)
        self.c.act({"action": "buscar"})
        first = self.c.wproc.pid
        self.until(self.args.exists)
        self.save(margin_pct="3")
        self.assertEqual(self.c.wproc.pid, first)
        for i, change in enumerate(({"tor_all": True}, {"only_onion_rendezvous": True}), 2):
            before = self.c.wproc.pid
            self.save(**change)
            self.assertFalse(CX._pid_alive(before))
            self.assertTrue(self.c.state()["watch"]["running"])
            self.until(lambda: len(self.args.read_text().splitlines()) == i)
        self.assertEqual(self.opts("--rendezvous-point"), [a for a in CX.DEFAULT_RENDEZVOUS if CX.is_onion(a)])
        self.assertEqual(self.last_env(), {CX.TOR_ALL_ENV: "1", CX.ONLY_RV_ENV: "1", CX.SOCKS_ENV: "%s:%s" % self.tor})

    def test_tor_for_everything_never_starts_without_tor(self):
        self.save(tor_all=True, electrum=[E_CLEAR], monero=["http://node.example:18081"])
        self.c.act({"action": "saldo"})
        self.wait()
        self.assertEqual(self.last_env(), {CX.TOR_ALL_ENV: "1", CX.SOCKS_ENV: "%s:%s" % self.tor})
        n = len(self.args.read_text().splitlines())
        self.srv.close()
        for tor in (self.tor, None):
            self.tor = tor
            for a in ({"action": "saldo"}, {"action": "buscar"}, {"action": "compra", "peer_id": PEER, "multiaddr": M_ONION, "max_price": "0.0069"}):
                with self.assertRaisesRegex(CX.CompraError, "Tor"):
                    self.c.act(a)
        self.assertEqual(len(self.args.read_text().splitlines()), n)
        self.save(electrum=self.LAN["electrum"])              # el Monero de fuera solo se usa al comprar y al reanudar
        self.assertIsNone(self.c.nodes_problem("saldo"))
        self.assertIn("Tor", self.c.nodes_problem("reanudar"))

    def test_nothing_starts_when_tor_for_an_onion_node_goes_away(self):
        self.electrum = [E_ONION]
        self.assertIsNone(self.c.state()["nodes_problem"])
        self.srv.close()
        with self.assertRaisesRegex(CX.CompraError, "Tor"):
            self.c.act({"action": "saldo"})
        self.assertFalse(self.args.exists())

    def test_a_pending_swap_without_nodes_is_notified_once(self):
        sent = []
        self.c.notify = sent.append
        self._db({"Bob": {"BtcLocked": {}}})
        self.electrum = []
        for _ in range(3):
            self.assertIsNone(self.c.resume_pending(time.time() + 9999))
        self.assertEqual(len(sent), 1)
        self.electrum = [E_ONION]
        self.assertTrue(self.c.resume_pending(time.time() + 9999)["ok"])
        self.wait()

    def test_only_onion_makers(self):
        now = int(time.time())
        mk = lambda i, a: {"peer_id": PEER[:-1] + i, "multiaddr": a, "price": 1, "min": 0, "max": 5, "last_seen": now, "first_seen": now}  # noqa: E731
        self.c.st["sellers"] = [mk("1", M_CLEAR), mk("2", M_ONION), mk("3", M_CLEAR)]
        self.assertEqual((len(self.c.state()["sellers"]), self.c.state()["sellers_hidden"]), (3, 0))
        self.save(only_onion_makers=True)
        st = self.c.state()
        self.assertEqual(([x["multiaddr"] for x in st["sellers"]], st["sellers_hidden"], st["watch"]["count"]), ([M_ONION], 2, 1))
        for m in (M_CLEAR, ""):
            with self.assertRaises(CX.CompraError):
                self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": m, "max_price": "0.0069"})
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": M_ONION, "max_price": "0.0069"})
        self.wait()
        self.assertEqual(self.last_env().get(CX.ONLY_MAKERS_ENV), "1")
        self.c.act({"action": "reanudar", "swap_id": SID})                  # lo empezado se termina con su maker
        self.wait()
        self.assertNotIn(CX.ONLY_MAKERS_ENV, self.last_env())

    def test_hidden_makers_from_the_running_search(self):
        os.environ.update(FAKE_SNAPS=json.dumps([[]]), FAKE_HIDDEN="7")
        self.save(only_onion_makers=True)
        self.c.view()
        for _ in range(100):
            if self.c.state()["sellers_hidden"] == 7:
                return
            time.sleep(0.05)
        self.fail("sin contar los ocultos")

    def test_automatic_buy_is_dropped_if_its_maker_is_not_onion(self):
        sent = []
        self.c.notify = sent.append
        self.c.st["order"] = {"peer_id": PEER, "multiaddr": M_CLEAR, "max_price": 690000, "since": 1, "fails": 1, "last": 0}
        self.save(only_onion_makers=True)
        self.assertIsNone(self.c.resume_pending(time.time() + 9999))
        self.assertIsNone(self.c.st["order"])
        self.assertEqual(len(sent), 1)
        self.assertFalse(self.args.exists())

    def test_changing_nodes_restarts_the_search(self):
        self.c.view()
        old = self.c.wproc
        self.save(auto_resume=False)
        self.assertIs(self.c.wproc, old)
        self.save(electrum=["tcp://otro.example:50001"])
        self.assertIsNot(self.c.wproc, old)
        self.assertIsNotNone(old.poll())


# Los de CompraTest ya se pasan en su clase.
for _n in [n for n in dir(CompraTest) if n.startswith("test_") and n not in OnionTest.__dict__]:
    setattr(OnionTest, _n, None)


class PasswordTest(unittest.TestCase):
    def test_only_spending_actions_ask_for_the_panel_password(self):
        import panel as app
        for a in ("buscar", "parar", "nueva_direccion", "elegir_direccion", "saldos", "saldo",
                  "reanudar", "reembolso", "detener", "ajustes", "diagnostico", None):
            self.assertFalse(app.needs_panel_password("/api/compra", {"action": a}), a)
        for a in ("compra", "retirar"):
            self.assertTrue(app.needs_panel_password("/api/compra", {"action": a}), a)
        self.assertTrue(app.needs_panel_password("/api/withdraw", {"action": "send"}))


class BinTest(unittest.TestCase):
    def test_unpacks_and_checks_sha256(self):
        import hashlib
        import lzma
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "bin").mkdir()
        data = b"#!/bin/sh\necho hola\n"
        (tmp / "bin" / "atomic_btc-5.1.0.xz").write_bytes(lzma.compress(data))
        (tmp / "bin" / "atomic_btc-5.1.0.sha256").write_text(hashlib.sha256(data).hexdigest() + "  atomic_btc-5.1.0\n")
        got = CX.ensure_bin(tmp / "panel")
        self.assertEqual(Path(got).read_bytes(), data)
        self.assertTrue(os.access(got, os.X_OK))
        self.assertEqual(CX.ensure_bin(tmp / "panel"), got)          # ya estaba: no se toca
        self.assertEqual(Path(got).name, "atomic_btc")
        (tmp / "bin" / "atomic_btc-5.1.0.sha256").write_text("0" * 64)
        Path(got).unlink()
        self.assertIsNone(CX.ensure_bin(tmp / "panel"))              # sha256 distinto: no se instala
        self.assertFalse((tmp / "bin" / "atomic_btc").exists())

    def test_old_name_still_works_until_the_new_one_exists(self):
        """Hasta v1.0.23 la herramienta era bin/swap-compra: se usa si todavía no hay bin/atomic_btc."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "bin").mkdir()
        old = tmp / "bin" / "swap-compra"
        old.write_text("#!/bin/sh\n")
        old.chmod(0o755)
        with patch.dict(os.environ, {CX.BIN_ENV: ""}), patch.object(Path, "home", return_value=tmp / "home"):
            self.assertEqual(CX.find_bin(tmp / "panel"), str(old))
            new = tmp / "bin" / "atomic_btc"
            new.write_text("#!/bin/sh\n")
            new.chmod(0o755)
            self.assertEqual(CX.find_bin(tmp / "panel"), str(new))

    def test_running_process_is_recognised_by_either_name(self):
        for cmd, want in (("/var/lib/atomic-market/bin/atomic_btc\0buy-xmr", True),
                          ("/var/lib/atomic-market/bin/swap-compra\0resume", True), ("/usr/bin/python3\0x", False)):
            with patch("os.kill"), patch.object(Path, "read_bytes", return_value=cmd.encode()):
                self.assertEqual(CX._pid_alive(1234), want, cmd)


if __name__ == "__main__":
    unittest.main()
