"""Detalle de un swap en Swaps: la tx XMR de bloqueo de la base de datos real del atomic_xmr (estado «Started» primero),
las tx BTC del swap por Electrum con sus confirmaciones «[ N / 10 ]», el precio en euros del momento y la línea de tiempo.

tests/fixtures/asb_alice_estado_real.json es un state3 de Alice serializado por el propio atomic_xmr (swap-machine, en
regtest) y anonimizado; con él se arma cada estado tal y como lo guarda swap-db (swap_states.state)."""
import hashlib
import json
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import btc_spend as BS  # noqa: E402
import datos as DB  # noqa: E402
import panel as app  # noqa: E402
import recogida as RC  # noqa: E402
import swap_detalle as SD  # noqa: E402

REAL = json.loads((ROOT / "tests" / "fixtures" / "asb_alice_estado_real.json").read_text())
ST3, PROOF, RESTORE = REAL["state3"], REAL["transfer_proof"], REAL["monero_wallet_restore_blockheight"]
SECRET = "5ec7e7"   # marcador de los secretos del fixture (claves del swap, tx_key): nunca deben salir
XMR_TX = PROOF["tx_hash"]
A = "ea030832-3be9-454f-bb98-5ea9a788406b"
T0 = 1_796_000_000


def alice(name, **body):
    """Un estado como lo guarda el atomic_xmr: {"Alice": {"Nombre": {...}}} (swap-db/src/alice.rs)."""
    return {"Alice": {name: body}}


# Cada estado relevante, con los campos y el orden de swap-db/src/alice.rs.
STATES = {
    "Started": alice("Started", state3=ST3),
    "BtcLockTransactionSeen": alice("BtcLockTransactionSeen", state3=ST3),
    "BtcLocked": alice("BtcLocked", state3=ST3),
    "XmrLockTransactionConstructed": alice("XmrLockTransactionConstructed", monero_wallet_restore_blockheight=RESTORE,
                                           xmr_lock_tx="00" * 40, transfer_proof=PROOF, state3=ST3),
    "XmrReadyToLock": alice("XmrReadyToLock", state3=ST3, monero_wallet_restore_blockheight=RESTORE),
    "XmrLockTransactionSent": alice("XmrLockTransactionSent", monero_wallet_restore_blockheight=RESTORE, transfer_proof=PROOF, state3=ST3),
    "XmrLocked": alice("XmrLocked", monero_wallet_restore_blockheight=RESTORE, transfer_proof=PROOF, state3=ST3),
    "XmrLockTransferProofSent": alice("XmrLockTransferProofSent", monero_wallet_restore_blockheight=RESTORE, transfer_proof=PROOF, state3=ST3),
    "EncSigLearned": alice("EncSigLearned", monero_wallet_restore_blockheight=RESTORE, transfer_proof=PROOF,
                           encrypted_signature={"R": "00" * 33, "R_hat": "00" * 33, "s": "00" * 32}, state3=ST3),
    "BtcRedeemTransactionPublished": alice("BtcRedeemTransactionPublished", state3=ST3, transfer_proof=PROOF),
    "BtcRedeemed": {"Alice": {"Done": "BtcRedeemed"}},
    "WaitingForCancelTimelockExpiration": alice("WaitingForCancelTimelockExpiration", monero_wallet_restore_blockheight=RESTORE,
                                                transfer_proof=None, state3=ST3),
    "BtcCancelled": alice("BtcCancelled", monero_wallet_restore_blockheight=RESTORE, transfer_proof=PROOF, state3=ST3),
    "BtcPunished": {"Alice": {"Done": {"BtcPunished": {"state3": ST3, "transfer_proof": PROOF}}}},
    "SafelyAborted": {"Alice": {"Done": "SafelyAborted"}},
}
HAPPY = ["Started", "BtcLockTransactionSeen", "BtcLocked", "XmrLockTransactionConstructed", "XmrLockTransactionSent", "XmrLocked",
         "XmrLockTransferProofSent", "EncSigLearned", "BtcRedeemTransactionPublished", "BtcRedeemed"]


