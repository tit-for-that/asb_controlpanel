// API sintética para tests/test_i18n_paginas.cjs (páginas traducidas en un navegador). Datos inventados que
// pasan por muchas ramas de cada página: avisos en amarillo, un rendezvous en pausa y otro desactivado, log con
// repeticiones, XMR en parte bloqueado, swaps en curso y terminados de cada tipo, estadísticas con datos.
// Los textos que genera el servidor (pasos, avisos del backend) no salen de aquí: /api/swaps y /api/swaps/estadisticas
// los pide la prueba a Python (tests/fixtures/i18n_api_py.py) en el idioma que toque.
const { panelCripto } = require("./cripto.cjs");
const NOW = Math.floor(Date.now() / 1000);
const iso = (t) => new Date(t * 1000).toISOString();
const PEER = "12D3KooWQmZk4sYntheticPeerIdForTestsOnly000000000000";
const RV1 = "12D3KooWRendezvousOneSyntheticPeerId00000000000000aa";
const RV2 = "12D3KooWRendezvousTwoSyntheticPeerId00000000000000bb";
const ONION = "abcdefghijklmnopqrstuvwxyz234567abcdefghijklmnopqrstuvwx";

function status() {
  return {
    generated_at: iso(NOW - 5), refreshing: false, refresh_error: null,
    service: { active: "active", sub: "running", started: NOW - 3 * 86400 - 5400, restarts: 2, memory: "245760 kB" },
    rpc: {
      configured: true,
      methods: {
        get_current_quote: { result: { price: 361250, min_quantity: 50000, max_quantity: 12000000 } },
        bitcoin_balance: { result: { balance: 1250000 } },
        monero_balance: { result: { balance: 5.25e12, unlocked_balance: 4.0e12, blocks_to_unlock: 6, time_to_unlock: 720 } },
        onion_service_status: { result: {
          state: "Running", reachable: true, working: true,
          incoming: { latest: { accepted: { t: NOW - 240 }, failed: { t: NOW - 3600, reason: "handshake timeout" }, quote: { t: NOW - 600 } }, rtt_med: 1.84 },
          selftest: { last: { ok: true, port: 9939, total_s: 2.31, connect_s: 1.42, first_byte_s: 0.37, t: NOW - 900 } },
        } },
        registration_status: { result: { registrations: [
          { peer_id: RV1, address: `/dns4/rv1.example.org/tcp/443/wss/p2p/${RV1}`, registration: "Registered", connection: "Connected", disabled: false, paused: false },
          { peer_id: RV2, address: `/dns4/rv2.example.org/tcp/443/wss/p2p/${RV2}`, registration: "RegisterOnceConnected", connection: "Disconnected", disabled: true },
        ] } },
        active_connections: { result: { connections: 4 } },
        get_swaps: { result: [{ swap_id: "a", state: "btc is redeemed", completed: true }, { swap_id: "b", state: "xmr is locked", completed: false }] },
        monero_address: { result: { address: "4" + "A".repeat(94) } },
        peer_id: { result: { peer_id: PEER } },
        multiaddresses: { result: { multiaddresses: [`/onion3/${ONION}:9939`] } },
      },
    },
    btc_redeem: { address: "bc1qsyntheticaddressfortestsonly0000000000", confirmed: 2450000, unconfirmed: -15000 },
    xmr_detail: { unlocked: 4.0e12, incoming: [{ amount: 1.25e12, conf: 4, unlock_at: NOW + 720 }], locked: 1.25e12,
                  last_unlock_at: NOW + 720, last_unlock_blocks: 6, age: 30, pool: 0 },
    log: {
      counts_in_window: { WARN: 3, ERROR: 1 },
      recent: [
        { level: "WARN", message: "Failed to connect to rendezvous point", timestamp: iso(NOW - 120), first: iso(NOW - 3000), count: 3,
          detail: "Connection refused (os error 111)" },
        { level: "ERROR", message: "Electrum request timed out", timestamp: iso(NOW - 1500), first: iso(NOW - 1500), count: 1 },
      ],
      last_quote: { timestamp: iso(NOW - 1200), ask_price: "0.0036125 BTC", max_bitcoin_for_monero: "0.12 BTC", unreserved_xmr_balance: "4.0 XMR" },
      electrum_servers: [{ url: "ssl://electrum.example.org:50002", why: "timeout", failures: 6 }],
    },
  };
}

const series = (start, step, n, f) => Array.from({ length: n }, (_, i) => [start + i * step, f(i)]);
function prices(range) {
  const span = range === "7d" ? 7 * 86400 : 86400, step = range === "7d" ? 3600 : 600, n = span / step;
  return { market: series(NOW - span, step, n, i => 0.00354 + Math.sin(i / 9) * 0.00004),
           ask: series(NOW - span, step, n, i => 0.003612 + Math.sin(i / 9) * 0.00004) };
}

