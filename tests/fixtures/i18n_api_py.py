"""Datos sintéticos de /api/swaps y /api/swaps/estadisticas para tests/test_i18n_paginas.cjs, hechos con el código de
verdad del panel (panel.swaps_data, pasos, swap_stats) sobre una base de datos temporal, en el idioma que se pida
(así los textos que genera el servidor, como los pasos de la línea de tiempo, salen ya traducidos).
Uso: python3 tests/fixtures/i18n_api_py.py <es|en>  → JSON {"swaps": …, "stats": {"default": …, "7d": …}} por stdout."""
import io
import json
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "panel"))
with redirect_stdout(io.StringIO()):
    import panel as app  # noqa: E402

LANG = sys.argv[1] if len(sys.argv) > 1 else "es"
NOW = int(time.time())
H, DAY = 3600, 86400
OPEN = "a1b2c3d4-0000-4000-8000-000000000001"   # el que la prueba abre (#swap=…): terminado, con todo


def iso(t):
    return time.strftime("%Y-%m-%d %H:%M:%S +00:00:00", time.gmtime(t))


def swap(sid, t, states, completed, btc=540_000, xmr=150_000_000_000, fee=1_850, peer="12D3KooWSyntheticClientPeer0001"):
    hist = [{"state": st, "at": iso(t + i * 420)} for i, st in enumerate(states)]
    return {"swap_id": sid, "start_date": iso(t), "state": states[-1], "completed": completed, "btc_amount": btc,
            "xmr_amount": xmr, "exchange_rate": None, "btc_redeem_fee": fee, "peer_id": peer, "state_history": hist}


HAPPY = ["started", "bitcoin lock transaction in mempool", "btc is locked", "xmr lock transaction sent", "xmr is locked",
         "xmr lock transfer proof sent", "encrypted signature is learned", "bitcoin redeem transaction published", "btc is redeemed"]
SWAPS = [
    swap(OPEN, NOW - 2 * DAY, HAPPY, True),
    swap("b2c3d4e5-0000-4000-8000-000000000002", NOW - 40 * 60, HAPPY[:5], False, btc=1_200_000, xmr=330_000_000_000),
    swap("c3d4e5f6-0000-4000-8000-000000000003", NOW - 5 * DAY, HAPPY[:5] + ["cancel timelock is expired", "btc is cancelled",
         "btc is refunded", "xmr is refunded"], True, btc=800_000, xmr=220_000_000_000),
    swap("d4e5f6a7-0000-4000-8000-000000000004", NOW - 9 * DAY, HAPPY[:5] + ["btc is punishable", "btc is punished"], True,
         peer="12D3KooWSyntheticClientPeer0002"),
    swap("e5f6a7b8-0000-4000-8000-000000000005", NOW - 12 * DAY, ["started", "safely aborted"], True, btc=300_000, xmr=80_000_000_000),
    swap("f6a7b8c9-0000-4000-8000-000000000006", NOW - 20 * DAY, HAPPY[:3] + ["btc is partially refunded", "btc withheld"], True),
] + [swap(f"0000{i:04d}-0000-4000-8000-0000000000{i:02d}", NOW - (i * 2 + 1) * DAY - i * 3 * H, HAPPY, True,
          btc=400_000 + i * 90_000, xmr=(110 + i * 25) * 1_000_000_000) for i in range(10, 22)]


def main():
    with tempfile.TemporaryDirectory() as d:
        store = app.DB.Store(Path(d) / "datos.sqlite")
        store.save_swaps(SWAPS, now=NOW - 10)
        for s in SWAPS:
            t = int(app.PASOS.epoch(s["start_date"]))
            store.save_swap_price(s["swap_id"], t, 84_000.0, 305.0, t, t)
        store.save_prices("btc", [[NOW - 600, 84_250.0]])
        store.save_prices("xmr", [[NOW - 600, 304.6]])
        app.I18N.setup(ROOT / "panel" / "i18n", lambda: LANG)
        with patch.object(app, "DATOS", store), patch.dict(app._datos, {"swaps_at": NOW - 12, "swaps_source": "rpc",
                                                                       "swaps_error": None, "chain_error": None}), \
                patch.object(app, "CONFIG_FILE", Path(d) / "no-config.toml"), redirect_stdout(io.StringIO()):
            out = {"swaps": app.swaps_data(),
                   "stats": {"default": app.swaps_estadisticas({}, now=NOW),
                             "30d": app.swaps_estadisticas({"period": ["30d"]}, now=NOW),
                             "7d": app.swaps_estadisticas({"period": ["7d"]}, now=NOW)}}
        store.close()
    print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
