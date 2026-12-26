"""Para tests/test_updates_servidor_page.cjs: el panel de verdad (Handler, contraseña «clave-buena») y un servidor local de
updates con una clave de usar y tirar, los dos en 127.0.0.1. Escribe {"panel": puerto, "local": puerto}."""
import http.server
import importlib.util
import json
import sys
import tempfile
import threading
import types
from pathlib import Path

try:
    import tomlkit  # noqa: F401
except ImportError:
    m = types.ModuleType("tomlkit")
    m.exceptions = types.SimpleNamespace(TOMLKitError=Exception)
    sys.modules["tomlkit"] = m
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "panel"))
import origen_updates as OU  # noqa: E402
import panel as app  # noqa: E402

spec = importlib.util.spec_from_file_location("servidor", ROOT / "scripts/servidor-updates.py")
servidor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(servidor)

with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    key = d / "clave.pem"
    key.write_bytes(servidor.openssl("genpkey", "-algorithm", "ed25519"))
    OU.PUBLIC_KEY = servidor.public_key(key)
    servidor.publish({OU.ASSET: b"x" * 48_300_000}, "v1.0.85", "- Cambio de prueba", d / "out", key)
    local = http.server.ThreadingHTTPServer(("127.0.0.1", 0), servidor.handler(d / "out"))
    threading.Thread(target=local.serve_forever, daemon=True).start()
    app.PS = type(app.PS)(d)
    app.PS.set({"lang": sys.argv[1]})
    app.UPDATE_STATE, app.UPDATES_CACHE, app.RELEASE_VERSION = d, d / "cache", d / "VERSION"
    (d / "VERSION").write_text("v1.0.84")
    (d / "request").touch()
    real = app.fetch_release
    app.fetch_release = lambda origin: real(origin) if origin else {   # sin salir a GitHub
        "tag_name": "v1.0.84", "draft": False, "prerelease": False, "body": "", "assets": []}
    app.root_release = lambda **k: None
    app.login_password = lambda: "clave-buena"
    app.login_ok = lambda pw: pw == "clave-buena"
    app._log_change = lambda *a, **k: None
    app.time.sleep = lambda s: None
    app.Handler._session = lambda h: True
    srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    print(json.dumps({"panel": srv.server_port, "local": local.server_port}), flush=True)
    srv.serve_forever()
