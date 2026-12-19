"""Idiomas de la línea de tiempo y del detalle de Swaps (pasos.py, panel.swap_txs / swap_timeline / swaps_data).

- Las claves pasos.* en español son exactamente los textos de fábrica de los avisos (avisos.STATE_TEXTS y STATE_LABELS),
  BOB_LABELS y los resultados: no pueden separarse.
- Con el panel en inglés, la web sale en inglés; avisos.state_label / state_text siguen en español (los avisos de SimpleX los pasan luego a su propio idioma).
"""
import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel as app  # noqa: E402  (antes que nada: configura el catálogo de idiomas)
import avisos as AV  # noqa: E402
import i18n  # noqa: E402
import pasos as P  # noqa: E402

T0 = 1_796_000_000
ES = i18n.flatten(json.loads((ROOT / "panel" / "i18n" / "es.json").read_text(encoding="utf-8")))
SPANISH = re.compile(r"[áéíóúñ¿¡]|\b(?:del|los|las|para|sin|aún|cliente|cobrado|bloqueo|enviado|preparando|esperando|plazo|"
                     r"reembolso|depósito|retenido|devuelto|castigado|curso|completado|recuperando|firma|maker dice)\b", re.I)


def h(*pairs):
    return [{"state": s, "at": T0 + dt} for s, dt in pairs]


def english():
    return patch.object(i18n.catalog(), "current", lambda: "en")


class SpanishKeysMatchSimplex(unittest.TestCase):
    def test_alice_keys_are_the_simplex_texts(self):
        got = {k[len("pasos.alice."):]: v for k, v in ES.items() if k.startswith("pasos.alice.")}
        self.assertEqual(got, {P.slug(st): txt for st, txt in AV.STATE_TEXTS.items()})

    def test_regex_fallback_labels_have_a_key_with_the_same_text(self):
        for rx, label in AV.STATE_LABELS:
            with self.subTest(rx=rx):
                state = next(s for s in ("btc withheld x", "mercy x", "btc punished x", "punish x", "early refund x", "xmr refund x",
                                         "btc refund x", "waiting cancel x", "cancel expired x", "cancel x", "abort x",
                                         "redeemed x", "redeem sent x", "enc sig x", "transfer proof x", "xmr locked x", "xmr lock x",
                                         "bitcoin lock seen x", "btc locked x", "btc mempool x", "setup x")
                             if AV.state_label(s) == label and s not in AV.STATE_TEXTS)
                key = P.alice_key(state)
                self.assertIsNotNone(key, state)
                self.assertEqual(ES[key], label)

    def test_bob_and_outcomes(self):
        self.assertEqual({k[len("pasos.bob."):]: v for k, v in ES.items() if k.startswith("pasos.bob.")}, P.BOB_LABELS)
        self.assertEqual({k[len("pasos.outcome."):]: v for k, v in ES.items() if k.startswith("pasos.outcome.")}, P.OUTCOMES)
        self.assertEqual(ES["pasos.estado_desconocido"], "estado desconocido")

    def test_spanish_output_unchanged(self):
        tl = P.alice(h(("btc is locked", 0), ("xmr is locked", 60)), "xmr is locked", False)
        cur = next(s for s in tl["steps"] if s["status"] == "current")
        self.assertEqual((cur["label"], cur["hint"]), ("XMR bloqueado y confirmado", "esperando la firma del cliente"))
        self.assertEqual((tl["outcome"], tl["outcome_code"]), ("En curso", "en_curso"))
        self.assertEqual(P.alice(h(("btc is redeemed", 0)), "btc is redeemed", True)["outcome"], "Completado")
        self.assertEqual(P.alice([], "algo nuevo raro", False)["steps"][0]["label"], "Algo nuevo raro")   # sin clave: tal cual


