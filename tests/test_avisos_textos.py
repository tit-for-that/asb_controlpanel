"""Configuración → Avisos → Configuración: textos propios de los avisos de SimpleX y /saldo con todas las carteras."""
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import avisos as AV  # noqa: E402
import avisos_textos as AT  # noqa: E402
import backup as BK  # noqa: E402
import pasos  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(AT, "TEXTOS", AT.Textos(self.dir)))
        self.T = AT.TEXTOS


class Validate(Base):
    def test_defaults_are_valid_and_render_with_examples(self):
        for k, t in AT.TEMPLATES.items():
            self.assertEqual(AT.validate(k, t["text"]), t["text"].strip(), k)
            for r in t["required"]:
                self.assertIn(r, AT.allowed(k), k)
            for v in AT.allowed(k):
                self.assertIn(v, AT.V, k)

    def test_errors(self):
        cases = [("swap_new", "🔄 {swap} {nada}", "Marcador desconocido: {nada}"),
                 ("swap_new", "🔄 Swap nuevo: {estado}", "Falta {swap}"),
                 ("swap_new", "🔄 {swap", "Llaves sin cerrar"),
                 ("swap_new", "<b>{swap}</b>", "Sin HTML"),
                 ("swap_new", "{swap} &amp;", "Sin HTML"),
                 ("swap_new", "{swap:>10}", "sin formato"),
                 ("swap_new", "{swap!r}", "sin formato"),
                 ("swap_new", "   ", "vacío"),
                 ("swap_new", "{swap}" + "x" * AT.MAX_LEN, "Demasiado largo"),
                 ("asb_up", "🟢 {swap}", "no admite marcadores"),
                 ("swap_new", "{swap}\x07", "control")]
        for key, text, err in cases:
            with self.assertRaises(ValueError, msg=text) as cm:
                AT.validate(key, text)
            self.assertIn(err, str(cm.exception), text)
        self.assertEqual(AT.validate("swap_new", "  {{nuevo}} {swap} → {importe_btc} <3 & co\r\n"), "{{nuevo}} {swap} → {importe_btc} <3 & co")

    def test_unknown_key(self):
        with self.assertRaises(ValueError):
            AT.validate("no_existe", "x")


