"""Red (/red) en inglés: textos del servidor que se guardan en español y se enseñan en el idioma del panel
(mensajes del ayudante de Nym, «Nueva ruta», motivos de conexión, navegadores de las visitas, veredicto de DNS,
detalles de la prueba propia). En español salen exactamente igual que antes. Sin red ni Nym de verdad."""
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
with redirect_stdout(io.StringIO()):
    import panel as app  # noqa: E402
import i18n  # noqa: E402

N, RI, AP = app.NYM, app.RI, app.AP


class RedI18n(unittest.TestCase):
    def lang(self, code):
        cat = i18n.Catalog(ROOT / "panel" / "i18n", lambda: code)
        self.enterContext(patch.object(i18n, "_catalog", cat))
        self.enterContext(patch.object(app.I18N, "_catalog", cat))

    def test_spanish_unchanged(self):
        self.lang("es")
        msg = "Red de Nym al día. Vuelta atrás automática en 150 s si el navegador no confirma."
        self.assertEqual(N.helper_text(msg), msg)
        self.assertEqual(app.reason_text("el otro lado cerró"), "el otro lado cerró")
        self.assertEqual(app.visit_label("Desconocido"), "Desconocido")
        self.assertEqual(N.explain("Permission denied"),
                         "nym-vpnd no deja entrar al usuario del panel (falta en el grupo nym-vpn): vuelve a instalar el cliente.")
        with self.assertRaises(N.NymError) as cm:
            N.check_lan_dns("8.8.8.8")
        self.assertEqual(str(cm.exception), "8.8.8.8 no es de la red local: el DNS de la red local tiene que ser una IP privada.")

    def test_english(self):
        self.lang("en")
        self.assertEqual(N.helper_text("Red de Nym al día. Vuelta atrás automática en 150 s si el navegador no confirma."),
                         "Nym network up to date. Automatic rollback in 150 s if the browser does not confirm.")
        self.assertEqual(N.helper_text("nym-vpnd no responde como se esperaba: v1.2"), "nym-vpnd does not respond as expected: v1.2")
        self.assertEqual(N.helper_text("algo desconocido"), "algo desconocido")
        with patch.dict(N._route, {"phase": "done", "t": 1, "msg": ("ruta_hecha", {"ruta": "a → b"})}, clear=True):
            self.assertEqual(N.route_public()["message"], "New route: a → b")
        with patch.dict(N._restart, {"pending": "x", "notice": N.SWAP_NOTICE, "result": None}):
            self.assertTrue(N.restart_public(text=True)["notice"].startswith("Restart atomic_xmr"))
            self.assertEqual(N.restart_public()["notice"], N.SWAP_NOTICE)   # lo guardado sigue en español
        with self.assertRaises(N.NymError) as cm:
            N.check_point("xx", N._t("entrada"))
        self.assertEqual(str(cm.exception), "Invalid entry")
        self.assertEqual(app.reason_text("saludo cifrado · el otro lado cerró"), "encrypted handshake · the other side closed")
        self.assertEqual(app.visit_label("oculto por Tor Browser"), "hidden by Tor Browser")
        self.assertEqual(app.visit_label("Firefox 128"), "Firefox 128")
        self.assertIn("Telefonica", RI.dns_verdict(["1.1.1.1"], [{"ip": "80.58.61.250", "isp": "Telefonica"}])["text"])
        self.assertTrue(RI.dns_verdict(["9.9.9.9"], [{"ip": "9.9.9.9"}])["text"].startswith("Queries go out"))
        self.assertEqual(AP.detail_text("primer mensaje de 19 bytes (byte inicial 0x13)"), "first message of 19 bytes (initial byte 0x13)")
        self.assertEqual(AP.detail_text("SOCKS 4"), "SOCKS 4")
        with patch.object(app, "_libp2p_scan", lambda: None), patch.object(app, "_tor_scan", lambda: None):
            cats = app.conn_logs_data({"hours": ["1"]})["cats"]
        self.assertEqual(next(c for c in cats if c["key"] == "in_ok")["label"], "Completed incoming")


if __name__ == "__main__":
    unittest.main()
