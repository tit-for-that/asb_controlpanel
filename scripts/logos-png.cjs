// Genera panel/icono-<logo>-32.png y -180.png desde panel/logos.py con un Firefox sin ventana. Solo hace falta si se
// cambia el dibujo de los iconos: node scripts/logos-png.cjs  (Node 20: NODE_OPTIONS=--experimental-websocket)
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { launch } = require("../tests/firefox_bidi.cjs");
const PANEL = path.join(__dirname, "../panel");
const icons = JSON.parse(execFileSync("python3", ["-c",
  "import sys,json; sys.path.insert(0,sys.argv[1]); import logos; print(json.dumps({i: logos.favicon(i) for i in logos.IDS}))", PANEL]));
(async () => {
  const b = await launch();
  try {
    const p = await b.page();
    await p.goto("about:blank");
    for (const [id, svg] of Object.entries(icons)) for (const size of [32, 180]) {
      // iOS redondea él las esquinas: el de 180 va a sangre, sin transparencia.
      const bg = size !== 180 ? null : ["monero", "ninguno"].includes(id) ? "#fff" : "#12151c";
      const sized = svg.replace("<svg ", `<svg width="${size}" height="${size}" `);
      const url = await p.eval(`(async () => {
        const img = new Image(); img.src = "data:image/svg+xml;base64,${Buffer.from(sized).toString("base64")}"; await img.decode();
        const c = document.createElement("canvas"); c.width = c.height = ${size}; const x = c.getContext("2d");
        ${bg ? `x.fillStyle = "${bg}"; x.fillRect(0, 0, ${size}, ${size});` : ""}
        x.drawImage(img, 0, 0, ${size}, ${size}); return c.toDataURL("image/png"); })()`);
      fs.writeFileSync(path.join(PANEL, `icono-${id}-${size}.png`), Buffer.from(url.split(",")[1], "base64"));
    }
  } finally { await b.close(); }
})().catch(e => { console.error(e); process.exit(1); });
