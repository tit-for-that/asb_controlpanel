"""Estadísticas de swaps: los errores del periodo (swap_stats.BadRange, que la página enseña tal cual) salen en el idioma
del panel (i18n: stats.srv.*), con el español de siempre por defecto."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import i18n  # noqa: E402
import swap_stats as SST  # noqa: E402

NOW = 1_797_000_000


def err(qs):
    try:
        SST.parse_range(qs, [], NOW)
    except SST.BadRange as e:
        return str(e)
    raise AssertionError("sin error")


CASES = [({"p": ["cosa"]}, "periodo no válido", "invalid period"),
         ({"desde": ["2026-13-01"]}, "fecha no válida", "invalid date"),
         ({"desde": ["mañana"]}, "fecha no válida: usa AAAA-MM-DD", "invalid date: use YYYY-MM-DD"),
         ({"desde": ["2026-12-10"], "hasta": ["2026-12-01"]}, "«desde» tiene que ser antes que «hasta»", "“from” must be before “to”")]


class BadRangeI18nTest(unittest.TestCase):
    def test_en_espanol(self):
        with patch.object(i18n.catalog(), "current", lambda: "es"):
            for qs, es, _en in CASES:
                self.assertEqual(err(qs), es)

    def test_en_ingles(self):
        with patch.object(i18n.catalog(), "current", lambda: "en"):
            for qs, _es, en in CASES:
                self.assertEqual(err(qs), en)

    def test_api_devuelve_el_error_traducido(self):
        import panel as app
        with patch.object(i18n.catalog(), "current", lambda: "en"):
            self.assertEqual(app.swaps_estadisticas({"p": ["cosa"]}, now=NOW), {"error": "invalid period"})


if __name__ == "__main__":
    unittest.main()