def asb_db(path, swaps):
    """Base de datos del atomic_xmr con las tablas de verdad (swap_states, peers) y el formato de entered_at de time."""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE swap_states (id INTEGER PRIMARY KEY autoincrement NOT NULL, swap_id TEXT NOT NULL, "
              "entered_at TEXT NOT NULL, state TEXT NOT NULL)")
    c.execute("CREATE TABLE peers (swap_id TEXT PRIMARY KEY NOT NULL, peer_id TEXT NOT NULL)")
    for sid, names in swaps.items():
        c.execute("insert into peers values (?, ?)", (sid, "12D3KooWPeer" + sid[:4]))
        for i, n in enumerate(names):
            c.execute("insert into swap_states (swap_id, entered_at, state) values (?, ?, ?)",
                      (sid, f"2026-12-01 9:{i:02d}:03.123456789 +00:00:00", json.dumps(STATES[n])))
    c.commit()
    c.close()


class AsbDatabaseRealStates(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"

    def test_started_first_like_the_real_asb(self):
        """El atomic_xmr guarda «Started» al acordar el swap: antes el panel tomaba todo el swap por un intento sin BTC
        y nunca veía su tx XMR de bloqueo (la causa de «— (aún no hay…)» también en los completados)."""
        asb_db(self.db, {A: HAPPY})
        (s,), xtx = RC.asb_db_swaps(self.db)
        self.assertEqual(xtx, {A: {"txid": XMR_TX, "sent": True}})
        self.assertEqual((s["state"], s["completed"], s["btc_amount"], s["xmr_amount"], s["btc_redeem_fee"]),
                         ("btc is redeemed", True, ST3["btc"], ST3["xmr"], ST3["tx_redeem_fee"]))
        self.assertEqual(s["start_date"], "2026-12-01 9:01:03.123456789 +00:00:00")   # el del BTC visto, como get_swaps
        self.assertEqual(s["state_history"][0]["state"], "bitcoin lock transaction in mempool")
        self.assertEqual(len(s["state_history"]), 9)
        self.assertNotIn(SECRET, json.dumps([s, xtx]))

    def test_each_relevant_state(self):
        cases = {   # últimos estados → (estado de get_swaps, terminado, txid XMR, publicada)
            ("BtcLockTransactionSeen",): ("bitcoin lock transaction in mempool", False, None, None),
            ("BtcLockTransactionSeen", "BtcLocked", "XmrLockTransactionConstructed"): ("xmr lock transaction constructed", False, XMR_TX, False),
            ("BtcLockTransactionSeen", "BtcLocked", "XmrLockTransactionSent"): ("xmr lock transaction sent", False, XMR_TX, True),
            ("BtcLockTransactionSeen", "XmrLockTransactionSent", "XmrLocked"): ("xmr is locked", False, XMR_TX, True),
            ("BtcLockTransactionSeen", "XmrLockTransactionSent", "EncSigLearned"): ("encrypted signature is learned", False, XMR_TX, True),
            ("BtcLockTransactionSeen", "XmrLockTransactionSent", "BtcRedeemTransactionPublished"): ("bitcoin redeem transaction published", False, XMR_TX, True),
            ("BtcLockTransactionSeen", "BtcLocked", "WaitingForCancelTimelockExpiration"): ("waiting for cancel timelock expiration", False, None, None),
            ("BtcLockTransactionSeen", "XmrLockTransactionConstructed", "BtcCancelled"): ("btc is cancelled", False, XMR_TX, False),
            ("BtcLockTransactionSeen", "XmrLockTransactionSent", "BtcPunished"): ("btc is punished", True, XMR_TX, True),
        }
        swaps = {f"{i:08d}-0000-4000-8000-000000000000": ["Started", *names] for i, names in enumerate(cases)}
        swaps["99999999-0000-4000-8000-000000000000"] = ["Started"]                    # acordado, sin BTC del cliente
        swaps["88888888-0000-4000-8000-000000000000"] = ["Started", "SafelyAborted"]   # tampoco es un swap (get_swaps)
        asb_db(self.db, swaps)
        got, xtx = RC.asb_db_swaps(self.db)
        by = {s["swap_id"]: s for s in got}
        self.assertEqual(len(by), len(cases))
        for (sid, _names), want in zip(swaps.items(), cases.values()):
            s, x = by[sid], xtx.get(sid) or {}
            self.assertEqual((s["state"], s["completed"], x.get("txid"), x.get("sent")), want, sid)
        self.assertNotIn(SECRET, json.dumps([got, xtx]))

    def test_end_to_end_to_the_page(self):
        """collect_swaps (RPC + base de datos del atomic_xmr) → /api/swaps: la tx XMR llega al detalle."""
        asb_db(self.db, {A: HAPPY})
        tmp = self.db.parent
        store = DB.Store(tmp / "datos.sqlite")
        self.addCleanup(store.close)
        pw = tmp / "pw"
        pw.write_text("x")
        rpc = {"result": [{"swap_id": A, "start_date": "2026-12-01 9:01:03.123456789 +00:00:00", "state": "btc is redeemed",
                           "completed": True, "btc_amount": ST3["btc"], "xmr_amount": ST3["xmr"], "btc_lock_txid": "11" * 32,
                           "btc_redeem_txid": "22" * 32, "btc_punish_txid": "33" * 32, "exchange_rate": 5000000}]}
        with patch.object(app, "DATOS", store), patch.object(app, "PASSWORD_FILE", pw), patch.object(app, "rpc_call", return_value=rpc), \
             patch.dict(app.os.environ, {"ASB_SWAP_DB": str(self.db)}), patch.object(app.XP, "sync_asb", lambda: None), \
             patch.dict(app._datos, {"swaps_at": None}):
            app.collect_swaps()
            out = app.swaps_data()
        s = out["swaps"][0]
        self.assertEqual(s["_panel"]["xmr_lock_txid"], XMR_TX)
        self.assertEqual([t["kind"] for t in s["_panel"]["txs"]], ["lock", "xmr_lock", "redeem"])
        self.assertIsNone(out["warning"])
        self.assertNotIn(SECRET, json.dumps(out))

    def test_db_error_is_shown_even_when_rpc_answers(self):
        pw = self.db.parent / "pw"
        pw.write_text("x")
        with patch.object(app, "PASSWORD_FILE", pw), patch.object(app, "rpc_call", return_value={"result": []}), \
             patch.object(app.DATOS, "save_swaps", return_value=[]), patch.dict(app.os.environ, {"ASB_SWAP_DB": str(self.db / "no")}), \
             patch.dict(app._datos, {"swaps_error": None}):
            app.collect_swaps()
            # la recogida guarda (clave, detalle); el texto sale en el idioma del panel al pedir /api/swaps
            self.assertIn("base de datos del asb", app._swaps_msg(app._datos["swaps_error"]))


# ------------------------------------------------------------- cadena BTC ---
def _tx(vin, vout):
    b = struct.pack("<I", 2) + b"\x00\x01" + bytes([len(vin)])
    for txid, n in vin:
        b += bytes.fromhex(txid)[::-1] + struct.pack("<I", n) + b"\x00" + b"\xff" * 4
    b += bytes([len(vout)])
    for v, s in vout:
        b += struct.pack("<Q", v) + bytes([len(s)]) + s
    return (b + b"\x00" * len(vin) + b"\x00" * 4).hex()


def _txid(h):
    return hashlib.sha256(hashlib.sha256(bytes.fromhex(h)).digest()).digest()[::-1].hex()


WSH = lambda n: b"\x00\x20" + bytes([n]) * 32   # noqa: E731
WPKH = lambda n: b"\x00\x14" + bytes([n]) * 20   # noqa: E731


class FakeElectrum:
    def __init__(self, txs, heights, tip=1000):
        self.txs = {_txid(h): h for h in txs}
        self.heights, self.tip, self.calls_ = heights, tip, []

    def call(self, method, params=None):
        self.calls_.append(method)
        if method == "blockchain.transaction.get":
            if params[0] not in self.txs:
                raise BS.SpendError("Electrum: No such mempool or blockchain transaction")
            return self.txs[params[0]]
        if method == "blockchain.scripthash.get_history":
            out = []
            for t, h in self.txs.items():
                p = RC.parse_tx(h)
                spends = [self.txs.get(pt) and RC.parse_tx(self.txs[pt])["vout"][n][1] for pt, n in p["vin"]]
                if any(BS.scripthash(s) == params[0] for _v, s in p["vout"]) or any(s and BS.scripthash(s) == params[0] for s in spends):
                    out.append({"tx_hash": t, "height": self.heights.get(t, 0)})
            return out
        if method == "blockchain.headers.subscribe":
            return {"height": self.tip, "hex": "00"}
        if method == "blockchain.block.header":
            return (b"\x00" * 68 + struct.pack("<I", T0 + params[0]) + b"\x00" * 8).hex()
        raise AssertionError(method)


def chain(el):
    cache = {}
    return SD.Chain(el, RC.BtcHistory(el, cache.get, cache.__setitem__))


class ChainTest(unittest.TestCase):
    def setUp(self):
        self.fund = _tx([("aa" * 32, 0)], [(60000, WPKH(1))])
        self.lock = _tx([(_txid(self.fund), 0)], [(50000, WSH(2)), (9000, WPKH(1))])
        self.L = _txid(self.lock)

    def test_lock_then_redeem(self):
        redeem = _tx([(self.L, 0)], [(47000, WPKH(3))])
        R = _txid(redeem)
        el = FakeElectrum([self.fund, self.lock, redeem], {self.L: 990, R: 995})
        got = chain(el).follow(self.L, 50000, R, "33" * 32)
        self.assertEqual([(e["kind"], e["txid"], e["height"], e["time"]) for e in got],
                         [("lock", self.L, 990, T0 + 990), ("redeem", R, 995, T0 + 995)])

    def test_cancel_then_refund_and_punish(self):
        cancel = _tx([(self.L, 0)], [(49000, WSH(4))])
        C = _txid(cancel)
        refund = _tx([(C, 0)], [(48000, WPKH(5))])
        el = FakeElectrum([self.fund, self.lock, cancel, refund], {self.L: 900, C: 950})   # reembolso aún en el mempool
        got = chain(el).follow(self.L, 50000, "22" * 32, "33" * 32)
        self.assertEqual([(e["kind"], e["height"]) for e in got], [("lock", 900), ("cancel", 950), ("refund", None)])
        punish = _tx([(C, 0)], [(48000, WPKH(6))])
        P = _txid(punish)
        el = FakeElectrum([self.fund, self.lock, cancel, punish], {self.L: 900, C: 950, P: 999})
        self.assertEqual([e["kind"] for e in chain(el).follow(self.L, 50000, "22" * 32, P)], ["lock", "cancel", "punish"])

    def test_partial_refund_then_deposit_and_early_refund(self):
        cancel = _tx([(self.L, 0)], [(49000, WSH(4))])
        C = _txid(cancel)
        partial = _tx([(C, 0)], [(40000, WPKH(5)), (8000, WSH(7))])
        Pp = _txid(partial)
        mercy = _tx([(Pp, 1)], [(7500, WPKH(5))])
        el = FakeElectrum([self.fund, self.lock, cancel, partial, mercy], {self.L: 1, C: 2, Pp: 3, _txid(mercy): 4})
        self.assertEqual([e["kind"] for e in chain(el).follow(self.L, 50000)], ["lock", "cancel", "refund", "amnesty"])
        early = _tx([(self.L, 0)], [(49500, WPKH(5))])
        el = FakeElectrum([self.fund, self.lock, early], {self.L: 1})
        self.assertEqual([(e["kind"], e["height"]) for e in chain(el).follow(self.L, 50000)], [("lock", 1), ("early_refund", None)])

    def test_lock_unknown_or_in_mempool(self):
        el = FakeElectrum([self.fund], {})
        self.assertEqual(chain(el).follow(self.L, 50000), [{"kind": "lock", "txid": self.L, "height": None, "time": None, "missing": True}])
        el = FakeElectrum([self.fund, self.lock], {})
        self.assertEqual(chain(el).follow(self.L, 50000), [{"kind": "lock", "txid": self.L, "height": None, "time": None}])

    def test_confs_settled_due_busy(self):
        self.assertEqual((SD.confs(None, 100), SD.confs(100, 100), SD.confs(91, 100), SD.confs(101, 100)), (0, 1, 10, None))
        done = [{"kind": "lock", "txid": "a", "height": 80}, {"kind": "redeem", "txid": "b", "height": 95}]
        self.assertFalse(SD.settled(done, True, 100))     # 6 confirmaciones
        self.assertTrue(SD.settled(done, True, 104))      # 10
        self.assertFalse(SD.settled(done, False, 200))    # aún no terminado
        now = T0 + 10 * 3600
        sw = {"swap_id": A, "btc_lock_txid": "a", "completed": True, "_panel": {"updated": T0}}
        self.assertTrue(SD.due(sw, None, now))
        self.assertFalse(SD.due(sw, {"data": done, "checked": now - 10, "settled": False}, now))      # solo faltan confirmaciones
        self.assertFalse(SD.due(sw, {"data": done[:1], "checked": now - 60, "settled": False}, now))  # terminado hace rato: cada 6 h
        self.assertTrue(SD.due(sw, {"data": done[:1], "checked": now - 7 * 3600, "settled": False}, now))
        self.assertTrue(SD.due(dict(sw, completed=False), {"data": done[:1], "checked": now, "settled": False}, now))
        self.assertFalse(SD.due(sw, {"data": done, "checked": 0, "settled": True}, now))
        rows = {A: {"data": done[:1], "checked": now - 60, "settled": False}}
        self.assertFalse(SD.busy([sw], rows, now))      # nada que hacer: Electrum no se toca
        self.assertTrue(SD.busy([dict(sw, completed=False)], rows, now))

    def test_collect_saves_and_stops_when_settled(self):
        redeem = _tx([(self.L, 0)], [(47000, WPKH(3))])
        R = _txid(redeem)
        el = FakeElectrum([self.fund, self.lock, redeem], {self.L: 990, R: 995}, tip=1000)
        store = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.addCleanup(store.close)
        sw = {"swap_id": A, "btc_lock_txid": self.L, "btc_amount": 50000, "btc_redeem_txid": R, "completed": True,
              "_panel": {"updated": T0}}
        h = RC.BtcHistory(el, store.raw_get, store.raw_put)
        self.assertEqual(SD.collect(store, [sw], el, h, now=T0 + 60), 1)
        row = store.swap_chains()[A]
        self.assertEqual(([e["kind"] for e in row["data"]], row["settled"]), (["lock", "redeem"], False))   # 6 conf.
        self.assertEqual(store.meta("btc_tip"), {"height": 1000, "at": T0 + 60})
        el.tip = 1004
        el.calls_.clear()
        self.assertEqual(SD.collect(store, [sw], el, h, now=T0 + 120), 0)   # no se sigue otra vez: solo la altura
        self.assertEqual(el.calls_, ["blockchain.headers.subscribe"])
        self.assertTrue(store.swap_chains()[A]["settled"])
        self.assertFalse(SD.busy([sw], store.swap_chains(), T0 + 200))


# ---------------------------------------------------------------- precios ---
class PricesTest(unittest.TestCase):
    def setUp(self):
        self.store = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.addCleanup(self.store.close)

    def test_new_swap_gets_the_price_of_the_moment(self):
        self.store.save_prices("btc", [(T0 - 600, 90000.0), (T0 - 86400, 80000.0)])
        self.store.save_prices("xmr", [(T0 - 300, 300.0)])
        new = {"swap_id": A, "start_date": "2026-11-30 00:53:20 +00:00:00"}   # T0
        old = {"swap_id": "old", "start_date": "2026-11-20 00:53:20"}
        self.assertEqual(SD.remember_prices(self.store, [new, old], now=T0 + 60), 1)
        self.assertEqual(SD.remember_prices(self.store, [new], now=T0 + 120), 0)   # una sola vez
        saved = self.store.swap_prices()
        self.assertEqual(set(saved), {A})
        p = SD.price_for(self.store, new, saved[A])
        self.assertEqual((p["btc_eur"], p["xmr_eur"], p["approx"], p["gap"]), (90000.0, 300.0, False, 600))

    def test_old_swaps_use_the_history_or_no_data(self):
        self.store.save_prices("btc", [(T0 - 3 * 3600, 85000.0), (T0 + 20 * 3600, 99000.0)])
        self.store.save_prices("xmr", [(T0 + 3600, 310.0)])
        p = SD.price_for(self.store, {"start_date": "2026-11-30 00:53:20"})
        self.assertEqual((p["btc_eur"], p["xmr_eur"], p["approx"], p["gap"]), (85000.0, 310.0, True, 3 * 3600))
        self.assertIsNone(SD.price_for(self.store, {"start_date": "2025-01-01 00:00:00"}))
        self.assertIsNone(SD.price_for(self.store, {}))

    def test_stale_price_is_not_saved_as_of_the_moment(self):
        self.store.save_prices("btc", [(T0 - 5 * 3600, 90000.0)])
        self.store.save_prices("xmr", [(T0 - 5 * 3600, 300.0)])
        self.assertEqual(SD.remember_prices(self.store, [{"swap_id": A, "start_date": "2026-11-30 00:53:20"}], now=T0 + 60), 0)


# --------------------------------------------------- detalle y línea de tiempo ---
class DetailTest(unittest.TestCase):
    def swap(self, state, completed=False, **kw):
        hist = [{"state": "bitcoin lock transaction in mempool", "at": T0}, {"state": "btc is locked", "at": T0 + 600},
                {"state": "xmr lock transaction sent", "at": T0 + 620}, {"state": "xmr is locked", "at": T0 + 1800},
                {"state": "bitcoin redeem transaction published", "at": T0 + 1900}, {"state": "btc is redeemed", "at": T0 + 2500}]
        n = next(i for i, h in enumerate(hist) if h["state"] == state) + 1
        return {"swap_id": A, "state": state, "completed": completed, "btc_lock_txid": "11" * 32, "btc_redeem_txid": "22" * 32,
                "state_history": hist[:n], "_panel": {"xmr_lock_txid": XMR_TX, "xmr_lock_sent": True, **kw}}

    def test_live_confirmations_in_the_steps(self):
        s = self.swap("btc is locked")
        chain_ = [{"kind": "lock", "txid": "11" * 32, "height": 998, "time": T0 + 300}]
        with patch.object(app.DATOS, "tx_info", return_value=None):
            txs = app.swap_txs(s, chain_, 1000, 10)
            tl = app.swap_timeline(s, txs)
        step = tl["steps"][0]
        self.assertEqual(step["conf"], {"n": 3, "need": 10, "coin": "btc", "txid": "11" * 32})
        self.assertEqual(step["label"], "BTC del cliente visto en la red")   # ya no «sin confirmar»
        self.assertNotIn("conf", tl["steps"][1])
        self.assertEqual(txs[1]["kind"], "xmr_lock")
        self.assertEqual((txs[1]["status"], txs[1]["conf"]), ("unknown", None))   # la copia de la cartera aún no la tiene

    def test_xmr_lock_and_redeem_confirmations(self):
        s = self.swap("btc is redeemed", True)
        chain_ = [{"kind": "lock", "txid": "11" * 32, "height": 900, "time": T0}, {"kind": "redeem", "txid": "22" * 32, "height": 999, "time": T0 + 2600}]
        with patch.object(app.DATOS, "tx_info", return_value={"height": 3000, "time": T0 + 700, "fee": 30000000}), \
             patch.object(app, "xmr_lock_confirmations", return_value=(57, 10)):
            txs = app.swap_txs(s, chain_, 1000, 10)
            tl = app.swap_timeline(s, txs)
        by = {t["kind"]: t for t in txs}
        self.assertEqual((by["lock"]["conf"], by["xmr_lock"]["conf"], by["redeem"]["conf"]), (101, 57, 2))
        self.assertEqual((by["xmr_lock"]["fee"], by["xmr_lock"]["time"], by["redeem"]["time"]), (30000000, T0 + 700, T0 + 2600))
        confs = {st["state"]: st.get("conf", {}).get("n") for st in tl["steps"]}
        self.assertEqual((confs["xmr lock transaction sent"], confs["bitcoin redeem transaction published"]), (57, 2))

    def test_redeem_known_before_electrum_sees_it(self):
        s = self.swap("bitcoin redeem transaction published")
        with patch.object(app.DATOS, "tx_info", return_value=None):
            txs = app.swap_txs(s, [{"kind": "lock", "txid": "11" * 32, "height": 900, "time": T0}], 1000, 10)
        self.assertEqual((txs[-1]["kind"], txs[-1]["status"], txs[-1]["conf"]), ("redeem", "pending", None))
        with patch.object(app.DATOS, "tx_info", return_value=None):   # antes del cobro no se enseña
            self.assertNotIn("redeem", [t["kind"] for t in app.swap_txs(self.swap("xmr is locked"), [], 1000, 10)])


if __name__ == "__main__":
    unittest.main()
