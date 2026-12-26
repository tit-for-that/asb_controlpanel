"""El paquete del LXC/Docker arranca: el código compila con el Python mínimo soportado y todo lo que el panel importa o
lee viaja en el paquete (deploy/package.sh) y en la puesta al día de deploy/install.sh (files=, setup_hashes y la
copia a /var/lib/atomic-market/panel)."""
import ast
import fnmatch
import re
import shutil
import subprocess
import sys
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
INSTALL = (ROOT / "deploy/install.sh").read_text()
MIN_PY = (3, 11)  # install.sh exige 3.11 (Debian 12); deploy/install.sh usa el python3 del sistema


def sources():
    out = []
    for folder in ("panel", "deploy", "scripts", "tests"):
        for p in sorted((ROOT / folder).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if not rel.startswith(("panel/lib/", "panel/.venv/")) and "__pycache__" not in rel:
                out.append(p)
    return out


def fstring_problems(path):
    """Lo que Python 3.12 (PEP 701) admite dentro de un f-string y 3.11 no: la misma comilla que el f-string,
    barras invertidas o comentarios en la parte de expresión. Solo se puede ver con el tokenizador de 3.12+."""
    if sys.version_info < (3, 12):
        return []
    problems, stack = [], []  # por f-string abierto: [comilla, profundidad de llaves]
    with path.open("rb") as f:
        for tok in tokenize.tokenize(f.readline):
            if tok.type == tokenize.FSTRING_START:
                if stack and stack[-1][1] > 0 and _quote(tok.string) in {s[0] for s in stack}:
                    problems.append(f"{path.name}:{tok.start[0]}: f-string anidado con la misma comilla")
                stack.append([_quote(tok.string), 0])
            elif tok.type == tokenize.FSTRING_END and stack:
                stack.pop()
            elif stack and tok.type == tokenize.OP and tok.string in "{}" and len(tok.string) == 1:
                stack[-1][1] += 1 if tok.string == "{" else -1
            elif stack and stack[-1][1] > 0:
                if tok.type == tokenize.STRING and _quote(tok.string) in {s[0] for s in stack}:
                    problems.append(f"{path.name}:{tok.start[0]}: cadena con la misma comilla dentro de un f-string")
                elif tok.type == tokenize.COMMENT:
                    problems.append(f"{path.name}:{tok.start[0]}: comentario dentro de un f-string")
                elif tok.type == tokenize.STRING and "\\" in tok.string:
                    problems.append(f"{path.name}:{tok.start[0]}: barra invertida dentro de un f-string")
    return problems


def _quote(s):
    body = s.lstrip("rRbBuUfF")
    return body[:3] if body[:3] in ('"""', "'''") else body[:1]


def local_imports(path, modules):
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found & modules


def panel_closure():
    """Módulos de panel/ que carga el panel en marcha: panel.py, el minero (vanity_worker.py, que lanza aparte) y
    todo lo que importan."""
    modules = {p.stem for p in PANEL.glob("*.py")}
    seen, todo = set(), ["panel", "vanity_worker"]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo += local_imports(PANEL / f"{name}.py", modules)
    return seen


def install_lists():
    files = re.search(r'files="([^"]+)"', INSTALL)[1].split()
    live = re.search(r"for file in (service\.py[^;]+);", INSTALL)[1].split()
    hashes = dict(reversed(line.split("  ", 1)) for line in
                  re.search(r"setup_hashes='([^']+)'", INSTALL)[1].strip().splitlines())
    return files, live, hashes


def packaged(rel):
    """¿Lo copia deploy/package.sh? (las órdenes cp con comodines de las fuentes del panel)."""
    script = (ROOT / "deploy/package.sh").read_text()
    for line in script.splitlines():
        words = line.split()
        if words[:1] != ["cp"]:
            continue
        srcs = [w for w in words[1:-1] if not w.startswith("-")]
        recursive = "-R" in words
        for src in srcs:
            if fnmatch.fnmatchcase(rel, src) or (recursive and rel.startswith(src.rstrip("/") + "/")):
                return True
    return False


class MinimumPython(unittest.TestCase):
    def test_everything_parses_with_the_minimum_python(self):
        bad = []
        for p in sources():
            try:
                ast.parse(p.read_text(), str(p), feature_version=MIN_PY)
            except SyntaxError as e:
                bad.append(f"{p.relative_to(ROOT)}:{e.lineno}: {e.msg}")
            bad += fstring_problems(p)
        self.assertEqual(bad, [])

    def test_installer_and_docs_agree_on_the_minimum(self):
        self.assertIn("sys.version_info >= (3, 11)", (ROOT / "install.sh").read_text())

    @unittest.skipUnless(shutil.which("python3.11"), "sin python3.11 en el PATH")
    def test_py_compile_with_python311(self):
        code = ("import sys, py_compile\nfor f in sys.argv[1:]:\n"
                "    py_compile.compile(f, cfile='/dev/null', doraise=True)\n")
        r = subprocess.run(["python3.11", "-I", "-c", code, *map(str, sources())], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])


class PackageContents(unittest.TestCase):
    def test_modules_the_panel_loads_are_packaged_and_synced(self):
        files, live, hashes = install_lists()
        for name in sorted(panel_closure()):
            rel = f"panel/{name}.py"
            self.assertTrue(packaged(rel), f"{rel} no está en deploy/package.sh")
            self.assertIn(rel, files, f"{rel} falta en files= de deploy/install.sh")
            self.assertIn(f"{name}.py", live, f"{name}.py falta en la copia a /var/lib/atomic-market/panel")
            self.assertTrue(rel in hashes, f"{rel} falta en setup_hashes")

    def test_translations_are_packaged_and_synced(self):
        files, live, hashes = install_lists()
        for p in sorted((PANEL / "i18n").glob("*.json")):
            rel = p.relative_to(ROOT).as_posix()
            self.assertTrue(packaged(rel), rel)
            self.assertIn(rel, files)
            self.assertIn(rel[len("panel/"):], live)
            self.assertTrue(rel in hashes, rel)

    def test_logo_icons_are_packaged_and_synced(self):
        files, live, hashes = install_lists()
        names = [f"icono-{i}-{n}.png" for i in ("atomo", "intercambio", "hexagono", "monero", "ninguno") for n in (32, 180)]
        self.assertEqual(sorted(names), sorted(p.name for p in PANEL.glob("*.png")))
        for name in [*names, "favicon.svg"]:
            rel = f"panel/{name}"
            self.assertTrue(packaged(rel), rel)
            self.assertIn(rel, files)
            self.assertIn(name, live)
            self.assertTrue(rel in hashes, rel)

    def test_files_list_and_hashes_match_the_tree(self):
        files, live, hashes = install_lists()
        self.assertEqual(len(files), len(set(files)))
        self.assertEqual(sorted(files), sorted(hashes), "files= y setup_hashes no tienen los mismos archivos")
        for rel in files:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertTrue(packaged(rel) or rel.startswith("bin/"), f"{rel} no está en deploy/package.sh")
        for name in live:
            self.assertIn(f"panel/{name}", files, f"{name}: se copia a /var/lib sin bajarlo antes")

    def test_package_copies_the_files_the_launchers_use(self):
        for rel in ("deploy/start", "deploy/supervisord.conf", "deploy/firstboot.py", "deploy/update.py",
                    "deploy/atomic_xmr-start", "deploy/tor-start", "deploy/torrc", "deploy/simplex-start",
                    "panel/tls/generar-certs.sh"):
            self.assertTrue(packaged(rel), rel)


if __name__ == "__main__":
    unittest.main()
