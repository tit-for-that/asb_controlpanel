"""Datos sintéticos de /api/swaps y /api/swaps/estadisticas para tests/test_i18n_paginas.cjs, hechos con el código de
verdad del panel (panel.swaps_data, pasos, swap_stats) sobre una base de datos temporal, en el idioma que se pida
(así los textos que genera el servidor, como los pasos de la línea de tiempo, salen ya traducidos).
También Avisos SimpleX (/api/avisos, con el catálogo de textos), Avisos del panel (/api/avisos/panel y la lista de la
campana, con los avisos traducidos), Logs (las pistas de log_hint) y los swaps de compra (BTC → XMR: estados y línea de
tiempo de pasos.bob). Lo que llega a SimpleX y las líneas del log siguen en su idioma (no se traducen).
Uso: python3 tests/fixtures/i18n_api_py.py <es|en>  → JSON {"swaps": …, "stats": {"default": …, "7d": …}, …} por stdout."""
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


def avisos_y_campana(d):
    """/api/avisos, /api/avisos/panel y /api/avisos/feed?full=1 hechos con avisos_textos y avisos_panel de verdad."""
    textos = app.AT.Textos(d)
    feed = app.APN.PanelFeed(d, app.AV.EVENTS)
    with patch.object(app.AT, "TEXTOS", textos):
        feed.push(app.AT.render("swap_end", swap="3f9c1a2b", estado="BTC cobrado", resultado="completado",
                                importes=" · 0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR"), "swap_end", now=NOW - 600)
        feed.push(app.AT.render("disk_full", uso="92", libres=14), "disk", now=NOW - 7200)
        feed.push(app.AT.render("onion_fail", veces=3, motivo="Tor no llega a la .onion"), "onion_selftest", now=NOW - 9000)
        feed.push(app.AT.render("asb_up"), "asb", now=NOW - 11000)
        feed.push(app.AT.render("prueba"), test=True, now=NOW - 12000)
        feed.mark_read([1])
        textos.save({"asb_up": "🟢 atomic_xmr de nuevo en marcha (texto propio)"})   # en la pestaña de textos: «propio»
        texts_lang = app.AT.effective_lang("panel")   # avisos «igual que el panel»: los de fábrica en el idioma de la prueba
        cat = textos.catalog(texts_lang)
    st = {"connected": True, "bot_name": "atomic_xmr test", "error": None, "service_active": "active", "host": "test-host",
          "owner": {"name": "test-phone", "since": NOW - 30 * DAY}, "unlinked_by_phone": None, "pending": None, "queued": 2,
          "settings": {"events": {k: v[1] for k, v in app.AV.EVENTS.items()} | {"gpu": False}, "xmr_min": 1.0, "disk_pct": 90, "detail": True,
                       "lang": "panel"},
          "events": {k: app.I18N.tr("avisos.ev." + k, default=v[0]) for k, v in app.AV.EVENTS.items()},
          "history": [{"t": NOW - 600, "text": "✅ Swap 3f9c1a2b completado: BTC cobrado"},
                      {"t": NOW - 7200, "text": "⚠️ Disco al 92% (14 GB libres)"}],
          "simplex": {"package": True, "found": True, "auto": True, "job": {}}, "texts": cat, "texts_lang": texts_lang, "texts_max": app.AT.MAX_LEN}
    panel = feed.status()
    panel["shared"] = {"xmr_min": 1.0, "disk_pct": 90, "detail": True}
    return st, panel, feed.feed(full=True)


def compra_swaps():
    """Swaps de la herramienta de compra como los da compra_xmr.Compra.swaps(): estado traducido y línea de tiempo."""
    done = ["Started", "SwapSetupCompleted", "BtcLocked", "XmrLockProofReceived", "XmrLocked", "EncSigSent", "BtcRedeemed",
            "XmrRedeemed"]
    out = []
    for sid, states, finished, t in (("c0ffee00-0000-4000-8000-00000000c001", done, True, NOW - 3 * DAY),
                                     ("c0ffee00-0000-4000-8000-00000000c002", done[:5], False, NOW - 50 * 60)):
        hist = [{"state": x, "at": t + i * 300} for i, x in enumerate(states)]
        out.append({"swap_id": sid, "started": iso(t), "state": states[-1], "done": finished, "at": iso(t + 300 * len(states)),
                    "timeline": app.PASOS.bob(hist, states[-1], finished),
                    "label": app.I18N.tr("pasos.bob." + states[-1], default=states[-1]), "paused": False, "retries": 0 if finished else 2})
    return out


def logs():
    """/api/logs: líneas del atomic_xmr (en inglés, no se traducen) con las pistas del panel en el idioma pedido."""
    lines = [("WARN", "Proposed swap fee rate 2500 sat/kvB is outside local limits 3000..=5000 sat/kvB", {"peer": "12D3KooWSynthetic"}, 5),
             ("ERROR", "Failed to fetch reserve proof: Zero balance", {}, 1),
             ("WARN", "Electrum request timed out", {"server_url": "ssl://electrum.example.org:50002"}, 1)]
    entries = []
    for i, (lvl, msg, fields, count) in enumerate(lines):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(NOW - 120 - i * 900))
        first = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(NOW - 4000 - i * 900))
        entries.append({"timestamp": ts, "first": first, "count": count, "level": lvl, "message": msg, "fields": fields,
                        "hint": app.log_hint(msg), "target": "asb"})
    return {"entries": entries, "file": "/var/lib/atomic-market/asb/logs/swap-all.log"}


