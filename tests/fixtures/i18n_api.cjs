// API sintética para tests/test_i18n_paginas.cjs (páginas traducidas en un navegador). Datos inventados que
// pasan por muchas ramas de cada página: avisos en amarillo, un rendezvous en pausa y otro desactivado, log con
// repeticiones, XMR en parte bloqueado, swaps en curso y terminados de cada tipo, estadísticas con datos.
// Los textos que genera el servidor (pasos, avisos del backend) no salen de aquí: /api/swaps y /api/swaps/estadisticas
// los pide la prueba a Python (tests/fixtures/i18n_api_py.py) en el idioma que toque.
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

function precios() {
  return {
    coins: { btc: { price: 84250 }, xmr: { price: 304.6 } },
    cards: {
      now: NOW, ask_spread: 0.02,
      ref: { label: "Kraken", source: "kraken" },
      offer: { observed_at: NOW - 140, validity: 900, label: "Kraken", every: 300, next_at: NOW + 160, published_at: NOW - 138, fetched_at: NOW - 140 },
      btc: [{ id: "kraken", label: "Kraken", eur: 84250, age: 140 }, { id: "coingecko", label: "CoinGecko", eur: 84190, age: 700, stale: true, stale_after: 600 }],
      xmr: [{ id: "kraken", label: "Kraken", eur: 304.6, btc: 0.003541, eur_direct: true, chosen: true, age: 140 },
            { id: "coingecko", label: "CoinGecko", eur: 305.1, btc: 0.003549, age: 700, stale: true, stale_after: 600, error: "HTTP 429" }],
    },
  };
}

function node() {
  return { primary: { last: { t: NOW - 60, ok: true, ms: 142, synced: true }, h24: { uptime: 99.6 } }, health_errors: { counts: [0, 2, 1] }, pool: false, using_backup: false };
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
  };
}

function gpu() {
  return { linked: true, local: false, engine_env: "auto", host: "192.168.1.50", port: 9555, fingerprint: "ab12cd34ef56ab78",
           ok: true, gpu: "NVIDIA GeForce RTX 3060", ready: true, jobs: 1, version: "1.2.0", worker_error: null,
           job: { kind: "onion", text: "atomic", engine: "cpu", gpu: null, started: NOW - 600, gpu_error: "connection timed out" } };
}

// Swaps y estadísticas: los genera Python (pasos, swap_stats) en el idioma de la prueba; ver i18n_api_py.py.
const PY = {};
function setPython(lang, data) { PY[lang] = data; }

function api(pathname, qs, method, lang) {
  if (method && method !== "GET") return { ok: true };
  const py = PY[lang] || {};
  switch (pathname) {
    case "/api/status": return status();
    case "/api/prices": return prices(qs.get("range") || "24h");
    case "/api/precios": return precios();
    case "/api/node": return node();
    case "/api/rendezvous": return rendezvous();
    case "/api/onion-autoprueba": return status().rpc.methods.onion_service_status.result.selftest;
    case "/api/ajustes": return ajustes(lang);
    case "/api/gpu": return gpu();
    case "/api/updates": return { update_available: false };
    case "/api/swaps/activos": return { maker: 1, compra: 0, total: 1 };
    case "/api/avisos/feed": return { now: NOW, last_id: 3, unread: 1, items: [], sound: { on: false } };
    case "/api/swaps": return py.swaps;
    case "/api/swaps/estadisticas": return py.stats && (py.stats[qs.get("p")] || py.stats.default);
    default: return undefined;
  }
}

const SWAP_OPEN = "a1b2c3d4-0000-4000-8000-000000000001";
module.exports = { api, setPython, SWAP_OPEN, NOW };