class Store(Base):
    def test_save_render_restore(self):
        self.assertEqual(AT.render("swap_step", swap="ab12cd34", estado="BTC cobrado"), "➡️ Swap ab12cd34: BTC cobrado")
        self.T.save({"swap_step": "Paso {swap} → {estado}"})
        f = self.dir / AT.FILE_NAME
        self.assertEqual(json.loads(f.read_text())["texts"], {"swap_step": "Paso {swap} → {estado}"})
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(AT.render("swap_step", swap="ab12cd34", estado="BTC cobrado"), "Paso ab12cd34 → BTC cobrado")
        # igual que el de fábrica: no se guarda; None: restaurar
        self.T.save({"asb_up": AT.TEMPLATES["asb_up"]["text"]})
        self.assertNotIn("asb_up", self.T.overrides())
        self.T.save({"swap_step": None})
        self.assertEqual(self.T.overrides(), {})
        self.assertEqual(AT.render("swap_step", swap="x", estado="y"), "➡️ Swap x: y")

    def test_invalid_batch_writes_nothing(self):
        with self.assertRaises(ValueError) as cm:
            self.T.save({"asb_up": "ok", "swap_new": "sin id"})
        self.assertIn("Swap nuevo: Falta {swap}", str(cm.exception))
        self.assertFalse((self.dir / AT.FILE_NAME).exists())

    def test_bad_override_falls_back_to_default_with_warning(self):
        (self.dir / AT.FILE_NAME).write_text(json.dumps({"texts": {"asb_down": "parado {nada}", "otro": "x"}}))
        out = StringIO()
        with redirect_stdout(out):
            txt = AT.render("asb_down", detalle_estado="inactive/dead")
        self.assertEqual(txt, "🔴 El atomic_xmr está parado (inactive/dead)")
        self.assertIn("asb_down", out.getvalue())
        (self.dir / AT.FILE_NAME).write_text("{roto")
        with redirect_stdout(StringIO()):
            self.assertEqual(self.T.overrides(), {})

    def test_catalog(self):
        self.T.save({"peer_rotation": "Peer: {antes} ⇒ {despues}"})
        cat = {c["key"]: c for c in self.T.catalog()}
        self.assertEqual(set(cat), set(AT.TEMPLATES))
        c = cat["peer_rotation"]
        self.assertTrue(c["custom"])
        self.assertEqual(c["preview"], "Peer: …7Hq2 (tienda) ⇒ …k9Lm")
        self.assertEqual(c["required"], ["antes", "despues"])
        self.assertEqual([v["name"] for v in c["vars"]], ["antes", "despues"])
        groups = {c["group"] for c in cat.values()}
        self.assertTrue({"Swaps", "Swaps: estados", "atomic_xmr", "Red y Tor", "Carteras y retiradas", "Sistema", "Comprar XMR"} <= groups)
        self.assertIn("estado_btc_cobrado", cat)
        self.assertEqual(cat["estado_btc_cobrado"]["vars"], [])

    def test_backup_includes_file(self):
        self.assertIn(AT.FILE_NAME, BK.PANEL_FILES)
        # «Idioma de los avisos» va con los demás ajustes de avisos (avisos.json), también en los backups
        self.assertIn("avisos.json", BK.PANEL_FILES)
        self.assertEqual(AV.DEFAULTS["lang"], "panel")

    def test_reset_removes_every_custom_text(self):
        self.T.save({"asb_up": "arriba", "estado_btc_cobrado": "cobrado ✓"}, "es")
        self.assertEqual(self.T.reset(), 2)
        self.assertEqual(json.loads((self.dir / AT.FILE_NAME).read_text())["texts"], {})
        self.assertEqual(AT.render("asb_up"), AT.TEMPLATES["asb_up"]["text"])
        self.assertEqual(self.T.reset(), 0)

    def test_english_defaults_and_custom_texts_side_by_side(self):
        self.T.save({"asb_up": "arriba (propio)"}, "es")
        self.assertEqual(self.T.render("asb_up", lang="en"), "arriba (propio)")   # el propio, tal cual
        self.assertEqual(self.T.render("asb_down", {"detalle_estado": "failed/failed"}, lang="en"), "🔴 atomic_xmr is stopped (failed/failed)")
        self.assertEqual(self.T.text("asb_down", "en"), "🔴 atomic_xmr is stopped ({detalle_estado})")
        self.assertEqual(self.T.text("asb_down", "es"), AT.TEMPLATES["asb_down"]["text"])
        self.assertEqual(AT.render("found", tipo="Bitcoin", motor="GPU", segundos=4, valor="bc1q…"),
                         "⛏️ Minado encontrado (Bitcoin, GPU, 4 s): bc1q…")   # sin ajuste y panel en español: como siempre


