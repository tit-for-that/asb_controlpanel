"""Bot de SimpleX: aviso en cada cambio de estado de un swap y /swaps con el estado y las cantidades."""
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
