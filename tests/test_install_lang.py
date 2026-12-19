"""deploy/install.sh (y los demás instaladores y scripts de la terminal, abajo) en español o en inglés: --lang en|es, si no ATOMIC_LANG, si no LC_ALL / LC_MESSAGES / LANG (orden
POSIX, «en…» → inglés; si no, español). Cada mensaje lleva las dos versiones y los argumentos de siempre siguen igual.
Los mensajes de deploy/update.py en la terminal (monero-cli, simplex, tor) salen en el idioma que le pasa (ATOMIC_LANG)."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "deploy/install.sh"
SCRIPT = INSTALL.read_text()
SPANISH = re.compile(r"[áéíóúñ¿¡]|\b(el|la|los|en|tu|con|ya|se|hay|que|del)\b", re.I)


def load_update():
    spec = importlib.util.spec_from_file_location("update_lang_test", ROOT / "deploy/update.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def lang_block():
    return SCRIPT.split("# --- idioma ---\n", 1)[1].split("# --- fin idioma ---", 1)[0]


def detect(*args, **env):
    """Ejecuta el bloque de idioma con sh: (idioma, argumentos que quedan)."""
    code = lang_block() + 'printf "%s\\n" "$L"; for a in "$@"; do printf "%s\\n" "$a"; done\n'
    out = subprocess.run(["sh", "-c", code, "install.sh", *args], capture_output=True, text=True, check=True,
                         env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}).stdout.splitlines()
    return out[0], out[1:]


def msg_calls():
    """Llamadas a msg del script (una por línea lógica): [(es, en)]."""
    joined = SCRIPT.replace("\\\n", " ")
    calls = []
    for line in joined.splitlines():
        for m in re.finditer(r"\bmsg ((?:'[^']*'|\"[^\"]*\")) +((?:'[^']*'|\"[^\"]*\"))", line):
            calls.append((m[1][1:-1], m[2][1:-1]))
    return calls


class LanguageDetectionTest(unittest.TestCase):
    def test_syntax_with_posix_sh(self):
        self.assertTrue(SCRIPT.startswith("#!/bin/sh\n"))
        for sh in ("sh", "dash", "bash"):
            if shutil.which(sh):
                subprocess.run([sh, "-n", str(INSTALL)], check=True)

    def test_explicit_option_and_variable(self):
        self.assertEqual(detect("--lang", "en")[0], "en")
        self.assertEqual(detect("--lang=en")[0], "en")
        self.assertEqual(detect("--lang", "es", LANG="en_GB.UTF-8")[0], "es")
        self.assertEqual(detect(ATOMIC_LANG="en")[0], "en")
        self.assertEqual(detect(ATOMIC_LANG="es", LC_ALL="en_US.UTF-8")[0], "es")
        self.assertEqual(detect("--lang", "en", ATOMIC_LANG="es")[0], "en")   # la opción manda
        self.assertEqual(detect("--lang", "fr", LANG="en_GB.UTF-8")[0], "en")  # valor desconocido: se ignora

    def test_environment_in_posix_order(self):
        self.assertEqual(detect()[0], "es")
        self.assertEqual(detect(LANG="en_GB.UTF-8")[0], "en")
        self.assertEqual(detect(LANG="en")[0], "en")
        self.assertEqual(detect(LANG="es_ES.UTF-8")[0], "es")
        self.assertEqual(detect(LANG="C.UTF-8")[0], "es")
        self.assertEqual(detect(LANG="es_ES.UTF-8", LC_MESSAGES="en_US.UTF-8")[0], "en")
        self.assertEqual(detect(LANG="en_US.UTF-8", LC_MESSAGES="es_ES.UTF-8")[0], "es")
        self.assertEqual(detect(LANG="es_ES.UTF-8", LC_MESSAGES="es_ES.UTF-8", LC_ALL="en_GB.UTF-8")[0], "en")
        self.assertEqual(detect(LANG="en_GB.UTF-8", LC_ALL="es_ES.UTF-8")[0], "es")
        self.assertEqual(detect(LANG="en_GB.UTF-8", LC_ALL="")[0], "en")  # vacía = sin valor

    def test_package_argument_still_works(self):
        self.assertEqual(detect("./atomic-market-amd64.tar.gz"), ("es", ["./atomic-market-amd64.tar.gz"]))
        self.assertEqual(detect("--lang", "en", "./p.tar.gz"), ("en", ["./p.tar.gz"]))
        self.assertEqual(detect("./p.tar.gz", "--lang=en"), ("en", ["./p.tar.gz"]))
        self.assertEqual(detect("./a b.tar.gz"), ("es", ["./a b.tar.gz"]))
        self.assertEqual(detect(), ("es", []))
        self.assertIn('if [ "$#" -eq 1 ]; then\n    cp "$1"', SCRIPT)

    def test_exports_the_language_for_update_py(self):
        self.assertIn('export ATOMIC_LANG="$L"', SCRIPT)
        self.assertLess(SCRIPT.index('export ATOMIC_LANG="$L"'), SCRIPT.index("update.py monero-cli"))


class MessagesTest(unittest.TestCase):
    def test_every_message_has_spanish_and_english(self):
        calls = msg_calls()
        self.assertGreaterEqual(len(calls), 5)
        for es, en in calls:
            self.assertTrue(es.strip() and en.strip(), (es, en))
            self.assertNotEqual(es, en)
            self.assertNotRegex(en, SPANISH, en)
        self.assertEqual(len(calls), len(re.findall(r"\bmsg [\'\"]", SCRIPT)), "msg con un formato que el test no entiende")

    def test_spanish_texts_unchanged(self):
        es = [c[0] for c in msg_calls()]
        for text in ("Ejecuta el instalador como root dentro del LXC.", "Se necesita Linux amd64 con systemd.",
                     "Ya existe /usr/local/bin/$name. Usa un LXC dedicado.",
                     "atomic_xmr actualizado. Si ya estaba en marcha, aplica el cambio con Reiniciar atomic_xmr en el panel.",
                     "Abre en tu red local: $url"):
            self.assertIn(text, es)

    def test_no_untranslated_terminal_text(self):
        for line in SCRIPT.splitlines():
            code = line.split(" #", 1)[0] if not line.lstrip().startswith("#") else ""
            if re.search(r"\b(echo|printf)\b", code):
                self.assertNotRegex(code, r"[áéíóúñ¿¡]|\becho '", line)

    @unittest.skipIf(os.geteuid() == 0, "como root el instalador seguiría (apt, systemd): solo sin root")
    def test_runs_and_speaks_the_chosen_language(self):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        for args, extra, text in ((["--lang", "en"], {}, "Run the installer as root inside the LXC."),
                                  ([], {"LANG": "en_GB.UTF-8"}, "Run the installer as root inside the LXC."),
                                  ([], {"LANG": "es_ES.UTF-8"}, "Ejecuta el instalador como root dentro del LXC."),
                                  (["./p.tar.gz"], {}, "Ejecuta el instalador como root dentro del LXC.")):
            r = subprocess.run(["sh", str(INSTALL), *args], capture_output=True, text=True, env={**env, **extra})
            self.assertEqual(r.returncode, 1)
            self.assertEqual(r.stderr, text + "\n")
            self.assertEqual(r.stdout, "")


class UpdatePyTerminalTest(unittest.TestCase):
    """update.py monero-cli / simplex / tor (lo llama deploy/install.sh): en la terminal, en el idioma de ATOMIC_LANG."""

    @classmethod
    def setUpClass(cls):
        cls.up = load_update()
        cls.es = json.loads((ROOT / "panel/i18n/es.json").read_text())["updates"]["det"]
        cls.en = json.loads((ROOT / "panel/i18n/en.json").read_text())["updates"]["det"]

    def test_every_template_round_trips(self):
        for key, tpl in self.es.items():
            params = {n: f"X{i}" for i, n in enumerate(re.findall(r"\{(\w+)\}", tpl))}
            msg = re.sub(r"\{(\w+)\}", lambda m: params[m[1]], tpl)
            want = re.sub(r"\{(\w+)\}", lambda m: params[m[1]], self.en[key])
            self.assertEqual(self.up.cli_text(msg, "en"), want, key)
            self.assertEqual(self.up.cli_text(msg, "es"), msg)

    def test_real_messages(self):
        t = lambda m: self.up.cli_text(m, "en")  # noqa: E731
        self.assertEqual(t("simplex-chat v7.1.5 instalado: el bot de avisos arranca solo."),
                         "simplex-chat v7.1.5 installed: the alerts bot starts by itself.")
        self.assertEqual(t("simplex-chat v7.1.5 ya está instalado."), "simplex-chat v7.1.5 is already installed.")
        self.assertEqual(t("Descargando simplex-chat-ubuntu-24_04-x86_64 v7.1.5…"),
                         "Downloading simplex-chat-ubuntu-24_04-x86_64 v7.1.5…")
        self.assertEqual(t(self.up.progress_text("simplex-chat-ubuntu-24_04-x86_64", 12_000_000, 50_000_000, 1.2e6)),
                         "Downloading simplex-chat-ubuntu-24_04-x86_64: 12/50 MB (24 %) · 1.2 MB/s")
        self.assertEqual(t("monero-wallet-cli v0.18.4.4 ya está instalado."), "monero-wallet-cli v0.18.4.4 is already installed.")
        self.assertEqual(t("Descargando monero-linux-x64-v0.18.4.4.tar.bz2 (unos 85 MB)…"),
                         "Downloading monero-linux-x64-v0.18.4.4.tar.bz2 (about 85 MB)…")
        self.assertEqual(t("apt-get install: código 100"), "apt-get install: exit code 100")
        self.assertEqual(t("[Errno 28] No space left on device"), "[Errno 28] No space left on device")  # del sistema: tal cual

    def test_all_report_messages_of_update_py_are_translated(self):
        for msg in report_messages():
            out = self.up.cli_text(msg, "en")
            self.assertNotEqual(out, msg, msg)
            self.assertNotRegex(out, r"[áéíóúñ¿¡]", f"{msg} → {out}")

    def test_command_line_uses_atomic_lang(self):
        up = load_update()
        with mock.patch.object(up, "prepare_simplex", lambda: up.LAST_SIMPLEX.update(
                message="simplex-chat v7.1.5 ya está instalado.") or True), \
                mock.patch.object(up.sys, "argv", ["update.py", "simplex"]), mock.patch("builtins.print") as out:
            for lang, want in (("en", "simplex-chat: simplex-chat v7.1.5 is already installed."),
                               ("es", "simplex-chat: simplex-chat v7.1.5 ya está instalado.")):
                with mock.patch.dict(os.environ, {"ATOMIC_LANG": lang}), self.assertRaises(SystemExit):
                    up.main()
                self.assertEqual(out.call_args[0][0], want)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(up.cli_text("tor ya está instalado."), "tor ya está instalado.")  # sin ATOMIC_LANG: español
        with mock.patch.object(up, "prepare_tor", lambda: False), mock.patch.object(up.sys, "argv", ["update.py", "tor"]), \
                mock.patch("builtins.print") as out, mock.patch.dict(os.environ, {"ATOMIC_LANG": "en"}):
            up.LAST_TOR.clear()
            with self.assertRaises(SystemExit):
                up.main()
            self.assertEqual(out.call_args[0][0], "tor: it must be run as root.")

    def test_missing_catalog_leaves_spanish(self):
        up = load_update()
        up.I18N_DIR = ROOT / "no-existe"
        self.assertEqual(up.cli_text("tor ya está instalado.", "en"), "tor ya está instalado.")


def report_messages():
    """Mensajes fijos de los ayudantes de update.py (monero-cli, simplex, tor), con valores de ejemplo."""
    src = (ROOT / "deploy/update.py").read_text()
    src = src[src.index("def _download("):src.index("def check_release(")]
    found = re.findall(r'_report\("\w+", f?"([^"]+)"', src)
    found += re.findall(r'raise (?:ValueError|RuntimeError)\(f?"([^"]+)"\)', src)
    found += ["".join(m) for m in re.findall(r'raise ValueError\(f"([^"]+)"\s*f"([^"]+)"\)', src)]
    found += ["hay que ejecutarlo como root.", "apt-get update: código 100"]
    assert len(found) >= 20, found
    return [re.sub(r"\{[^{}]*\}", lambda m: "v7.1.5" if "VERSION" in m[0] or m[0] == "{ver}" else "x-1", f) for f in found]


# --- El resto de instaladores y scripts que se ejecutan a mano o desde la instalación -----------------------------------
# Todos llevan el mismo bloque de idioma (entre «# --- idioma ---» y «# --- fin idioma ---»). Los que ejecutan el panel o
# deploy/update.py y leen su salida (instalar-nym.sh, generar-certs.sh) usan la variante «estricta»: sin --lang ni
# ATOMIC_LANG, español aunque LANG sea inglés.
SCRIPTS = {  # ruta: (intérpretes para -n, variante estricta)
    "deploy/install.sh": (("sh", "dash", "bash"), False),
    "install.sh": (("bash",), False),
    "uninstall.sh": (("bash",), False),
    "scripts/instalar-asb.sh": (("bash",), False),
    "scripts/instalar-monero-cli.sh": (("bash",), False),
    "scripts/instalar-nvidia.sh": (("bash",), False),
    "scripts/instalar-gpu-worker.sh": (("bash",), False),
    "scripts/instalar-simplex-bot.sh": (("bash",), False),
    "scripts/restaurar-backup.sh": (("bash",), False),
    "scripts/importar-btc-macos.sh": (("bash",), False),
    "scripts/instalar-nym.sh": (("sh", "dash", "bash"), True),
    "panel/tls/generar-certs.sh": (("bash",), True),
}
# Funciones de mensajes: (mínimo, máximo) de argumentos. Con dos, el segundo es el inglés.
MSG_FUNCS = {"msg": (1, 2), "_t": (1, 2), "say": (1, 2), "ok": (1, 2), "warn": (1, 2), "die": (1, 2), "fallo": (1, 2),
             "rojo": (1, 2), "verde": (1, 2), "negrita": (1, 2), "ask": (3, 3), "yes": (2, 2), "si": (2, 2), "yesd": (2, 2)}
ES_WORDS = re.compile(r"[áéíóúñ¿¡«»]|(?<![\w|/${(-])(el|la|las|los|que|en|con|para|por|sin|se|es|un|una|ya|hay|lo|al|tu|tus|"
                      r"sus|del|de|mira|falta|hace|puede|ver|instálalo|listo)(?![\w|/-])", re.I)
CMD_START = re.compile(r"(?:^|[;&|({!]|\$\(|\bthen|\belse|\bdo|\bif|\belif|\bwhile|\buntil)\s*$")


def text(rel):
    return (ROOT / rel).read_text()


def block_of(rel):
    parts = text(rel).split("# --- idioma ---\n")
    assert len(parts) == 2, rel
    return parts[1].split("# --- fin idioma ---", 1)[0]


def _paren_end(s, i):
    """s[i] == "(": índice tras su ")" (con comillas y $(…) dentro)."""
    i += 1
    while s[i] != ")":
        if s[i] in "'\"\\$":
            i = _unit_end(s, i)
        elif s[i] == "(":
            i = _paren_end(s, i)
        else:
            i += 1
    return i + 1


def _unit_end(s, i):
    c = s[i]
    if c == "'":
        return s.index("'", i + 1) + 1
    if c == '"':
        i += 1
        while s[i] != '"':
            i = i + 2 if s[i] == "\\" else _unit_end(s, i) if s.startswith(("$(", "${"), i) else i + 1
        return i + 1
    if s.startswith("$(", i):
        return _paren_end(s, i + 1)
    if s.startswith("${", i):
        return s.index("}", i) + 1
    return i + 2 if c == "\\" else i + 1


def words(s, i):
    """Palabras de un comando simple de shell desde s[i] (comillas, $(…) y ${…}), hasta ; | & ) } < > # o el final."""
    out, cur = [], None
    while i < len(s):
        c = s[i]
        if c in " \t":
            if cur is not None:
                out.append(cur)
                cur = None
            i += 1
        elif c in ";|&)}<>\n" or (c == "#" and cur is None):
            break
        else:
            j = _unit_end(s, i)
            cur = (cur or "") + s[i:j]
            i = j
    if cur is not None:
        out.append(cur)
    return out