class Senders(Base):
    def bot(self, sources):
        b = AV.Avisos(self.dir, sources)
        b.state["owner"] = {"id": 1, "name": "yo", "since": 0}
        sent = []
        b.send = lambda text, record=True: sent.append(text) or True
        return b, sent

    def test_swap_notices_use_custom_texts_but_timeline_keeps_defaults(self):
        swaps = {"swaps": [{"swap_id": "ab12cd34ef", "state": "btc is locked", "btc_amount": 1_250_000, "xmr_amount": 500_000_000_000}]}
        b, sent = self.bot({"swaps": lambda: swaps})
        b.settings = lambda: {"events": {k: True for k in AV.EVENTS}, "detail": True}
        b.state["swap_states"] = {}
        self.T.save({"swap_new": "NUEVO {swap}: {estado} por {importe_btc} / {importe_xmr} @ {precio}",
                     "estado_btc_del_cliente_confirmado": "BTC dentro ✓"})
        b.check_swaps()
        self.assertEqual(sent, ["NUEVO ab12cd34: BTC dentro ✓ por 0.0125 BTC / 0.5 XMR @ 0.02500000 BTC/XMR"])
        self.assertEqual(AV.state_label("btc is locked"), "BTC del cliente confirmado")
        self.assertEqual(AV.state_text("btc is locked"), "BTC dentro ✓")
        self.assertEqual(b.state["swap_notified"]["ab12cd34ef"], "BTC del cliente confirmado")   # se compara con el de fábrica
        # la línea de tiempo de Swaps sigue con el texto de fábrica
        self.assertNotIn("BTC dentro", json.dumps(pasos.__dict__.get("STEPS", ""), ensure_ascii=False))
        self.assertIs(pasos.AV.state_label, AV.state_label)
        # importes desactivados
        b.settings = lambda: {"events": {k: True for k in AV.EVENTS}, "detail": False}
        swaps["swaps"][0]["state"] = "btc is redeemed"
        self.T.save({"swap_end": "FIN {swap} {resultado} ({importe_btc}){importes}"})
        b.check_swaps()
        self.assertEqual(sent[-1], "FIN ab12cd34 completado (oculto)")

    def test_flag_notices(self):
        b, sent = self.bot({})
        b.settings = lambda: {"events": {k: True for k in AV.EVENTS}, "detail": True}
        self.T.save({"node_down": "Nodo KO 🔴"})
        b._flag("node_down", True, 1, AT.render("node_down"), AT.render("node_up"), "node")
        self.assertEqual(sent, ["Nodo KO 🔴"])

    def test_test_text(self):
        b, sent = self.bot({})
        b.connected = lambda: True
        r = b.test_text("peer_rotation")
        self.assertTrue(r["ok"])
        self.assertEqual(sent[-1], "🧪 Prueba («Peer ID rotado», con datos de ejemplo):\n🔄 Peer ID rotado: …7Hq2 (tienda) → …k9Lm")
        b.test_text("peer_rotation", "Rotado {antes}→{despues}")   # lo escrito, sin guardar
        self.assertTrue(sent[-1].endswith("\nRotado …7Hq2 (tienda)→…k9Lm"))
        self.assertEqual(self.T.overrides(), {})
        with self.assertRaises(ValueError):
            b.test_text("peer_rotation", "sin marcadores")
        with self.assertRaises(ValueError):
            b.test_text("nada")

    def test_other_modules_send_through_templates(self):
        """Ningún módulo arma ya a mano el texto de un aviso: todos pasan por AT.render."""
        rx = re.compile(r"(?:_notify|self\.notify|texts\.append)\(\s*f?[\"'(]|AVISOS\.notify\(\"\w+\",\s*f?[\"'(]")
        for f in ("panel.py", "withdrawals.py", "compra_xmr.py", "autoprueba.py", "rendezvous.py", "web_publica.py", "avisos.py"):
            src = (ROOT / "panel" / f).read_text()
            self.assertEqual(rx.findall(src), [], f)
        self.assertNotRegex((ROOT / "panel" / "avisos.py").read_text(), r"self\.send\(f?\"")

    def test_rendered_other_modules(self):
        self.T.save({"rendezvous_back": "RV {nombre} OK", "retirada_xmr": "Sale {importe} → {hacia}{etiqueta}"})
        self.assertEqual(AT.render("rendezvous_back", nombre="rv.example"), "RV rv.example OK")
        self.assertEqual(AT.render("retirada_xmr", importe="1 XMR", desde="a", hacia="4Ab…cd", etiqueta="", tx="t"), "Sale 1 XMR → 4Ab…cd")


ROWS = [
    {"key": "btc:asb", "kind": "btc", "label": "Wallet interna del atomic_xmr", "address": None, "balance": 0, "available": 0},
    {"key": "btc:m1", "kind": "btc", "label": "tienda", "address": "bc1qtienda7xk3l9f0a2zq8w4e5r6t7y8u9i0p3k9", "balance": 4_120_000,
     "available": 4_020_000, "pending": 100_000, "tags": ["cobro"]},
    {"key": "btc:m2", "kind": "btc", "label": "vacía", "address": "bc1qvacia000000000000000000000000000077de", "balance": 0},
    {"key": "btc:m3", "kind": "btc", "label": "viejo", "address": "bc1qviejo", "balance": None, "error": "Electrum no responde"},
    {"key": "btc:atomic_btc", "kind": "btc", "label": "Monedero de atomic_btc (Comprar XMR)", "address": "bc1qcompra000000000000000000000001a2b",
     "balance": 250_000, "available": 200_000, "locked": 50_000},
    {"key": "xmr:asb", "kind": "xmr", "label": "Wallet del atomic_xmr · principal", "address": "4AdUndXHHZ6cfufTMvppY6JwXNouMBzSkbLYfpAV5Usx3skxNgY4Rge",
     "balance": 12_500_000_000_000, "available": 11_200_000_000_000, "pending": 300_000_000_000, "locked": 1_000_000_000_000},
    {"key": "xmr:w2", "kind": "xmr", "label": "Reserva", "address": "48daf1rG3hE1Txapcsxh6WXNe9MLNKtu7W7tKTivtSoVLHP6tU",
     "balance": 3_000_000_000_000, "available": 3_000_000_000_000},
    {"key": "xmr:w3", "kind": "xmr", "label": "Vieja", "address": "48zzz", "balance": 0, "available": 0},
]


