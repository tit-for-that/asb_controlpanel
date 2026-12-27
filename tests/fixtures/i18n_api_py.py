"""Datos sintéticos de /api/swaps y /api/swaps/estadisticas para tests/test_i18n_paginas.cjs, hechos con el código de
verdad del panel (panel.swaps_data, pasos, swap_stats) sobre una base de datos temporal, en el idioma que se pida
(así los textos que genera el servidor, como los pasos de la línea de tiempo, salen ya traducidos).
También Avisos SimpleX (/api/avisos, con el catálogo de textos), Avisos del panel (/api/avisos/panel y la lista de la
campana, con los avisos traducidos), Logs (las pistas de log_hint), los swaps de compra (BTC → XMR: estados y línea de
tiempo de pasos.bob) y Red (ver red()). Lo que llega a SimpleX y las líneas del log siguen en su idioma (no se traducen).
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
    cfg.write_text("[maker]\nmin_buy_btc = 0.001\nmax_buy_btc = 0.05\nask_spread = 0.02\n"
                   "min_ask_price_btc_per_xmr = 0.0052\n")   # lejos del mercado y actuando: salen los dos avisos
    pw = Path(d) / "rpc-password"
    pw.write_text("x")
    eff = {"maker": {"min_buy_btc": 0.001, "max_buy_btc": 0.05, "ask_spread": 0.02, "developer_tip_address": None,
                     "min_ask_price_btc_per_xmr": 0.0052, "price_ticker_validity_duration_secs": 3600}}
    live = {"price": 520000, "min_quantity": 150000, "max_quantity": 2000000}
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


PEER_A = "12D3KooWSyntheticPeerAaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
PEER_B = "12D3KooWSyntheticPeerBbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
ONION = "abcdefghijklmnopqrstuvwxyz234567abcdefghijklmnopqrstuvwx"


def red(d):
    """Red (/red): Conexiones, Logs de conexión y Onion website hechos con panel.conexiones_data, conn_logs_data y
    web_visits_data de verdad (sin mirar la red de este equipo: sockets, DNS, relés y estado del atomic_xmr inventados);
    Información y Nym con los textos que da el servidor (veredicto de DNS, mensajes del ayudante, «Nueva ruta», errores)."""
    tin = {"has_logs": True, "since": NOW - 6 * H, "ok": [NOW - 300] * 3, "fail": [NOW - 900], "inc_fail": [NOW - 500, NOW - 400],
           "open": {(PEER_A, f"L|/onion3/{ONION}:9939|/onion3/{ONION}:9939"): [NOW - 120],
                    (PEER_B, "D|/dns4/rv1.example.org/tcp/443/wss"): [NOW - 3000]},
           "events": [{"t": NOW - 3000, "ev": "abre", "peer": PEER_B, "in": False, "addr": "/dns4/rv1.example.org/tcp/443/wss"},
                      {"t": NOW - 200, "ev": "cierra", "peer": PEER_A, "in": True, "addr": f"/onion3/{ONION}:9939",
                       "why": "circuito de Tor cerrado"},
                      {"t": NOW - 150, "ev": "cierra", "peer": PEER_B, "in": False, "addr": "/dns4/rv1.example.org/tcp/443/wss",
                       "why": "el otro lado cerró"}],
           "conn": [(NOW - 3000, "out_ok", "", "rv1.example.org"), (NOW - 2500, "in_ok", "", "aaaaaaaa"),
                    (NOW - 2000, "in_fail", "saludo cifrado · circuito de Tor cerrado", ""),
                    (NOW - 1800, "rend_fail", "tiempo agotado al abrir el circuito Tor", ""),
                    (NOW - 1500, "hs_dial_fail", "no se pudo bajar la descripción (circuitos lentos)", "…abcdefgh.onion"),
                    (NOW - 1400, "dial_fail", "el DNS no encuentra el nombre", "rv2.example.org"),
                    (NOW - 1300, "ping_fail", "tiempo agotado", "entrante"), (NOW - 1200, "circ_slow", "circuito de Tor tardó demasiado", ""),
                    (NOW - 1100, "hsdir_fail", "ningún directorio respondió", ""), (NOW - 1000, "self_test", "prueba propia del panel", ""),
                    (NOW - 900, "closed", "sin actividad", "bbbbbbbb"), (NOW - 800, "onion_status", "DegradedReachable", ""),
                    (NOW - 700, "upgrade_fail", "Select(ProtocolError)", "")],
           "rtt": [(NOW - 600, 0.84), (NOW - 590, 2.4)], "latest": {}}
    rpc = {"peer_id": {"result": {"peer_id": PEER_A}}, "multiaddresses": {"result": {"multiaddresses": [f"/onion3/{ONION}:9939"]}},
           "active_connections": {"result": {"connections": 4}},
           "registration_status": {"result": {"registrations": [
               {"address": "/dns4/rv1.example.org/tcp/443/wss/p2p/" + PEER_B, "connection": "Connected", "registration": "Registered"},
               {"address": "/dns4/rv2.example.org/tcp/443/wss/p2p/" + PEER_B, "connection": "Disconnected", "paused": True},
               {"address": "/dns4/rv3.example.org/tcp/443/wss/p2p/" + PEER_B, "connection": "Disconnected", "disabled": True}]}},
           "onion_service_status": {"result": {"state": "Running", "working": True, "incoming": {
               "count": 3, "inc_fail": 2, "rend_fail": 1, "rtt_med": 1.84,
               "latest": {"accepted": {"t": NOW - 240}, "failed": {"t": NOW - 500, "reason": app.reason_text("saludo cifrado · circuito de Tor cerrado")},
                          "quote": {"t": NOW - 600}}}}}}
    cfg = {"monero": {"daemon_url": "http://node.example.org:18089"},
           "bitcoin": {"electrum_rpc_urls": ["ssl://electrum.example.org:50002", "tcp://192.168.1.20:50001"]},
           "network": {"rendezvous_point": ["/dns4/rv1.example.org/tcp/443/wss/p2p/" + PEER_B, f"/onion3/{ONION}:8888/p2p/{PEER_B}"]},
           "maker": {"price_ticker_ws_url_kraken": "wss://ws.kraken.com"}}
    relays = {"map": {("185.220.101.1", 443): "SyntheticRelay"}, "count": 7123, "valid_after": "2026-12-19 10:00:00", "key": None}
    socks = [("10.0.0.5", 40000, "185.220.101.1", 443), ("10.0.0.5", 40001, "203.0.113.9", 18089),
             ("10.0.0.5", 9939, "198.51.100.7", 51000), ("10.0.0.5", 40002, "192.168.1.20", 50001), ("10.0.0.5", 40003, "198.51.100.8", 1234)]
    dns = {"node.example.org": ["203.0.113.9"], "electrum.example.org": ["0.0.0.0"], "192.168.1.20": [], "rv1.example.org": ["198.51.100.20"],
           "ws.kraken.com": ["104.16.1.1"]}
    st = {"ok": False, "error": "unreachable", "reason": app.AP.reason_text("unreachable"), "detail": "SOCKS 4", "t": NOW - 900,
          "port": 9939, "source": "auto"}
    selftest = {"last": st, "streak": 2, "warn": True, "running": False, "every": 1800,
                "history": [st, {"t": NOW - 2700, "ok": True, "total_s": 3.1}, {"t": NOW - 4500, "ok": None, "error": "tor_down"}]}
    with patch.dict(app._tin, tin), patch.object(app, "_libp2p_scan", lambda: None), patch.object(app, "_tor_scan", lambda: None), \
            patch.object(app, "status", lambda: {"rpc": {"methods": rpc}}), patch.object(app.SVC, "pid", lambda *a: 4242), \
            patch.object(app, "effective_config", lambda: cfg), patch.object(app.CX, "resolve", lambda hosts: {h: dns.get(h, []) for h in hosts}), \
            patch.object(app.CX, "tor_relays", lambda *_: relays), patch.object(app.CX, "sockets", lambda pid: socks), \
            patch.object(app.CX, "listening", lambda pid: [("0.0.0.0", 9939), ("127.0.0.1", 9944)]), \
            patch.object(app.CX, "network_info", lambda: {"hostname": "maker-test", "ips": [{"iface": "eth0", "ip": "10.0.0.5"}], "gateway": "10.0.0.1"}), \
            patch.object(app.CX, "public_ip", lambda: {"ipv4": "203.0.113.50", "ipv6": None, "via": app.CX.OPENDNS, "t": NOW}), \
            patch.object(app, "active_daemon_url", lambda: "http://node.example.org:18089"), \
            patch.object(app, "node_data", lambda: {"primary": {"last": {"ok": True, "ms": 142, "height": 3_512_345, "synced": False, "t": NOW - 60}}}), \
            patch.object(app.SELFTEST, "summary", lambda: selftest), patch.object(app, "RPC_URL", "http://127.0.0.1:9944"):
        conexiones = app.conexiones_data(public=True)
        logs_cx = app.conn_logs_data({"hours": ["3"]})
    visits = app.DB.Visits(Path(d) / "web-visitas.sqlite")
    uas = ["Mozilla/5.0 (Windows NT 10.0; rv:128.0) Gecko/20100101 Firefox/128.0", "", "curl/8.5.0",
           "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36", "SomethingOdd/1.0"]
    notes = [None, "web_off", "contact_sent", "captcha_bad", "not_found"]
    for i in range(12):
        ua = uas[i % len(uas)]
        br, osname = app.WP.browser_info(ua)
        visits.save({"at": NOW - i * 5000, "visitor": f"{i % 4:032x}", "new": int(i < 4), "method": "GET" if i % 5 else "POST",
                     "path": "/" if i % 3 else "/contacto", "status": (200, 200, 303, 400, 404)[i % 5], "bytes": 4000, "ms": 12 + i,
                     "lang": ("es", "en", "fr")[i % 3], "browser": br, "os": osname, "ua": ua, "accept_language": "es-ES,es;q=0.9",
                     "note": notes[i % len(notes)]})
    with patch.object(app, "VISITAS", visits), patch.object(app.WP_SETTINGS, "get", lambda: {"enabled": False}):
        web = app.web_visits_data({"period": ["0"], "per": ["25"]})
    visits.close()
    ext = {"t": NOW - 30, "cached": True,
           "ipv4": {"ip": "203.0.113.50", "isp": "Example ISP", "asn": "AS64500", "country": "Spain", "city": "Madrid", "via": "ipleak.net"},
           "ipv6": {"ip": None, "error": app.I18N.tr("red.srv.info.sin_respuesta")},
           "dns": {"resolvers": [{"ip": "80.58.61.250", "isp": "Telefonica", "country": "Spain", "queries": 3}],
                   "configured": ["1.1.1.1"], "verdict": app.RI.dns_verdict(["1.1.1.1"], [{"ip": "80.58.61.250", "isp": "Telefonica"}])}}
    info = {"t": NOW - 5, "available": True, "hostname": "maker-test", "fqdn": "maker-test.lan", "main": "eth0",
            "interfaces": [{"name": "eth0", "state": "UP", "mac": "bc:24:11:00:00:01",
                            "ipv4": [{"ip": "10.0.0.5", "prefix": 24, "mask": "255.255.255.0"}], "ipv6": [{"ip": "fe80::1", "prefix": 64, "scope": "link"}],
                            "dhcp": {"dhcp": True, "source": app.I18N.tr("red.srv.info.dhcp_kernel"), "server": "10.0.0.1", "expires": NOW + 7200}},
                           {"name": "eth1", "state": "DOWN", "mac": "bc:24:11:00:00:02", "ipv4": [{"ip": "192.168.5.2", "prefix": 24}], "ipv6": [],
                            "dhcp": {"dhcp": False, "source": app.I18N.tr("red.srv.info.ipv4_fija")}}],
            "gateways4": [{"gateway": "10.0.0.1", "dev": "eth0"}], "gateways6": [{"gateway": "fe80::1", "dev": "eth0"}],
            "dns": {"stub": True, "resolv_conf": ["127.0.0.53"], "upstream": [{"servers": ["10.0.0.1"], "link": "eth0"}], "search": ["lan"]}}
    test = {"running": False, "finished": NOW - 3600, "error": None, "result": {
        "latency": [{"host": "1.1.1.1", "port": 443, "ip": "1.1.1.1", "min": 8.2, "avg": 9.1, "ok": 3, "tries": 3},
                    {"host": "speed.cloudflare.com", "port": 443, "ip": "104.16.1.1", "error": "timed out", "ok": 0, "tries": 3}],
        "download": {"mbps": 94.3, "bytes": 30_000_000, "secs": 2.5}, "upload": {"error": app.I18N.tr("red.srv.info.nada_subido")}}}
    gw = {"entry": [{"id": "8nZ3aKk5kqbdHGWGCbmjTVrkKoDPpLz9xN4FchQFDeMh", "name": "zurich-1", "city": "Zurich", "country": "CH", "score": "High"},
                    {"id": "MASi45ub7Qe4ZE36UT5G6cU4ud8Fhhe4deS4F3cw9KTA", "name": "vienna-1", "city": "Vienna", "country": "AT", "score": "Medium"}],
          "exit": [{"id": "2xU4CBE6QiiYt6EyBXSALwxkNvM7gqJfjHXaMkjiFmYW", "name": "oslo-1", "city": "Oslo", "country": "NO", "score": "High"}]}
    N = app.NYM
    with patch.dict(N._route, {"phase": "running", "t": NOW - 7, "msg": ("ruta_fallback", {}),
                               "to": {"entry": {"id": gw["entry"][1]["id"], "name": "vienna-1", "country": "AT"},
                                      "exit": {"id": gw["exit"][0]["id"], "name": "oslo-1", "country": "NO"}}}, clear=True), \
            patch.dict(N._restart, {"pending": "x", "notice": N.SWAP_NOTICE, "result": None, "last": 0.0}):
        route, restart = N.route_public(), N.restart_public(text=True)
    nym = {"settings": dict(N.DEFAULTS, enabled=True, entry="CH", exit="node:" + gw["exit"][0]["id"]), "helper": True, "tun": False,
           "docker": False, "version": N.VERSION, "installed": True, "installed_version": "2026.16.0", "lockdown": True, "daemon": True,
           "auto_setup": True, "job": {"phase": "running", "message": N.helper_text("Instalando NymVPN…"), "t": NOW},
           "asb": {"ready": True, "want": True, "applied": True, "running": True, "direct": True, "report": {"applied": True, "table": ["x"]},
                   "restart": restart},
           "firewall": {"t": NOW - 10, "lockdown": True, "nym": True, "nym_lan": False, "lan_rules": 4, "lan_order": False},
           "desired": {"lockdown": True, "lan": True}, "reverted": None, "lan_dns_suggest": "192.168.1.1", "guard_seconds": 150,
           "route": route, "guard": {"kind": "connect", "remaining": 117, "confirmed": False},
           "error": N.explain("Permission denied"),
           "status": {"state": "connecting", "mode": "dvpn", "entry_id": gw["entry"][0]["id"], "entry_addr": "1.2.3.4:51820",
                      "exit_id": gw["exit"][0]["id"], "exit_addr": "5.6.7.8:51820"},
           "live": {"allow_lan": True, "mode": "dvpn", "entry": "CH", "exit": "", "lan_dns": "192.168.1.1"},
           "account": {"id": "n1syntheticaccount0000000000000000000000", "state": "Active", "device": "MASi45ub7Qe4ZE36UT5G6cU4ud8Fhhe4deS4F3cw9KTA"}}
    account = {"summary": {"active": True, "kind": "Annual", "valid_until": "2027-06-01 00:00 UTC", "devices_active": 2, "devices_max": 10,
                           "devices_remaining": 8, "used_gb": 12, "limit_gb": 200},
               "devices": [{"id": "MASi45ub7Qe4ZE36UT5G6cU4ud8Fhhe4deS4F3cw9KTA", "created": "2026-11-01", "updated": "2026-12-18", "status": "Active"},
                           {"id": "b8dLcukC7edhDQ7cn5d4gEYkbUrMWeWQLGsCmrG6dLaY", "created": "2026-10-01", "updated": "2026-10-02", "status": "Active"}],
               "this_device": "MASi45ub7Qe4ZE36UT5G6cU4ud8Fhhe4deS4F3cw9KTA"}
    return {"conexiones": conexiones, "logs_conexiones": logs_cx, "web_visitas": web, "red_info": info, "red_externo": ext,
            "red_test": test, "nym": nym, "nym_gateways": gw, "nym_account": account, "selftest": selftest}


def contabilidad(store):
    """/api/contabilidad con un movimiento de cada tipo: ventas, compra, reembolso, interna, comisión, sin precio…"""
    T = lambda n: f"{n:064x}"  # noqa: E731
    asb, tool, xmr, ext = "btc:asb:f1", "btc:compra:f2", "xmr:4SyntheticMaker", "btc:bc1qsyntheticpayout0000000000000000000000"
    lock = "0200000001" + "00" * 36 + "00" + "ffffffff" + "01" + (450_000).to_bytes(8, "little").hex() + "220020" + "22" * 32 + "00000000"
    store.raw_put(T(301), lock)
    for d in range(0, 30):
        store.save_prices("btc", [[NOW - d * DAY, 84_000.0 + d * 40]])
        store.save_prices("xmr", [[NOW - d * DAY, 305.0 - d * 0.4]])
    for n, s in enumerate(SWAPS):
        t = int(app.PASOS.epoch(s["start_date"]))
        if s["state"] == "btc is redeemed":
            store.save_swap_chain(s["swap_id"], [{"kind": "redeem", "txid": T(100 + n)}], NOW, True)
            store.save_txs(asb, "btc", [{"txid": T(100 + n), "direction": "in", "amount": s["btc_amount"] - s["btc_redeem_fee"], "fee": None,
                                         "height": 900, "time": t + 3360, "status": "ok"}])
    tx = lambda n, d, amount, days, fee=None, status="ok": {"txid": T(n), "direction": d, "amount": amount, "fee": fee,  # noqa: E731
                                                            "height": 900, "time": NOW - int(days * DAY), "status": status}
    store.save_txs(xmr, "xmr", [tx(200, "in", 6 * 10 ** 12, 29), tx(201, "out", 5 * 10 ** 11, 3, 44_000_000), tx(202, "in", 1_290_000_000_000, 1.4),
                                tx(203, "in", 10 ** 12, 45)])
    store.save_txs(asb, "btc", [tx(210, "out", 700_000, 2.5, 420), tx(211, "out", 0, 2, 310), tx(212, "out", 250_000, 0.01, 280, "pool")])
    store.save_txs(ext, "btc", [tx(210, "in", 700_000, 2.5)])
    store.save_txs(tool, "btc", [tx(300, "in", 600_000, 4), tx(301, "out", 450_000, 1.5, 350)])
    for w, k, a, b in ((asb, "btc", 90_000, 8_500_000), (xmr, "xmr", 0, 5_800_000_000_000), (ext, "btc", 0, 700_000)):
        store.save_balance(w, k, a, now=NOW - 31 * DAY)
        store.save_balance(w, k, b, now=NOW - 60)
    buys = [{"id": "99887766-0000-4000-8000-000000000001", "t": NOW - int(1.5 * DAY) - 60, "end": NOW - int(1.4 * DAY), "state": "XmrRedeemed", "done": True,
             "btc": 450_000, "xmr": 1_290_400_000_000, "deposit": 9_000},
            {"id": "99887766-0000-4000-8000-000000000002", "t": NOW - 7 * DAY, "end": NOW - 6 * DAY, "state": "BtcWithheld", "done": True,
             "btc": 300_000, "xmr": 860_000_000_000, "deposit": 6_000}]
    labels = {asb: app.I18N.tr("conta.cartera.asb_btc"), tool: app.I18N.tr("conta.cartera.compra"), xmr: app.I18N.tr("conta.cartera.asb_xmr"),
              ext: app.I18N.tr("conta.cartera.externa")}
    led = app.CT.Ledger(store, buys, labels)
    more = {"explorers": app.EXPLORERS.get(), "btc_error": None, "compra_error": None}
    return {q or "default": {**app.CT.report(led, {"p": [q]} if q else {}, now=NOW), **more} for q in ("", "todo", "hoy")}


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
                   "identidad": identidad(), "red": red(d),
                   "stats": {"default": app.swaps_estadisticas({}, now=NOW),
                             "30d": app.swaps_estadisticas({"period": ["30d"]}, now=NOW),
                             "7d": app.swaps_estadisticas({"period": ["7d"]}, now=NOW)}}
            out["conta"] = contabilidad(store)
        store.close()
    print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