def literal(word):
    """Texto fijo de una palabra: sin comillas ni lo que va dentro de $(…)."""
    out, i = "", 0
    while i < len(word):
        j = _unit_end(word, i)
        if word.startswith("$(", i):
            pass
        elif word[i] == '"':
            out += literal(word[i + 1:j - 1].replace("\\\"", "\""))
        elif word[i] == "'":
            out += word[i + 1:j - 1]
        else:
            out += word[i:j]
        i = j
    return out


def code_of(line):
    """La línea sin su comentario final (un # fuera de comillas al empezar una palabra)."""
    i = 0
    while i < len(line):
        if line[i] == "#" and (i == 0 or line[i - 1] in " \t;"):
            return line[:i]
        try:
            i = _unit_end(line, i)
        except (ValueError, IndexError):
            return line
    return line


def calls(rel):
    """[(línea, función, [palabras])] de las funciones de mensajes en posición de orden."""
    found = []
    src = text(rel).replace("\\\n", " ")
    heredoc = None
    for n, line in enumerate(src.splitlines(), 1):
        if heredoc:
            if line.strip() == heredoc:
                heredoc = None
            continue
        m = re.search(r"<<-?'?(\w+)'?", line)
        if m:
            heredoc = m[1]
        line = code_of(line)
        for m in re.finditer(r"(?<![\w-])(" + "|".join(map(re.escape, MSG_FUNCS)) + r")(?=[ \t])", line):
            if CMD_START.search(line[:m.start()]):
                found.append((n, m[1], words(line, m.end())))
    return found


