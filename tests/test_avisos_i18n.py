"""Avisos en el idioma del panel: Configuración → Avisos SimpleX (nombres, grupos, marcadores, errores) y la campana del
panel (avisos_panel.PanelFeed), que enseña el aviso con la plantilla traducida (avisos.tpl.*). Lo que va a SimpleX sale
en el «Idioma de los avisos» (español, inglés o igual que el panel): los textos de fábrica de ese idioma o el propio,
que no se traduce nunca."""
import re
import string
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
            cat = {t["key"]: t for t in AT.Textos().catalog("es")}   # avisos en español con el panel en inglés
        t = cat["swap_new"]
        self.assertEqual((t["group"], t["group_id"], t["name"]), ("Swaps", "Swaps", "New swap"))
        self.assertEqual(t["text"], AT.TEMPLATES["swap_new"]["text"])   # el texto (lo que va a SimpleX) no cambia
        self.assertEqual(t["default"], AT.TEMPLATES["swap_new"]["text"])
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
        with lang("en"), patch.object(AT, "_pref", lambda: "es"):   # avisos en español, panel en inglés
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

    def test_simplex_in_english_and_the_bell_in_spanish(self):
        with lang("es"), patch.object(AT, "_pref", lambda: "en"):
            msg = AT.render("swap_end", swap="3f9c1a2b", estado="BTC cobrado", resultado="completado",
                            importes=" · 0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR")
            self.assertEqual(msg, "✅ Swap 3f9c1a2b completed: BTC redeemed · 0.0125 BTC ↔ 0.5 XMR · price 0.02500000 BTC/XMR")
            self.assertEqual((msg.lang, msg.values["resultado"]), ("en", "completado"))   # los valores se guardan en español
            self.feed.deliver("swap_end", msg)
            item = self.feed.feed(full=True)["items"][0]
        self.assertEqual(item["text"], "✅ Swap 3f9c1a2b completado: BTC cobrado · 0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR")
        self.assertEqual(AT.localized(msg), item["text"])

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


def fields(text):
    return sorted(f for _, f, _, _ in string.Formatter().parse(text) if f is not None)


