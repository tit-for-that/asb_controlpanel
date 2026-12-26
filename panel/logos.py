"""Logos de Atomic Market (Configuración → Panel → General → Logo). Diseños originales del proyecto.

- svg(id): el de la cabecera y la página de entrar, con los colores del panel (--accent y el del texto), para que
  valga en modo claro y oscuro. page_html (panel.py) lo pone donde las páginas llevan <!--logo-->.
- favicon(id): el de la pestaña del navegador, con colores fijos sobre un cuadrado oscuro y sin los detalles que no
  se leen a 16 px. Sus PNG (icono-<id>-32.png para los navegadores sin favicon SVG e icono-<id>-180.png para iOS) se
  hacen con scripts/logos-png.cjs: hay que repetirlo si se cambia el dibujo.
- «monero»: el clásico, con el símbolo de Monero. Es favicon.svg tal cual, con sus colores en la cabecera y en la pestaña.
- «ninguno»: sin logo en la cabecera; la pestaña lleva el icono de siempre (favicon.svg).
El asistente (deploy/setup.html) lleva dentro una copia del logo por defecto (tests/test_logos.py la compara).
"""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT = "intercambio"
MONERO = "monero"
NONE = "ninguno"
ORANGE, LIGHT, DARK = "#F26822", "#F4F5F7", "#12151c"

# {o}: naranja, {t}: color del texto.
_DRAW = {
    "atomo": (
        '<ellipse cx="50" cy="50" rx="44" ry="16" fill="none" stroke="{o}" stroke-width="5"/>'
        '<ellipse cx="50" cy="50" rx="44" ry="16" fill="none" stroke="{o}" stroke-width="5" transform="rotate(60 50 50)"/>'
        '<ellipse cx="50" cy="50" rx="44" ry="16" fill="none" stroke="{o}" stroke-width="5" transform="rotate(120 50 50)"/>'
        '<circle cx="50" cy="50" r="13" fill="{t}"/>'
        '<path d="M50 37 a13 13 0 0 1 0 26 a6.5 6.5 0 0 1 0-13 a6.5 6.5 0 0 0 0-13z" fill="{o}"/>'
        '<circle cx="94" cy="50" r="5" fill="{t}"/>'),
    "intercambio": (
        '<g transform="rotate(-20 50 50)">'
        '<path d="M12.41 36.32 A40 40 0 0 1 84.64 30.00" fill="none" stroke="{o}" stroke-width="8" stroke-linecap="round"/>'
        '<polygon points="90.14,39.53 76.03,28.20 87.39,21.64" fill="{o}"/>'
        '<path d="M87.59 63.68 A40 40 0 0 1 15.36 70.00" fill="none" stroke="{t}" stroke-width="8" stroke-linecap="round"/>'
        '<polygon points="9.86,60.47 23.97,71.80 12.61,78.36" fill="{t}"/></g>'
        '<ellipse cx="50" cy="50" rx="22" ry="9" fill="none" stroke="{o}" stroke-width="3" opacity=".8" transform="rotate(35 50 50)"/>'
        '<ellipse cx="50" cy="50" rx="22" ry="9" fill="none" stroke="{t}" stroke-width="3" opacity=".8" transform="rotate(-35 50 50)"/>'
        '<circle cx="50" cy="50" r="7" fill="{o}"/>'),
    "hexagono": (
        '<polygon points="50.00,4.00 89.84,27.00 89.84,73.00 50.00,96.00 10.16,73.00 10.16,27.00" fill="none" stroke="{o}" stroke-width="5" stroke-linejoin="round"/>'
        '<path d="M30 76 L50 24 L70 76" fill="none" stroke="{t}" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>'
        '<ellipse cx="50" cy="56" rx="30" ry="10" fill="none" stroke="{o}" stroke-width="4.5" transform="rotate(-18 50 56)"/>'
        '<circle cx="50" cy="56" r="6" fill="{o}"/><circle cx="78" cy="47" r="4" fill="{t}"/>'),
}
# Simplificados para 16 px: trazos más gruesos y sin las piezas pequeñas.
_ICON = {
    "atomo": (
        '<ellipse cx="50" cy="50" rx="46" ry="17" fill="none" stroke="{o}" stroke-width="7"/>'
        '<ellipse cx="50" cy="50" rx="46" ry="17" fill="none" stroke="{o}" stroke-width="7" transform="rotate(60 50 50)"/>'
        '<ellipse cx="50" cy="50" rx="46" ry="17" fill="none" stroke="{o}" stroke-width="7" transform="rotate(120 50 50)"/>'
        '<circle cx="50" cy="50" r="15" fill="{t}"/>'),
    "intercambio": (
        '<g transform="rotate(-20 50 50)">'
        '<path d="M12.41 36.32 A40 40 0 0 1 80 25" fill="none" stroke="{o}" stroke-width="12" stroke-linecap="round"/>'
        '<polygon points="93,46 69,32 91,16" fill="{o}"/>'
        '<path d="M87.59 63.68 A40 40 0 0 1 20 75" fill="none" stroke="{t}" stroke-width="12" stroke-linecap="round"/>'
        '<polygon points="7,54 31,68 9,84" fill="{t}"/></g>'
        '<circle cx="50" cy="50" r="13" fill="{o}"/>'),
    "hexagono": (
        '<polygon points="50,2 91.57,26 91.57,74 50,98 8.43,74 8.43,26" fill="none" stroke="{o}" stroke-width="8" stroke-linejoin="round"/>'
        '<path d="M31 75 L50 25 L69 75" fill="none" stroke="{t}" stroke-width="11" stroke-linecap="round" stroke-linejoin="round"/>'
        '<path d="M31 63 L69 51" fill="none" stroke="{o}" stroke-width="9" stroke-linecap="round"/>'),
}
IDS = (*_DRAW, MONERO, NONE)


def valid(logo):
    return isinstance(logo, str) and logo in IDS


def svg(logo):
    """El logo para meterlo en la página («» sin logo)."""
    if logo == MONERO:
        s = re.sub(r"<!--.*?-->|\n\s*", "", favicon(MONERO), flags=re.S).strip()
        return s.replace('<svg xmlns="http://www.w3.org/2000/svg"', '<svg class="logo" aria-hidden="true"', 1)
    if logo not in _DRAW:
        return ""
    return ('<svg class="logo" viewBox="0 0 100 100" aria-hidden="true">'
            + _DRAW[logo].format(o="var(--accent)", t="currentColor") + "</svg>")


def favicon(logo):
    if logo not in _ICON:
        return (HERE / "favicon.svg").read_text(encoding="utf-8")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" fill="{DARK}"/>'
            '<g transform="translate(11 11) scale(.78)">' + _ICON[logo].format(o=ORANGE, t=LIGHT) + "</g></svg>")


def png(logo, size):
    return (HERE / f"icono-{logo}-{size}.png").read_bytes()


def links(logo):
    """Las etiquetas del icono. ?l= cambia con el logo, así el navegador no enseña el que tenía guardado."""
    return (f'<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png?l={logo}">\n'
            f'<link rel="icon" type="image/svg+xml" sizes="any" href="/favicon.svg?l={logo}">\n'
            f'<link rel="apple-touch-icon" href="/apple-touch-icon.png?l={logo}">')


def choices():
    return [{"id": i, "svg": svg(i)} for i in IDS]
