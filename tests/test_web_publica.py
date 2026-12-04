"""Web pública de la .onion: ajustes, tiempo online, contacto, página y servidor."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402
import web_publica as WP  # noqa: E402
import captcha as CAP  # noqa: E402
import datos as DB  # noqa: E402

DAY = 86400
T0 = 1_796_000_000  # 2026-11-29 UTC


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.s = WP.Settings(Path(self.enterContext(tempfile.TemporaryDirectory())) / "w.json")

    def test_defaults_and_set(self):
        self.assertFalse(self.s.get()["enabled"])
        cur = self.s.set({"enabled": True, "name": " Mi\x00 maker \x1b", "about": "a\r\nb", "nope": 1})
        self.assertEqual(cur["name"], "Mi maker")
        self.assertEqual(cur["about"], "a\nb")
        self.assertNotIn("nope", self.s.get())
        self.assertEqual(oct(self.s.path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(len(self.s.set({"about": "x" * 5000})["about"]), WP.TEXT_LIMITS["about"])
        with self.assertRaises(ValueError):
            self.s.set({"enabled": "yes"})

    def test_corrupt_file_types(self):
        self.s.path.write_text(json.dumps({"enabled": "true", "name": 5}))
        self.assertEqual(self.s.get()["enabled"], False)
        self.assertEqual(self.s.get()["name"], "")


class UptimeTest(unittest.TestCase):
    def setUp(self):
        self.u = WP.Uptime(Path(self.enterContext(tempfile.TemporaryDirectory())) / "u.json")

    def test_samples_and_gaps(self):
        for i in range(10):
            self.u.sample(True, T0 + 60 * i)
        self.u.sample(False, T0 + 600)
        self.u.sample(True, T0 + 4000)   # el panel estuvo parado: cuenta como mucho 60 s
        s = self.u.summary(T0 + 4000)
        self.assertEqual(s["total_s"], 600 + 60)  # 10 muestras de 60 s; la de «parado» no suma; tras el hueco, solo 60 s
        self.assertEqual(s["since"], T0)

    def test_backfill_once_and_pct(self):
        self.assertTrue(self.u.backfill({WP._day(T0 - DAY): 720, WP._day(T0 - 2 * DAY): 1440}, T0 - 2 * DAY))
        self.assertFalse(self.u.backfill({WP._day(T0 - 3 * DAY): 1440}, T0 - 3 * DAY))
        s = self.u.summary(T0)
        self.assertEqual(s["total_s"], (720 + 1440) * 60)
        self.assertEqual(s["since"], T0 - 2 * DAY)
        self.assertAlmostEqual(s["pct_30d"], 75.0, delta=0.1)

    def test_full_uptime_is_100_at_any_hour(self):
        midnight = T0 - T0 % DAY
        for hour in (0.5, 6, 23.9):
            u = WP.Uptime(Path(self.enterContext(tempfile.TemporaryDirectory())) / "u.json")
            now = midnight + hour * 3600
            u.backfill({WP._day(now - i * DAY): 1440 for i in range(1, 40)}, now - 40 * DAY)
            d = u.load()
            d["days"][WP._day(now)] = int(hour * 3600)
            WP._write(u.path, d)
            self.assertEqual(u.summary(now)["pct_30d"], 100.0, hour)

    def test_logs_cap_keeps_newest(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        old, new = d / "swap-all.log.1", d / "swap-all.log"
        old.write_text("".join(f'{{"timestamp":"2026-11-01T10:{m:02d}:00Z"}}\n' for m in range(60)))
        new.write_text("".join(f'{{"timestamp":"2026-12-01T10:{m:02d}:00Z"}}\n' for m in range(60)))
        os.utime(old, (T0 - DAY, T0 - DAY))
        mins, _ = WP.minutes_from_logs([old, new], max_bytes=new.stat().st_size + 10)
        self.assertEqual(mins.get("2026-12-01"), 60)
        self.assertNotIn("2026-11-01", mins)

    def test_minutes_from_logs(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        f = d / "swap-all.log"
        f.write_text('{"timestamp":"2026-12-01T10:00:01Z","x":1}\n{"timestamp":"2026-12-01T10:00:59Z"}\n'
                     '{"timestamp":"2026-12-01T10:05:00Z"}\nbasura\n{"timestamp":"2026-12-02T00:00:00Z"}\n')
        mins, first = WP.minutes_from_logs([f, d / "no-existe.log"])
        self.assertEqual(mins, {"2026-12-01": 2, "2026-12-02": 1})
        self.assertEqual(WP._day(first), "2026-12-01")


class InboxTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.inbox = WP.Inbox(Path(self.enterContext(tempfile.TemporaryDirectory())) / "b" / "m.jsonl", self.sent.append)

    def test_validation_and_honeypot(self):
        self.assertEqual(self.inbox.submit({"message": "hey"}), (False, "short"))
        self.assertEqual(self.inbox.submit({"message": "x" * 2000}), (False, "long"))
        self.assertEqual(self.inbox.submit({"message": "hola buenas", "website": "spam"}), (True, "sent"))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.inbox.submit({"message": "Hola, ¿tienes liquidez?", "contact": "simplex:/x\nfoo"}), (True, "sent"))
        self.assertIn("liquidez", self.sent[0])
        self.assertEqual(self.inbox.recent()[0]["contact"], "simplex:/x foo")
        self.assertEqual(oct(self.inbox.path.stat().st_mode & 0o777), "0o600")

    def test_rate_limit(self):
        for i in range(4):
            self.assertTrue(self.inbox.submit({"message": f"mensaje {i}"}, now=T0 + i)[0])
        self.assertEqual(self.inbox.submit({"message": "otro más"}, now=T0 + 5), (False, "busy"))
        self.assertTrue(self.inbox.submit({"message": "más tarde"}, now=T0 + 700)[0])


class RenderTest(unittest.TestCase):
    DATA = {"generated": T0, "online": True, "uptime": {"total_s": 3 * DAY + 7200, "since": T0 - 10 * DAY, "pct_30d": 99.1},
            "onion": "a" * 56, "peer_id": "12D3KooWtest", "version": "5.1.0", "price": "0.0067", "min_btc": "0.001",
            "max_btc": "0.04", "swaps_done": 7}

    def test_escapes_and_sections(self):
        st = {**WP.DEFAULTS, "enabled": True, "name": "<script>alert(1)</script>", "about": "<img src=x onerror=1>"}
        out = WP.render(self.DATA, st, "en")
        self.assertNotIn("<script>alert", out)
        self.assertNotIn("<img", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertIn("a" * 56 + ".onion", out)
        self.assertIn("3 d 2 h", out)
        self.assertIn('action="/contact?lang=en#contact"', out)
        self.assertNotIn("Completed swaps", out)  # desactivado por defecto
        self.assertIn("Completed swaps", WP.render(self.DATA, {**st, "show_swaps": True}, "en"))
        self.assertNotIn("<form", WP.render(self.DATA, {**st, "contact": False}, "es"))
        self.assertIn("Tiempo online", WP.render(self.DATA, st, "es"))

    def test_all_languages_complete_and_menu(self):
        keys = set(WP.T["en"])
        st = {**WP.DEFAULTS, "enabled": True}
        for lang, t in WP.T.items():
            self.assertEqual(set(t), keys, lang)
            self.assertIn(lang, WP.FLAGS)
            out = WP.render(self.DATA, st, lang)
            self.assertIn(t["online"], out)
            self.assertIn(f'action="/contact?lang={lang}#contact"', out)
            for other in WP.T:
                self.assertIn(f'href="/?lang={other}"', out)
            self.assertEqual(out.count("aria-current=true"), 1)
            self.assertNotIn("<script", out)
        self.assertIn('<html lang="zh-Hans" dir="ltr">', WP.render(self.DATA, st, "zh"))
        for rtl in ("fa", "ar"):
            out = WP.render(self.DATA, st, rtl)
            self.assertIn(f'<html lang="{rtl}" dir="rtl">', out)
            self.assertIn("<code dir=ltr>" + "a" * 56 + ".onion</code>", out)
        self.assertEqual(sorted(WP.ORDER), sorted(WP.T))
        self.assertIn('href="/web-publica?lang=ru"', WP.render(self.DATA, st, "es", base="/web-publica"))
        self.assertIn("Online time", WP.render(self.DATA, st, "xx"))

    def test_units_and_percent_per_language(self):
        ar = WP.T["ar"]
        self.assertEqual(WP.fmt_duration(1 * 86400 + 2 * 3600, ar), "1 يوم 2 ساعتان")
        self.assertEqual(WP.fmt_duration(3 * 86400 + 11 * 3600, ar), "3 أيام 11 ساعةً")
        self.assertEqual(WP.fmt_duration(5 * 3600 + 45 * 60, ar), "5 ساعات 45 دقيقةً")
        self.assertEqual(WP.fmt_duration(3 * 86400 + 7200, WP.T["en"]), "3 d 2 h")
        self.assertIn("%99,1 kullanılabilirlik", WP.render(self.DATA, {**WP.DEFAULTS, "enabled": True}, "tr"))
        self.assertIn("99.1 % de disponibilité", WP.render(self.DATA, {**WP.DEFAULTS, "enabled": True}, "fr"))

    def test_lang(self):
        self.assertEqual(WP.pick_lang("", "ru-RU,ru;q=0.9,en;q=0.5"), "ru")
        self.assertEqual(WP.pick_lang("", "pt-BR,de;q=0.8"), "pt")
        self.assertEqual(WP.pick_lang("", "nl-NL,fa;q=0.8"), "fa")
        self.assertEqual(WP.pick_lang("", "zh-CN"), "zh")
        self.assertEqual(WP.pick_lang("eo", "en"), "eo")
        self.assertEqual(WP.pick_lang("", "es-ES,es;q=0.9"), "es")
        self.assertEqual(WP.pick_lang("", "en-US,en;q=0.5"), "en")
        self.assertEqual(WP.pick_lang("es", "en-US"), "es")
        self.assertEqual(WP.pick_lang("xx", None), "en")


class ServerTest(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = WP.Settings(d / "w.json")
        self.sent = []
        self.enterContext(patch.object(app, "WP_SETTINGS", self.settings))
        # Las visitas se apuntan en web-visitas.sqlite: en una temporal, no en la del panel.
        db = DB.Visits(d / "v.sqlite")
        self.addCleanup(db.close)
        self.enterContext(patch.object(app, "VISITAS", db))
        self.enterContext(patch.object(app, "WP_INBOX", WP.Inbox(d / "m.jsonl", self.sent.append)))
        self.enterContext(patch.object(app, "public_data", return_value=RenderTest.DATA))
        self.enterContext(patch.object(app, "WP_CAPTCHA", CAP.Captchas()))
        self.enterContext(patch.object(CAP, "MIN_AGE", 0))
        self.enterContext(patch.object(CAP, "_random_text", lambda: "40417"))
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.PublicHandler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def solve(self, body, wrong=False):
        """Saca el id del captcha de la página y lo responde (la respuesta es siempre 40417 en estos tests)."""
        import re
        cid = re.search(rb'name=c value="([^"]+)"', body).group(1).decode()
        return f"c={cid}&answer={'40418' if wrong else '40417'}".encode()

    def test_disabled_is_404(self):
        self.assertEqual(self.req("GET", "/")[0], 404)
        self.assertEqual(self.req("POST", "/contact", b"message=hola+que+tal")[0], 404)

    def test_enabled(self):
        self.settings.set({"enabled": True})
        code, h, body = self.req("GET", "/?lang=es")
        self.assertEqual(code, 200)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertNotIn("Python", h.get("Server", ""))
        self.assertIn(b"Tiempo online", body)
        self.assertEqual(self.req("GET", "/api/ajustes")[0], 404)
        self.assertEqual(self.req("GET", "/../panel.py")[0], 404)
        self.assertIn("img-src data:", h["Content-Security-Policy"])
        self.assertIn(b'<img src="data:image/png;base64,', body)
        form = b"message=Hola+maker%2C+%C2%BFliquidez%3F&contact=x&"
        # Sin captcha o con la respuesta mal: no se envía, se vuelve a pintar con lo escrito y un captcha nuevo.
        code, h, again = self.req("POST", "/contact?lang=es", form + b"answer=12345")
        self.assertEqual((code, self.sent), (200, []))
        self.assertIn("El código no era correcto".encode(), again)
        self.assertIn("¿liquidez?</textarea>".encode(), again)
        long = "\r\n".join(["a" * 29] * 50)   # 1499 caracteres para el navegador, 1548 con los \r\n
        again2 = self.req("POST", "/contact?lang=es", b"message=" + long.encode() + b"&answer=1")[2]
        self.assertIn(("\n".join(["a" * 29] * 50) + "</textarea>").encode(), again2)
        self.assertIn(b'value="x"', again)
        bad = self.solve(again, wrong=True)
        self.assertEqual(self.req("POST", "/contact?lang=es", form + bad)[0], 200)
        good = self.solve(self.req("GET", "/?lang=es")[2])
        code, h, _ = self.req("POST", "/contact?lang=es", form + good,
                              {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(code, 303)
        self.assertEqual(h["Location"], "/?lang=es&n=sent#contact")
        self.assertIn("¿liquidez?", self.sent[0])
        # Doble clic: el mismo id ya acertado no se vuelve a enviar, pero se le dice que llegó.
        code, h, _ = self.req("POST", "/contact?lang=es", form + good)
        self.assertEqual((code, h["Location"], len(self.sent)), (303, "/?lang=es&n=sent#contact", 1))
        # Con el campo trampa relleno no se pide captcha: se finge que se envió y no llega nada.
        code, h, _ = self.req("POST", "/contact?lang=es", form + b"website=spam")
        self.assertEqual((code, h["Location"], len(self.sent)), (303, "/?lang=es&n=sent#contact", 1))
        self.assertIn("El mensaje ha llegado".lower(), self.req("GET", "/?lang=es&n=sent")[2].decode().lower())
        self.assertNotIn(b"class='notice", self.req("GET", "/?lang=es&n=%3Cb%3E")[2])
        self.assertEqual(self.req("POST", "/contact", b"x" * 30000)[0], 413)

    def test_contact_off(self):
        self.settings.set({"enabled": True, "contact": False})
        self.assertEqual(self.req("POST", "/contact", b"message=hola+que+tal")[0], 404)


class CaptchaTest(unittest.TestCase):
    def test_png_and_rules(self):
        import base64
        c = CAP.Captchas()
        OK, BAD, AGAIN = CAP.OK, CAP.BAD, CAP.AGAIN
        with patch.object(CAP, "_random_text", lambda: "40417"):
            new = lambda: c.new(now=1000)   # noqa: E731
            png = base64.b64decode(new()["img"].split(",", 1)[1])
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(CAP.normalize(" ۴۰۴۱۷ "), "40417")       # cifras persas
            self.assertEqual(CAP.normalize("٤٠٤١٧"), "40417")         # cifras árabes
            cid = new()["id"]
            self.assertNotIn("40417", cid)
            self.assertEqual(c.check(cid, "40417", now=1001), BAD)     # demasiado rápido (y ya se gastó)
            self.assertEqual(c.check(cid, "40417", now=1010), BAD)
            cid = new()["id"]
            self.assertEqual(c.check(cid, "40418", now=1010), BAD)     # mal: se gasta
            self.assertEqual(c.check(cid, "40417", now=1011), BAD)
            self.assertEqual(c.check(new()["id"], "40417", now=1000 + CAP.TTL + 1), BAD)   # caducado
            cid = new()["id"]
            self.assertEqual(c.check(cid, "4 0 4 1 7", now=1010), OK)
            self.assertEqual(c.check(cid, "40417", now=1011), AGAIN)    # cada id vale una vez (doble clic)
            self.assertEqual(c.check(cid, "99999", now=1011), AGAIN)
            ts, nonce, idm, okm = new()["id"].split(".")
            self.assertEqual(c.check(f"{ts}.otro.{idm}.{okm}", "40417", now=1010), BAD)   # firma que no cuadra
            self.assertEqual(CAP.Captchas().check(new()["id"], "40417", now=1010), BAD)   # otra clave (reinicio)
            for bad in (None, "", "a.b.c.d", "1.2.3", "x" * 500, f"{ts}.{nonce}.ñ{idm[1:]}.{okm}", "١٠٠٠.a.b.c"):
                self.assertEqual(c.check(bad, "40417", now=1010), BAD)

    def test_invented_ids_are_not_remembered(self):
        c = CAP.Captchas()
        for i in range(50):
            c.check(f"1000.n{i}.{'0' * 32}.{'0' * 32}", "1", now=1010)
        self.assertEqual(c._used, {})
        with patch.object(CAP, "MAX_USED", 5):
            for _ in range(12):
                c.check(c.new(now=1000)["id"], "1", now=1010)
        self.assertEqual(len(c._used), 5)


class AdminTest(unittest.TestCase):
    def test_web_set_logs_and_validates(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "WP_SETTINGS", WP.Settings(d / "w.json")))
        log = self.enterContext(patch.object(app, "_log_change"))
        notify = self.enterContext(patch.object(app, "_notify"))
        self.enterContext(patch.object(app, "ajustes_data", return_value={}))
        app.ajustes_action({"action": "web_set", "changes": {"enabled": True, "about": "hola"}})
        self.assertTrue(log.call_args[0][0]["web_publica"]["enabled"])
        self.assertIn("activada", notify.call_args[0][0])
        with self.assertRaises(app.EditError):
            app.ajustes_action({"action": "web_set", "changes": {"enabled": "sí"}})


class ForwardStateTest(unittest.TestCase):
    """onion_forward_state(): ¿el asb en marcha reenvía el puerto 80 de la .onion a la web?"""
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.dir / "swap-all.log"
        self.log.write_text("")
        app._fwd_cache.update(t=0, pid=None, state=None)
        self.enterContext(patch.object(app, "LOG_FILE", self.log))
        self.enterContext(patch.object(app, "PUBLIC_PORT", 8099))
        real = Path.read_bytes
        self.environ = {}

        def fake(path):
            s = str(path)
            if s.startswith("/proc/") and s.endswith("/environ"):
                v = self.environ.get(s.split("/")[2])
                if v is None:
                    raise PermissionError(s)
                return v
            return real(path)
        self.enterContext(patch.object(Path, "read_bytes", fake))

    def state(self, pid=4242):
        app._fwd_cache.update(t=0, pid=None, state=None)
        return app.onion_forward_state(pid=pid)

    def test_environ(self):
        self.environ["4242"] = b"HOME=/x\0ASB_ONION_HTTP_FORWARD=127.0.0.1:8099\0"
        self.assertEqual(self.state(), "on")
        self.environ["4242"] = b"HOME=/x\0ASB_ONION_HTTP_FORWARD=127.0.0.1:9000\0"
        self.assertEqual(self.state(), "off")
        self.environ["4242"] = b"HOME=/x\0"
        self.assertEqual(self.state(), "off")
        with patch.object(app, "PUBLIC_PORT", 0):
            self.environ["4242"] = b"ASB_ONION_HTTP_FORWARD=127.0.0.1:0\0"
            self.assertEqual(self.state(), "off")

    def test_log_fallback(self):
        start = '{"fields":{"message":"Setting up context","version":"4.0.0"}}'
        self.assertEqual(self.state(), "unknown")             # entorno ilegible y log vacío
        self.assertEqual(self.state(pid=None), "unknown")     # asb parado
        self.log.write_text(f"{start}\n" + '{"fields":{"message":"Onion port 80 is forwarded to a local web page"}}\n')
        self.assertEqual(self.state(), "on")
        self.log.write_text(f"{start}\n" + '{"fields":{"message":"ASB_ONION_HTTP_FORWARD=x; the onion web page stays off"}}\n')
        self.assertEqual(self.state(), "off")
        # Lo dicho antes del último arranque no cuenta.
        self.log.write_text('{"fields":{"message":"Onion port 80 is forwarded to a local web page"}}\n' + f"{start}\n")
        self.assertEqual(self.state(), "unknown")

    def test_cache(self):
        self.environ["4242"] = b"ASB_ONION_HTTP_FORWARD=127.0.0.1:8099\0"
        self.assertEqual(app.onion_forward_state(pid=4242, now=1000), "on")
        self.environ["4242"] = b""
        self.assertEqual(app.onion_forward_state(pid=4242, now=1010), "on")    # caché de 30 s
        self.assertEqual(app.onion_forward_state(pid=4243, now=1010), "unknown")  # otro pid: se mira de nuevo
        self.assertEqual(app.onion_forward_state(pid=4242, now=1100), "off")


class AsbStartTest(unittest.TestCase):
    """deploy/atomic_xmr-start pone ASB_ONION_HTTP_FORWARD para el atomic_xmr del paquete LXC/Docker."""
    SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "atomic_xmr-start"
    SHIM = Path(__file__).resolve().parents[1] / "deploy" / "asb-start"

    def run_start(self, **extra):
        import subprocess
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "configured").touch()
        fake = home / "atomic_xmr-start"
        fake.write_text(self.SCRIPT.read_text().replace("exec /opt/atomic-market/bin/atomic_xmr ", "exec env #"))
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "ASB_HOME": str(home / "asb"), **extra}
        out = subprocess.run(["/bin/sh", str(fake)], env=env, capture_output=True, text=True, timeout=10, check=True).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line).get("ASB_ONION_HTTP_FORWARD")

    def test_syntax(self):
        import subprocess
        subprocess.run(["/bin/sh", "-n", str(self.SCRIPT)], check=True)
        self.assertIn("exec /opt/atomic-market/bin/atomic_xmr ", self.SCRIPT.read_text())
        subprocess.run(["/bin/sh", "-n", str(self.SHIM)], check=True)

    def test_old_launcher_name_runs_the_new_one(self):
        """Un supervisord.conf de v1.0.23 o antes lanza deploy/asb-start hasta que se reinicia: pasa a atomic_xmr-start."""
        import subprocess
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "asb-start").write_text(self.SHIM.read_text())
        (d / "atomic_xmr-start").write_text('echo "nuevo $*"\n')
        out = subprocess.run(["/bin/sh", str(d / "asb-start"), "x"], capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(out.stdout.strip(), "nuevo x")

    def test_supervisor_keeps_the_program_name_and_runs_the_new_launcher(self):
        """El programa sigue llamándose «asb» en Supervisor: el actualizador de v1.0.23 (el que instala esta versión)
        espera «panel» y «asb» en RUNNING; si no, deshace la actualización."""
        conf = (Path(__file__).resolve().parents[1] / "deploy" / "supervisord.conf").read_text()
        self.assertIn("[program:asb]\ncommand=/bin/sh /opt/atomic-market/deploy/atomic_xmr-start\n", conf)

    def test_forward(self):
        self.assertEqual(self.run_start(), "127.0.0.1:8099")
        self.assertEqual(self.run_start(PANEL_PUBLIC_PORT="8100"), "127.0.0.1:8100")
        self.assertIsNone(self.run_start(PANEL_PUBLIC_PORT="0"))
        self.assertEqual(self.run_start(ASB_ONION_HTTP_FORWARD="[::1]:9000"), "[::1]:9000")


if __name__ == "__main__":
    unittest.main()
