"""Exploradores de bloques (enlaces de Swaps) y txid del bloqueo de XMR leído de la base de datos del asb."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import exploradores as EX  # noqa: E402
import panel as app  # noqa: E402

TX = "ab" * 32
KEY = "cd" * 32


class ExplorersTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ex = EX.Explorers(self.d / "e.json")

    def test_defaults_set_reset(self):
        g = self.ex.get()
        self.assertEqual(g["btc"], {**EX.DEFAULTS["btc"], "custom": False})
        self.assertNotIn("address", g["xmr"])
        g = self.ex.set({"btc": {"root": "http://192.168.1.183:8080/", "tx": "/tx/"}})
        self.assertEqual(g["btc"], {"root": "http://192.168.1.183:8080", "tx": "tx", "address": "address", "custom": True})
        self.assertEqual(oct(self.ex.path.stat().st_mode & 0o777), "0o600")
        self.assertFalse(g["xmr"]["custom"])
        self.assertEqual(self.ex.set({"btc": None})["btc"]["root"], "https://mempool.space")
        self.assertNotIn("btc", json.loads(self.ex.path.read_text()))

    def test_testnet_defaults_follow_network(self):
        nets = {"btc": "Testnet", "xmr": "Stagenet"}
        ex = EX.Explorers(self.d / "t.json", lambda: nets)
        self.assertEqual(ex.get()["btc"]["root"], "https://mempool.space/testnet")
        self.assertEqual(ex.get()["xmr"]["root"], "https://stagenet.xmrchain.net")
        self.assertFalse(ex.get()["btc"]["custom"])
        ex.set({"xmr": {"root": "http://xmr.lan"}})
        nets.update(btc="Mainnet", xmr="Mainnet")
        g = ex.get()
        self.assertEqual((g["btc"]["root"], g["xmr"]["root"], g["xmr"]["custom"]), ("https://mempool.space", "http://xmr.lan", True))

    def test_rejects_bad_values(self):
        for bad in ({"btc": {"root": "javascript:alert(1)"}}, {"btc": {"root": "ftp://x"}}, {"btc": {"root": ""}},
                    {"btc": {"root": "https://a b"}}, {"btc": {"root": 'https://x"><script>'}},
                    {"btc": {"root": "https://user:pw@x"}}, {"btc": {"root": "https://x/?q=1"}},
                    {"btc": {"tx": "../x"}}, {"btc": {"tx": "a b"}}, {"btc": {"tx": ""}}, {"xmr": "x"}, "nada"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.ex.set(bad)
        self.assertFalse(self.ex.get()["btc"]["custom"])

    def test_corrupt_file_falls_back(self):
        self.ex.path.write_text(json.dumps({"btc": {"root": "javascript:x", "tx": 5}, "xmr": []}))
        self.assertEqual(self.ex.get()["btc"]["root"], "https://mempool.space")
        self.ex.path.write_text("{")
        self.assertEqual(self.ex.get()["xmr"]["root"], "https://xmrchain.net")

    def test_admin_action(self):
        self.enterContext(patch.object(app, "EXPLORERS", self.ex))
        log = self.enterContext(patch.object(app, "_log_change"))
        self.enterContext(patch.object(app, "ajustes_data", lambda: {"explorers": self.ex.get()}))
        r = app.ajustes_action({"action": "explorers_set", "changes": {"xmr": {"root": "http://xmr.lan"}}})
        self.assertEqual(r["explorers"]["xmr"]["root"], "http://xmr.lan")
        self.assertIn("exploradores", log.call_args[0][0])
        with self.assertRaises(app.EditError):
            app.ajustes_action({"action": "explorers_set", "changes": {"xmr": {"root": "nada"}}})


class XmrLockTxidTest(unittest.TestCase):
    def test_reads_tx_hash_not_key(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"
        c = sqlite3.connect(db)
        c.execute("create table swap_states (id integer primary key autoincrement, swap_id text, entered_at text, state text)")
        proof = {"tx_hash": TX, "tx_key": KEY}
        old = {"tx_hash": "ee" * 32, "tx_key": KEY}
        rows = [("s1", {"Alice": {"BtcLocked": {}}}), ("s1", {"Alice": {"XmrLockTransactionSent": {"transfer_proof": proof}}}),
                ("s1", {"Alice": {"Done": "BtcRedeemed"}}), ("s2", {"Alice": {"Started": {}}}),
                ("s3", {"Alice": {"XmrLocked": {"transfer_proof": {"tx_key": KEY, "tx_hash": TX.upper()}}}}),
                # el asb rehízo el bloqueo: la primera transacción nunca se publicó
                ("s4", {"Alice": {"XmrLockTransactionConstructed": {"transfer_proof": old}}}), ("s4", {"Alice": {"XmrReadyToLock": {}}}),
                ("s4", {"Alice": {"XmrLockTransactionConstructed": {"transfer_proof": proof}}}),
                ("s4", {"Alice": {"XmrLockTransactionSent": {"transfer_proof": proof}}}),
                ("s5", {"Alice": {"XmrLockTransactionConstructed": {"transfer_proof": proof}}})]
        c.executemany("insert into swap_states (swap_id, entered_at, state) values (?, '', ?)", [(a, json.dumps(b)) for a, b in rows])
        c.commit()
        c.close()
        got = app.xmr_lock_txids(db)
        sent = {"txid": TX, "sent": True}
        self.assertEqual(got, {"s1": sent, "s3": sent, "s4": sent, "s5": {"txid": TX, "sent": False}})
        self.assertNotIn(KEY, json.dumps(got))
        with patch.dict("os.environ", {"ASB_SWAP_DB": ""}), patch.object(app, "asb_data_dir", lambda: db.parent):
            self.assertEqual(app.swap_db(), db)
        self.assertEqual(app.xmr_lock_txids(db.parent / "no-existe"), {})


if __name__ == "__main__":
    unittest.main()
