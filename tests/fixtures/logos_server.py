"""El panel de verdad (Handler) por HTTP en 127.0.0.1 con ajustes en una carpeta temporal, para tests/test_logos_page.cjs."""
import sys
import tempfile
import types
from pathlib import Path

try:
    import tomlkit  # noqa: F401
except ImportError:
    m = types.ModuleType("tomlkit")
    m.exceptions = types.SimpleNamespace(TOMLKitError=Exception)
    sys.modules["tomlkit"] = m
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "panel"))
import panel as app  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    app.PS = type(app.PS)(d)
    app.PS.set({"lang": sys.argv[1]})
    app.login_password = lambda: "x"
    app._log_change = lambda *a, **k: None
    app.Handler._session = lambda h: True
    srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    print(srv.server_port, flush=True)
    srv.serve_forever()