class Saldo(unittest.TestCase):
    def test_all_wallets_with_balance(self):
        out = AV.saldo_text(ROWS)
        self.assertEqual(out, "💰 Saldos (Wallets → Carteras)\n\n"
                              "Bitcoin\n"
                              "• tienda · cobro bc1qti…p3k9: 0.0412 BTC (0.001 BTC sin confirmar)\n"
                              "• Monedero de atomic_btc (Comprar XMR) bc1qco…1a2b: 0.0025 BTC (0.0005 BTC reservado)\n"
                              "Total BTC: 0.0437 BTC\n\n"
                              "Monero\n"
                              "• Wallet del atomic_xmr · principal 4AdUnd…4Rge: 12.5 XMR (desbloqueado 11.2 XMR, entrando 0.3 XMR, bloqueado 1 XMR)\n"
                              "• Reserva 48daf1…P6tU: 3 XMR\n"
                              "Total XMR: 15.5 XMR\n\n"
                              "Sin dato ahora: viejo")
        self.assertNotIn("Wallet interna", out)   # 0 BTC: no sale
        self.assertNotIn("vacía", out)

    def test_internal_btc_shown_when_not_zero_and_asb_xmr_always(self):
        rows = [dict(ROWS[0], balance=10_000, available=10_000), dict(ROWS[5], balance=0, available=0, pending=None, locked=0)]
        out = AV.saldo_text(rows)
        self.assertIn("• Wallet interna del atomic_xmr: 0.0001 BTC", out)
        self.assertIn("• Wallet del atomic_xmr · principal 4AdUnd…4Rge: 0 XMR", out)
        out = AV.saldo_text([dict(ROWS[5], balance=None, error="sin RPC")])
        self.assertIn("• Ninguna cartera BTC con saldo\nTotal BTC: 0 BTC", out)
        self.assertIn("• Wallet del atomic_xmr · principal: no disponible (sin RPC)", out)

    def test_never_keys(self):
        rows = [dict(ROWS[1], seed="semilla secreta", key="clave", spend_key="x")]
        out = AV.saldo_text(rows)
        self.assertNotIn("semilla", out)
        self.assertNotIn("bc1qtienda7xk3l9f0a2zq8w4e5r6t7y8u9i0p3k9", out)   # dirección acortada

    def test_bot_command_uses_wallets_source(self):
        b = AV.Avisos(Path(self.enterContext(tempfile.TemporaryDirectory())), {"wallets": lambda: ROWS})
        b.settings = lambda: {"detail": True}
        self.assertTrue(b._saldo().startswith("💰 Saldos (Wallets → Carteras)"))
        b.settings = lambda: {"detail": False}
        self.assertIn("desactivados", b._saldo())


class PanelSource(unittest.TestCase):
    def test_saldo_wallets(self):
        import panel as app
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "pw").write_text("x")
        self.enterContext(patch.object(app, "PASSWORD_FILE", root / "pw"))
        self.enterContext(patch.object(app, "_btcbal", {"bc1qext": {"confirmed": 7000, "unconfirmed": 500, "at": 9e12}}))
        self.enterContext(patch.object(app, "_extaddr", {"v": None}))
        self.enterContext(patch.object(app, "mined_btc", return_value=[]))
        rpc = {"get_external_bitcoin_redeem_address": {"result": {"address": "bc1qext"}}, "bitcoin_balance": {"result": {"balance": 0}},
               "monero_balance": {"result": {"balance": 5}}, "monero_address": {"result": {"address": "4abc"}}}
        self.enterContext(patch.object(app, "rpc_call", side_effect=lambda m, pw: rpc[m]))
        self.enterContext(patch.object(app, "all_wallets", return_value=[{"key": "btc:asb", "kind": "btc", "label": "Wallet interna", "balance": 0,
                                                                          "seed": "nunca"}]))
        self.enterContext(patch.object(app.COMPRA, "wallet_balance", return_value={"spendable": 900, "total": 1000, "at": 1, "address": "bc1qbuy"}))
        rows = {r["key"]: r for r in app.saldo_wallets()}
        self.assertEqual(rows["btc:cobro"]["balance"], 7500)
        self.assertEqual(rows["btc:cobro"]["pending"], 500)
        self.assertEqual((rows["btc:atomic_btc"]["balance"], rows["btc:atomic_btc"]["available"], rows["btc:atomic_btc"]["locked"]), (1000, 900, 100))
        self.assertNotIn("seed", rows["btc:asb"])
        self.assertIs(app.AVISOS.src["wallets"], app.saldo_wallets)


if __name__ == "__main__":
    unittest.main()
