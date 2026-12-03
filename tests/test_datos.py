"""Base de datos propia del panel y recogida de datos sin el RPC del asb."""
import hashlib
import json
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import btc_spend as BS  # noqa: E402
import datos as DB  # noqa: E402
import panel as app  # noqa: E402
import recogida as RC  # noqa: E402
import xmr_retiro as XR  # noqa: E402

SECRET = "f" * 64


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.db = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.addCleanup(self.db.close)

    def test_file_is_private(self):
        self.db.set_meta("x", 1)
        self.assertEqual(self.db.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.db.meta("x"), 1)

    def test_swaps_keep_history_events_and_xmr_txid(self):
        s = {"swap_id": "a", "start_date": "2026-12-01 10:00:00", "state": "btc is locked", "btc_amount": 1000, "xmr_amount": 10 ** 12}
        self.assertEqual(self.db.save_swaps([s], now=100), [("a", None, "btc is locked")])
        self.assertEqual(self.db.save_swaps([s], {"a": {"txid": "ab" * 32, "sent": True}}, now=110), [])
        self.assertEqual(self.db.save_swaps([{**s, "state": "btc is redeemed"}], now=120), [("a", "btc is locked", "btc is redeemed")])
        self.db.save_swaps([], now=130)   # el asb deja de darlo: sigue guardado
        got = self.db.swaps()
        self.assertEqual(len(got), 1)
        p = got[0]["_panel"]
        self.assertEqual((got[0]["state"], p["xmr_lock_txid"], p["xmr_lock_sent"], p["first_seen"], p["updated"]),
                         ("btc is redeemed", "ab" * 32, True, 100, 120))
        self.assertEqual([e["state"] for e in p["events"]], ["btc is locked", "btc is redeemed"])

    def test_swap_fields_survive_a_poorer_source(self):
        rpc = {"swap_id": "a", "start_date": "2026-12-03 9:05:03.5 +00:00:00", "state": "btc is locked", "btc_amount": 1000,
               "btc_lock_txid": "11" * 32, "btc_redeem_address": "bc1q", "exchange_rate": 5}
        self.db.save_swaps([rpc], now=100)
        # el RPC no responde: solo la base de datos del asb (sin txid BTC ni dirección, con otra fecha)
        self.db.save_swaps([{"swap_id": "a", "start_date": "2026-12-03 09:05:03", "state": "btc is locked", "btc_amount": 1000}], now=200)
        s = self.db.swaps()[0]
        self.assertEqual((s["btc_lock_txid"], s["btc_redeem_address"], s["exchange_rate"], s["start_date"]),
                         ("11" * 32, "bc1q", 5, rpc["start_date"]))
        self.assertEqual(s["_panel"]["last_seen"], 100)    # nada cambió: no se reescribió
        self.db.save_swaps([{"swap_id": "a", "state": "xmr is locked"}], now=300)
        s = self.db.swaps()[0]
        self.assertEqual((s["state"], s["btc_lock_txid"], s["_panel"]["updated"]), ("xmr is locked", "11" * 32, 300))

    def test_swaps_sorted_by_real_date(self):
        self.db.save_swaps([{"swap_id": "morning", "start_date": "2026-12-03 9:05:03.1 +00:00:00", "state": "x"},
                            {"swap_id": "evening", "start_date": "2026-12-03 21:00:00.1 +00:00:00", "state": "x"},
                            {"swap_id": "old", "start_date": "2026-11-30 23:00:00", "state": "x"}], now=1)
        self.assertEqual([s["swap_id"] for s in self.db.swaps()], ["evening", "morning", "old"])

    def test_replaced_unconfirmed_txs_are_pruned(self):
        self.db.save_txs("btc:a", "btc", [{"txid": "orig", "direction": "out", "status": "pool"},
                                          {"txid": "old", "direction": "in", "status": "ok"}])
        self.assertEqual(self.db.prune_unconfirmed("btc:a", ["bump", "old"]), 1)
        self.assertEqual([t["txid"] for t in self.db.txs("btc:a")], ["old"])

    def test_shutdown_leaves_no_wal(self):
        self.db.save_swaps([{"swap_id": "a", "state": "x"}])
        wal = Path(str(self.db.path) + "-wal")
        self.db.shutdown()
        self.assertFalse(wal.exists() and wal.stat().st_size)
        with self.assertRaises(sqlite3.Error):
            self.db.swaps()
        self.db.reopen()
        self.assertEqual(len(self.db.swaps()), 1)

    def test_balance_points_on_change_or_hourly(self):
        self.assertTrue(self.db.save_balance("xmr:A", "xmr", 5, 5, now=1000))
        self.assertFalse(self.db.save_balance("xmr:A", "xmr", 5, 5, now=1100))
        self.assertTrue(self.db.save_balance("xmr:A", "xmr", 6, 5, now=1200))
        self.assertTrue(self.db.save_balance("xmr:A", "xmr", 6, 5, now=1200 + DB.BALANCE_EVERY))
        self.assertFalse(self.db.save_balance("xmr:A", "xmr", None, None))
        self.assertEqual([b["balance"] for b in self.db.balances("xmr:A")], [5, 6, 6])
        self.assertEqual(self.db.last_balance("xmr:A")["balance"], 6)
        self.assertIsNone(self.db.last_balance("xmr:B"))

    def test_txs_insert_then_update(self):
        t = {"txid": "t1", "direction": "in", "amount": 5, "status": "pool"}
        self.assertEqual(self.db.save_txs("btc:asb", "btc", [t, {"txid": "x", "direction": "raro"}], now=1), 1)
        self.assertEqual(self.db.save_txs("btc:asb", "btc", [{**t, "status": "ok", "height": 7, "time": 50}], now=2), 0)
        (row,) = self.db.txs("btc:asb")
        self.assertEqual((row["status"], row["height"], row["time"], row["first_seen"]), ("ok", 7, 50, 1))

    def test_xmr_transfers(self):
        rows = DB.xmr_transfers({"in": [{"txid": "a", "type": "in", "amount": 3, "height": 9, "timestamp": 99, "address": "SUB", "fee": 1}],
                                 "out": [{"txid": "b", "type": "out", "amount": 2, "fee": 1, "height": 10, "timestamp": 100}],
                                 "pool": [{"txid": "c", "type": "pool", "amount": 4, "height": 0, "timestamp": 101}]})
        self.assertEqual([(r["txid"], r["direction"], r["status"], r["fee"]) for r in rows],
                         [("a", "in", "ok", None), ("b", "out", "ok", 1), ("c", "in", "pool", None)])
        self.assertIsNone(rows[2]["height"])
        self.assertEqual(DB.xmr_transfers(None), [])


