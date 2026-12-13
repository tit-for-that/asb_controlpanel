"""Bot de SimpleX: aviso en cada cambio de estado de un swap y /swaps con el estado y las cantidades."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import avisos as AV  # noqa: E402

SID = "a1b2c3d4-0000-4000-8000-000000000001"


class Labels(unittest.TestCase):
    def test_states(self):
        cases = {
            "bitcoin lock transaction in mempool": "visto en la red",
            "btc is locked": "BTC del cliente confirmado",
            "xmr lock transaction sent": "XMR enviado al bloqueo",
            "xmr is locked": "XMR bloqueado y confirmado",
            "xmr lock transfer proof sent": "prueba del bloqueo",
            "encrypted signature is learned": "firma del cliente",
            "btc redeem transaction is published": "cobro del BTC enviado",
            "btc is redeemed": "BTC cobrado",
            "cancel timelock is expired": "plazo de cancelación vencido",
            "btc is cancelled": "cancelado",
            "btc is refunded": "BTC devuelto",
            "xmr is refunded": "XMR recuperado",
            "btc is punishable": "se puede penalizar",
            "btc is punished": "penalizado",
            "safely aborted": "abortado",
            "algo nuevo": "algo nuevo",
        }
        for st, want in cases.items():
            self.assertIn(want, AV.state_label(st), st)


class Alerts(unittest.TestCase):
    def setUp(self):
        self.swaps = []
        self.sent = []
        self.bot = AV.Avisos(Path(self.enterContext(tempfile.TemporaryDirectory())), {"swaps": lambda: {"swaps": list(self.swaps)}})
        self.enterContext(patch.object(self.bot, "send", side_effect=lambda t, **k: self.sent.append(t)))

    def sw(self, state, sid=SID):
        return {"swap_id": sid, "state": state, "btc_amount": 1_050_000, "xmr_amount": 6_997_000_000_000, "start_date": "2026-12-03 00:26:03"}

    def test_every_state_change(self):
        self.swaps = [self.sw("btc is redeemed", "old-swap")]
        self.bot.check_swaps()  # primera vez: se apunta sin avisar
        self.assertEqual(self.sent, [])
        steps = ["bitcoin lock transaction in mempool", "btc is locked", "xmr lock transaction sent", "xmr is locked",
                 "encrypted signature is learned", "btc redeem transaction is published", "btc is redeemed"]
        for st in steps:
            self.swaps = [self.sw("btc is redeemed", "old-swap"), self.sw(st)]
            self.bot.check_swaps()
            self.bot.check_swaps()  # sin cambios: nada
            self.assertEqual(self.bot.swaps_active, st != "btc is redeemed")
        self.assertEqual(len(self.sent), len(steps))
        self.assertTrue(self.sent[0].startswith("🔄 Swap nuevo a1b2c3d4: BTC del cliente visto en la red"))
        self.assertIn("0.0105 BTC ↔ 6.997 XMR · precio 0.00150064 BTC/XMR", self.sent[0])
        self.assertIn("precio 0.00150064 BTC/XMR", self.sent[-1])
        self.assertTrue(self.sent[3].startswith("➡️ Swap a1b2c3d4: XMR bloqueado y confirmado"))
        self.assertNotIn("antes", self.sent[3])
        self.assertTrue(self.sent[-1].startswith("✅ Swap a1b2c3d4 completado: BTC cobrado"))

    def test_step_alerts_can_be_turned_off(self):
        self.bot.check_swaps()
        self.bot.save_settings({"events": {"swap_step": False}})
        for st in ("btc is locked", "xmr is locked", "btc is refunded"):  # nuevo, paso (silenciado), reembolso
            self.swaps = [self.sw(st)]
            self.bot.check_swaps()
        self.assertEqual(len(self.sent), 2)  # el nuevo y el reembolso, no el paso intermedio
        self.assertIn("reembolsado", self.sent[1])

    def test_upgrade_from_old_state_file(self):
        self.bot.state["seen_swaps"] = {SID: "en curso", "done": "completado", "other": "en curso"}
        self.swaps = [self.sw("xmr is locked"), self.sw("btc is redeemed", "done"), self.sw("btc is redeemed", "other")]
        self.bot.check_swaps()
        # Solo avisa del que cambió de categoría mientras se actualizaba el panel
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith("✅ Swap other completado"))
        self.assertNotIn("seen_swaps", self.bot.state)
        self.swaps[0] = self.sw("encrypted signature is learned")
        self.bot.check_swaps()
        self.assertTrue(self.sent[-1].startswith("➡️ Swap a1b2c3d4: firma del cliente"))

    def test_refund_path_one_problem_alert_then_steps(self):
        self.bot.check_swaps()
        path = ["btc is locked", "xmr is locked", "cancel timelock is expired", "btc is cancelled", "btc is refunded", "xmr is refunded"]
        for st in path:
            self.swaps = [self.sw(st)]
            self.bot.check_swaps()
        problems = [m for m in self.sent if m.startswith("⚠️")]
        self.assertEqual(len(problems), 1)
        self.assertIn("plazo de cancelación vencido", problems[0])
        self.assertTrue(self.sent[-1].startswith("➡️ Swap a1b2c3d4: XMR recuperado"))
        self.sent.clear()
        self.bot.save_settings({"events": {"swap_step": False}})
        self.swaps = [self.sw("btc is punishable", "p2")]
        self.bot.check_swaps()
        self.swaps = [self.sw("btc is punished", "p2")]
        self.bot.check_swaps()
        self.assertEqual(len(self.sent), 1)  # el «se puede penalizar»; «penalizado» es un paso más de la misma categoría

    def test_swaps_command(self):
        self.swaps = [self.sw("xmr is locked")]
        with patch.object(self.bot, "settings", return_value={"detail": True, "events": {}}):
            out = self.bot._swaps()
        self.assertIn("a1b2c3d4 · en curso", out)
        self.assertIn("XMR bloqueado y confirmado", out)
        self.assertIn("0.0105 BTC ↔ 6.997 XMR", out)
        with patch.object(self.bot, "settings", return_value={"detail": False, "events": {}}):
            self.assertNotIn("XMR ↔", self.bot._swaps().replace("BTC ↔", "XMR ↔"))

class NoDuplicates(unittest.TestCase):
    """Cada aviso de un swap llega una sola vez (antes «XMR enviado al bloqueo» llegaba dos)."""

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.swaps = []
        self.sent = []
        self.bot = self.make()

    def make(self):
        bot = AV.Avisos(self.dir, {"swaps": lambda: {"swaps": list(self.swaps)}})
        self.enterContext(patch.object(bot, "send", side_effect=lambda t, **k: self.sent.append(t)))
        return bot

    def sw(self, state, sid=SID):
        return {"swap_id": sid, "state": state, "btc_amount": 1_050_000, "xmr_amount": 6_997_000_000_000}

    def run_path(self, path, start=None):
        self.swaps = [self.sw(start)] if start else []
        self.bot.check_swaps()  # primera vez: se apunta sin avisar
        for st in path:
            self.swaps = [self.sw(st)]
            self.bot.check_swaps()
            self.bot.check_swaps()  # el bucle de 15 s y el de cada minuto ven el mismo estado
        self.assertEqual(len(self.sent), len(set(self.sent)), self.sent)
        return self.sent

    def test_every_asb_state_has_its_own_text(self):
        import recogida
        for st in recogida.STATE_TEXT.values():
            self.assertIn(st, AV.STATE_TEXTS, st)
        labels = [AV.state_label(st) for st in AV.STATE_TEXTS if st not in AV.QUIET_STATES]
        dup = {x for x in labels if labels.count(x) > 1}
        self.assertEqual(dup, {"devolviendo el depósito anti-spam"})  # concedida y publicada: un solo aviso

    def test_xmr_lock_sent_once(self):
        path = ["bitcoin lock transaction in mempool", "btc is locked", "xmr is ready to lock",
                "xmr lock transaction constructed", "xmr lock transaction sent", "xmr is locked",
                "xmr lock transfer proof sent", "encrypted signature is learned",
                "bitcoin redeem transaction published", "btc is redeemed"]
        sent = self.run_path(path)
        self.assertEqual(sum("XMR enviado al bloqueo" in m for m in sent), 1, sent)
        self.assertEqual(len(sent), len(path) - 2)  # los dos pasos internos no avisan
        self.assertTrue(sent[-1].startswith("✅"))

    def test_same_text_from_unknown_states_once(self):
        # Estados de otra versión del ASB que caen en la misma explicación: un solo aviso
        self.run_path(["btc is locked", "xmr lock queued", "xmr lock transaction sent"])
        self.assertEqual(sum("XMR enviado al bloqueo" in m for m in self.sent), 1, self.sent)

    def test_refund_paths(self):
        self.run_path(["btc is locked", "xmr lock transaction sent", "xmr is locked", "waiting for cancel timelock expiration",
                       "cancel timelock is expired", "btc is cancelled", "btc is refunded", "xmr is refundable",
                       "xmr refund tx is constructed", "xmr refund tx is published", "xmr is refunded"])
        self.assertEqual(sum(m.startswith("⚠️") for m in self.sent), 1)
        self.assertEqual(sum("XMR recuperado" in m for m in self.sent), 1, self.sent)
        self.sent.clear()
        self.bot.state.pop("swap_states")  # otro arranque desde cero
        self.run_path(["btc is early refundable", "btc is early refunded"], start="btc is locked")
        self.assertEqual(len(self.sent), 2, self.sent)  # «en marcha» y «devuelto»: dos avisos distintos

    def test_mercy_path(self):
        self.run_path(["btc withhold published", "btc withheld", "btc mercy granted", "btc mercy published",
                       "btc mercy confirmed"], start="xmr is refunded")
        want = ["➡️ Swap a1b2c3d4: reteniendo", "⚠️ Swap a1b2c3d4 retenido", "➡️ Swap a1b2c3d4: devolviendo",
                "✅ Swap a1b2c3d4 depósito devuelto"]
        self.assertEqual(len(self.sent), len(want), self.sent)
        for m, w in zip(self.sent, want):
            self.assertTrue(m.startswith(w), m)

    def test_all_paths_share_one_lock(self):
        # check() que falla + reserva + bucle de 15 s a la vez: el mismo cambio se avisa una vez
        import threading
        self.bot.check_swaps()
        self.swaps = [self.sw("xmr lock transaction sent")]
        gate = threading.Barrier(4)

        def run():
            gate.wait()
            self.bot.check_swaps()
        ts = [threading.Thread(target=run) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(self.sent), 1, self.sent)

    def test_saved_before_sending(self):
        self.bot.check_swaps()
        self.swaps = [self.sw("btc is locked")]
        self.bot.check_swaps()
        self.swaps = [self.sw("xmr lock transaction sent")]
        with patch.object(self.bot, "send", side_effect=RuntimeError("se cae el panel mientras envía")):
            with self.assertRaises(RuntimeError):
                self.bot.check_swaps()
        n = len(self.sent)
        self.bot = self.make()  # panel reiniciado: lee avisos-state.json
        self.bot.check_swaps()
        self.assertEqual(len(self.sent), n)


class Flush(unittest.TestCase):
    def test_two_threads_do_not_send_the_same_message(self):
        import threading
        bot = AV.Avisos(Path(self.enterContext(tempfile.TemporaryDirectory())), {})
        bot.state["owner"] = {"id": 7, "name": "m", "since": 0}
        got = []

        class C:
            alive = True

            def send_text(self, cid, text):
                time.sleep(0.02)
                got.append(text)
        bot.client = C()
        bot.outbox.extend(["a", "b", "c"])
        ts = [threading.Thread(target=bot._flush) for _ in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(got, ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()