// /api/precios: Estado (tarjetas) y Mercado → Precios (tarjetas de BTC, XMR y XMR/BTC, gráficas, conversor y pie).
function precios() {
  const pts = (base, amp) => series(NOW - 7 * 86400, 3600, 168, i => base + Math.sin(i / 11) * amp);
  const xmr = pts(304.6, 6), btc = pts(84250, 900);
  return {
    range: "7d", updated: NOW - 300, charts_at: NOW - 3600, route: "Tor (127.0.0.1:9050)", error: "HTTP 429", next_in: 900,
    since: NOW - 400 * 86400, every: 1200, charts_every: 21600,
    series: { btc, xmr, xmrbtc: xmr.map(([t, v], i) => [t, v / btc[i][1]]) },
    coins: { btc: { price: 84250, ch24: 1.25, ch7: -3.4, high24: 85010, low24: 83120, market_cap: 1.67e12, rank: 1, volume: 3.1e10, ath: 98500, ath_date: NOW - 300 * 86400 },
             xmr: { price: 304.6, ch24: -0.8, ch7: 5.2, high24: 309.1, low24: 298.4, market_cap: 5.6e9, rank: 31, volume: 8.4e7, ath: 517, ath_date: NOW - 2900 * 86400 },
             xmrbtc: { price: 0.0036154, ch24: -2.0, ch7: 8.9, high24: 0.00366, low24: 0.00356 } },
    cards: {
      now: NOW, ask_spread: 0.02,
      floor: { sats: 361250, btc: "0.00361250", base_sats: 355000, base_btc: "0.00355000", below: true },   // el tope mínimo, actuando
      node: { ok: false, expired: false, expires: NOW + 1200, error: "HTTP 503" },   // nodo-cripto caído: aviso en «Tu oferta»
      ref: { label: "Kraken", source: "kraken" },
      offer: { observed_at: NOW - 140, validity: 900, label: "Kraken", every: 300, next_at: NOW + 160, published_at: NOW - 138, fetched_at: NOW - 140 },
      btc: [{ id: "kraken", label: "Kraken", eur: 84250, age: 140 }, { id: "coingecko", label: "CoinGecko", eur: 84190, age: 700, stale: true, stale_after: 600 }],
      xmr: [{ id: "kraken", label: "Kraken", eur: 304.6, btc: 0.003541, eur_direct: true, chosen: true, age: 140 },
            { id: "coingecko", label: "CoinGecko", eur: 305.1, btc: 0.003549, age: 700, stale: true, stale_after: 600, error: "HTTP 429" }],
    },
  };
}

// /api/node: Estado y Nodo (nodo principal de confianza con su latencia, respaldo que no responde, fallos por hora).
function node() {
  const lat = series(NOW - 86400, 300, 288, i => (i % 37 === 5 ? null : 120 + Math.round(Math.sin(i / 7) * 40)));
  return {
    active_url: "http://node.example.org:18089", primary_url: "http://node.example.org:18089", backup_url: "http://backup.example.org:18081",
    pool: false, using_backup: false, trusted: true, can_edit: true,
    primary: { last: { t: NOW - 60, ok: true, ms: 142, synced: true }, h24: { uptime: 99.6, fails: 4, samples: 1440, ms_avg: 131, ms_p95: 240 }, series: lat },
    backup: { last: { t: NOW - 60, ok: false, ms: null }, h24: { uptime: 81.2, fails: 271, samples: 1440 } },
    health_errors: { start: NOW - 24 * 3600, counts: Array.from({ length: 24 }, (_, i) => [0, 2, 1, 0, 0, 3][i % 6]) },
  };
}

// /api/mercado: makers del registro (uno recomendado, uno por Tor, el propio fuera del registro), error del registro con
// la última lista y la tarjeta de comprar con la app de eigenwallet (retiradas activadas, solo libreta y límite diario).
function mercado(lang) {
  const mk = (peer, extra) => ({ peer, addr: `/dns4/${extra.where}/tcp/9939/p2p/${peer}`, via: "directa", price: 0.0036, min: 0.001, max: 0.05,
    markup: 0.5, version: "3.2.1", age_days: 41, recommended: false, mine: false, in_registry: true, ...extra });
  return {
    makers: [mk("12D3KooWMakerOneSyntheticPeerId000000000000000000001", { where: "maker1.example.org:9939", price: 0.00358, markup: -1.1, recommended: true, age_days: 1 }),
             mk("12D3KooWMakerTwoSyntheticPeerId000000000000000000002", { where: "abcdefghij….onion", via: "tor", price: 0.0037, markup: 3.6, max: 0.2, version: null }),
             { peer: PEER, addr: null, via: "tor", where: lang === "en" ? "your atomic_xmr" : "tu atomic_xmr", price: 0.003612, min: 0.0005, max: 0.12, markup: 2.0,
               version: null, age_days: null, recommended: false, mine: true, in_registry: false }],
    market: 0.003541, fetched: NOW - 30, error: "timed out", source: "https://api.unstoppableswap.net/api/list", testnet: false,
    buy: { enabled: true, xmr_address: "4" + "A".repeat(94), btc_balance: "0.01250000", allowlist_only: true, daily_limit_btc: 0.5,
           used_24h_btc: "0.01000000", network: "mainnet", rpc_configured: true },
  };
}

function rendezvous() {
  return {
    nodes: [
      { peer_id: RV1, name: "rv1.example.org", addresses: [`/dns4/rv1.example.org/tcp/443/wss/p2p/${RV1}`, `/onion3/${ONION}:8891/p2p/${RV1}`], disabled: false, check: null, checking: false },
      { peer_id: RV2, name: "rv2.example.org", addresses: [`/dns4/rv2.example.org/tcp/443/wss/p2p/${RV2}`], disabled: true,
        check: { t: NOW - 1800, ok: true, back: NOW - 1800, results: [{ address: `/dns4/rv2.example.org/tcp/443/wss/p2p/${RV2}`, ok: true, detail: "ok" }] }, checking: false },
    ],
    pause: { fresh: false },
  };
}

