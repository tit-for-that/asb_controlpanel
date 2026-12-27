// Lo que devuelven el panel (ajustes → cripto) y el asistente (/cripto) con el JSON de ejemplo, calculado por
// panel/criptonodo.py y deploy/firstboot.py de verdad (sin red: el JSON sale del archivo).
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const PY = `
import json, sys, types
try:
    import tomlkit
except ImportError:
    m = types.ModuleType("tomlkit"); m.exceptions = types.SimpleNamespace(TOMLKitError=Exception); sys.modules["tomlkit"] = m
root, what, lang, patch = sys.argv[1:]
sys.path[:0] = [root + "/deploy"]
import firstboot as FB
doc = json.load(open(root + "/tests/fixtures/cripto_nodos.json"))
for k, v in json.loads(patch).items():
    *p, last = k.split("."); cur = doc
    for x in p: cur = cur[x]
    cur[last] = v
if what == "setup":
    FB.CN.fetch = lambda url: doc
    print(json.dumps(FB.read_cripto("192.168.10.11", lang)[0]))
else:
    print(json.dumps(FB.CN.view(doc, {"btc": "mainnet", "xmr": "mainnet"})))
`;
const run = (...a) => JSON.parse(execFileSync("python3", ["-I", "-c", PY, path.join(__dirname, "../.."), ...a]));
const setupReply = (lang, patch = {}) => run("setup", lang, JSON.stringify(patch));
function panelCripto(patch = {}) {
  const v = run("panel", "es", JSON.stringify(patch));
  return { ...v, url: "192.168.10.11", t: 1798264235, id: "id-1", applied: false, using: null,
    price: { ok: true, sats: 660000, btc: "0.00660000", eur: { btc: 84250.5, xmr: 304.6 }, from: "Kraken", age: 120, error: null }, config: [
    { key: "bitcoin.electrum_rpc_urls", old: ["ssl://respaldo.example:50002"], new: ["tcp://192.168.10.11:50001", "ssl://respaldo.example:50002"], ok: true },
    { key: "monero.daemon_url", old: null, new: "http://192.168.10.11:18089", ok: !patch["monero.sincronizado"] && patch["monero.sincronizado"] !== false }] };
}
module.exports = { setupReply, panelCripto };
