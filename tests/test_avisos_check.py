"""Comprobación periódica completa de los avisos: check() no debe fallar y avisa de los swaps y del ASB.

Desde la v1.0.33 un comentario se tragaba un argumento de _flag("asb", …): check() lanzaba TypeError cada
minuto y no llegaba ningún aviso automático (las respuestas a órdenes sí, porque van por otro camino)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import avisos as AV  # noqa: E402

SID = "a1b2c3d4-0000-4000-8000-000000000001"


class FullCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.swaps, self.sent = [], []
        self.svc = {"active": "active", "sub": "running"}
        src = {
            "service": lambda: dict(self.svc),
            "node": lambda: {"ok": True, "synced": True, "height": 3_000_000},
            "quote_health": lambda: {"bad": False},
            "balances": lambda: {"btc": 0, "xmr": 5 * 10**12},
            "disk_path": str(self.tmp),
            "gpu_expected": lambda: False,
            "gpu_ok": lambda: True,
            "swaps": lambda: {"swaps": list(self.swaps)},
            "vanity": lambda: [],
        }
        self.bot = AV.Avisos(self.tmp, src)
        self.enterContext(patch.object(self.bot, "send", side_effect=lambda t, **k: self.sent.append(t)))

    def sw(self, state):
        return {"swap_id": SID, "state": state, "btc_amount": 1_050_000, "xmr_amount": 6_997_000_000_000}

    def test_check_runs_and_notifies_swaps(self):
        self.bot.check()  # primera vez: se apunta sin avisar
        self.assertEqual(self.sent, [])
        self.swaps = [self.sw("btc is locked")]
        self.bot.check()
        self.assertTrue(self.bot.swaps_active)
        self.swaps = [self.sw("xmr is locked")]
        self.bot.check()
        self.assertEqual(len(self.sent), 2, self.sent)
        self.assertIn("Swap nuevo", self.sent[0])
        self.assertIn("XMR bloqueado", self.sent[1])

    def test_asb_stopped_and_back(self):
        self.svc = {"active": "inactive", "sub": "dead"}
        self.bot.check()
        self.bot.check()
        self.assertEqual(self.sent, ["🔴 El atomic_xmr está parado (inactive/dead)"])
        self.svc = {"active": "active", "sub": "running"}
        self.bot.check()
        self.assertEqual(self.sent[-1], "🟢 El atomic_xmr vuelve a estar en marcha")

    def test_asb_held_is_not_a_failure(self):
        self.svc = {"active": "inactive", "sub": "dead", "held": True}
        for _ in range(3):
            self.bot.check()
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