class English(unittest.TestCase):
    def test_alice_timeline_in_english(self):
        with english():
            tl = P.alice(h(("bitcoin lock transaction in mempool", 0), ("btc is locked", 540), ("xmr is locked", 900)), "xmr is locked", False)
            done = P.alice(h(("btc is locked", 0), ("btc withheld", 60)), "btc withheld", True)
            fallback = P.alice([], "BtcEarlyRefundX", False)
        labels = [s["label"] for s in tl["steps"]]
        self.assertEqual(labels[:3], ["Client's BTC seen on the network, unconfirmed", "Client's BTC confirmed", "XMR locked and confirmed"])
        self.assertEqual(tl["steps"][2]["hint"], "waiting for the client's encrypted signature")
        self.assertEqual((tl["outcome"], tl["outcome_code"]), ("In progress", "en_curso"))
        self.assertEqual((done["outcome"], done["outcome_code"], done["steps"][-1]["label"]),
                         ("Deposit withheld", "deposito_retenido", "Anti-spam deposit withheld"))
        self.assertEqual(fallback["steps"][0]["label"], "Early refund to the client")
        for s in tl["steps"] + done["steps"]:
            self.assertIsNone(SPANISH.search(s["label"] + " " + s["hint"]), s)

    def test_every_state_in_english(self):
        with english():
            for st in list(AV.STATE_TEXTS):
                lbl, hint = P.ALICE.label(st)
                self.assertIsNone(SPANISH.search(lbl + " " + hint), st)
            for st in P.BOB_LABELS:
                lbl, hint = P.BOB.label(st)
                self.assertIsNone(SPANISH.search(lbl + " " + hint), st)
            for code in P.OUTCOMES:
                self.assertIsNone(SPANISH.search(i18n.tr(f"pasos.outcome.{code}")), code)
            self.assertEqual(P.BOB.label(None), ("Unknown state", ""))

    def test_bob_in_english(self):
        with english():
            tl = P.bob(h(("Started", 0), ("BtcLocked", 10), ("XmrRedeemed", 900)), "XmrRedeemed", True)
        self.assertEqual((tl["outcome"], tl["steps"][-1]["label"], tl["steps"][-1]["hint"]), ("Completed", "XMR received", "purchase complete"))

    def test_simplex_stays_spanish(self):
        with english():
            self.assertEqual(i18n.current(), "en")
            for st, txt in AV.STATE_TEXTS.items():
                self.assertEqual(AV.state_label(st), txt)
            self.assertEqual(AV.state_label("btc early refund something"), "reembolso anticipado al cliente")
            self.assertIn("cobrado", AV.state_text("btc is redeemed").lower())

    def test_swap_txs_and_timeline_in_english(self):
        s = {"swap_id": "x", "state": "btc is partially refunded", "completed": True, "btc_lock_txid": "11" * 32,
             "state_history": h(("bitcoin lock transaction in mempool", 0), ("btc is cancelled", 100), ("btc is partially refunded", 200)),
             "_panel": {"xmr_lock_txid": "aa" * 32, "xmr_lock_sent": False}}
        chain = [{"kind": "lock", "txid": "11" * 32, "height": 990, "time": T0}, {"kind": "cancel", "txid": "22" * 32, "height": 995, "time": T0 + 100},
                 {"kind": "refund", "txid": "33" * 32, "height": 999, "time": T0 + 200}]
        with english(), patch.object(app.DATOS, "tx_info", return_value=None), patch.object(app, "xmr_lock_confirmations", return_value=None):
            txs = app.swap_txs(s, chain, 1000, 10)
            tl = app.swap_timeline(s, txs)
            red = app.swap_txs(dict(s, state="btc is redeemed", btc_redeem_txid="44" * 32, _panel={}), chain[:1], 1000, 10)
            msgs = [app._swaps_msg(("electrum", "timed out")), app._swaps_msg(("sin_electrum", None)), app._swaps_msg(("asb_db", "boom"))]
        self.assertEqual([t["label"] for t in txs], ["Client's BTC lock", "XMR lock (yours)", "BTC cancel", "BTC partial refund to the client"])
        self.assertEqual(txs[1]["note"], "built: it may never have been published")
        self.assertEqual(red[-1]["note"], "published by atomic_xmr: Electrum does not show it yet")
        self.assertEqual(tl["steps"][0]["label"], "Client's BTC seen on the network")   # sin «, unconfirmed»: ya tiene confirmaciones
        self.assertEqual(tl["outcome"], "Refunded")
        self.assertEqual(msgs[1:], ["atomic_xmr has no Electrum server configured", "Could not read the asb database: boom"])
        self.assertTrue(msgs[0].startswith("Electrum: "))
        # y en español, lo de siempre
        with patch.object(app.DATOS, "tx_info", return_value=None), patch.object(app, "xmr_lock_confirmations", return_value=None):
            es = app.swap_txs(s, chain, 1000, 10)
            tl_es = app.swap_timeline(s, es)
        self.assertEqual([t["label"] for t in es], ["Bloqueo BTC del cliente", "Bloqueo XMR (tuyo)", "Cancelación BTC", "Reembolso parcial BTC al cliente"])
        self.assertEqual(tl_es["steps"][0]["label"], "BTC del cliente visto en la red")
        self.assertEqual(app._swaps_msg(("sin_electrum", None)), "El atomic_xmr no tiene servidor Electrum configurado")
        self.assertEqual(app._swaps_msg("error del RPC"), "error del RPC")

    def test_grant_mercy_errors_in_english(self):
        with english():
            with self.assertRaises(app.EditError) as e:
                app.grant_mercy("no!")
        self.assertEqual(str(e.exception), "Invalid swap ID")


if __name__ == "__main__":
    unittest.main()
