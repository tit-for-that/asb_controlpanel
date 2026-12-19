"""deploy/install.sh en español o en inglés: --lang en|es, si no ATOMIC_LANG, si no LC_ALL / LC_MESSAGES / LANG (orden
POSIX, «en…» → inglés; si no, español). Cada mensaje lleva las dos versiones y los argumentos de siempre siguen igual.
Los mensajes de deploy/update.py en la terminal (monero-cli, simplex, tor) salen en el idioma que le pasa (ATOMIC_LANG)."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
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


if __name__ == "__main__":
    unittest.main()
