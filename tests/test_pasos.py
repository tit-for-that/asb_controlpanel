"""Línea de tiempo de los swaps (panel/pasos.py): horas de cada estado, camino normal, ramas y textos."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import avisos as AV  # noqa: E402
import pasos as P  # noqa: E402
import recogida as RC  # noqa: E402

T0 = 1_796_000_000   # una hora cualquiera (segundos UTC)


def h(*pairs):
    return [{"state": s, "at": T0 + dt} for s, dt in pairs]


class EpochTest(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(P.epoch("2026-12-01 10:00:00.123"), 1796119200.123)
        self.assertEqual(P.epoch("2026-12-01 10:00:00.5 +00:00:00"), 1796119200.5)
        self.assertEqual(P.epoch("2026-12-01 9:05:03 +01:00:00"), P.epoch("2026-12-01 08:05:03"))   # hora sin cero
        self.assertEqual(P.epoch("2026-12-01T10:00:00Z"), 1796119200)
        self.assertEqual(P.epoch("2026-12-01T10:00:00-02:30"), 1796119200 + 9000)
        self.assertEqual(P.epoch(1796119200), 1796119200.0)
        for bad in (None, "", "ayer", True, 0, "2026-13-45 99:00:00"):
            self.assertIsNone(P.epoch(bad), bad)


class AliceTest(unittest.TestCase):
    def test_in_progress_shows_passed_current_and_remaining(self):
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 540), ("xmr is ready to lock", 541),
                       ("xmr lock transaction constructed", 542), ("xmr lock transaction sent", 545)),
                     "xmr lock transaction sent", False, {"xmr lock transaction sent": "3/10 confirmaciones"})
        st = [(s["state"], s["status"]) for s in tl["steps"]]
        self.assertEqual(st, [("bitcoin lock transaction in mempool", "done"), ("btc is locked", "done"),   # los internos no salen
                              ("xmr lock transaction sent", "current"), ("xmr is locked", "future"),
                              ("xmr lock transfer proof sent", "future"), ("encrypted signature is learned", "future"),
                              ("bitcoin redeem transaction published", "future"), ("btc is redeemed", "future")])
        cur = tl["steps"][2]
        self.assertEqual((cur["label"], cur["at"], cur["note"]), ("XMR enviado al bloqueo", T0 + 545, "3/10 confirmaciones"))
        self.assertEqual(tl["steps"][1]["at"], T0 + 540)
        self.assertTrue(all(s["at"] is None for s in tl["steps"][3:]))
        self.assertEqual((tl["outcome"], tl["tone"], tl["started"], tl["ended"]), ("En curso", "ok", T0, None))

    def test_labels_are_the_simplex_ones(self):
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 1), ("xmr lock transaction sent", 2),
                       ("xmr is locked", 3)), "xmr is locked", False)
        for s in tl["steps"]:
            text = AV.state_label(s["state"])
            self.assertEqual(s["label"].lower(), text.split(": ")[0].lower(), s["state"])
        cur = tl["steps"][3]
        self.assertEqual((cur["label"], cur["hint"]), ("XMR bloqueado y confirmado", "esperando la firma del cliente"))
        self.assertEqual(tl["steps"][0]["hint"], "")   # la explicación solo en el último paso alcanzado

    def test_completed(self):
        happy = ["bitcoin lock transaction in mempool", "btc is locked", "xmr lock transaction sent", "xmr is locked",
                 "xmr lock transfer proof sent", "encrypted signature is learned", "bitcoin redeem transaction published", "btc is redeemed"]
        tl = P.alice(h(*[(s, i * 60) for i, s in enumerate(happy)]), "btc is redeemed", True)
        self.assertEqual([s["status"] for s in tl["steps"]], ["done"] * 8)
        self.assertEqual({s["tone"] for s in tl["steps"]}, {"ok"})
        self.assertEqual((tl["outcome"], tl["tone"], tl["started"], tl["ended"]), ("Completado", "ok", T0, T0 + 420))
        self.assertEqual(tl["steps"][-1]["label"], "BTC cobrado")

    def test_refund_branch_drops_the_happy_path(self):
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 60), ("xmr lock transaction sent", 120),
                       ("xmr is locked", 180), ("cancel timelock is expired", 7200), ("btc is cancelled", 7260),
                       ("btc is refunded", 7300), ("xmr is refundable", 7400), ("xmr is refunded", 7500)),
                     "xmr is refunded", True)
        self.assertEqual([s["tone"] for s in tl["steps"]], ["ok"] * 4 + ["warn"] * 5)
        self.assertNotIn("future", [s["status"] for s in tl["steps"]])
        self.assertEqual((tl["outcome"], tl["tone"]), ("Reembolsado", "warn"))

    def test_refund_in_progress_is_amber_and_has_no_future(self):
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 60), ("cancel timelock is expired", 99)),
                     "cancel timelock is expired", False)
        self.assertEqual([s["status"] for s in tl["steps"]], ["done", "done", "current"])
        self.assertEqual((tl["outcome"], tl["tone"], tl["steps"][-1]["tone"]), ("En curso", "warn", "warn"))

    def test_punish_is_red(self):
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is punishable", 50)), "btc is punishable", False)
        self.assertEqual((tl["steps"][-1]["tone"], tl["tone"]), ("bad", "bad"))
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is punishable", 50), ("btc is punished", 60)), "btc is punished", True)
        self.assertEqual((tl["outcome"], tl["tone"]), ("Castigado", "bad"))

    def test_deposit_outcomes(self):
        base = [("bitcoin lock transaction in mempool", 0), ("btc is cancelled", 5)]
        self.assertEqual(P.alice(h(*base, ("btc withheld", 9)), "btc withheld", True)["outcome"], "Depósito retenido")
        self.assertEqual(P.alice(h(*base, ("btc mercy confirmed", 9)), "btc mercy confirmed", True)["outcome"], "Depósito devuelto")

    def test_repeated_states_and_missing_times(self):
        tl = P.alice([{"state": "bitcoin lock transaction in mempool", "at": T0}, {"state": "bitcoin lock transaction in mempool", "at": T0 + 9},
                      {"state": "btc is locked", "at": "no es una fecha"}], "xmr is locked", False)
        self.assertEqual([(s["state"], s["at"], s["status"]) for s in tl["steps"][:3]],
                         [("bitcoin lock transaction in mempool", T0, "done"), ("btc is locked", None, "done"),
                          ("xmr is locked", None, "current")])          # lo de ahora aún no estaba en el historial
        self.assertEqual(tl["steps"][3]["state"], "xmr lock transfer proof sent")

    def test_empty_history(self):
        tl = P.alice([], "bitcoin lock transaction in mempool", False)
        self.assertEqual(tl["steps"][0]["status"], "current")
        self.assertEqual(len(tl["steps"]), 8)
        self.assertEqual(P.alice(None, None, False)["steps"][0]["status"], "future")

    def test_quiet_state_shown_while_current(self):
        tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 1), ("xmr is ready to lock", 2)), "xmr is ready to lock", False)
        self.assertEqual([s["status"] for s in tl["steps"][:4]], ["done", "done", "current", "future"])
        self.assertEqual(tl["steps"][3]["state"], "xmr lock transaction sent")


class BobTest(unittest.TestCase):
    def test_purchase(self):
        tl = P.bob(h(("Started", 0), ("SwapSetupCompleted", 2), ("BtcLocked", 30), ("XmrLockProofReceived", 900)), "XmrLockProofReceived", False)
        self.assertEqual([(s["state"], s["status"]) for s in tl["steps"]],
                         [("Started", "done"), ("BtcLocked", "done"), ("XmrLockProofReceived", "current"), ("XmrLocked", "future"),
                          ("EncSigSent", "future"), ("BtcRedeemed", "future"), ("XmrRedeemed", "future")])
        self.assertEqual(tl["steps"][2]["label"], "El maker dice que bloqueó el XMR")
        done = P.bob(h(("Started", 0), ("BtcLocked", 30), ("XmrLocked", 60), ("EncSigSent", 70), ("BtcRedeemed", 80), ("XmrRedeemed", 90)), "XmrRedeemed", True)
        self.assertEqual((done["outcome"], done["steps"][-1]["label"], done["steps"][-1]["hint"]), ("Completado", "XMR recibido", "compra terminada"))
        ref = P.bob(h(("Started", 0), ("BtcLocked", 30), ("CancelTimelockExpired", 99), ("BtcCancelled", 100), ("BtcRefunded", 120)), "BtcRefunded", True)
        self.assertEqual((ref["outcome"], [s["tone"] for s in ref["steps"]]), ("Reembolsado", ["ok", "ok", "warn", "warn", "warn"]))


class FromDatabasesTest(unittest.TestCase):
    def test_asb_db_gives_the_time_of_each_state(self):
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"
        c = sqlite3.connect(db)
        c.execute("create table swap_states (id integer primary key autoincrement, swap_id text, entered_at text, state text)")
        c.execute("create table peers (swap_id text, peer_id text)")
        rows = [("2026-12-01 10:00:00.5 +00:00:00", {"BtcLockTransactionSeen": {}}), ("2026-12-01 10:09:00 +00:00:00", {"BtcLocked": {}}),
                ("2026-12-01 10:09:00 +00:00:00", {"BtcLocked": {}}), ("2026-12-01 10:09:01 +00:00:00", {"XmrLockTransactionSent": {}}),
                ("2026-12-01 10:30:00 +00:00:00", {"Done": "BtcRedeemed"})]
        for at, st in rows:
            c.execute("insert into swap_states (swap_id, entered_at, state) values ('s1', ?, ?)", (at, json.dumps({"Alice": st})))
        c.commit()
        c.close()
        (s,), _ = RC.asb_db_swaps(db)
        self.assertEqual(s["state_history"], [{"state": "bitcoin lock transaction in mempool", "at": 1796119200.5},
                                              {"state": "btc is locked", "at": 1796119740},
                                              {"state": "xmr lock transaction sent", "at": 1796119741},
                                              {"state": "btc is redeemed", "at": 1796121000}])

    def test_panel_timeline_uses_history_then_events(self):
        import panel as app
        s = {"swap_id": "s1", "state": "btc is locked", "completed": 0,
             "state_history": h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 60)),
             "_panel": {"events": [{"at": T0 + 999, "state": "btc is locked"}]}}
        tl = app.swap_timeline(s)
        self.assertEqual([x["at"] for x in tl["steps"][:2]], [T0, T0 + 60])
        del s["state_history"]
        tl = app.swap_timeline(s)
        self.assertEqual((tl["steps"][0]["state"], tl["steps"][0]["at"], tl["steps"][0]["status"]), ("btc is locked", T0 + 999, "current"))

    def test_xmr_confirmations_note(self):
        import panel as app
        s = {"swap_id": "s1", "state": "xmr lock transaction sent", "completed": 0,
             "state_history": h(("bitcoin lock transaction in mempool", 0), ("xmr lock transaction sent", 60)),
             "_panel": {"xmr_lock_txid": "ab" * 32}}
        with patch.object(app, "xmr_lock_confirmations", return_value=(4, 10)), patch.object(app.DATOS, "tx_info", return_value=None):
            tl = app.swap_timeline(s, app.swap_txs(s, [], None, 10))
        self.assertEqual(tl["steps"][1]["conf"], {"n": 4, "need": 10, "coin": "xmr", "txid": "ab" * 32})
        with patch.object(app.XP, "snapshot", return_value={"wallets": {"asb": {"height": 105}}}), \
             patch.object(app.DATOS, "tx_height", return_value=100), patch.object(app, "CONFIG_FILE", Path("/nonexistent/config.toml")):
            self.assertEqual(app.xmr_lock_confirmations("ab" * 32), (5, 10))
        with patch.object(app.XP, "snapshot", return_value={"wallets": {"asb": {"height": 150}}}), \
             patch.object(app.DATOS, "tx_height", return_value=100), patch.object(app, "CONFIG_FILE", Path("/nonexistent/config.toml")):
            self.assertEqual(app.xmr_lock_confirmations("ab" * 32), (50, 10))   # sin tope: «✓ 10+ conf.» lo pone la página
        with patch.object(app.DATOS, "tx_height", return_value=None):
            self.assertIsNone(app.xmr_lock_confirmations("ab" * 32))


if __name__ == "__main__":
    unittest.main()