class Idioma(unittest.TestCase):
    """«Idioma de los avisos»: textos de fábrica en español y en inglés, elección y textos propios."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.textos = AT.Textos(self.tmp.name)
        for p in (patch.object(AT, "TEXTOS", self.textos), patch.object(AT, "_pref", None)):
            p.start()
            self.addCleanup(p.stop)

    def test_english_defaults_are_complete_with_the_same_placeholders(self):
        es, en = AT.defaults("es"), AT.defaults("en")
        self.assertEqual(set(es), set(AT.TEMPLATES))
        self.assertEqual(set(en), set(es))
        self.assertEqual(es, {k: t["text"] for k, t in AT.TEMPLATES.items()})   # los españoles, los de siempre
        for k in es:
            self.assertEqual(fields(en[k]), fields(es[k]), k)
            self.assertEqual(AT.validate(k, en[k]), en[k].strip(), k)   # mismos marcadores obligatorios y admitidos
            self.assertNotRegex(en[k], r"[áéíóúñ¿¡«»]", k)
            en[k].format_map(AT.examples(k, "en"))
            if AT.TEMPLATES[k]["group"] == AT.STATE_GROUP:
                self.assertEqual(en[k], DICT["en"][AT.state_key(es[k])])
            else:
                self.assertEqual(en[k], DICT["en"]["avisos.tpl." + k])
        self.assertEqual(sum(es[k] != en[k] for k in es), len(es) - 2)   # solo «➡️ Swap {swap}: {estado}» y el de swap_end coinciden
        # Las palabras fijas que el panel mete en los valores, también en inglés
        for k in set(AT.VALUE_EXACT.values()) | set(AT.VALUE_PHRASES.values()) | {"y_mas"}:
            self.assertNotRegex(DICT["en"]["avisos.val." + k], r"[áéíóúñ¿¡«»]", k)
        self.assertEqual(set(AT.V_EN) - set(AT.V), set())

    def test_effective_language(self):
        for pref, panel_lang, want in (("panel", "es", "es"), ("panel", "en", "en"), ("es", "en", "es"), ("en", "es", "en"),
                                       ("panel", "fr", "es"), ("raro", "en", "en")):
            with lang(panel_lang), patch.object(AT, "_pref", lambda p=pref: p):
                self.assertEqual(AT.effective_lang(), want, (pref, panel_lang))
        with lang("en"):
            self.assertEqual(AT.effective_lang(), "en")   # sin ajuste: igual que el panel

    def test_render_by_language(self):
        vals = dict(swap="ab12cd34", estado="BTC del cliente confirmado", importes="", importe_btc="oculto",
                    importe_xmr="oculto", precio="oculto")
        with lang("es"), patch.object(AT, "_pref", lambda: "en"):
            self.assertEqual(AT.render("swap_new", **vals), "🔄 New swap ab12cd34: client's BTC confirmed")
            self.assertEqual(AT.render("reglas_relajadas", solo_libreta="sí", limite_btc="sin límite", limite_xmr="10"),
                             "⚠️ The panel's withdrawal rules have been relaxed: address book only yes, 24 h limit no limit BTC / 10 XMR")
            self.assertEqual(AT.render("prueba"), "Test alert from the atomic_xmr panel. If you can read it, alerts work.")
        with lang("en"), patch.object(AT, "_pref", lambda: "es"):
            self.assertEqual(AT.render("swap_new", **vals), "🔄 Swap nuevo ab12cd34: BTC del cliente confirmado")
        with lang("en"):   # «igual que el panel»
            self.assertEqual(AT.render("asb_up"), "🟢 atomic_xmr is running again")

    def test_custom_texts_are_never_translated(self):
        self.textos.save({"swap_new": "Nuevo {swap}: {estado} ({importe_btc})", "estado_btc_cobrado": "cobrado ✓"}, "es")
        with lang("en"):
            msg = AT.render("swap_new", swap="ab12cd34", estado="BTC del cliente confirmado", importe_btc="oculto")
            # el propio, tal cual, con los valores tal cual (no se traduce nada de lo que escribió el usuario)
            self.assertEqual(msg, "Nuevo ab12cd34: BTC del cliente confirmado (oculto)")
            self.assertTrue(msg.custom)
            self.assertEqual(self.textos.state("BTC cobrado", "en"), "cobrado ✓")
            self.assertEqual(self.textos.state("BTC del cliente confirmado", "en"), "client's BTC confirmed")
            self.assertEqual(self.textos.state("BTC del cliente confirmado"), "BTC del cliente confirmado")
            cat = {t["key"]: t for t in self.textos.catalog()}
        self.assertEqual(json.loads((Path(self.tmp.name) / AT.FILE_NAME).read_text())["texts"]["swap_new"],
                         "Nuevo {swap}: {estado} ({importe_btc})")
        self.assertEqual(cat["swap_new"]["text"], "Nuevo {swap}: {estado} ({importe_btc})")
        self.assertEqual(cat["swap_new"]["default"], "🔄 New swap {swap}: {estado}{importes}")
        self.assertEqual(cat["swap_new"]["preview"], "Nuevo 3f9c1a2b: BTC redeemed (0.0125 BTC)")

    def test_catalog_shows_the_defaults_of_the_alert_language(self):
        with lang("es"):
            cat = {t["key"]: t for t in self.textos.catalog("en")}
        t = cat["peer_rotation"]
        self.assertEqual((t["name"], t["custom"]), ("Peer ID rotado", False))   # la página, en el idioma del panel
        self.assertEqual(t["text"], t["default"])
        self.assertEqual(t["default"], "🔄 Peer ID rotated: {antes} → {despues}")
        self.assertEqual(t["preview"], "🔄 Peer ID rotated: …7Hq2 (shop) → …k9Lm")
        self.assertEqual({v["name"]: v["example"] for v in cat["swap_end"]["vars"]}["resultado"], "completed")
        self.assertEqual(cat["estado_btc_cobrado"]["default"], "BTC redeemed")
        self.assertEqual(cat["web_publica"]["preview"], "🌐 .onion public website enabled")
        es = {t["key"]: t for t in self.textos.catalog("es")}
        self.assertEqual(es["peer_rotation"]["preview"], "🔄 Peer ID rotado: …7Hq2 (tienda) → …k9Lm")

    def test_saving_the_english_default_stores_nothing_and_reset_restores(self):
        en = AT.default_text("asb_up", "en")
        self.textos.save({"asb_up": en}, "en")
        self.assertEqual(self.textos.overrides(), {})
        self.textos.save({"asb_up": en}, "es")   # con los avisos en español, el inglés es un texto propio
        self.assertEqual(self.textos.overrides(), {"asb_up": en})
        self.textos.save({"asb_down": "parado {detalle_estado}"}, "en")
        self.assertEqual(self.textos.reset(), 2)
        self.assertEqual(self.textos.overrides(), {})
        with lang("en"):
            self.assertEqual(AT.render("asb_down", detalle_estado="inactive/dead"), "🔴 atomic_xmr is stopped (inactive/dead)")
        with lang("es"):
            self.assertEqual(AT.render("asb_down", detalle_estado="inactive/dead"), "🔴 El atomic_xmr está parado (inactive/dead)")

    def test_unreadable_preference_falls_back_to_the_panel(self):
        def boom():
            raise OSError("avisos.json")
        with lang("en"), patch.object(AT, "_pref", boom), patch("sys.stdout"):
            self.assertEqual(AT.effective_lang(), "en")

    def test_the_bot_and_alerts_page_mention_both_command_sets(self):
        self.assertIn("/status", DICT["en"]["avisos.hist.ordenes_html"])
        self.assertIn("/help", DICT["en"]["avisos.tpl.bot_vinculado"])
        self.assertIn("/ayuda", DICT["es"]["avisos.tpl.bot_vinculado"])
        self.assertTrue(re.search(r"/estado.*/saldo.*/swaps.*/ayuda", DICT["es"]["avisos.hist.ordenes_html"]))


if __name__ == "__main__":
    unittest.main()