class AllScriptsTest(unittest.TestCase):
    def test_syntax(self):
        for rel, (shells, _) in SCRIPTS.items():
            for sh in shells:
                if shutil.which(sh):
                    r = subprocess.run([sh, "-n", str(ROOT / rel)], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f"{sh} -n {rel}: {r.stderr}")

    def test_same_language_block_everywhere(self):
        full = {block_of(r) for r, (_, strict) in SCRIPTS.items() if not strict}
        strict = {block_of(r) for r, (_, s) in SCRIPTS.items() if s}
        self.assertEqual(len(full), 1, "el bloque de idioma no es igual en todos los scripts")
        self.assertEqual(len(strict), 1, "el bloque estricto no es igual en todos los scripts")
        full, strict = full.pop(), strict.pop()
        self.assertIn("LC_ALL", full.split("export ATOMIC_LANG")[0].split("\n", 3)[-1])
        self.assertNotIn("${LC_ALL", strict)
        self.assertIn('export ATOMIC_LANG="$L"', strict)
        for rel, (shells, _) in SCRIPTS.items():
            src = text(rel)
            self.assertLess(src.index("# --- fin idioma ---"), min(
                (src.index(x) for x in ('"$1"', "${1:-", '"$#"', "$#", '"$@"') if x in src.split("# --- fin idioma ---")[1]),
                default=len(src)) + len(src.split("# --- fin idioma ---")[0]) + 1, rel)

    def run_block(self, rel, *args, **env):
        code = block_of(rel) + 'printf "%s\\n" "$L" "$ATOMIC_LANG"; for a in ${1+"$@"}; do printf "%s\\n" "$a"; done\n'
        out = subprocess.run(["bash", "-c", "set -u\n" + code, "x", *args], capture_output=True, text=True, check=True,
                             env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}).stdout.splitlines()
        return out[0], out[1], out[2:]

    def test_detection_full_and_strict(self):
        for rel in ("install.sh", "scripts/importar-btc-macos.sh"):
            self.assertEqual(self.run_block(rel, LANG="en_GB.UTF-8"), ("en", "en", []))
            self.assertEqual(self.run_block(rel, "x.json", "--lang", "en", "cartera"), ("en", "en", ["x.json", "cartera"]))
            self.assertEqual(self.run_block(rel, LANG="es_ES.UTF-8", LC_ALL="en_US.UTF-8"), ("en", "en", []))
            self.assertEqual(self.run_block(rel), ("es", "es", []))
        for rel in ("scripts/instalar-nym.sh", "panel/tls/generar-certs.sh"):
            self.assertEqual(self.run_block(rel, "panel", LANG="en_GB.UTF-8", LC_ALL="en_GB.UTF-8"), ("es", "es", ["panel"]))
            self.assertEqual(self.run_block(rel, "panel", ATOMIC_LANG="en"), ("en", "en", ["panel"]))
            self.assertEqual(self.run_block(rel, "--lang", "en", "panel", "--instalar"), ("en", "en", ["panel", "--instalar"]))

    def test_every_message_in_both_languages(self):
        total = 0
        for rel in SCRIPTS:
            for n, fn, args in calls(rel):
                total += 1
                lo, hi = MSG_FUNCS[fn]
                where = f"{rel}:{n} {fn} {args}"
                self.assertTrue(lo <= len(args) <= hi, where)
                if fn == "ask":
                    es, en = args[0], args[1]
                elif len(args) == 1:
                    self.assertNotRegex(literal(args[0]), ES_WORDS, f"sin inglés: {where}")
                    continue
                else:
                    es, en = args
                self.assertNotRegex(literal(en), ES_WORDS, f"inglés con español: {where}")
                if ES_WORDS.search(literal(es)):
                    self.assertNotEqual(literal(es), literal(en), where)
        self.assertGreater(total, 250)

    def test_no_untranslated_output_left(self):
        for rel in SCRIPTS:
            src = text(rel).replace("\\\n", " ")
            heredoc, english = None, False
            for n, line in enumerate(src.splitlines(), 1):
                if heredoc:
                    if line.strip() == heredoc:
                        heredoc = None
                    elif english:
                        self.assertNotRegex(line, ES_WORDS, f"{rel}:{n}")
                    continue
                m = re.search(r"<<-?'?(\w+)'?", line)
                if m:
                    heredoc = m[1]
                    # A la terminal (cat <<EOF): solo con las dos versiones (then en inglés, else en español).
                    if re.search(r"(^|\s)cat <<", line) and ">" not in line.split("<<")[0]:
                        self.assertRegex(line, r"^\s*(then|else) cat <<|^if \[ \"\$L\" = en \]; then cat <<", f"{rel}:{n}")
                        english = "then cat" in line
                    else:
                        english = False
                code = code_of(line)
                for m2 in re.finditer(r"(?<![\w-])(echo|printf|read\s+-r(?:\s+-s)?\s+-p)(?=\s)", code):
                    if not CMD_START.search(code[:m2.start()]) and not code[:m2.start()].endswith(" "):
                        continue
                    for w in words(code, m2.end()):
                        self.assertNotRegex(literal(w), ES_WORDS, f"sin traducir: {rel}:{n}: {line.strip()}")

    def test_children_get_the_language(self):
        root = text("install.sh")
        self.assertEqual(root.count('sudo "$REPO/scripts/instalar-nym.sh" --lang "$L" "$ME"'), 2)  # sudo no pasa ATOMIC_LANG
        self.assertNotRegex(root, r'sudo "\$REPO/scripts/instalar-nym.sh" "\$ME"')

    @unittest.skipIf(os.geteuid() == 0, "solo sin root")
    def test_runs_in_both_languages(self):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/tmp")}

        def run(rel, *args, **extra):
            return subprocess.run(["bash", str(ROOT / rel), *args], capture_output=True, text=True, env={**env, **extra},
                                  stdin=subprocess.DEVNULL, timeout=30)
        r = run("scripts/instalar-nym.sh", "--lang", "en", "panel")
        self.assertEqual((r.returncode, r.stderr), (1, "Run it as root (sudo).\n"))
        r = run("scripts/instalar-nym.sh", "panel", LANG="en_GB.UTF-8")   # estricto: español sin ATOMIC_LANG
        self.assertEqual((r.returncode, r.stderr), (1, "Ejecútalo como root (sudo).\n"))
        r = run("scripts/restaurar-backup.sh", "--lang", "en")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Usage: ", r.stdout)
        self.assertIn("(or asb-backup-… from earlier versions)", r.stdout)
        r = run("scripts/restaurar-backup.sh", LANG="es_ES.UTF-8")
        self.assertIn("Uso: ", r.stdout)
        r = run("scripts/importar-btc-macos.sh", "x", "mal nombre", LANG="en_US.UTF-8")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Error: invalid wallet name: use letters, digits, _ . -", r.stderr)
        r = run("scripts/importar-btc-macos.sh", "x", "mal nombre")
        self.assertIn("Error: nombre de cartera no válido: usa letras, números, _ . -", r.stderr)
        with tempfile.TemporaryDirectory() as d:  # copia: el script trabaja en su carpeta
            shutil.copy(ROOT / "panel/tls/generar-certs.sh", d)
            script = str(Path(d) / "generar-certs.sh")
            for extra, want in (({}, "8.8.8.8 no es una IP privada"), ({"ATOMIC_LANG": "en"}, "8.8.8.8 is not a private IP"),
                                ({"LANG": "en_GB.UTF-8"}, "8.8.8.8 no es una IP privada")):
                r = subprocess.run(["bash", script, "8.8.8.8"], capture_output=True, text=True, env={**env, **extra}, timeout=30)
                self.assertEqual(r.returncode, 2)
                self.assertTrue(r.stdout.startswith(want), r.stdout)
            r = subprocess.run(["bash", script, "--lang", "en", "-x"], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (2, "Unknown option: -x\n"))
            self.assertEqual(sorted(os.listdir(d)), ["generar-certs.sh"])

    def test_asb_config_errors_follow_the_language(self):
        src = text("scripts/instalar-asb.sh")
        py = src.split("python3 - \"$CONFIG\" <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        env = dict(NET="mainnet", DATA="/x/", LISTEN_PORT="9939", ELECTRUM="", XMR_URL="", XMR_TRUSTED="false", ONION="true",
                   MIN_BUY="1", MAX_BUY="0.5", SPREAD="0.02", RDV="true", TIP="0", PATH=os.environ.get("PATH", "/usr/bin:/bin"))
        with tempfile.TemporaryDirectory() as d:
            for lang, want in (("en", "The minimum purchase cannot be larger than the maximum"),
                               ("es", "La compra mínima no puede ser mayor que la máxima")):
                r = subprocess.run([sys.executable, "-I", "-", str(Path(d) / "config.toml")], input=py, capture_output=True,
                                   text=True, env={**env, "ATOMIC_LANG": lang})
                self.assertEqual((r.returncode, r.stderr.strip()), (1, want))
            self.assertEqual(os.listdir(d), [])


if __name__ == "__main__":
    unittest.main()
