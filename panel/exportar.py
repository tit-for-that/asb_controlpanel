"""Wallets → Exportar: descargar las carteras Monero (archivos de monero-wallet-cli/GUI) y todas las claves Bitcoin
en un solo wallet.dat de Bitcoin Core (ver wallet_export.py).

Qué sale de dónde:
- Monero: la wallet del atomic_xmr y las de la colección (~/wallets/xmr). Se prefiere la copia que sincroniza el
  panel (xmr-sync/w, la más al día), copiada con el monero-wallet-rpc del panel bloqueado (y con «store» si está
  abierta): así nunca se copia una caché a medio escribir. Sin copia del panel: los archivos de la colección, que
  están quietos; de la wallet en uso por el atomic_xmr (que la escribe a menudo) solo el .keys, y la caché se rehace
  al abrirla. Una cartera minada sin archivos (faltaba monero-wallet-cli) se crea en el momento; si no se puede, va
  su clave en texto con las instrucciones.
- Bitcoin: la wallet interna del atomic_xmr (seed.pem del asb), la del atomic_btc (compra-xmr/datos/<red>/seed.pem)
  y las direcciones minadas (~/wallets/btc/*/key.json). La dirección de cobro externa, si no es una minada, no
  tiene clave en el panel y no va.
Altura de inicio de cada cartera Monero (restore height), de más a menos fiable:
- la que tiene guardada la propia wallet (refresh-from-block-height del .keys), leída con monero-wallet-cli sin
  conexión sobre una copia del .keys en una carpeta temporal: nunca se abre la wallet viva del atomic_xmr;
- la del atomic_xmr por su RPC (monero_seed devuelve también la altura: solo se usa la altura), si no hay cli;
- la que anotó el panel al crear la cartera (info.json/keys.json de las minadas);
- si no hay ninguna: aproximada por la fecha más antigua de sus archivos (y la del seed.pem del asb para la suya),
  con un mes de margen hacia atrás, y marcada como «aproximada».
Si la wallet guarda 0 (creada sin conexión antes de la corrección), se avisa: abierta sin caché revisaría la cadena
entera desde 2014.
Todo se prepara en una carpeta 0700 que se borra al terminar. Aquí nunca se escriben claves en registros.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

import i18n
import vanity_core as VC
import wallet_export as WE

SEGWIT_TIME = 1503532800      # 24-08-2017: antes no había direcciones bc1q
BIRTH_MARGIN = 7 * 86400      # margen hacia atrás de la fecha de nacimiento de las wallets con seed
MINED_MARGIN = 86400          # y de las minadas (la clave no existía antes de minarla)
XMR_LOCK_WAIT = 30
APPROX_MARGIN = 30 * 86400    # margen de la altura aproximada (monero-wallet-cli también resta un mes sin conexión)
CLI_TIMEOUT = 90
WALLET_NAME = "atomic_market"  # nombre de la cartera en Bitcoin Core (carpeta que lleva el wallet.dat)


class ExportError(Exception):
    pass


def _safe(s, n=40):
    return re.sub(r"[^A-Za-z0-9_-]", "", str(s or ""))[:n] or "wallet"


def _sha(p):
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


def _date(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _json(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def _copy600(src, dst):
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o600)


def _fmt(h):
    return f"{int(h):,}".replace(",", ".")


def _fmt_web(h):
    """Altura para la web, con los miles como los escribe el idioma del panel (es: 3.456.789; en: 3,456,789)."""
    return _fmt(h) if i18n.current() == "es" else f"{int(h):,}"


# Nombre en Wallets → Exportar de las carteras con seed (en el README del wallet.dat van en español).
_SEED_LABELS = {"atomic_xmr": "wallets.srv.exp.label_atomic_xmr", "atomic_btc": "wallets.srv.exp.label_atomic_btc"}


def _label_web(wid, label):
    return i18n.tr(_SEED_LABELS[wid], default=label) if wid in _SEED_LABELS else label


def keys_refresh_height(cli, keys_path, timeout=CLI_TIMEOUT):
    """La altura de inicio guardada en un .keys (contraseña vacía), o None si no se puede leer.

    Se copia el .keys a una carpeta temporal 0700 y se abre esa copia con monero-wallet-cli --offline y la orden
    «set», que lista los ajustes de la wallet (sin claves) y sale. El archivo original no se toca."""
    if not cli or not Path(cli).exists() or not Path(keys_path).exists():
        return None
    with tempfile.TemporaryDirectory(prefix="altura-") as tmp:
        os.chmod(tmp, 0o700)
        _copy600(keys_path, Path(tmp) / "w.keys")
        try:
            r = subprocess.run([str(cli), "--offline", "--wallet-file", str(Path(tmp) / "w"), "--password", "",
                                "--log-file", str(Path(tmp) / "cli.log"), "set"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, cwd=tmp)
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"refresh-from-block-height = (\d+)", re.sub(r"\x1b\[[0-9;]*m", "", r.stdout))
        return int(m.group(1)) if m else None


class Exporter:
    def __init__(self, *, wallets_dir, xmr_pool, xmr_sources, wallets_state, asb_data_dir, compra_dir, btc_network,
                 xmr_wallet_files, external_address=lambda: None, wallet_height=None, asb_height=None,
                 height_estimate=None):
        self.wallets_dir = Path(wallets_dir)
        self.pool = xmr_pool
        self.xmr_sources = xmr_sources
        self.wallets_state = wallets_state
        self.asb_data_dir = asb_data_dir
        self.compra_dir = Path(compra_dir)
        self.btc_network = btc_network
        self.xmr_wallet_files = xmr_wallet_files
        self.external_address = external_address
        self.wallet_height = wallet_height        # (ruta del .keys) -> altura guardada en la wallet | None
        self.asb_height = asb_height              # () -> altura de la wallet del atomic_xmr por su RPC | None
        self.height_estimate = height_estimate    # (fecha) -> altura de la cadena en esa fecha (por debajo)
        self._hcache = {}

    # ------------------------------------------------------------------ Monero ---
    def xmr_items(self):
        """[{id, label, address, dir, active, restore_height, source}] de todas las carteras Monero exportables."""
        st = self.wallets_state() or {}
        active = st.get("xmr_active")
        infos = {}
        for d in sorted((self.wallets_dir / "xmr").glob("*")):
            info = _json(d / "info.json")
            if info and info.get("id"):
                infos[info["id"]] = (d, info)
        items = []
        srcs = self.xmr_sources()
        self._warm([Path(s["dir"]) / "asb-wallet.keys" for s in srcs.values()])
        for wid, s in srcs.items():
            info = infos.get(active if wid == "asb" else wid, (None, {}))[1]
            it = {"id": wid, "label": s.get("label") or wid, "address": s.get("address") or info.get("address"),
                  "dir": Path(s["dir"]), "active": wid == "asb", "source": "archivos"}
            # la wallet propia del asb: la que usa sin haber cambiado nunca, o la «original» guardada en la colección
            own = (wid == "asb" and not active) or bool(info.get("original"))
            it.update(self._height(it, info, own))
            items.append(it)
        have = {i["id"] for i in items}
        for wid, (d, info) in infos.items():
            if wid in have or wid == active or not (d / "keys.json").exists():
                continue
            it = {"id": wid, "label": info.get("label") or wid, "address": info.get("address"), "dir": d,
                  "active": False, "source": "claves"}
            k = _json(d / "keys.json") or {}
            rec = {"restore_height": info.get("restore_height") or k.get("restore_height"), "created": info.get("created")}
            it.update(self._height(it, rec, False))
            items.append(it)
        return items

    def _warm(self, keys_list):
        """Lee en paralelo las alturas que aún no están en caché (cada lectura con monero-wallet-cli tarda ~2 s)."""
        todo = [k for k in keys_list if self.wallet_height is not None and k.exists() and _sha(k) not in self._hcache]
        if len(todo) > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
                list(pool.map(self._stored_height, todo))

    def _stored_height(self, keys):
        """Altura guardada en el .keys (en caché por su sha256: leerla cuesta unos segundos)."""
        if self.wallet_height is None or not keys.exists():
            return None
        sha = _sha(keys)
        if sha not in self._hcache:
            try:
                h = self.wallet_height(keys)
            except Exception:  # noqa: BLE001
                h = None
            self._hcache[sha] = int(h) if h is not None else None
        return self._hcache[sha]

    def _height(self, it, info, own):
        """{restore_height, height_source, height_note, wallet_height, height_zero} de una cartera Monero."""
        keys = it["dir"] / "asb-wallet.keys"
        stored, how = (self._stored_height(keys), "wallet") if it["source"] == "archivos" else (None, None)
        if stored is None and it["active"] and self.asb_height is not None:
            try:
                h = self.asb_height()
                stored, how = (int(h), "asb") if h is not None else (None, None)
            except Exception:  # noqa: BLE001
                pass
        rec = int(info.get("restore_height") or 0) or None
        out = {"wallet_height": stored, "height_zero": stored == 0}
        if stored and rec and rec < stored:
            # la wallet empieza después de lo anotado al crear la clave: manda lo anotado (no se pierde nada)
            return out | {"restore_height": rec, "height_source": "panel",
                          "height_note": f"exacta: la anotada por el panel al crearla (la wallet guarda {_fmt(stored)}, posterior)",
                          "height_note_tr": i18n.tr("wallets.srv.exp.nota_panel_posterior", altura=_fmt_web(stored))}
        if stored:
            note = "exacta: la que tiene guardada la propia wallet" if how == "wallet" else "exacta: la que da el atomic_xmr de su wallet"
            return out | {"restore_height": stored, "height_source": how, "height_note": note,
                          "height_note_tr": i18n.tr("wallets.srv.exp.nota_wallet" if how == "wallet" else "wallets.srv.exp.nota_asb")}
        if rec:
            return out | {"restore_height": rec, "height_source": "panel", "height_note": "exacta: la anotada por el panel al crear la cartera",
                          "height_note_tr": i18n.tr("wallets.srv.exp.nota_panel")}
        est = self._estimate(it, info, own)
        if est:
            return out | {"restore_height": est, "height_source": "aprox",
                          "height_note": "aproximada: por la fecha de sus archivos, con un mes de margen hacia atrás",
                          "height_note_tr": i18n.tr("wallets.srv.exp.nota_aprox")}
        return out | {"restore_height": None, "height_source": None, "height_note": "desconocida",
                      "height_note_tr": i18n.tr("wallets.srv.exp.nota_desconocida")}

    def _estimate(self, it, info, own):
        if self.height_estimate is None:
            return None
        times = []
        for f in (it["dir"] / "asb-wallet.keys", it["dir"] / "asb-wallet", it["dir"] / "keys.json"):
            try:
                times.append(f.stat().st_mtime)
            except OSError:
                pass
        if info.get("created"):
            times.append(int(info["created"]))
        if own:
            try:
                times.append((Path(self.asb_data_dir()) / "seed.pem").stat().st_mtime)
            except OSError:
                pass
        if not times:
            return None
        try:
            return int(self.height_estimate(min(times) - APPROX_MARGIN)) or None
        except Exception:  # noqa: BLE001
            return None

    def _xmr_copy_files(self, it, out, name):
        """Copia los archivos de la cartera a out/name(.keys). Devuelve cómo: copia | archivos | solo_keys | creados | claves."""
        src_keys = it["dir"] / "asb-wallet.keys"
        if it["source"] == "archivos" and src_keys.exists():
            pdir = Path(getattr(self.pool, "dir", "/nonexistent")) / "w"
            ck, cc = pdir / f"{it['id']}.keys", pdir / it["id"]
            lock = getattr(self.pool, "lock", None)
            if lock is not None and ck.exists() and cc.exists() and lock.acquire(timeout=XMR_LOCK_WAIT):
                try:
                    if _sha(ck) == _sha(src_keys):
                        if getattr(self.pool, "open_id", None) == it["id"]:
                            try:
                                self.pool.call("store", {}, timeout=120)
                            except Exception:  # noqa: BLE001  (lo del disco es lo del último store: también vale)
                                pass
                        _copy600(ck, out / f"{name}.keys")
                        _copy600(cc, out / name)
                        return "copia"
                finally:
                    lock.release()
            _copy600(src_keys, out / f"{name}.keys")
            if not it["active"] and (it["dir"] / "asb-wallet").exists():
                _copy600(it["dir"] / "asb-wallet", out / name)
                return "archivos"
            return "solo_keys"
        k = _json(it["dir"] / "keys.json")
        if not k or VC.xmr_address(bytes.fromhex(k["spend_key"])) != k.get("address"):
            raise ExportError(i18n.tr("wallets.srv.exp.sin_archivos", cartera=it["label"]))
        tmp = out / ".gen"
        tmp.mkdir(mode=0o700)
        try:
            self.xmr_wallet_files(tmp, k["spend_key"], int(k.get("restore_height") or it.get("restore_height") or 0))
            os.replace(tmp / "asb-wallet.keys", out / f"{name}.keys")
            os.replace(tmp / "asb-wallet", out / name)
            return "creados"
        except Exception:  # noqa: BLE001  (sin monero-wallet-cli: la clave en texto)
            fd = os.open(out / "claves.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"Dirección: {k['address']}\nClave privada de gasto (spend key): {k['spend_key']}\n"
                        f"Clave privada de vista (view key): {k.get('view_key', '')}\n"
                        f"Altura de inicio (restore height): {k.get('restore_height') or it.get('restore_height') or 0}\n")
            return "claves"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _xmr_readme(self, it, name, how):
        h = it.get("restore_height")
        hs = f"{_fmt(h)} ({it.get('height_note')})" if h else "desconocida (la que va guardada en el archivo .keys)"
        lines = [f"Cartera Monero: {it['label']}", f"Dirección principal: {it.get('address') or '(la que enseñe la wallet al abrirla)'}",
                 f"Altura de inicio (restore height): {hs}", ""]
        if it.get("height_source") == "aprox":
            lines += ["La altura es APROXIMADA (no se pudo leer de la wallet): está calculada un mes antes de la fecha de sus",
                      "archivos para no saltarse nada. Empezar unos bloques antes solo cuesta unos minutos más de sincronización.", ""]
        if it.get("height_zero") and how != "claves":
            fix = f"  monero-wallet-cli --offline --wallet-file {name} --password \"\" set refresh-from-block-height {h}" if h else \
                "  (no se conoce la altura buena: busca la fecha de creación de la wallet y su altura en un explorador)"
            lines += ["OJO: esta wallet tiene guardada altura de inicio 0. Si se abre sin su caché (o si se restaura igual), revisa",
                      "la cadena entera desde 2014: horas de CPU y muchos GB de descargas. Antes de abrirla por primera vez,",
                      "ponle la altura buena (no hace falta conexión):", "", fix, ""]
            if h:
                lines += [f"o, dentro de monero-wallet-cli: set refresh-from-block-height {h}", ""]
        if h:
            lines += [f"Si restauras esta cartera desde su semilla o sus claves (monero-wallet-gui: «Restaurar un monedero",
                      f"desde claves» o «desde semilla»; monero-wallet-cli: --restore-height {h}), pon {int(h)}",
                      "como «Altura de restauración» (restore height).", ""]
        if how == "claves":
            lines += ["No había archivos de wallet ni forma de crearlos en el panel (falta monero-wallet-cli): va la clave en",
                      "claves.txt. Para crear la wallet con el cliente oficial:", "",
                      f"  monero-wallet-cli --generate-from-spend-key {name} --restore-height {h or 0}",
                      "", "y pega la clave de gasto cuando la pida. Pon una contraseña nueva cuando la pida.", ""]
        else:
            lines += [f"Archivos: {name}.keys (las claves) y, si va, {name} (la caché: lo ya sincronizado).",
                      "La contraseña de la wallet está VACÍA (pulsa Enter): ponle una al abrirla.", "",
                      "Con monero-wallet-gui (cliente oficial, getmonero.org):",
                      "  1. Al empezar, «Abrir un monedero desde un archivo» y elige " + f"{name}.keys.",
                      "  2. Contraseña: déjala vacía.",
                      "  3. Ajustes → Monedero → «Cambiar contraseña» y pon una buena.", "",
                      "Con monero-wallet-cli:",
                      f"  monero-wallet-cli --wallet-file {name} --password \"\"",
                      "  y dentro, la orden «password» para ponerle una contraseña.", ""]
            if how == "solo_keys":
                lines += ["Solo va el .keys: la caché la estaba usando el atomic_xmr y no se ha copiado a medias.",
                          "Al abrirla, la wallet revisa la cadena desde la altura de inicio (minutos u horas).", ""]
            lines += ["Si la caché da problemas: borra el archivo sin extensión (" + name + ") y vuelve a abrir el .keys;",
                      "se sincroniza de nuevo desde la altura de inicio.", ""]
        if it["active"]:
            lines += ["OJO: es la wallet que usa AHORA el atomic_xmr. No gastes desde aquí mientras funciona: los swaps",
                      "cuentan con ese saldo. Ábrela para mirar o úsala con el atomic_xmr parado.", ""]
        lines += ["AVISO: estos archivos dan control TOTAL sobre los fondos (con la contraseña vacía).",
                  "Guárdalos sin conexión (USB cifrado, disco apagado) y no los subas a ningún sitio."]
        return "\n".join(lines) + "\n"

    def build_xmr(self, wid, work):
        """Zip con la cartera wid (o todas con wid="all"), dentro de work. Devuelve (ruta, nombre, resumen)."""
        items = self.xmr_items()
        if wid != "all":
            items = [i for i in items if i["id"] == wid]
            if not items:
                raise ExportError(i18n.tr("wallets.srv.exp.no_existe"))
        if not items:
            raise ExportError(i18n.tr("wallets.srv.exp.sin_xmr"))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        zname = f"monero-{'todas' if wid == 'all' else _safe(items[0]['label'], 24)}-{stamp}.zip"
        zpath = Path(work) / zname
        summary = []
        with zipfile.ZipFile(zpath, "w") as z:
            for it in items:
                name = "atomic_xmr" if it["active"] else f"xmr-{_safe(it['label'], 24)}"
                folder = f"{name}-{_safe((it.get('address') or '')[:8], 8)}" if it.get("address") else name
                d = Path(work) / folder
                d.mkdir(mode=0o700)
                how = self._xmr_copy_files(it, d, name)
                (d / "README.txt").write_text(self._xmr_readme(it, name, how))
                for f in sorted(d.iterdir()):
                    big = f.name in (name, f"{name}.keys")
                    z.write(f, f"{folder}/{f.name}", zipfile.ZIP_STORED if big else zipfile.ZIP_DEFLATED)
                summary.append({"id": it["id"], "label": it["label"], "como": how})
        os.chmod(zpath, 0o600)
        return zpath, zname, summary

    # ----------------------------------------------------------------- Bitcoin ---
    def _net(self):
        n = str(self.btc_network() or "mainnet").lower()
        return "main" if n in ("mainnet", "bitcoin", "main") else "test"

    @staticmethod
    def _bdk(db):
        """(descriptor, descriptor de cambio, primera fecha vista) de la base de datos BDK, sin claves."""
        if not Path(db).exists():
            return None, None, None
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            row = c.execute("select descriptor, change_descriptor from bdk_wallet").fetchone() or (None, None)
            times = []
            for q in ("select min(confirmation_time) from bdk_anchors where confirmation_time > 0",
                      "select min(first_seen) from bdk_txs where first_seen > 0"):
                try:
                    v = c.execute(q).fetchone()[0]
                    if v:
                        times.append(int(v))
                except sqlite3.Error:
                    pass
            return row[0], row[1], (min(times) if times else None)
        except sqlite3.Error:
            return None, None, None
        finally:
            c.close()

    def _seed_wallets(self):
        net = self._net()
        sub = "mainnet" if net == "main" else "testnet"
        d = Path(self.asb_data_dir())
        cd = self.compra_dir / "datos" / sub
        return [("atomic_xmr", "Wallet interna del atomic_xmr", d / "seed.pem", d / "wallet" / "wallet-post-bdk-1.0" / "wallet-db.sqlite"),
                ("atomic_btc", "Wallet del atomic_btc (Comprar XMR)", cd / "seed.pem", cd / "wallet" / "wallet-post-bdk-1.0" / "wallet-db.sqlite")]

    def _seed_birth(self, seed, db):
        times = [int(seed.stat().st_mtime)]
        first = self._bdk(db)[2]
        if first:
            times.append(first)
        return max(SEGWIT_TIME, min(times) - BIRTH_MARGIN)

    def _mined(self):
        out = []
        for d in sorted((self.wallets_dir / "btc").glob("*")):
            info, key = _json(d / "info.json"), _json(d / "key.json")
            if info and key and key.get("wif"):
                out.append((d.name, info, key))
        return out

    def btc_items(self):
        """Lo que irá en el wallet.dat (sin leer claves): [{id, label, kind, birth, included, note}]."""
        items = []
        for wid, label, seed, db in self._seed_wallets():
            if seed.exists():
                items.append({"id": wid, "label": _label_web(wid, label),
                              "kind": i18n.tr("wallets.srv.exp.kind_bip84"), "birth": self._seed_birth(seed, db),
                              "included": True, "active": wid == "atomic_xmr"})
            elif wid == "atomic_xmr":
                items.append({"id": wid, "label": _label_web(wid, label), "included": False,
                              "note": i18n.tr("wallets.srv.exp.sin_seed")})
        addrs = set()
        for wid, info, _key in self._mined():
            addrs.add(info.get("address"))
            items.append({"id": wid, "label": i18n.tr("wallets.srv.exp.label_minada", nombre=info.get("label") or wid), "address": info.get("address"),
                          "kind": i18n.tr("wallets.srv.exp.kind_wpkh"), "birth": max(SEGWIT_TIME, int(info.get("created") or time.time()) - MINED_MARGIN),
                          "included": True})
        ext = self.external_address()
        if ext and ext not in addrs:
            items.append({"id": "externa", "label": i18n.tr("wallets.srv.exp.label_externa"), "address": ext, "included": False,
                          "note": i18n.tr("wallets.srv.exp.externa_nota")})
        return items

    def btc_descriptors(self):
        """[(Desc, etiqueta para el README)] con las claves, comprobadas contra BDK y contra cada dirección minada."""
        net = self._net()
        out = []
        for wid, label, seed, db in self._seed_wallets():
            if not seed.exists():
                continue
            try:
                s32 = VC.seed_from_pem(seed.read_text())
            except (OSError, ValueError) as e:
                raise ExportError(i18n.tr("wallets.srv.exp.seed_ilegible", id=wid)) from e
            ds = WE.asb_descriptors(s32, wid, self._seed_birth(seed, db), net)
            bd, bc, _ = self._bdk(db)
            if bd and not WE.bdk_public_matches(ds, bd, bc):
                raise ExportError(i18n.tr("wallets.srv.exp.seed_bdk", id=wid))
            out += [(x, label) for x in ds]
        for wid, info, key in self._mined():
            k, _comp, knet = WE.wif_decode(key["wif"])
            d = WE.Desc(wid, max(SEGWIT_TIME, int(info.get("created") or time.time()) - MINED_MARGIN), key=k,
                        label=f"vanity {info.get('label') or wid}", net=net)
            if knet != net or d.address() != info.get("address"):
                raise ExportError(i18n.tr("wallets.srv.exp.clave_minada", id=wid))
            out.append((d, f"Dirección minada «{info.get('label') or wid}»"))
        if not out:
            raise ExportError(i18n.tr("wallets.srv.exp.sin_btc"))
        return out

    def _btc_readme(self, pairs, encrypted):
        lines = ["Cartera de Bitcoin Core con todas las claves BTC del panel", "=" * 58, "",
                 f"Carpeta {WALLET_NAME}/ con el archivo wallet.dat (cartera de descriptores, SQLite).",
                 "Probado con Bitcoin Core 25.2 y 32.1 (vale desde la 0.21, la primera con descriptores).",
                 ("CIFRADA con la contraseña que pusiste al descargarla. Sin ella no se puede gastar ni ver las claves."
                  if encrypted else "SIN CIFRAR: cualquiera con el archivo puede gastar. Cífrala al abrirla (ver abajo)."), "",
                 "Qué lleva (fecha desde la que se revisa la cadena · primera dirección):"]
        seen = set()
        for d, label in pairs:
            if (label, d.ranged) in seen and d.ranged:
                continue
            seen.add((label, d.ranged))
            lines.append(f"  - {label}: desde {_date(d.birth)} · {d.address(0)}"
                         + (" (BIP84, recepción /0/* y cambio /1/*)" if d.ranged else ""))
        lines += ["",
                  "Las direcciones nuevas que dé Bitcoin Core (getnewaddress) salen de la wallet interna del atomic_xmr.", "",
                  "Cómo abrirla", "------------",
                  f"A) Bitcoin Core (ventana): Archivo → Restaurar cartera… → elige {WALLET_NAME}/wallet.dat y ponle un nombre.",
                  f"B) Copia la carpeta {WALLET_NAME} a la carpeta de carteras de Bitcoin Core y ábrela con Archivo → Abrir cartera:",
                  "     Linux:   ~/.bitcoin/wallets/", "     macOS:   ~/Library/Application Support/Bitcoin/wallets/",
                  "     Windows: %LOCALAPPDATA%\\Bitcoin\\wallets\\",
                  f"   o desde la consola: loadwallet \"{WALLET_NAME}\"",
                  f"C) Consola: restorewallet \"{WALLET_NAME}\" \"/ruta/a/{WALLET_NAME}/wallet.dat\"", "",
                  "Al abrirla por primera vez, Bitcoin Core revisa la cadena desde la fecha más antigua de la lista (puede",
                  "tardar). El nodo tiene que estar sincronizado y, si está podado (prune), conservar los bloques desde esa",
                  "fecha; si no, hace falta un nodo completo.", "",
                  "Comprobar: getaddressinfo \"<una dirección de la lista>\" tiene que dar \"ismine\": true, y getbalances el saldo.", ""]
        if encrypted:
            lines += ["Para gastar o ver las claves: walletpassphrase \"TU_CONTRASEÑA\" 300 (o la ventana te la pide).",
                      "La contraseña no se guarda en ningún sitio: si la pierdes, este archivo no sirve (las seeds siguen",
                      "en el atomic_xmr y en sus backups).", ""]
        else:
            lines += ["Cifrar: Configuración → Cifrar cartera, o encryptwallet \"UNA_CONTRASEÑA_NUEVA\".", ""]
        if encrypted:
            lines += ["descriptores-publicos.txt: los descriptores SIN claves privadas, para una cartera de solo vigilancia",
                      "(createwallet con disable_private_keys=true + importdescriptors). Con contraseña, las claves privadas",
                      "no van en texto: salen con listdescriptors true tras walletpassphrase.", ""]
        else:
            lines += ["descriptors.txt: lo mismo en formato de importdescriptors (con las claves privadas), por si prefieres",
                      "crear la cartera a mano: createwallet \"nombre\" false true y luego importdescriptors con su contenido.", ""]
        lines += ["AVISOS", "------",
                  "- Estos archivos dan control TOTAL sobre los fondos. Guárdalos sin conexión y no los compartas.",
                  "- Son las MISMAS claves que usa el atomic_xmr. No gastes desde Bitcoin Core mientras el atomic_xmr",
                  "  funciona: podría gastar las mismas monedas que un swap necesita. Úsala como copia o con él parado.",
                  "- La dirección de cobro externa, si no es una minada en el panel, no va: el panel no tiene su clave."]
        return "\n".join(lines) + "\n"

    @staticmethod
    def _import_json(pairs, private):
        out = []
        for d, _label in pairs:
            e = {"desc": d.string(private), "timestamp": d.birth}
            if d.ranged:
                e.update(range=[0, WE.KEYPOOL - 1], internal=d.chain == 1)
                if private:
                    e["active"] = d.name == pairs[0][0].name
            elif private:
                e["label"] = d.label
            out.append(e)
        return json.dumps(out, indent=1) + "\n"

    def build_btc(self, passphrase, work):
        """Zip con WALLET_NAME/wallet.dat, README.txt y los descriptores. Devuelve (ruta, nombre, resumen)."""
        pairs = self.btc_descriptors()
        descs = [d for d, _ in pairs]
        net = self._net()
        wdir = Path(work) / WALLET_NAME
        wdir.mkdir(mode=0o700)
        wf = wdir / "wallet.dat"
        WE.write_wallet_dat(str(wf), descs, passphrase or None, net)
        WE.check_written(str(wf), descs, passphrase or None)
        (Path(work) / "README.txt").write_text(self._btc_readme(pairs, bool(passphrase)))
        extra = "descriptores-publicos.txt" if passphrase else "descriptors.txt"
        fd = os.open(Path(work) / extra, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(self._import_json(pairs, private=not passphrase))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        zname = f"bitcoin-core-{WALLET_NAME}-{stamp}.zip"
        zpath = Path(work) / zname
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(wf, f"{WALLET_NAME}/wallet.dat")
            z.write(Path(work) / "README.txt", "README.txt")
            z.write(Path(work) / extra, extra)
        os.chmod(zpath, 0o600)
        names = []
        for d, label in pairs:
            if label not in names:
                names.append(label)
        return zpath, zname, {"carteras": names, "descriptores": len(descs), "cifrado": bool(passphrase)}
