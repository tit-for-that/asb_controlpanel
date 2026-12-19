"""i18n.from_spanish: los textos que deploy/update.py escribe en español (simplex.json) salen en el idioma del panel
por su plantilla updates.det.* (Avisos SimpleX → instalación del bot)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import i18n  # noqa: E402


class FromSpanish(unittest.TestCase):
    def test_plantilla_con_marcadores(self):
        msg = "Descargando simplex-chat v6.4.5…"
        self.assertEqual(i18n.from_spanish("updates.det", msg, lang="es"), msg)
        en = i18n.from_spanish("updates.det", msg, lang="en")
        self.assertNotEqual(en, msg)
        self.assertIn("simplex-chat", en)
        self.assertIn("v6.4.5", en)

    def test_desconocido_tal_cual(self):
        self.assertEqual(i18n.from_spanish("updates.det", "algo raro", lang="en"), "algo raro")
        self.assertEqual(i18n.from_spanish("updates.det", "", lang="en"), "")


if __name__ == "__main__":
    unittest.main()
