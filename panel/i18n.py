"""Idiomas del panel web: textos en panel/i18n/<código>.json (los mismos para el navegador y para el servidor).

- El español (es.json) es el idioma base: si a otro idioma le falta una clave, se usa la española; si tampoco está,
  la clave nunca sale tal cual (se devuelve el texto por defecto que se pase, o "").
- Cada archivo: {"_meta": {"name": "English", "locale": "en-GB"}, "nav": {"estado": "Status", …}, …}. Las claves van
  anidadas por página (nav, comun, estado, swaps, timeline, stats…) y se usan con puntos: «nav.estado».
- Plurales: un objeto con «one»/«other» (y opcionalmente «zero»): {"one": "{n} swap", "other": "{n} swaps"}.
- Marcadores: {n}, {nombre}… se sustituyen con los parámetros; los que no llegan se dejan como están.
- El idioma elegido es una preferencia del panel (ajustes.json → «lang», va en los backups). Los avisos de SimpleX van
  en su propio idioma (avisos.json → «lang»; avisos_textos.py lee sus textos de fábrica ingleses con un idioma fijo).
"""
import json
import re
import threading
from pathlib import Path

BASE = "es"
_PH = re.compile(r"\{(\w+)\}")
_CODE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")


def flatten(tree, prefix=""):
    """{"a": {"b": "x"}} → {"a.b": "x"}; un objeto con «other» es un plural y se deja entero."""
    out = {}
    for k, v in (tree or {}).items():
        if k.startswith("_"):
            continue
        key = f"{prefix}{k}"
        if isinstance(v, dict) and "other" not in v:
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


def placeholders(value):
    """Marcadores de un texto (o de todas las formas de un plural) → set de nombres."""
    if isinstance(value, dict):
        return set().union(*(placeholders(x) for x in value.values())) if value else set()
    return set(_PH.findall(str(value)))


def fill(text, params):
    return _PH.sub(lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0), str(text))


def plural_form(lang, n):
    """Regla simple de plurales: español, inglés y la mayoría de idiomas europeos («one» solo con 1)."""
    try:
        n = abs(float(n))
    except (TypeError, ValueError):
        return "other"
    if lang.split("-")[0] == "fr":
        return "one" if n < 2 else "other"
    return "one" if n == 1 else "other"


class Catalog:
    """Los textos de todos los idiomas, leídos de la carpeta (se vuelven a leer si cambia un archivo)."""

    def __init__(self, folder, current=None):
        self.folder = Path(folder)
        self.current = current or (lambda: BASE)   # función → código del idioma elegido
        self.lock = threading.Lock()
        self._cache = {}   # código → (mtime, meta, plano)

    def _load(self, code):
        p = self.folder / f"{code}.json"
        try:
            mt = p.stat().st_mtime_ns
        except OSError:
            return None
        with self.lock:
            hit = self._cache.get(code)
            if hit and hit[0] == mt:
                return hit
            try:
                tree = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            meta = tree.get("_meta") if isinstance(tree.get("_meta"), dict) else {}
            hit = (mt, {"code": code, "name": meta.get("name") or code, "locale": meta.get("locale") or code},
                   flatten(tree))
            self._cache[code] = hit
            return hit

    def languages(self):
        """[{code, name, locale}] de los archivos que hay, el español primero."""
        codes = sorted(p.stem for p in self.folder.glob("*.json") if _CODE.match(p.stem))
        codes.sort(key=lambda c: (c != BASE, c))
        return [h[1] for h in (self._load(c) for c in codes) if h]

    def valid(self, code):
        return isinstance(code, str) and _CODE.match(code) is not None and self._load(code) is not None

    def lang(self, code=None):
        code = code if code is not None else self.current()
        return code if self.valid(code) else BASE

    def browser(self, header):
        """Idioma del navegador (cabecera Accept-Language): el preferido (mayor q) si hay archivo de ese idioma
        («en-GB» → «en»); si no, el español."""
        best, best_q = None, -1.0
        for part in str(header or "").split(",")[:20]:
            tag, _, params = part.strip().partition(";")
            q = 1.0
            for prm in params.split(";"):
                k, _, v = prm.strip().partition("=")
                if k == "q":
                    try:
                        q = float(v)
                    except ValueError:
                        q = 0.0
            code = tag.strip().lower().split("-")[0]
            if code and code != "*" and q > best_q:
                best, best_q = code, q
        return best if best and self.valid(best) else BASE

    def merged(self, code=None):
        """Diccionario plano del idioma con los huecos rellenos con el español (lo que recibe el navegador)."""
        code = self.lang(code)
        base = self._load(BASE)
        out = dict(base[2]) if base else {}
        if code != BASE:
            own = self._load(code)
            if own:
                out.update(own[2])
        return out

    def meta(self, code=None):
        h = self._load(self.lang(code))
        return h[1] if h else {"code": BASE, "name": "Español", "locale": "es-ES"}

    def t(self, key, params=None, lang=None, default=""):
        """Texto de «key» en el idioma (por defecto, el elegido en el panel); con params[«n»] elige el plural."""
        code = self.lang(lang)
        params = params or {}
        val = None
        for c in (code, BASE) if code != BASE else (BASE,):
            h = self._load(c)
            if h and key in h[2]:
                val = h[2][key]
                break
        if val is None:
            return fill(default, params) if default else ""
        if isinstance(val, dict):
            form = "zero" if params.get("n") == 0 and "zero" in val else plural_form(code, params.get("n", 0))
            val = val.get(form, val.get("other", ""))
        return fill(val, params)


_catalog = None


def setup(folder, current):
    """Lo llama panel.py al arrancar: la carpeta de los textos y la función que da el idioma elegido."""
    global _catalog
    _catalog = Catalog(folder, current)
    return _catalog


def catalog():
    global _catalog
    if _catalog is None:
        _catalog = Catalog(Path(__file__).resolve().parent / "i18n")
    return _catalog


def tr(key, default="", **params):
    """Texto del servidor en el idioma del panel. tr("swaps.error_x", n=3); sin clave → default (con marcadores)."""
    return catalog().t(key, params, default=default)


def current():
    return catalog().lang()


def from_spanish(prefix, text, lang=None):
    """Un texto que otro programa escribe en español (p. ej. deploy/update.py), en el idioma del panel: se busca la
    plantilla de es.json bajo «prefix» (p. ej. "updates.det") cuyos {marcadores} encajan y se da la del idioma elegido.
    Si no encaja ninguna, el texto tal cual."""
    cat = catalog()
    code = cat.lang(lang)
    if not text or code == BASE:
        return text
    es = cat._load(BASE)
    if not es:
        return text
    pre = prefix.rstrip(".") + "."
    for key, tpl in es[2].items():
        if not key.startswith(pre) or not isinstance(tpl, str):
            continue
        parts = _PH.split(tpl)
        m = re.fullmatch("".join("(.+?)" if i % 2 else re.escape(x) for i, x in enumerate(parts)), str(text), re.S)
        if m:
            return cat.t(key, dict(zip(parts[1::2], m.groups())), lang=code, default=text)
    return text