// Configuración → Panel (/api/ajustes y /api/gpu): pasa por las ramas con avisos (retiradas bloqueadas, certificado que
// no vale para una IP, autoridad que no puede firmar para ella, equipo fuera de PANEL_ALLOW, panel sin HTTPS, minado con
// CPU teniendo GPU…). /api/ajustes lleva además login y lang, que usan las demás páginas.
function ajustes(lang) {
  return {
    logo: "intercambio", logos: ["atomo", "intercambio", "hexagono", "monero", "ninguno"].map(id => ({ id, svg: "" })),
    login: true, lang, xmr_sync: true, withdraw_btc: true, withdraw_xmr: false, withdraw_locked: true,
    has_panel_password: true, has_rpc_password: true, auth_file: "/home/asb/rpc-auth", sessions: 2,
    rotation: { state: "idle" },
    backup: { parts: { asb: 48 * 1048576, panel: 3 * 1048576, wallets: 420 * 1024, simplex: 12 * 1048576 }, total: 64 * 1048576, simplex: true },
    tls: {
      port: 8443, active: false, can_sign: true, days_left: 21,
      cert: { ips: ["127.0.0.1", "192.168.1.40"], dns: ["localhost", "asb.lan"], not_after: NOW + 21 * 86400 },
      ca: { nets: ["127.0.0.0/8", "192.168.0.0/16"], dns: ["localhost", "asb.lan"], fingerprint: "AB:CD:EF:01:23:45:67:89" },
      machine_ips: ["192.168.1.40", "10.8.0.2"], uncovered: ["10.8.0.2"], outside_allow: ["10.8.0.2"],
    },
    web: {
      settings: { enabled: true, name: "Night owl maker", about: "Fast swaps, Tor only.", show_price: true, show_limits: true,
                  show_version: false, show_swaps: true, contact: true },
      uptime: { total_s: 41 * 86400 + 5 * 3600, since: NOW - 60 * 86400, pct_30d: 97.4 },
      messages: [{ t: NOW - 7200, message: "Hello, are you online tonight?", contact: "simplex:/contact#abc" }],
      port: 8099, forward_env: "ASB_ONION_HTTP_FORWARD=127.0.0.1:8099", forward: "off", managed: false, onion: ONION,
    },
    explorers: {
      btc: { root: "https://mempool.space", tx: "tx", address: "address", custom: false },
      xmr: { root: "http://192.168.1.20:8081", tx: "tx", custom: true },
    },
    cripto: panelCripto(), swaps: 0, pending_restart: true,
  };
}

