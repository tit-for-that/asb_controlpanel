"""Avisos en el idioma del panel: Configuración → Avisos SimpleX (nombres, grupos, marcadores, errores) y la campana del
panel (avisos_panel.PanelFeed), que enseña el aviso con la plantilla traducida (avisos.tpl.*). Lo que va a SimpleX no
cambia: el texto del aviso (str) es siempre el de fábrica en español o el propio."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import i18n  # noqa: E402
import avisos as AV  # noqa: E402,F401  (registra los estados de los swaps en avisos_textos)
import avisos_textos as AT  # noqa: E402
import avisos_panel as APN  # noqa: E402

DICT = {lang: i18n.flatten(json.loads((ROOT / "panel/i18n" / f"{lang}.json").read_text(encoding="utf-8"))) for lang in ("es", "en")}


def lang(code):
    return patch.object(i18n.catalog(), "current", lambda: code)


class Catalogo(unittest.TestCase):
    def test_every_template_state_var_and_event_has_its_text(self):
        for k, t in AT.TEMPLATES.items():
            if t["group"] == AT.STATE_GROUP:
                key = AT.state_key(t["text"])
                self.assertEqual(DICT["es"][key], t["text"])
            else:
                self.assertEqual(DICT["es"]["avisos.tx.n." + k], t["name"])
                # avisos.tpl en español es el texto de fábrica (el mismo que va a SimpleX)
                self.assertEqual(DICT["es"]["avisos.tpl." + k], t["text"])
                self.assertLessEqual(i18n.placeholders(DICT["en"]["avisos.tpl." + k]), set(AT.allowed(k)), k)
                self.assertEqual(i18n.placeholders(DICT["en"]["avisos.tpl." + k]), i18n.placeholders(t["text"]), k)
            self.assertIn("avisos.tx.grupo." + AT.GROUP_IDS[t["group"]], DICT["en"])
        for v, (help_, _) in AT.V.items():
            self.assertEqual(DICT["es"]["avisos.tx.var." + v], help_)
        for k, (label, _) in AV.EVENTS.items():
            self.assertEqual(DICT["es"]["avisos.ev." + k], label)
        for k in APN.TONES:
            self.assertIn("avisos.tono." + k, DICT["en"])
        for k in set(AT.VALUE_EXACT.values()) | set(AT.VALUE_PHRASES.values()):
            self.assertIn("avisos.val." + k, DICT["en"])

    def test_catalog_in_english_keeps_the_texts(self):
        with lang("en"):
            cat = {t["key"]: t for t in AT.Textos().catalog()}
        t = cat["swap_new"]
        self.assertEqual((t["group"], t["group_id"], t["name"]), ("Swaps", "Swaps", "New swap"))
        self.assertEqual(t["text"], AT.TEMPLATES["swap_new"]["text"])   # el texto (lo que va a SimpleX) no cambia
        self.assertEqual(cat["disk_full"]["group"], "System")
        self.assertEqual(cat["estado_btc_cobrado"]["name"], "BTC redeemed")
        self.assertEqual({v["name"]: v["help"] for v in t["vars"]}["swap"], "first 8 characters of the swap ID")
        with lang("es"):
            self.assertEqual({t["key"]: t for t in AT.Textos().catalog()}["swap_new"]["name"], "Swap nuevo")

    def test_validation_errors_in_the_panel_language(self):
        with lang("en"):
            with self.assertRaisesRegex(ValueError, r"^Unknown placeholder: \{nada\}\. This alert accepts: \{swap\}"):
                AT.validate("swap_new", "{swap} {nada}")
            with self.assertRaisesRegex(ValueError, r"^\{swap\} is missing"):
                AT.validate("swap_new", "Swap {estado}")
        with lang("es"):
            with self.assertRaisesRegex(ValueError, r"^Falta \{swap\}: este aviso lo necesita"):
                AT.validate("swap_new", "Swap {estado}")


class Campana(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.feed = APN.PanelFeed(self.tmp.name, AV.EVENTS)
        self.textos = AT.Textos(self.tmp.name)
        patcher = patch.object(AT, "TEXTOS", self.textos)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_text_sent_stays_spanish_and_the_bell_follows_the_language(self):
        with lang("en"):
            msg = AT.render("swap_end", swap="3f9c1a2b", estado="BTC cobrado", resultado="completado",
                            importes=" · 0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR")
        self.assertEqual(msg, "✅ Swap 3f9c1a2b completado: BTC cobrado · 0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR")
        self.feed.deliver("swap_end", msg)
        # Se guarda en disco y se lee otra vez (como tras reiniciar el panel)
        feed = APN.PanelFeed(self.tmp.name, AV.EVENTS)
        with lang("en"):
            item = feed.feed(full=True)["items"][0]
        self.assertEqual(item["text"], "✅ Swap 3f9c1a2b completed: BTC redeemed · 0.0125 BTC ↔ 0.5 XMR · price 0.02500000 BTC/XMR")
        self.assertEqual(item["label"], "Swap completed")
        self.assertNotIn("tpl", item)
        with lang("es"):
            item = feed.feed(full=True)["items"][0]
        self.assertEqual(item["text"], msg)
        self.assertEqual(item["label"], "Swap completado")

    def test_values_with_fixed_panel_words(self):
        with lang("en"):
            self.feed.push(AT.render("reglas_relajadas", solo_libreta="no", limite_btc="sin límite", limite_xmr="10"))
            self.feed.push(AT.render("onion_fail", veces=3, motivo="Tor no llega a la .onion"))
            self.feed.push(AT.render("config_toml", claves=": a, b y 3 más"))
            self.feed.push(AT.render("claves_descargadas", que="las carteras Monero", archivo="x.zip"))
            self.feed.push(AT.render("web_mensaje", mensaje="Hola, ¿tienes liquidez?", contacto="\n\nContacto: simplex:/x"))
            texts = [i["text"] for i in self.feed.feed(full=True)["items"]]
        self.assertEqual(texts, [
            "📩 Message from your .onion website:\n\nHola, ¿tienes liquidez?\n\nContact: simplex:/x",   # el mensaje, tal cual
            "🔐 The Monero wallets were downloaded from the panel (x.zip). They give full control over the funds.",
            "📝 config.toml edited by hand from the panel: a, b and 3 more. It applies when atomic_xmr restarts.",
            "🧅 Your .onion does not respond to its own test over Tor (3 times in a row): Tor cannot reach the .onion. "
            "See Network → Connections in the panel.",
            "⚠️ The panel's withdrawal rules have been relaxed: address book only no, 24 h limit no limit BTC / 10 XMR",
        ])

    def test_custom_texts_and_old_items_are_shown_as_they_are(self):
        self.textos.save({"asb_up": "Vuelve el atomic_xmr (propio)"})
        self.feed.push(AT.render("asb_up"), "asb")
        self.feed.push("Aviso de una versión anterior, sin plantilla", "asb")
        with lang("en"):
            items = self.feed.feed(full=True)["items"]
        self.assertEqual([i["text"] for i in items], ["Aviso de una versión anterior, sin plantilla", "Vuelve el atomic_xmr (propio)"])
        self.assertEqual(items[0]["label"], "atomic_xmr stopped / recovered")

    def test_status_events_and_tones_translated(self):
        with lang("en"):
            st = self.feed.status()
        self.assertEqual(st["events"]["disk"], "Disk almost full")
        self.assertEqual(st["tones"]["doble"], "Two-tone")
        with lang("en"), self.assertRaisesRegex(ValueError, "Volume goes from 0 to 100"):
            self.feed.save_settings({"volume": 300})


if __name__ == "__main__":
    unittest.main()