def _asb_db(path, states):
    c = sqlite3.connect(path)
    c.execute("create table swap_states (id integer primary key autoincrement, swap_id text, entered_at text, state text)")
    c.execute("create table peers (swap_id text, peer_id text)")
    c.execute("insert into peers values ('s1', 'PEER')")
    for sid, st in states:
        c.execute("insert into swap_states (swap_id, entered_at, state) values (?, '2026-12-01 10:00:00.123', ?)", (sid, json.dumps(st)))
    c.commit()
    c.close()


class AsbDbTest(unittest.TestCase):
    def test_reads_amounts_and_never_secrets(self):
        st3 = {"a": SECRET, "s_a": SECRET, "v": SECRET, "btc": 50000, "xmr": 2 * 10 ** 11, "tx_redeem_fee": 300}
        proof = {"tx_hash": "AB" * 32, "tx_key": SECRET}
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"
        _asb_db(db, [("s1", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s1", {"Alice": {"BtcLocked": {"state3": st3}}}),
                     ("s1", {"Alice": {"XmrLockTransactionConstructed": {"state3": st3, "transfer_proof": proof}}}),
                     ("s1", {"Alice": {"XmrLockTransactionSent": {"state3": st3, "transfer_proof": proof}}}),
                     ("s1", {"Alice": {"Done": "BtcRedeemed"}}),
                     ("s2", {"Alice": {"Started": {"state3": st3}}}),            # intento sin BTC del cliente: no es un swap
                     ("s2", {"Alice": {"Done": "SafelyAborted"}}),
                     ("s3", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s3", {"Alice": {"Done": {"BtcPunished": {"state3": st3, "transfer_proof": proof}}}}),
                     ("s4", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s4", {"Alice": {"Done": {"BtcWithheld": {"state3": st3}}}}),
                     ("s5", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s5", {"Alice": {"Done": {"XmrRefunded": {"state3": {**st3, "should_publish_tx_withhold": True}}}}}),
                     ("s6", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s6", {"Alice": {"CancelTimelockExpired": {"state3": st3}}})])
        swaps, xtx = RC.asb_db_swaps(db)
        s1 = next(s for s in swaps if s["swap_id"] == "s1")
        self.assertEqual((s1["state"], s1["completed"], s1["btc_amount"], s1["xmr_amount"], s1["btc_redeem_fee"], s1["peer_id"]),
                         ("btc is redeemed", True, 50000, 2 * 10 ** 11, 300, "PEER"))
        self.assertEqual(s1["exchange_rate"], 250000)   # sats por XMR
        self.assertEqual(s1["start_date"], "2026-12-01 10:00:00.123")
        self.assertEqual(xtx, {"s1": {"txid": "ab" * 32, "sent": True}, "s3": {"txid": "ab" * 32, "sent": False}})   # nunca pasó por un estado con el XMR publicado
        by = {s["swap_id"]: (s["state"], s["completed"]) for s in swaps}
        self.assertNotIn("s2", by)
        self.assertEqual(by["s3"], ("btc is punished", True))
        self.assertEqual(by["s4"], ("btc withheld", True))
        self.assertEqual(by["s5"], ("xmr is refunded", False))     # aún tiene que publicar TxWithhold
        self.assertEqual(by["s6"], ("cancel timelock is expired", False))   # el mismo texto que get_swaps
        self.assertNotIn(SECRET, json.dumps([swaps, xtx]))

    def test_xmr_lock_not_sent_when_timelock_expired_first(self):
        st3 = {"btc": 1, "xmr": 10 ** 12}
        proof = {"tx_hash": "cd" * 32, "tx_key": SECRET}
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"
        _asb_db(db, [("s1", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s1", {"Alice": {"XmrLockTransactionConstructed": {"state3": st3, "transfer_proof": proof}}}),
                     ("s1", {"Alice": {"WaitingForCancelTimelockExpiration": {"state3": st3, "transfer_proof": proof}}}),
                     ("s1", {"Alice": {"BtcCancelled": {"state3": st3, "transfer_proof": proof}}}),
                     ("s2", {"Alice": {"BtcLockTransactionSeen": {"state3": st3}}}),
                     ("s2", {"Alice": {"XmrLockTransactionSent": {"state3": st3, "transfer_proof": proof}}}),
                     ("s2", {"Alice": {"BtcCancelled": {"state3": st3, "transfer_proof": proof}}})])
        _swaps, xtx = RC.asb_db_swaps(db)
        self.assertEqual((xtx["s1"]["sent"], xtx["s2"]["sent"]), (False, True))


def _tx(vin, vout, segwit=True):
    b = struct.pack("<I", 2) + (b"\x00\x01" if segwit else b"") + bytes([len(vin)])
    for txid, n in vin:
        b += bytes.fromhex(txid)[::-1] + struct.pack("<I", n) + b"\x00" + b"\xff" * 4
    b += bytes([len(vout)])
    for v, s in vout:
        b += struct.pack("<Q", v) + bytes([len(s)]) + s
    if segwit:
        b += b"\x00" * len(vin)
    return (b + b"\x00" * 4).hex()


def _txid(h):
    return hashlib.sha256(hashlib.sha256(bytes.fromhex(h)).digest()).digest()[::-1].hex()


class BtcTest(unittest.TestCase):
    def test_parse_tx(self):
        for segwit in (True, False):
            t = RC.parse_tx(_tx([("11" * 32, 3)], [(1000, b"\x00\x14" + b"\x01" * 20), (5, b"\x6a")], segwit))
            self.assertEqual(t["vin"], [("11" * 32, 3)])
            self.assertEqual(t["vout"], [(1000, b"\x00\x14" + b"\x01" * 20), (5, b"\x6a")])

    def test_scan_in_and_out_with_fee(self):
        mine, other = b"\x00\x14" + b"\x01" * 20, b"\x00\x14" + b"\x02" * 20
        fund = _tx([("00" * 32, 0)], [(10000, mine)])
        f = _txid(fund)
        spend = _tx([(f, 0)], [(6000, other), (3500, mine)])
        s = _txid(spend)
        txs = {f: fund, s: spend}
        hdr = (b"\x00" * 68 + struct.pack("<I", 1700000000) + b"\x00" * 8).hex()

        class El:
            def call(self, method, params=None):
                if method == "blockchain.scripthash.get_balance":
                    return {"confirmed": 3500, "unconfirmed": 0} if params[0] == BS.scripthash(mine) else {}
                if method == "blockchain.scripthash.get_history":
                    return [{"tx_hash": f, "height": 5}, {"tx_hash": s, "height": 0}] if params[0] == BS.scripthash(mine) else []
                if method == "blockchain.transaction.get":
                    return txs[params[0]]
                if method == "blockchain.block.header":
                    return hdr
                raise AssertionError(method)
        cache = {}
        bal, out = RC.BtcHistory(El(), cache.get, cache.__setitem__).scan([mine])
        self.assertEqual(bal, {"confirmed": 0, "unconfirmed": 3500})   # el cambio vuelve en una tx aún sin confirmar
        got = {t["txid"]: t for t in out}
        self.assertEqual((got[f]["direction"], got[f]["amount"], got[f]["fee"], got[f]["time"], got[f]["status"]),
                         ("in", 10000, None, 1700000000, "ok"))
        self.assertEqual((got[s]["direction"], got[s]["amount"], got[s]["fee"], got[s]["height"], got[s]["status"]),
                         ("out", 6000, 500, None, "pool"))
        self.assertEqual(set(cache), {f, s})


class ElectrumBatchTest(unittest.TestCase):
    def test_calls_match_answers_by_id(self):
        import socket
        import threading
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)

        def server():
            f = b.makefile("rb")
            reqs = [json.loads(f.readline()) for _ in range(3)]
            b.sendall(b'{"jsonrpc":"2.0","method":"blockchain.headers.subscribe","params":[]}\n')   # aviso sin id
            for r in reversed(reqs):
                b.sendall(json.dumps({"id": r["id"], "result": None if r["params"] == ["n"] else r["params"][0]}).encode() + b"\n")
        threading.Thread(target=server, daemon=True).start()
        el = BS.Electrum("tcp://127.0.0.1:1")
        el.sock, el.f = a, a.makefile("rb")
        self.assertEqual(el.calls([("m", ["x"]), ("m", ["n"]), ("m", ["z"])]), ["x", None, "z"])


class PanelDatosTest(unittest.TestCase):
    def setUp(self):
        self.db = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.enterContext(patch.object(app, "DATOS", self.db))
        self.enterContext(patch.dict(app._datos, swaps_at=None, swaps_source=None, swaps_error=None))

    def test_swaps_come_from_asb_db_when_rpc_is_down(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"
        _asb_db(db, [("s1", {"Alice": {"BtcLockTransactionSeen": {"state3": {"btc": 1, "xmr": 10 ** 12, "a": SECRET}}}})])
        self.enterContext(patch.object(app, "swap_db", lambda: db))
        self.enterContext(patch.object(app, "PASSWORD_FILE", Path("/nonexistent/rpc-password")))
        d = app.swaps_data()
        self.assertEqual(d["source"], "asb-db")
        self.assertEqual([s["swap_id"] for s in d["swaps"]], ["s1"])
        self.assertNotIn(SECRET, json.dumps(d))

    def test_rpc_swaps_win_and_wallet_sync_on_change(self):
        self.enterContext(patch.object(app, "swap_db", lambda: Path("/nonexistent/sqlite")))
        pw = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pw"
        pw.write_text("x")
        self.enterContext(patch.object(app, "PASSWORD_FILE", pw))
        state = {"v": "btc is locked"}
        self.enterContext(patch.object(app, "rpc_call", lambda m, p, params=None: {"result": {"swaps": [{"swap_id": "r", "state": state["v"]}]}}))
        pool = XR.Pool(Path(self.enterContext(tempfile.TemporaryDirectory())), dict)
        pool._last["asb"] = 1
        self.enterContext(patch.object(app, "XP", pool))
        app.collect_swaps()
        self.assertIn("asb", pool._last)   # swap nuevo: no hace falta
        state["v"] = "xmr is locked"
        app.collect_swaps()
        self.assertNotIn("asb", pool._last)
        self.assertEqual(app._datos["swaps_source"], "rpc")
        self.assertEqual(self.db.swaps()[0]["state"], "xmr is locked")

    def test_xmr_refresh_is_saved_by_address(self):
        app._xmr_refreshed("asb", {"address": "ADDR", "balance": 9, "unlocked": 4},
                           {"in": [{"txid": "t", "type": "in", "amount": 9, "height": 3, "timestamp": 5}]})
        self.assertEqual(self.db.last_balance("xmr:ADDR")["balance"], 9)
        self.enterContext(patch.object(app, "xmr_sources", lambda: {"asb": {"address": "ADDR"}}))
        self.enterContext(patch.object(app, "mined_btc", lambda: [{"id": "m1", "address": "bc1x"}]))
        self.enterContext(patch.object(app.EXPLORERS, "get", dict))
        self.assertEqual([t["txid"] for t in app.movimientos_data({"wallet": ["xmr:asb"]})["txs"]], ["t"])
        self.assertEqual(app.wallet_db_key("btc:m1"), "btc:bc1x")
        self.assertEqual(app.wallet_db_key("btc:asb"), "btc:asb")
        self.assertIsNone(app.wallet_db_key("btc:nada"))
        self.assertEqual(app.movimientos_data({"wallet": ["otra"]})["txs"], [])

    def test_internal_btc_key_follows_the_bdk_wallet(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        c = sqlite3.connect(d / "w.sqlite")
        c.execute("create table bdk_descriptor_derived_spks (descriptor_id text, spk_index integer, spk blob)")
        c.execute("insert into bdk_descriptor_derived_spks values ('A', 0, x'0014'), ('B', 0, x'0015')")
        c.commit()
        c.close()
        self.enterContext(patch.object(app, "BTC_DB", d / "w.sqlite"))
        k = app.btc_asb_key()
        self.assertTrue(k.startswith("btc:asb:"))
        self.assertEqual(app.wallet_db_key("btc:asb"), k)
        self.enterContext(patch.object(app, "BTC_DB", d / "no-existe.sqlite"))
        self.assertEqual(app.btc_asb_key(), k)       # el asb parado: la última conocida

    def test_internal_btc_falls_back_to_saved_balance(self):
        self.db.save_balance("btc:asb", "btc", 777, 700)
        self.enterContext(patch.object(app, "mined_btc", list))
        self.enterContext(patch.object(app, "btc_balances", lambda a: {}))
        self.enterContext(patch.object(app, "xmr_sources", dict))
        row = app.all_wallets({})[0]
        self.assertEqual((row["balance"], row["available"], row["source"]), (777, 700, "electrum"))
        row = app.all_wallets({"bitcoin_balance": {"result": {"balance": 5}}})[0]
        self.assertEqual((row["balance"], row["source"]), (5, "asb"))


if __name__ == "__main__":
    unittest.main()