def precio_fuentes(d):
    """/api/precio-fuentes (Estado → Precios): las fuentes con sus notas, rutas, errores y el aviso de la mediana, y la
    tarjeta del precio con las notas de la cotización en vivo, hechas por el panel (precios.py, offer_data) en el idioma
    pedido. Sin red ni atomic_xmr: precios, rutas y errores puestos a mano; config.toml de prueba en la carpeta temporal."""
    store = app.DB.Store(Path(d) / "precios.sqlite")
    pr = app.PR.Prices(store, proxy=lambda: None, fetch=None, fetch_url=None, fetch_source=None)
    pr.set_url_conf("https://price.example.org/xmr.json", 600)
    pr.url_sample = {"sats_per_xmr": 372000, "observed_at": NOW - 120}
    pr.url_st.update(at=NOW - 120, route=app.PR._sin_tor(app.PR._tr("ruta.directa"), None),
                     error=app.PR._tr("err.url_respondio", status=503))
    pr.feed = {"src_at": NOW - 200, "btc": 84250.0, "xmr": 300.0}
    pr.st.update(route="Tor (127.0.0.1:9050)", markets_at=NOW - 200)
    pr.samples = {"kraken": {"sats": 355500, "at": NOW - 90}, "wagyu": {"sats": 351000, "at": NOW - 7200}}
    pr.src_st["kraken"].update(at=NOW - 90, route="Tor (127.0.0.1:9050)")
    pr.src_st["wagyu"].update(at=NOW - 7200, route=app.PR._sin_tor(app.PR._tr("ruta.directa"), ("127.0.0.1", 9050)),
                              error=app.PR._tr("err.respondio", fuente="Wagyu", status=502))
    pr.src_st["changenow"].update(error=app.PR._tr("err.no_json", fuente="ChangeNOW"))
    pr.set_sources_conf(["url", "coingecko", "kraken", "wagyu", "changenow"], [])
    cfg = Path(d) / "precios-config.toml"
    cfg.write_text("[maker]\nmin_buy_btc = 0.001\nmax_buy_btc = 0.05\nask_spread = 0.02\n")
    pw = Path(d) / "rpc-password"
    pw.write_text("x")
    eff = {"maker": {"min_buy_btc": 0.001, "max_buy_btc": 0.05, "ask_spread": 0.02, "developer_tip_address": None,
                     "price_ticker_validity_duration_secs": 3600}}
    live = {"price": 375000, "min_quantity": 150000, "max_quantity": 2000000}
    with patch.object(app, "PRECIOS", pr), patch.object(app, "CONFIG_FILE", cfg), patch.object(app, "PASSWORD_FILE", pw), \
            patch.object(app, "effective_config", lambda: eff), patch.object(app, "config_pending_restart", lambda: True), \
            patch.object(app, "live_quote", lambda: live):
        out = app.precio_fuentes_data()
    store.close()
    return out


ID_P = ["12D3KooWAaaaSyntheticRotationPeer" + "1" * 19, "12D3KooWBbbbSyntheticRotationPeer" + "2" * 19,
        "12D3KooWCcccSyntheticRotationPeer" + "3" * 19]


def identidad():
    """Identidad (/identidad): los textos del servidor que enseña la página (motivos de la rotación, condiciones del
    Peer ID, errores de los patrones, la instalación de monero-wallet-cli, la GPU…), hechos por el panel en el idioma
    pedido. tests/fixtures/i18n_api.cjs los pone en su /api/identity."""
    tr = app.I18N.tr
    cfg = {"enabled": True, "minutes": 30, "pool": ID_P, "fail": {"t": NOW - 60, "error": tr("identidad.srv.rot.no_guardado")}}
    status = app.RO.decide(cfg, NOW, ID_P, ID_P[1], NOW - 600,
                           {"unfinished": 1, "last_start": NOW - 300, "last_end": NOW - 1200, "error": None})
    return {
        "rotation_status": status,
        "blockers": [tr("identidad.srv.pre.saldo", sats=12000), tr("identidad.srv.pre.swaps")],
        "pattern_error": app._estimate_or_error("peer", "Xm0", "start", False).get("error"),
        "mcli_message": app.mcli_message("Descargando monero-linux-x64-v0.18.4.4.tar.bz2: 68/85 MB (80 %) · 240 KB/s"),
        "gpu": tr("identidad.srv.gpu_remota", gpu="NVIDIA GeForce RTX 3060"),
        "gpu_error": tr("identidad.srv.gpu.remota_fallo", host="192.168.1.50:9555",
                        msg=tr("identidad.srv.gpu.no_responde", error="timed out")),
        "files_error": tr("identidad.srv.sin_cli", hint=tr("identidad.srv.mcli.boton")),
        "wallet_error": tr("identidad.srv.clave_no_dir"),
        "item_error": tr("identidad.srv.ya_minando"),
        "original": tr("identidad.srv.wallet_original"),
        "anterior": tr("identidad.srv.rot.anterior"),
    }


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
            avisos, avisos_panel, feed = avisos_y_campana(d)
            out = {"swaps": app.swaps_data(), "avisos": avisos, "avisos_panel": avisos_panel, "feed": feed,
                   "compra_swaps": compra_swaps(), "logs": logs(), "precio_fuentes": precio_fuentes(d),
                   "identidad": identidad(),
                   "stats": {"default": app.swaps_estadisticas({}, now=NOW),
                             "30d": app.swaps_estadisticas({"period": ["30d"]}, now=NOW),
                             "7d": app.swaps_estadisticas({"period": ["7d"]}, now=NOW)}}
        store.close()
    print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
