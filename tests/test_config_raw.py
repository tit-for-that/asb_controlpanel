"""Configuración → «Editar config.toml» y «Backup»: el archivo entero como texto (/api/config/raw)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402

CONFIG = """# mi config
[data]
dir = "/home/atomic/asb/data"

[bitcoin]
network = "Mainnet"
electrum_rpc_urls = ["ssl://electrum.example:50002"]

[monero]
network = "Mainnet"
daemon_url = "http://user:secreto@node.example:18089"

[maker]
min_buy_btc = 0.001
max_buy_btc = 0.05
ask_spread = 0.02
price_ticker_source_exolix_api_key = "clave-vieja"
"""


class RawConfig(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = self.root / "config.toml"
        self.cfg.write_text(CONFIG)
        self.cfg.chmod(0o640)
        self.enterContext(patch.object(app, "CONFIG_FILE", self.cfg))
        self.enterContext(patch.object(app, "HERE", self.root))
        self.validate = self.enterContext(patch.object(app, "asb_validate"))
        self.notify = self.enterContext(patch.object(app, "_notify"))
        self.enterContext(patch.object(app, "config_pending_restart", return_value=False))
        self.nodes = {"primary_url": "http://old", "backup_url": ""}
        self.enterContext(patch.object(app, "node_settings", side_effect=lambda: dict(self.nodes)))
        self.saved_nodes = self.enterContext(patch.object(app, "save_node_settings"))

    def act(self, **data):
        return app.config_raw_action(data)

    def test_load(self):
        r = self.act(action="load")
        self.assertEqual(r["text"], CONFIG)
        self.assertEqual(r["sha"], app._sha(CONFIG))
        self.assertIn("data.dir", r["readonly"])

    def test_save_writes_backup_log_and_notifies(self):
        sha = self.act(action="load")["sha"]
        new = CONFIG.replace("ask_spread = 0.02", "ask_spread = 0.03  # más margen") \
                    .replace("clave-vieja", "clave-nueva") \
                    .replace("node.example", "otro.example")
        r = self.act(action="save", text=new, base_sha=sha)
        self.assertTrue(r["ok"])
        self.assertEqual(self.cfg.read_text(), new)
        self.assertEqual(oct(self.cfg.stat().st_mode & 0o777), "0o640")
        bak = self.root / r["backup"]
        self.assertEqual(bak.read_text(), CONFIG)
        self.assertEqual(oct(bak.stat().st_mode & 0o777), "0o600")
        self.validate.assert_called_once_with(new)
        ch = r["changed"]
        self.assertEqual(ch["maker.ask_spread"], {"antes": 0.02, "ahora": 0.03})
        self.assertEqual(ch["maker.price_ticker_source_exolix_api_key"], {"antes": "*** oculto ***", "ahora": "*** oculto ***"})
        self.assertNotIn("secreto", json.dumps(ch))
        log = (self.root / "backups" / "cambios.log").read_text()
        self.assertNotIn("clave-nueva", log)
        self.assertNotIn("secreto", log)
        self.assertIn("maker.ask_spread", self.notify.call_args[0][0])
        self.assertEqual(r["sha"], app._sha(new))
        self.saved_nodes.assert_called_once()
        self.assertEqual(self.saved_nodes.call_args[0][0]["primary_url"], "http://user:secreto@otro.example:18089")

    def test_invalid_toml_points_to_line(self):
        sha = app._sha(CONFIG)
        with self.assertRaises(app.EditError) as cm:
            self.act(action="save", text=CONFIG + "\n[maker\nx = 1\n", base_sha=sha)
        self.assertIn("No es TOML válido", str(cm.exception))
        self.assertEqual(cm.exception.line, CONFIG.count("\n") + 2)
        self.assertEqual(self.cfg.read_text(), CONFIG)
        self.validate.assert_not_called()

    def test_protected_keys(self):
        sha = app._sha(CONFIG)
        self.enterContext(patch.object(app, "effective_config", return_value=None))
        for new in (CONFIG.replace('network = "Mainnet"\nelectrum', 'network = "Testnet"\nelectrum'),
                    CONFIG.replace('dir = "/home/atomic/asb/data"', 'dir = "/tmp/otra"'),
                    CONFIG.replace('dir = "/home/atomic/asb/data"\n', '')):
            with self.assertRaisesRegex(app.EditError, "No se puede cambiar"):
                self.act(action="save", text=new, base_sha=sha)
        self.assertEqual(self.cfg.read_text(), CONFIG)
        # Escribir el valor por defecto que ya usaba el ASB no cambia nada
        with patch.object(app, "effective_config", return_value={"data": {"dir": "/home/atomic/asb/data"}}):
            with self.assertRaisesRegex(app.EditError, "data.dir"):
                self.act(action="check", text=CONFIG.replace('dir = "/home/atomic/asb/data"\n', 'dir = "/otra"\n'), base_sha=sha)
        # Quitarla tampoco: el ASB pasaría a usar su valor por defecto
        with self.assertRaisesRegex(app.EditError, "quitar data.dir"):
            self.act(action="check", text=CONFIG.replace('dir = "/home/atomic/asb/data"\n', ''), base_sha=sha)
        # Añadir una que no estaba, con el valor por defecto que ya usaba el ASB, sí
        no_net = CONFIG.replace('[monero]\nnetwork = "Mainnet"\n', '[monero]\n')
        self.cfg.write_text(no_net)
        with patch.object(app, "effective_config", return_value={"monero": {"network": "Mainnet"}}):
            self.assertFalse(self.act(action="check", text=CONFIG, base_sha=app._sha(no_net))["same"])
            with self.assertRaisesRegex(app.EditError, "monero.network"):
                self.act(action="check", text=CONFIG.replace('[monero]\nnetwork = "Mainnet"', '[monero]\nnetwork = "Stagenet"'), base_sha=app._sha(no_net))
        self.cfg.write_text(CONFIG)
        # Moverlas de sitio o comentar al lado no las cambia
        ok = CONFIG.replace('dir = "/home/atomic/asb/data"', 'dir = "/home/atomic/asb/data"  # no tocar')
        self.assertTrue(self.act(action="save", text=ok, base_sha=sha)["ok"])

    def test_conflict_and_no_changes(self):
        sha = app._sha(CONFIG)
        self.cfg.write_text(CONFIG + "# cambiado por otro\n")
        with self.assertRaisesRegex(app.EditError, "ha cambiado desde que lo abriste"):
            self.act(action="save", text=CONFIG.replace("0.02", "0.04"), base_sha=sha)
        with self.assertRaisesRegex(app.EditError, "Recarga"):
            self.act(action="save", text=CONFIG, base_sha="")
        sha = app._sha(self.cfg.read_text())
        with self.assertRaisesRegex(app.EditError, "No hay cambios"):
            self.act(action="save", text=self.cfg.read_text(), base_sha=sha)

    def test_asb_rejects_nothing_written(self):
        self.validate.side_effect = app.EditError("El ASB no acepta este cambio: falta la clave `min_buy_btc`")
        with self.assertRaisesRegex(app.EditError, "no acepta"):
            self.act(action="save", text=CONFIG.replace("min_buy_btc = 0.001\n", ""), base_sha=app._sha(CONFIG))
        self.assertEqual(self.cfg.read_text(), CONFIG)
        self.assertFalse((self.root / "backups").exists() and list((self.root / "backups").glob("config-*.toml")))
        self.notify.assert_not_called()

    def test_check_writes_nothing_and_normalizes(self):
        r = self.act(action="check", text="﻿" + CONFIG.replace("\n", "\r\n"), base_sha=app._sha(CONFIG))
        self.assertTrue(r["same"])
        self.validate.assert_not_called()
        r = self.act(action="check", text=CONFIG.replace("0.05", "0.06").rstrip("\n"), base_sha=app._sha(CONFIG))
        self.assertFalse(r["same"])
        self.assertEqual(r["changed"], {"maker.max_buy_btc": {"antes": 0.05, "ahora": 0.06}})
        self.validate.assert_called_once_with(CONFIG.replace("0.05", "0.06"))
        self.assertEqual(self.cfg.read_text(), CONFIG)

    def test_limits(self):
        for bad in (None, 5, "a = 1\x00\n", "# x\n" * 12000):
            with self.assertRaises(app.EditError):
                self.act(action="check", text=bad)
        with self.assertRaises(app.EditError):
            self.act(action="otra")

    def test_backups_list_and_get(self):
        sha = app._sha(CONFIG)
        r = self.act(action="save", text=CONFIG.replace("0.02", "0.025"), base_sha=sha)
        (self.root / "backups" / "cambios.log").touch()
        (self.root / "backups" / "notas.toml").write_text("x")
        names = [b["name"] for b in app.config_backup_list()]
        self.assertEqual(names, [r["backup"].split("/")[-1]])
        self.assertEqual(self.act(action="backup_get", name=names[0])["text"], CONFIG)
        for bad in ("../config.toml", "config-../../x.toml", "notas.toml", "", None, "config-20260101-000000.toml"):
            with self.assertRaises(app.EditError, msg=bad):
                self.act(action="backup_get", name=bad)

    def test_broken_file_can_be_repaired(self):
        sha0 = app._sha(CONFIG)
        good = self.act(action="save", text=CONFIG.replace("0.02", "0.021"), base_sha=sha0)  # deja una copia buena
        self.cfg.write_text("\ufeff" + CONFIG.replace("0.02", "0.022"))  # con BOM: se lee igual
        self.assertTrue(self.act(action="check", text=CONFIG, base_sha=app._sha(self.cfg.read_text()))["ok"])
        broken = CONFIG.replace('network = "Mainnet"\nelectrum', 'network = Mainnet\nelectrum')
        self.cfg.write_text(broken)
        with patch.object(app, "effective_config", return_value=None):
            r = self.act(action="save", text=CONFIG, base_sha=app._sha(broken))
            self.assertTrue(r["ok"])
            self.assertEqual(self.cfg.read_text(), CONFIG)
            self.cfg.write_text(broken)
            with self.assertRaisesRegex(app.EditError, "última copia buena"):
                self.act(action="save", text=CONFIG.replace('dir = "/home/atomic/asb/data"', 'dir = "/otra"'), base_sha=app._sha(broken))
        self.assertTrue(good["ok"])

    def test_panel_password_only_when_the_redeem_address_changes(self):
        for a in ("load", "check", "backup_get"):
            self.assertFalse(app.needs_panel_password("/api/config/raw", {"action": a, "text": CONFIG}), a)
        self.assertFalse(app.needs_panel_password("/api/config", {"changes": {"maker.ask_spread": 0.03}}))
        self.assertTrue(app.needs_panel_password("/api/config", {"changes": {"maker.external_bitcoin_redeem_address": "bc1q"}}))
        sha = app._sha(self.cfg.read_text())
        same = CONFIG.replace("[maker]", "[maker]\n# comentario", 1)
        self.assertFalse(app.needs_panel_password("/api/config/raw", {"action": "save", "text": same, "base_sha": sha}))
        redeem = CONFIG.replace("[maker]", '[maker]\nexternal_bitcoin_redeem_address = "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"', 1)
        self.assertTrue(app.needs_panel_password("/api/config/raw", {"action": "save", "text": redeem, "base_sha": sha}))


if __name__ == "__main__":
    unittest.main()
