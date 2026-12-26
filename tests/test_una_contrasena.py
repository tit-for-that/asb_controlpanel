"""Una sola contraseña: la del panel.

- Las acciones normales (configuración, reiniciar/detener/iniciar, rendezvous, Updates, nodo, avisos…)
  funcionan solo con la sesión del panel: no miran ningún campo de contraseña.
- Las críticas (mover fondos, cambiar a dónde van, ver o exportar claves, backups, borrar carteras,
  relajar la seguridad del panel) piden volver a escribir la contraseña del panel, comprobada igual
  que en el login, con el mismo bloqueo por intentos fallidos.
- La interna del RPC (rpc-password, la antigua de asb-controller) no vale para nada de eso.
"""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402

PANEL_PW = "clave-del-panel-larga"
RPC_PW = "clave-interna-rpc"
OK = {"ok": True}


class Server(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rpc = self.root / "rpc-password"
        rpc.write_text(RPC_PW + "\n")
        panel = self.root / "panel-password"
        panel.write_text(PANEL_PW + "\n")
        for p in (patch.object(app, "PASSWORD_FILE", rpc), patch.object(app, "PANEL_PASSWORD_FILE", panel),
                  patch.object(app.Handler, "_session", lambda h: True), patch.object(app.time, "sleep", lambda s: None)):
            self.enterContext(p)
        app._fails.clear()
        self.addCleanup(app._fails.clear)
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, path, body, headers=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        h = {"X-Panel": "1", "Content-Type": "application/json"} if headers is None else headers
        c.request("POST", path, body=raw if raw is not None else json.dumps(body).encode(), headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data or b"{}")
        except ValueError:
            return r.status, data


# (ruta, cuerpo, función del panel que hace el trabajo)
CRITICAL = [
    ("/api/updates/server", {"action": "save", "kind": "local", "address": "192.168.1.2"}, "updates_server"),
    ("/api/withdraw", {"action": "send", "kind": "btc", "address": "bc1q", "amount": "0.1"}, "withdraw_action"),
    ("/api/withdraw", {"action": "send_btc", "address": "bc1q", "amount": "0.1"}, "withdraw_action"),
    ("/api/withdraw", {"action": "send_split"}, "withdraw_action"),
    ("/api/withdraw", {"action": "add_address", "kind": "btc", "address": "bc1q"}, "withdraw_action"),
    ("/api/withdraw", {"action": "set_rules", "allowlist_only": False}, "withdraw_action"),
    ("/api/redeem-address", {"address": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"}, "set_redeem_address"),
    ("/api/config", {"changes": {"maker.external_bitcoin_redeem_address": "bc1q"}}, "save_config"),
    ("/api/identity", {"action": "reveal", "kind": "xmr", "id": "x"}, "reveal_wallet"),
    ("/api/identity", {"action": "trash", "kind": "btc", "id": "x"}, "trash_wallet"),
    ("/api/identity", {"action": "use_wallet", "kind": "btc", "id": "x"}, "use_btc_wallet"),
    ("/api/identity", {"action": "use_internal_btc"}, "set_redeem_address"),
    ("/api/backup/restore", {"token": "t"}, "restore_apply"),
    ("/api/nas", {"action": "save", "settings": {}}, "nas_action"),
    ("/api/nas", {"action": "forget"}, "nas_action"),
    ("/api/nas", {"action": "run"}, "nas_action"),
    ("/api/nas", {"action": "restore", "name": "x", "backup_password": "y"}, "nas_action"),
    ("/api/ajustes", {"action": "set", "changes": {"withdraw_btc": True}}, "ajustes_action"),
    ("/api/ajustes", {"action": "set", "changes": {"withdraw_xmr": True}}, "ajustes_action"),
    ("/api/ajustes", {"action": "set", "changes": {"login": False}}, "ajustes_action"),
]

ROUTINE = [
    ("/api/config", {"changes": {"maker.ask_spread": 0.03}}, "save_config"),
    ("/api/config/raw", {"action": "load"}, "config_raw_action"),
    ("/api/restart", {}, "restart_asb"),
    ("/api/asb/stop", {"force": False}, "asb_stop"),
    ("/api/asb/start", {}, "asb_start"),
    ("/api/rendezvous", {"action": "disable", "peer_id": "12D3KooW"}, "rendezvous_action"),
    ("/api/rendezvous", {"action": "enable", "peer_id": "12D3KooW"}, "rendezvous_action"),
    ("/api/updates/apply", {"tag": "v1.0.38"}, "request_update"),
    ("/api/updates/server", {"action": "test", "kind": "local", "address": "192.168.1.2"}, "updates_server"),
    ("/api/updates/server", {"action": "save", "kind": "github"}, "updates_server"),
    ("/api/precio-url", {"url": "", "every": 900}, "price_url_action"),
    ("/api/precio-fuentes", {"order": [], "off": []}, "price_sources_action"),
    ("/api/node", {"action": "set_backup", "url": ""}, "node_action"),
    ("/api/avisos", {"action": "link"}, "avisos_action"),
    ("/api/grant-mercy", {"swap_id": "x"}, "grant_mercy"),
    ("/api/identity", {"action": "apply", "id": "x"}, "apply_identity"),
    ("/api/identity", {"action": "fix_height", "kind": "xmr", "id": "x"}, "fix_xmr_height"),
    ("/api/withdraw", {"action": "preview", "kind": "btc"}, "withdraw_action"),
    ("/api/ajustes", {"action": "set", "changes": {"withdraw_btc": False, "login": True}}, "ajustes_action"),
    ("/api/ajustes", {"action": "tls_renew", "names": []}, "ajustes_action"),
    ("/api/ajustes", {"action": "web_set", "changes": {}}, "ajustes_action"),
    ("/api/nas", {"action": "test", "settings": {}}, "nas_action"),
    ("/api/nas", {"action": "list"}, "nas_action"),
    ("/api/nas", {"action": "install"}, "nas_action"),
]


class CriticalActions(Server):
    def test_reject_missing_wrong_or_internal_password(self):
        for path, body, fn in CRITICAL:
            for pw in (None, "", app.NO_PW, "mala", RPC_PW, PANEL_PW.upper()):
                with self.subTest(path=path, action=body.get("action"), pw=pw), \
                        patch.object(app, fn, side_effect=AssertionError("no debe llegar")):
                    app._fails.clear()
                    st, d = self.post(path, body if pw is None else {**body, "password": pw})
                    self.assertEqual(st, 401)
                    self.assertTrue(d.get("need_password"))
                    self.assertNotIn("asb-controller", d["error"])
                    self.assertIn("contraseña del panel", d["error"].lower())

    def test_accept_the_panel_password(self):
        for path, body, fn in CRITICAL:
            with self.subTest(path=path, action=body.get("action")), patch.object(app, fn, return_value=OK) as f:
                st, d = self.post(path, {**body, "password": PANEL_PW})
                self.assertEqual((st, d), (200, OK))
                f.assert_called_once()

    def test_compra_spending_needs_it_searching_does_not(self):
        with patch.object(app.COMPRA, "act", return_value=OK) as act, patch.object(app, "compra_asb_off", return_value=None):
            for a in ("compra", "retirar"):
                self.assertEqual(self.post("/api/compra", {"action": a, "password": "mala"})[0], 401, a)
                self.assertEqual(self.post("/api/compra", {"action": a, "password": PANEL_PW}), (200, OK))
            app._fails.clear()
            for a in ("buscar", "saldo", "reanudar", "reembolso", "ajustes"):
                self.assertEqual(self.post("/api/compra", {"action": a}), (200, OK), a)
        self.assertEqual(act.call_count, 2 + 5)

    def test_wallet_export_and_backup_download(self):
        f = self.root / "b.tar.bz2"
        f.write_bytes(b"backup")
        with patch.object(app, "make_backup", side_effect=lambda: (f, "b.tar.bz2", {"files": [1]})):
            self.assertEqual(self.post("/api/backup", {"password": RPC_PW})[0], 401)
            st, body = self.post("/api/backup", {"password": PANEL_PW})
            self.assertEqual((st, body), (200, b"backup"))
        with patch.object(app, "export_build", side_effect=AssertionError("no debe llegar")):
            st, d = self.post("/api/wallets/export", {"kind": "xmr", "id": "all", "password": RPC_PW})
            self.assertEqual((st, d.get("need_password")), (401, True))

    def test_wrong_attempts_count_like_the_login(self):
        with patch.object(app, "withdraw_action", return_value=OK):
            for _ in range(5):
                self.assertEqual(self.post("/api/withdraw", {"action": "send", "password": "mala"})[0], 401)
            # bloqueado: ni con la buena durante 10 minutos (como el login)
            self.assertEqual(self.post("/api/withdraw", {"action": "send", "password": PANEL_PW})[0], 429)
            self.assertEqual(self.post("/login", {"password": PANEL_PW})[0], 429)

    def test_missing_password_does_not_count_as_a_failure(self):
        with patch.object(app, "withdraw_action", return_value=OK):
            for _ in range(8):
                self.assertEqual(self.post("/api/withdraw", {"action": "send", "password": app.NO_PW})[0], 401)
            self.assertEqual(self.post("/api/withdraw", {"action": "send", "password": PANEL_PW}), (200, OK))

    def test_change_panel_password_uses_current_as_confirmation(self):
        with patch.object(app, "_notify", lambda m: None), patch.object(app, "_log_change", lambda d: None):
            st, d = self.post("/api/ajustes", {"action": "panel_password", "current": "mala", "new": "x" * 12, "new2": "x" * 12})
            self.assertEqual(st, 401)
            self.assertNotIn("need_password", d)  # su propio formulario ya pide la actual: nada de diálogo
            self.assertEqual(len(app._fails["127.0.0.1"]), 1)
            st, d = self.post("/api/ajustes", {"action": "panel_password", "current": PANEL_PW, "new": "n" * 12, "new2": "n" * 12})
            self.assertEqual(st, 200, d)
        self.assertEqual(app.PANEL_PASSWORD_FILE.read_text().strip(), "n" * 12)

    def test_backup_upload_header_is_the_panel_password(self):
        h = {"X-Panel": "1", "Content-Type": "application/octet-stream"}
        with patch.object(app, "restore_upload", return_value={"token": "t"}) as up:
            for pw in (None, RPC_PW, app.NO_PW):
                hh = dict(h, **({"X-Password": pw} if pw else {}))
                st, d = self.post("/api/backup/upload", None, headers=hh, raw=b"x")
                self.assertEqual((st, d.get("need_password")), (401, True), pw)
            st, d = self.post("/api/backup/upload", None, headers=dict(h, **{"X-Password": PANEL_PW}), raw=b"x")
            self.assertEqual((st, d), (200, {"token": "t"}))
        up.assert_called_once()

    def test_backup_upload_encrypted_copy_password_header(self):
        """Copia cifrada del NAS: la contraseña de las copias va en X-Backup-Password (base64 del UTF-8)."""
        import base64
        h = {"X-Panel": "1", "Content-Type": "application/octet-stream", "X-Password": PANEL_PW}
        with patch.object(app, "restore_upload", return_value={"token": "t"}) as up:
            hh = dict(h, **{"X-Backup-Password": base64.b64encode("contraseña-ñ larga".encode()).decode()})
            self.assertEqual(self.post("/api/backup/upload", None, headers=hh, raw=b"x"), (200, {"token": "t"}))
            self.assertEqual(up.call_args.args[2], "contraseña-ñ larga")
            st, d = self.post("/api/backup/upload", None, headers=dict(h, **{"X-Backup-Password": "%%no-base64%%"}), raw=b"x")
            self.assertEqual(st, 400)
        up.assert_called_once()


class RoutineActions(Server):
    def test_work_without_any_password_field(self):
        with patch.object(app, "login_ok", side_effect=AssertionError("no debe pedirse")):
            for path, body, fn in ROUTINE:
                with self.subTest(path=path, action=body.get("action")), patch.object(app, fn, return_value=OK) as f:
                    st, d = self.post(path, body)
                    self.assertEqual((st // 100, d), (2, OK))  # Updates contesta 202
                    f.assert_called_once()

    def test_a_leftover_password_field_is_ignored(self):
        with patch.object(app, "login_ok", side_effect=AssertionError("no debe pedirse")):
            for path, body, fn in ROUTINE:
                for pw in (app.NO_PW, "cualquiera", RPC_PW):
                    with self.subTest(path=path, pw=pw), patch.object(app, fn, return_value=OK):
                        st, d = self.post(path, {**body, "password": pw})
                        self.assertEqual((st // 100, d), (2, OK))
        self.assertEqual(app._fails.get("127.0.0.1", []), [])

    def test_still_needs_the_session_and_same_origin(self):
        with patch.object(app, "restart_asb", side_effect=AssertionError("no debe llegar")):
            with patch.object(app.Handler, "_session", lambda h: False):
                st, d = self.post("/api/restart", {})
                self.assertEqual((st, d.get("login")), (401, True))
            self.assertEqual(self.post("/api/restart", {}, headers={"Content-Type": "application/json"})[0], 403)


class NoAsbControllerPassword(unittest.TestCase):
    def test_setting_is_gone(self):
        with tempfile.TemporaryDirectory() as d:
            import ajustes as AJ
            s = AJ.Settings(d)
            (Path(d) / "ajustes.json").write_text(json.dumps({"asb_password": False, "login": True}))
            self.assertNotIn("asb_password", s.get())
            self.assertNotIn("asb_password", s.set({"asb_password": True}))

    def test_texts(self):
        src = (Path(app.__file__)).read_text()
        self.assertNotIn("Aquí hace falta la de asb-controller", src)
        self.assertNotIn("Contraseña de asb-controller incorrecta", src)
        self.assertFalse(hasattr(app, "check_password"))
        self.assertFalse(hasattr(app, "needs_asb_password"))

    def test_rotation_does_not_return_the_internal_password(self):
        src = Path(app.__file__).read_text()
        body = src[src.index("def rotate_asb_password"):src.index("def _rot_verify")]
        self.assertNotIn('"password": pw', body)


if __name__ == "__main__":
    unittest.main()