// Configuración → Panel → Backups → Copia en NAS (/api/nas): configurada por SFTP con huella, la última automática fallida
// (texto del servidor en el idioma de la prueba), una buena antes, copia en marcha subiendo, lista con una de otro equipo
// y sin el cliente SMB (aviso con el botón de instalar).
function nas(lang) {
  const en = lang === "en";
  const ok = { t: NOW - 26 * 3600, auto: true, ok: true, name: "atomicmarket-backup-asb-20261219-033000.tar.bz2.enc", size: 48 * 1048576,
               files: 812, deleted: 1, clean_error: null, duration: 41.2 };
  const bad = { t: NOW - 3 * 3600, auto: true, ok: false, code: "no_responde", duration: 20.1,
                error: en ? "The NAS does not respond: check the IP, that it is on and that this machine can reach it." : "El NAS no responde: comprueba la IP, que esté encendido y que este equipo llegue a él." };
  return {
    settings: { protocol: "sftp", host: "192.168.1.60", port: null, user: "atomic", share: "", dir: "/srv/dev-disk-by-uuid-1234/backups/atomic", auto: true,
                mode: "interval", every_hours: 12, at: "03:30", keep: 14, hostkey: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIK4H7bs4NnRzEw38" },
    has_password: true, has_backup_password: true, configured: true, target: "sftp://atomic@192.168.1.60:22/srv/dev-disk-by-uuid-1234/backups/atomic",
    fingerprint: "SHA256:DGMH2pltx3xZ0Tbtt7PRd1YsxFRpYDCrzixeoCqenI8", last: bad, history: [bad, ok],
    remote: { t: NOW - 600, free: 812 * 1e9, files: [
      { name: ok.name, size: ok.size, t: NOW - 26 * 3600, own: true, encrypted: true },
      { name: "atomicmarket-backup-otro-20261218-033000.tar.bz2.enc", size: 45 * 1048576, t: NOW - 50 * 3600, own: false, encrypted: true }] },
    next_run: NOW + 3600, progress: { phase: "upload", done: 20 * 1048576, total: 49 * 1048576, started: NOW - 30, auto: false },
    tag: "asb", pattern: "atomicmarket-backup-asb-AAAAMMDD-HHMMSS.tar.bz2.enc",
    clients: { smb: true, sftp: false, package: true, docker: false, job: null, can_request: true }, pw_min: 12,
  };
}

function gpu() {
  return { linked: true, local: false, engine_env: "auto", host: "192.168.1.50", port: 9555, fingerprint: "ab12cd34ef56ab78",
           ok: true, gpu: "NVIDIA GeForce RTX 3060", ready: true, jobs: 1, version: "1.2.0", worker_error: null,
           job: { kind: "onion", text: "atomic", engine: "cpu", gpu: null, started: NOW - 600, gpu_error: "connection timed out" } };
}

// Configuración (/config y sus pestañas): config.toml con todas las secciones, valores por defecto del atomic_xmr
// (etiqueta «por defecto»), listas, porcentajes, la propina sin dirección, cambios pendientes de reinicio y copias.
const CFG_RV = `/dns4/rv1.example.org/tcp/443/wss/p2p/${RV1}`;
function configData() {
  const config = {
    data: { dir: "/var/lib/atomic-market/asb" },
    network: { listen: ["/ip4/0.0.0.0/tcp/9939", "/ip6/::/tcp/9939"], rendezvous_point: [CFG_RV, `/onion3/${ONION}:8888/p2p/${RV2}`], external_addresses: [] },
    bitcoin: { electrum_rpc_urls: ["ssl://electrum.example.org:50002", "tcp://electrum2.example.org:50001"], target_block: 1, network: "Mainnet", finality_confirmations: 1 },
    monero: { daemon_url: "http://node.example.org:18089", network: "Mainnet", finality_confirmations: 10, trusted_daemon: false },
    tor: { register_hidden_service: true, hidden_service_num_intro_points: 5 },
    maker: { min_buy_btc: 0.0005, max_buy_btc: 0.12, ask_spread: 0.02, developer_tip: 0.01, btc_swap_fee_rate_multiplier: 1, btc_redeem_base_fee_multiplier: "1.00",
             api_key: "*** oculto ***", refund_policy: { anti_spam_deposit_ratio: 0.01 } },
  };
  const effective = JSON.parse(JSON.stringify(config));
  Object.assign(effective.tor, { max_concurrent_rend_requests: 100, wormhole_enabled: false });
  Object.assign(effective.maker, { developer_tip_address: null, min_ask_price_btc_per_xmr: null, btc_swap_fee_rate_floor_sat_per_vb: 3, price_ticker_validity_duration_secs: 3600,
                                   external_bitcoin_redeem_address: null, hermes_enabled: false });
  effective.network.prometheus_port = null;
  const editable = {
    "network.listen": ["maddrs", null, null], "network.rendezvous_point": ["maddrs", null, null], "network.external_addresses": ["maddrs", null, null],
    "network.prometheus_port": ["int", 1, 65535], "bitcoin.electrum_rpc_urls": ["urls", null, null], "bitcoin.target_block": ["int", 1, 1008],
    "bitcoin.finality_confirmations": ["int", 1, 100], "monero.daemon_url": ["nodeurl", null, null], "monero.finality_confirmations": ["int", 1, 1000],
    "monero.trusted_daemon": ["bool", null, null], "tor.register_hidden_service": ["bool", null, null], "tor.hidden_service_num_intro_points": ["int", 1, 20],
    "tor.max_concurrent_rend_requests": ["int", 1, 10000], "tor.wormhole_enabled": ["bool", null, null],
    "maker.min_buy_btc": ["float", 0.0001, 100], "maker.max_buy_btc": ["float", 0.0001, 100], "maker.ask_spread": ["float", -0.5, 1], "maker.min_ask_price_btc_per_xmr": ["float", 0.0001, 0.99],
    "maker.developer_tip": ["float", 0, 0.2], "maker.developer_tip_address": ["xmraddr", null, null], "maker.btc_swap_fee_rate_multiplier": ["float", 1, 3],
    "maker.btc_swap_fee_rate_floor_sat_per_vb": ["float", 1, 3], "maker.btc_redeem_base_fee_multiplier": ["decstr", 1, 10],
    "maker.price_ticker_validity_duration_secs": ["int", 10, 86400], "maker.external_bitcoin_redeem_address": ["btcaddr", null, null],
    "maker.hermes_enabled": ["bool", null, null], "maker.api_key": ["secret", null, null], "maker.refund_policy.anti_spam_deposit_ratio": ["float", 0, 0.2],
  };
  return {
    file: "/var/lib/atomic-market/asb/config.toml", modified: "2026-12-18 10:15:00", config, effective, editable,
    readonly: ["bitcoin.network", "data.dir", "monero.network"], pending_restart: true, can_edit: true,
    exec_start: "/opt/atomic-market/bin/atomic_xmr --config /var/lib/atomic-market/asb/config.toml start",
    market: { average_ask: "0.003541 BTC", ask_price: "0.003612 BTC", timestamp: iso(NOW - 600) },
    developer_tip_default: { network: "mainnet", address: "4" + "B".repeat(94) },
    external_redeem: { result: { address: null } },
    config_backups: [{ name: "config-20261218-101500.toml", size: 2150, date: "2026-12-18 10:15:00" },
                     { name: "config-20261201-090000.toml", size: 2088, date: "2026-12-01 09:00:00" }],
  };
}
// /api/config/raw: la página lo pide (POST «load») al abrir la pestaña «Editar config.toml».
function configRaw() {
  return { text: "[maker]\nmin_buy_btc = 0.0005\nask_spread = 0.02\n", sha: "0".repeat(64), file: "/var/lib/atomic-market/asb/config.toml",
           modified: "2026-12-18 10:15:00", readonly: ["bitcoin.network", "data.dir", "monero.network"], pending_restart: true };
}

// Updates: una actualización a medias con el status.json que escribe deploy/update.py (en español, también el del
// actualizador instalado): la página lo enseña en el idioma elegido. Las notas de la versión son de GitHub (no se traducen).
function updates() {
  return { origin: "", installed: "v1.0.76", latest: { tag: "v1.0.77", ready: true, notes: "## Cambios\n- **Avisos** en inglés\n- Corrección del `status.json`" },
    update_available: true, native: true, docker: false, can_update: false, checked: NOW - 300,
    job: { tag: "v1.0.77", phase: "applying", step: "probe", percent: 90, since: NOW - 95, t: NOW - 2,
           message: "Comprobando que el panel y atomic_xmr responden… (7 s)" } };
}

// Swaps BTC → XMR (/api/compra): una compra en marcha, makers encontrados (uno sin contestar), saldo, depósitos,
// transferencias y órdenes anteriores. Los estados y la línea de tiempo de cada swap los da Python (pasos.bob).
const MK1 = "12D3KooWMakerOneSyntheticPeerId000000000000000000001", MK2 = "12D3KooWMakerTwoSyntheticPeerId000000000000000000002";
function compra(py) {
  const dep = "bc1qdepositsyntheticaddressfortests000000000";
  return {
    available: true, network: "mainnet", bin: "/opt/atomic-market/bin/atomic_btc", data_dir: "/var/lib/atomic-market/panel/compra-xmr/datos",
    deposit: dep, deposit_at: NOW - 86400, balance: 1250000, balance_total: 1300000, balance_at: NOW - 400,
    addresses: [{ address: dep, index: 0, balance_sat: 1250000, used: true }, { address: "bc1qsecondsyntheticaddress0000000000000000000", index: 1, used: false }],
    addr_at: NOW - 500, asb_off: null, mine: PEER, market: 0.003541,
    sellers: [{ peer_id: MK1, multiaddr: `/dns4/maker1.example.org/tcp/9939/p2p/${MK1}`, price: 356000, min: 50000, max: 9000000, version: "3.2.1",
                via: "direct", where: "maker1.example.org", age_days: 41, recommended: true },
              { peer_id: MK2, multiaddr: `/onion3/${ONION}:9939/p2p/${MK2}`, price: 361000, min: 100000, max: 4000000, via: "tor", where: ".onion",
                stale: true, last_seen: NOW - 1500, age_days: 3 }],
    sellers_at: NOW - 60,
    watch: { running: true, since: NOW - 700, updated: NOW - 40, count: 2, log: [],
             rendezvous: [{ addr: `/dns4/rv1.example.org/tcp/443/wss/p2p/${RV1}`, addrs: [`/dns4/rv1.example.org/tcp/443/wss/p2p/${RV1}`, `/onion3/${ONION}:8891/p2p/${RV1}`],
                            state: "connected", makers: 2, last_discover: NOW - 90 },
                          { addr: `/dns4/rv2.example.org/tcp/443/wss/p2p/${RV2}`, state: "discover_failed", error: "timeout", makers: null }] },
    job: null,
    last: { kind: "compra", title: "Comprar XMR", started: NOW - 7200, ended: NOW - 5400, code: 0, ok: true, swap_id: "c0ffee00-0000-4000-8000-00000000c001",
            log: [{ t: NOW - 7100, level: "INFO", msg: "Swap setup completed" }, { t: NOW - 5500, level: "WARN", msg: "Bitcoin fee estimate is high" }] },
    order: null, xmr_address: "4" + "C".repeat(94), electrum: true, withdraw: true,
    xmr: { address: "4" + "C".repeat(94), balance: 5.25e12, unlocked: 4.0e12 },
    settings: { auto_resume: true, margin_pct: 0.5, rendezvous: [`/dns4/rv1.example.org/tcp/443/wss/p2p/${RV1}`, `/onion3/${ONION}:8888/p2p/${RV1}`], rendezvous_default: true,
                electrum: [], monero: ["http://lan.example.org:18081", `http://${ONION}.onion:18081`], monero_login: [`http://${ONION}.onion:18081`], only_onion_rendezvous: false, only_onion_makers: true, tor_all: true },
    sellers_hidden: 3, nodes_problem: null,
    rules: { enabled: true, allowlist_only: false, daily_limit_btc: 0.5, used_24h_btc: "0.01", book: ["bc1qbooksyntheticaddress000000000000000000000"] },
    sources: [{ key: "btc:hot", label: "Hot wallet", address: "bc1qhotsyntheticaddress00000000000000000000", balance: 2000000, available: 1900000, can_send: true },
              { key: "btc:cold", label: "Cold wallet", address: "bc1qcoldsyntheticaddress0000000000000000000", can_send: false }],
    transfers: [{ t: NOW - 86000, dir: "entra", kind: "btc", from: "btc:hot", sats: 1250000, ok: true, txid: "ab".repeat(32) }],
    history: [{ kind: "compra", title: "Comprar XMR", started: NOW - 7200, ended: NOW - 5400, ok: true, swap_id: "c0ffee00-0000-4000-8000-00000000c001", peer_id: MK1, max_price: 358000 },
              { kind: "retirar", title: "Retirar BTC", started: NOW - 3 * 86400, ended: NOW - 3 * 86400 + 60, ok: false, sats: 20000, address: "bc1qbooksyntheticaddress000000000000000000000",
                error: "Insufficient funds" }],
    nodes: { electrum: ["ssl://electrum.example.org:50002", `tcp://${ONION}.onion:50001`], monero: "http://node.example.org:18089", monero_from: "asb", monero_why_not: null },
    monero_node: "http://node.example.org:18089", monero_login: false,
    swaps: py.compra_swaps || [],
  };
}

// Identidad (/identidad, todas sus pestañas): un minado en marcha que sigue con la CPU porque la GPU remota falló, un
// grupo en marcha y otro incompleto ya aplicado (con un tipo fallido, otro cancelado y un resultado borrado), resultados
// de los cuatro tipos (uno importado y uno con error al guardar), carteras Monero con y sin archivos (creándose, con
// error, revisar altura, la original) sin monero-wallet-cli mientras se instala, BTC externa, la rotación activada
// esperando y copias (una de «antes de restaurar»). Los textos del servidor salen de Python en el idioma de la prueba.
function identity(py) {
  const t = py.identidad || {};
  const [P1, P2, P3] = ["12D3KooWAaaaSyntheticRotationPeer" + "1".repeat(19), "12D3KooWBbbbSyntheticRotationPeer" + "2".repeat(19),
    "12D3KooWCcccSyntheticRotationPeer" + "3".repeat(19)];
  const XA = "4AXMR" + "9".repeat(90), XB = "48" + "7".repeat(93), XC = "4B" + "6".repeat(93), XD = "4A" + "5".repeat(93);
  const BA = "bc1qm0ner0syntheticaddress00000000000000", BB = "bc1qxmrsyntheticaddress000000000000000000";
  const ONION2 = "xmr" + "q".repeat(52) + "d";
  const job = { id: "j1", kind: "onion", text: "atomic", pos: "start", icase: false, started: NOW - 600, tries: 1.2e9, rate: 2.1e6,
    elapsed: 600, status: "running", engine: "cpu", gpu_error: t.gpu_error, expected: 1.1e9 };
  return {
    job, procs: 8, gpu: t.gpu, peer_id: P2, onion: ONION, peer_blockers: t.blockers || [],
    results: [
      { id: "r1", kind: "peer", value: P1, text: "Aaaa", pos: "start", icase: true, found: NOW - 86400, tries: 4.1e7, seconds: 1500, engine: "cpu" },
      { id: "r2", kind: "onion", value: ONION2.slice(0, -6), text: "xmr", pos: "start", found: NOW - 7200, tries: 32768, seconds: 3, engine: "gpu" },
      { id: "r3", kind: "xmr", value: XA, text: "AXMR", pos: "start", icase: true, found: NOW - 5000, tries: 9e6, seconds: 700, engine: "cpu", wallet: "w-xmr-a" },
      { id: "r4", kind: "btc", value: BA, text: "m0ner0", pos: "start", found: NOW - 4000, tries: 1e9, seconds: 360, engine: "gpu", wallet_error: t.wallet_error },
      { id: "r5", kind: "peer", value: P3, text: "", label: "anterior", pos: "", found: NOW - 3000, tries: 0, seconds: 0, engine: "importado" },
    ],
    groups: [
      { id: "g1", word: "atomic", created: NOW - 900, status: "running", applied: null, items: [
        { kind: "btc", text: "at0mlc", pos: "start", status: "found", value: BB, result_id: "r9", seconds: 30 },
        { kind: "onion", text: "atomic", pos: "start", status: "running", job_id: "j1", seconds: 520 },
        { kind: "peer", text: "atomic", pos: "start", status: "pending", seconds: 4000 }] },
      { id: "g2", word: "monero", created: NOW - 3 * 86400, status: "partial", applied: NOW - 2 * 86400, items: [
        { kind: "onion", text: "monero", pos: "start", status: "found", value: ONION2.slice(0, -6), result_id: "gone", seconds: 400 },
        { kind: "xmr", text: "Monero", pos: "middle", status: "failed", error: t.item_error, seconds: 90000 },
        { kind: "peer", text: "monero", pos: "start", status: "cancelled", seconds: 3000 }] },
    ],
    wallets: {
      dir: "/home/asb/wallets", btc_external: BA, xmr_active: "w-xmr-a", monero_cli: false,
      monero_cli_setup: { found: false, auto: true, docker: false, job: { phase: "running", message: t.mcli_message } },
      xmr: [
        { id: "w-xmr-a", kind: "xmr", label: "AXMR", address: XA, mined: true, active: true, files: true, height_ok: false, restore_height: 3818000 },
        { id: "w-xmr-orig", kind: "xmr", label: t.original, address: XB, mined: false, original: true, active: false, files: true },
        { id: "w-xmr-c", kind: "xmr", label: "B66", address: XC, mined: true, active: false, files: false, files_pending: true, height_ok: true },
        { id: "w-xmr-d", kind: "xmr", label: "A55", address: XD, mined: true, active: false, files: false, files_error: t.files_error, height_ok: true },
      ],
      btc: [
        { id: "w-btc-a", kind: "btc", label: "m0ner0", address: BA, mined: true, active: true },
        { id: "w-btc-b", kind: "btc", label: "xmr", address: BB, mined: true, active: false },
      ],
    },
    rotation: { enabled: true, minutes: 30, min: 10, max: 1440, last: { t: NOW - 7200, from: P1, to: P2 }, fail: null, since: NOW - 600,
      status: t.rotation_status || null, checked: NOW - 20,
      items: [{ peer: P1, tag: "Aaaa", label: "", checked: true, current: false, key: true },
              { peer: P2, tag: "", label: "", checked: true, current: true, key: false },
              { peer: P3, tag: "", label: t.anterior, checked: false, current: false, key: true }] },
    backups: [
      { name: "identidad-20261218-101500-peer-ab12", kind: "peer", fecha: NOW - 86400, anterior: P1, nuevo: P2 },
      { name: "identidad-20261217-091000-onion-cd34", kind: "onion", fecha: NOW - 2 * 86400, anterior: "(antes de restaurar identidad-20261216-080000-onion-ef56)", nuevo: ONION },
    ],
  };
}
// Wallets (/wallets): saldos de las dos carteras con XMR bloqueado y entrando, BTC con dirección de cobro externa y dato
// antiguo, la tabla de todas las carteras (sincronizando, con error, sin clave), retiradas activadas con libreta,
// límites e historial (también una fallida), movimientos y exportar. Los nombres y notas que pone el servidor salen del
// diccionario de ese idioma (como wallets_web / export_list del panel).
const WSYN = { btc: "bc1qwalletsyntheticaddressfortests000000000", ext: "bc1qsyntheticaddressfortestsonly0000000000",
               xmr: "4" + "D".repeat(94), xmr2: "8" + "E".repeat(94), book: "bc1qbooksyntheticaddress000000000000000000000" };
function srvText(lang, key, params) {
  const pick = (l) => key.split(".").reduce((o, k) => (o || {})[k], JSON.parse(require("node:fs").readFileSync(
    require("node:path").join(__dirname, "../../panel/i18n", l + ".json"), "utf8")));
  return String(pick(lang) ?? pick("es")).replace(/\{(\w+)\}/g, (m, k) => (params && k in params ? params[k] : m));
}
function wallets(lang) {
  const s = (k, p) => srvText(lang, "wallets.srv." + k, p);
  return {
    rpc_configured: true,
    rpc: { monero_address: { result: { address: WSYN.xmr } }, monero_balance: { result: { balance: 5.25e12 } },
           bitcoin_balance: { result: { balance: 125000 } }, get_external_bitcoin_redeem_address: { result: { address: WSYN.ext } } },
    btc_redeem: { address: WSYN.ext, confirmed: 2450000, unconfirmed: -15000, ok_at: NOW - 400, error: "timeout" },
    xmr_log: { refresh: { timestamp: iso(NOW - 600), total: "5.25", unlocked: "4.0" }, sync: { wallet_height: 3456780, node_height: 3456790 } },
    btc_db: { txs: [{ time: iso(NOW - 86400), received_sats: 150000, block_height: 870001, txid: "cd".repeat(32) },
                    { time: iso(NOW - 600), received_sats: 2000, block_height: null, txid: "ef".repeat(32) }],
              addresses_used: 4, synced_height: 870100 },
    paths: { btc_dir: "/var/lib/atomic-market/asb/data/wallet", btc_db: { path: "/var/lib/atomic-market/asb/data/wallet/db.sqlite", exists: true, size: 204800, modified: "2026-12-18 10:00" },
             xmr_dir: "/var/lib/atomic-market/asb/monero/wallets", xmr_wallet: { path: "/var/lib/atomic-market/asb/monero/wallets/asb-wallet", exists: true, size: 900 },
             xmr_keys: { path: "/var/lib/atomic-market/asb/monero/wallets/asb-wallet.keys", exists: false },
             seed: { path: "/var/lib/atomic-market/asb/data/seed.pem", exists: true, size: 300, modified: "2026-01-02 03:04" } },
    unreserved_xmr: "4.0 XMR",
    withdraw: { enabled: true, enabled_xmr: true, network: "mainnet", network_xmr: "mainnet", allowlist_only: false,
                daily_limit_btc: 0.5, used_24h_btc: "0.01000000", daily_limit_xmr: 10, used_24h_xmr: "1",
                addresses: [{ kind: "btc", address: WSYN.book, label: "Cold BTC", added: NOW - 9 * 86400 },
                            { kind: "xmr", address: WSYN.xmr2, label: "Cake", added: NOW - 3 * 86400 }],
                history: [{ t: NOW - 3600, kind: "btc", ok: true, sats: 50000, address: WSYN.book, label: "Cold BTC", txid: "aa".repeat(32) },
                          { t: NOW - 7200, kind: "xmr_split", ok: true, atomic: 2e12, outputs: 4, address: WSYN.xmr, txid: "bb".repeat(32) },
                          { t: NOW - 9000, kind: "xmr", ok: true, atomic: null, address: WSYN.xmr2, txid: "cc".repeat(32) },
                          { t: NOW - 86400, kind: "btc", ok: false, sats: null, address: WSYN.book, error: "Insufficient funds" }],
                min_btc: "0.00001000", xmr_sync: { running: true, msg: "", round: NOW - 300 }, xmr_sync_on: true, xmr_rpc: true, xmr_node: true,
                electrum: "ssl://electrum.example.org:50002", monero_cli_setup: { found: true } },
    all: [
      { key: "btc:asb", kind: "btc", label: s("wallet_interna"), address: null, balance: 125000, available: 125000, source: "asb", tags: [], can_send: true },
      { key: "btc:m1", kind: "btc", label: "vanity1", address: WSYN.btc, balance: 52000, available: 50000, pending: 2000, at: NOW - 120,
        source: "electrum", tags: [s("tag_cobro")], can_send: true },
      { key: "btc:m2", kind: "btc", label: "vanity2", address: WSYN.ext, balance: null, available: null, at: NOW - 60, error: "Connection refused",
        source: "electrum", tags: [], can_send: false, why_not: s("sin_clave") },
      { key: "xmr:asb", kind: "xmr", label: s("wallet_asb_de", { nombre: "principal" }), address: WSYN.xmr, balance: 5.25e12, available: 4.0e12,
        locked: 1.0e12, incoming: 2, pending: 0.25e12, at: NOW - 90, source: "asb", tags: [s("tag_en_uso")], can_send: true },
      { key: "xmr:x2", kind: "xmr", label: "Monero 2", address: WSYN.xmr2, syncing: true, source: "sync", tags: [], can_send: true },
      { key: "xmr:x3", kind: "xmr", label: "Monero 3", address: "4" + "F".repeat(94), at: null, source: "sync", tags: [], can_send: true },
    ],
    xmr_detail: { unlocked: 4.0e12, incoming: [{ amount: 0.5e12, conf: 4, unlock_at: NOW + 720 }, { amount: 0.5e12, conf: null }], locked: 1.0e12,
                  last_unlock_at: NOW + 720, last_unlock_blocks: 6, pool: 0.25e12, asb_missing: 0.1e12, asb_stuck: null },
  };
}
function movimientos(qs, lang) {
  const w = qs.get("wallet") || "";
  if (w === "xmr:x3") return { txs: [], balances: [], note: srvText(lang, "wallets.srv.sin_direccion") };
  const xmr = w.startsWith("xmr:");
  const many = Array.from({ length: 26 }, (_, i) => ({ txid: (i % 10 + "a").repeat(32), direction: i % 2 ? "out" : "in", amount: xmr ? 1e11 : 10000,
    fee: i % 2 ? (xmr ? 3e7 : 300) : null, time: NOW - (i + 3) * 86400, status: i === 5 ? "failed" : "ok", unlocked: true, conf: 20 }));
  return { wallet: w, kind: xmr ? "xmr" : "btc",
    txs: [{ txid: "11".repeat(32), direction: "in", amount: xmr ? 0.25e12 : 2000, first_seen: NOW - 60, mempool: xmr, status: xmr ? "ok" : "pool" },
          { txid: "22".repeat(32), direction: "in", amount: xmr ? 0.5e12 : 9000, time: NOW - 480, conf: 4, blocks_left: 6, unlock_at: NOW + 720, status: "pending" },
          ...many],
    balances: [{ at: NOW - 40 * 86400, balance: xmr ? 3e12 : 40000 }, { at: NOW - 86400, balance: xmr ? 5e12 : 50000 }],
    btc_at: xmr ? null : NOW - 300, btc_error: xmr ? null : "timeout",
    explorers: { btc: { root: "https://mempool.space", tx: "tx" }, xmr: { root: "https://xmrchain.net", tx: "tx" } } };
}
function walletsExport(lang) {
  const s = (k, p) => srvText(lang, "wallets.srv." + k, p);
  return { xmr: [{ id: "asb", label: s("wallet_asb"), address: WSYN.xmr, active: true, restore_height: 3200000, source: "archivos",
                   height_source: "wallet", height_note: s("exp.nota_wallet"), wallet_height: 3200000, height_zero: false },
                 { id: "x2", label: "Monero 2", address: WSYN.xmr2, active: false, restore_height: 3100000, source: "claves",
                   height_source: "aprox", height_note: s("exp.nota_aprox"), wallet_height: 0, height_zero: true }],
           btc: [{ id: "atomic_xmr", label: s("exp.label_atomic_xmr"), kind: s("exp.kind_bip84"), birth: NOW - 200 * 86400, included: true, active: true },
                 { id: "m1", label: s("exp.label_minada", { nombre: "vanity1" }), address: WSYN.btc, kind: s("exp.kind_wpkh"), birth: NOW - 30 * 86400, included: true },
                 { id: "externa", label: s("exp.label_externa"), address: WSYN.ext, included: false, note: s("exp.externa_nota") }],
           btc_network: "mainnet", wallet_name: "atomic-market", pass_min: 8 };
}

// Swaps y estadísticas: los genera Python (pasos, swap_stats) en el idioma de la prueba; ver i18n_api_py.py.
const PY = {};
function setPython(lang, data) { PY[lang] = data; }

function api(pathname, qs, method, lang) {
  if (pathname === "/api/config/raw") return configRaw();
  const py = PY[lang] || {};
  const red = py.red || {};
  if (pathname === "/api/red/externo") return red.red_externo;   // Red → Información / Nym: «Comprobar IP» (POST)
  if (method && method !== "GET") return { ok: true };
  switch (pathname) {
    case "/api/status": return status();
    case "/api/prices": return prices(qs.get("range") || "24h");
    case "/api/precios": return precios();
    case "/api/node": return node();
    case "/api/mercado": return mercado(lang);
    case "/api/precio-fuentes": return py.precio_fuentes;
    case "/api/rendezvous": return rendezvous();
    case "/api/config": return configData();
    case "/api/onion-autoprueba": return status().rpc.methods.onion_service_status.result.selftest;
    case "/api/ajustes": return ajustes(lang);
    case "/api/gpu": return gpu();
    case "/api/nas": return nas(lang);
    case "/api/updates": return updates();
    case "/api/swaps/activos": return { maker: 1, compra: 0, total: 1 };
    case "/api/identity": return identity(py);
    case "/api/identity/estimate": return { error: (py.identidad || {}).pattern_error, rate: 2.1e6 };
    case "/api/monero-cli": return identity(py).wallets.monero_cli_setup;
    case "/api/avisos/feed": return qs.get("full") === "1" && py.feed ? py.feed : { now: NOW, last_id: 3, unread: 1, items: [], sound: { on: false } };
    case "/api/avisos": return py.avisos;
    case "/api/avisos/panel": return py.avisos_panel;
    case "/api/logs": return py.logs;
    case "/api/compra": return compra(py);
    case "/api/swaps": return py.swaps;
    case "/api/wallets": return wallets(lang);
    case "/api/movimientos": return movimientos(qs, lang);
    case "/api/wallets/export": return walletsExport(lang);
    case "/api/swaps/estadisticas": return py.stats && (py.stats[qs.get("p")] || py.stats.default);
    case "/api/contabilidad": return py.conta && (py.conta[qs.get("p")] || py.conta.default);
    // Red (/red): todo hecho por el panel (Python) en el idioma de la prueba; ver red() en i18n_api_py.py.
    case "/api/conexiones": return red.conexiones;
    case "/api/logs/conexiones": return red.logs_conexiones;
    case "/api/web-visitas": return red.web_visitas;
    case "/api/red/info": return red.red_info;
    case "/api/red/test": return red.red_test;
    case "/api/red/nym": return red.nym;
    case "/api/red/nym/gateways": return red.nym_gateways;
    case "/api/red/nym/account": return red.nym_account;
    default: return undefined;
  }
}

const SWAP_OPEN = "a1b2c3d4-0000-4000-8000-000000000001";
module.exports = { api, setPython, SWAP_OPEN, NOW, WSYN };
