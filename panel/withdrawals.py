"""Coordina la revisión, el envío y las reglas de las retiradas del panel."""
import json
import threading

import avisos_textos as AT
import btc_spend as BS
import i18n
import retiradas as RT
import xmr_retiro as XR

SPLIT_MAX = 15              # una transacción Monero lleva como mucho 16 salidas
SPLIT_MIN_PART = 10 ** 9    # 0.001 XMR por parte como mínimo


def _units(kind, data):
    amt = str(data.get("amount") or "").strip().lower()
    if amt in ("todo", "all", "max"):
        return None
    if kind == "btc":
        v = RT.btc_to_sats(amt)
        if v < RT.MIN_SATS:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.minimo", min=RT.fmt_btc(RT.MIN_SATS), moneda="BTC"))
        return v
    v = RT.xmr_to_atomic(amt)
    if v < 10 ** 8:
        raise RT.WithdrawError(i18n.tr("wallets.srv.wd.minimo", min="0.0001", moneda="XMR"))
    return v


def xmr_error(what, e, wid=None):
    """El error de monero-wallet-rpc, con una explicación cuando es de los habituales."""
    msg, low = str(e), str(e).lower()
    if "no unlocked balance" in low:
        why = i18n.tr("wallets.srv.wd.xmr_sin_desbloqueado")
    elif "not enough unlocked money" in low:
        why = i18n.tr("wallets.srv.wd.xmr_no_bastante")
    else:
        return f"{what}: {msg}"
    tail = " " + i18n.tr("wallets.srv.wd.xmr_cambiada") if wid == "asb" else ""
    return i18n.tr("wallets.srv.wd.xmr_error", que=what, por_que=why, msg=msg) + tail


class Withdrawals:
    def __init__(self, *, rules, settings, xmr_pool, password_file, btc_network, xmr_network,
                 electrum_url, wallet_dir, active_swaps, xmr_sources, xmr_daemon, rpc_call,
                 rpc_number, log_change, notify, invalidate_status, invalidate_btc_balance):
        self.rules = rules
        self.settings = settings
        self.xmr_pool = xmr_pool
        self.password_file = password_file
        self.btc_network = btc_network
        self.xmr_network = xmr_network
        self.electrum_url = electrum_url
        self.wallet_dir = wallet_dir
        self.active_swaps = active_swaps
        self.xmr_sources = xmr_sources
        self.xmr_daemon = xmr_daemon
        self.rpc_call = rpc_call
        self.rpc_number = rpc_number
        self.log_change = log_change
        self.notify = notify
        self.invalidate_status = invalidate_status
        self.invalidate_btc_balance = invalidate_btc_balance
        self.lock = threading.Lock()
        self.btc_prepared = {}
        self.xmr_prepared = {}

    def clear_reviews(self):
        """Descarta las revisiones antes de cambiar las carteras durante una restauración."""
        self.xmr_pool.prepared = None
        self.btc_prepared.clear()
        self.xmr_prepared.clear()
        self.rules.pending.clear()

    def act(self, data):
        with self.lock:
            if self.xmr_pool.paused:
                raise RT.WithdrawError(i18n.tr("wallets.srv.wd.pausa"))
            action = data.get("action")
            settings = self.settings()
            if action in ("preview_btc", "send_btc"):
                return self._asb_btc(action == "preview_btc", data, settings)
            if action in ("preview", "send"):
                return self._wallet(action == "preview", data, settings)
            if action in ("preview_split", "send_split"):
                return self._split(action == "preview_split", data, settings)
            return self._change_rules(action, data, settings)

    def _wallet(self, preview, data, settings):
        key = str(data.get("wallet") or "")
        kind, _, wid = key.partition(":")
        if kind == "btc":
            if wid == "asb":
                return self._asb_btc(preview, data, settings)
            return self._mined_btc(preview, data, settings, key, wid)
        if kind == "xmr":
            return self._xmr(preview, data, settings, key, wid)
        raise RT.WithdrawError(i18n.tr("wallets.srv.cartera_no_valida"))

    def _mined_btc(self, preview, data, settings, key, wid):
        if not settings["withdraw_btc"]:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.btc_off"))
        d = self.wallet_dir("btc", wid)
        info = json.loads((d / "info.json").read_text())
        if not (d / "key.json").exists():
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.sin_clave"))
        addr = RT.validate_btc(str(data.get("address") or ""), self.btc_network())
        sats = _units("btc", data)
        speed = data.get("speed") if data.get("speed") in ("rapida", "normal", "economica") else "normal"
        params = {"kind": "btc", "wallet": key, "address": addr, "sats": sats, "speed": speed}
        url = self.electrum_url()
        if not url:
            raise RT.WithdrawError(i18n.tr("wallets.srv.sin_electrum"))
        if preview:
            if addr == info["address"]:
                raise RT.WithdrawError(i18n.tr("wallets.srv.wd.misma"))
            k = json.loads((d / "key.json").read_text())
            try:
                tx = BS.prepare(url, k["private_key_hex"], info["address"], addr, sats, self.btc_network(), speed)
            except (BS.SpendError, OSError) as e:
                raise RT.WithdrawError(str(e)) from None
            s = self.rules.check("btc", addr, tx["amount"])
            tok = self.rules.issue(params)
            for t in [t for t in self.btc_prepared if t not in self.rules.pending]:
                del self.btc_prepared[t]
            self.btc_prepared[tok] = tx
            book = next((x["label"] for x in s["addresses"] if x["address"] == addr), None)
            return {"ok": True, "token": tok, "kind": "btc", "wallet": key, "from": info.get("label"), "from_address": info["address"],
                    "address": addr, "label": book, "network": self.btc_network(), "all": sats is None,
                    "amount": RT.fmt_btc(tx["amount"]), "fee": RT.fmt_btc(tx["fee"]), "fee_rate": tx["fee_rate"], "vsize": tx["vsize"],
                    "speed": speed, "rates": tx["rates"], "balance": RT.fmt_btc(tx["balance"]),
                    "after": RT.fmt_btc(tx["balance"] - tx["amount"] - tx["fee"]), "expires_in": RT.TOKEN_TTL}
        self.rules.redeem(data.get("token"), params)
        tx = self.btc_prepared.pop(str(data.get("token")), None)
        if not tx:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.ya_no_esta"))
        self.rules.check("btc", addr, tx["amount"])
        try:
            got = BS.broadcast(url, tx["hex"])
        except (BS.SpendError, OSError) as e:
            self.rules.record({"kind": "btc", "ok": False, "from": key, "address": addr, "sats": tx["amount"], "error": str(e)[:300]})
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.no_emitir", error=str(e))) from None
        txid = got if isinstance(got, str) and len(got) == 64 else tx["txid"]
        book = next((x["label"] for x in self.rules.settings()["addresses"] if x["address"] == addr), None)
        self.rules.record({"kind": "btc", "ok": True, "from": key, "address": addr, "sats": tx["amount"], "fee": tx["fee"], "txid": txid, "label": book})
        self.log_change({"retirada_btc": addr, "desde": info["address"], "sats": tx["amount"], "txid": txid})
        self.notify(AT.render("retirada_btc", importe=f"{RT.fmt_btc(tx['amount'])} BTC", desde=f"{info['address'][:10]}…",
                              hacia=f"{addr[:12]}…{addr[-6:]}", etiqueta=f" ({book})" if book else "", tx=txid))
        self.invalidate_btc_balance(info["address"])
        return {"ok": True, "txid": txid, "amount": RT.fmt_btc(tx["amount"]), "fee": RT.fmt_btc(tx["fee"]), "network": self.btc_network()}

    def _xmr(self, preview, data, settings, key, wid):
        if not settings["withdraw_xmr"]:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.xmr_off"))
        srcs = self.xmr_sources()
        if wid not in srcs:
            raise RT.WithdrawError(i18n.tr("wallets.srv.xmr_desconocida"))
        if wid == "asb":
            sw = self.active_swaps()
            if sw:
                raise RT.WithdrawError(i18n.tr("wallets.srv.wd.swaps_retirar_asb", n=len(sw)))
        if not self.xmr_daemon()[0]:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.sin_nodo_retirar"))
        addr = RT.validate_xmr(str(data.get("address") or ""), self.xmr_network())
        atomic = _units("xmr", data)
        params = {"kind": "xmr", "wallet": key, "address": addr, "atomic": atomic}
        if preview:
            try:
                prep = self.xmr_pool.prepare_tx(wid, addr, atomic)
            except XR.XmrError as e:
                raise RT.WithdrawError(xmr_error(i18n.tr("wallets.srv.wd.no_preparar_tx"), e, wid)) from None
            try:
                s = self.rules.check("xmr", addr, prep["amount"])
            except RT.WithdrawError:
                self.xmr_pool.drop_prepared(prep["revision"])
                raise
            tok = self.rules.issue(params)
            self._keep_xmr_review(tok, prep)
            book = next((x["label"] for x in s["addresses"] if x["address"] == addr), None)
            total = prep["amount"] + prep["fee"]
            return {"ok": True, "token": tok, "kind": "xmr", "wallet": key, "from": srcs[wid]["label"], "from_address": srcs[wid].get("address"),
                    "address": addr, "label": book, "network": self.xmr_network(), "all": atomic is None,
                    "amount": RT.fmt_xmr(prep["amount"]), "fee": RT.fmt_xmr(prep["fee"]), "txs": prep["count"],
                    "balance": RT.fmt_xmr(prep["balance"] or 0), "unlocked": RT.fmt_xmr(prep["unlocked"] or 0),
                    "after": RT.fmt_xmr(max(0, (prep["balance"] or 0) - total)), "expires_in": RT.TOKEN_TTL}
        self.rules.redeem(data.get("token"), params)
        prep = self.xmr_prepared.pop(str(data.get("token")), None)
        if not prep:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.ya_no_esta"))
        try:
            self.rules.check("xmr", addr, prep["amount"])
        except RT.WithdrawError:
            self.xmr_pool.drop_prepared(prep["revision"])
            raise
        try:
            txids = self.xmr_pool.relay(wid, prep["revision"])
        except XR.XmrError as e:
            self.rules.record({"kind": "xmr", "ok": False, "from": key, "address": addr, "atomic": prep["amount"], "error": str(e)[:300]})
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.no_enviar", error=str(e))) from None
        book = next((x["label"] for x in self.rules.settings()["addresses"] if x["address"] == addr), None)
        self.rules.record({"kind": "xmr", "ok": True, "from": key, "address": addr, "atomic": prep["amount"], "fee": prep["fee"],
                   "txid": txids[0] if txids else None, "txids": txids, "label": book})
        self.log_change({"retirada_xmr": addr, "desde": key, "xmr": RT.fmt_xmr(prep["amount"]), "txids": txids})
        self.notify(AT.render("retirada_xmr", importe=f"{RT.fmt_xmr(prep['amount'])} XMR", desde=srcs[wid]["label"],
                              hacia=f"{addr[:10]}…{addr[-6:]}", etiqueta=f" ({book})" if book else "",
                              tx=", ".join(t or "?" for t in txids)))
        self.invalidate_status()
        return {"ok": True, "txids": txids, "amount": RT.fmt_xmr(prep["amount"]), "fee": RT.fmt_xmr(prep["fee"])}

    def _split(self, preview, data, settings):
        """Reparte el saldo desbloqueado de una cartera Monero en varias salidas iguales a sí misma.
        Así el ASB puede atender varios swaps seguidos: cada gasto bloquea 10 bloques solo la salida
        que usa (y su cambio), no todo el saldo. No sale nada de la cartera: no cuenta para el límite
        diario ni necesita la libreta, y el destino lo pone la propia cartera."""
        key = str(data.get("wallet") or "")
        kind, _, wid = key.partition(":")
        if kind != "xmr":
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.solo_xmr"))
        if not settings["withdraw_xmr"]:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.xmr_off"))
        srcs = self.xmr_sources()
        if wid not in srcs:
            raise RT.WithdrawError(i18n.tr("wallets.srv.xmr_desconocida"))
        if preview and wid == "asb":   # al enviar se mira más abajo, después de gastar la revisión
            sw = self.active_swaps()
            if sw:
                raise RT.WithdrawError(i18n.tr("wallets.srv.wd.swaps_repartir", n=len(sw)))
        if not self.xmr_daemon()[0]:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.sin_nodo_repartir"))
        try:
            parts = int(str(data.get("parts")).strip())
        except (TypeError, ValueError):
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.partes")) from None
        if not 2 <= parts <= SPLIT_MAX:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.elige_partes", max=SPLIT_MAX))
        params = {"kind": "xmr_split", "wallet": key, "parts": parts}
        if preview:
            try:
                prep = self.xmr_pool.prepare_split(wid, parts)
            except XR.XmrError as e:
                raise RT.WithdrawError(xmr_error(i18n.tr("wallets.srv.wd.no_preparar_reparto"), e, wid)) from None
            outs = parts * prep["count"]
            # sweep_all reparte cada transacción por separado: si salen varias, las partes de cada una son
            # distintas. Se comprueba la más pequeña, no la media.
            per = min(prep["amounts"]) // parts if prep.get("amounts") else 0
            per_max = max(prep["amounts"]) // parts if prep.get("amounts") else 0
            if per < SPLIT_MIN_PART:
                self.xmr_pool.drop_prepared(prep["revision"])
                raise RT.WithdrawError(i18n.tr("wallets.srv.wd.partes_pequenas" if prep["count"] == 1 else "wallets.srv.wd.partes_pequenas_varias",
                                               n=parts, xmr=RT.fmt_xmr(per)))
            tok = self.rules.issue(params)
            self._keep_xmr_review(tok, prep)
            return {"ok": True, "token": tok, "kind": "xmr_split", "wallet": key, "from": srcs[wid]["label"],
                    "address": prep["address"], "network": self.xmr_network(), "parts": parts, "outputs": outs,
                    "amount": RT.fmt_xmr(prep["amount"]), "per_part": RT.fmt_xmr(per), "per_part_max": RT.fmt_xmr(per_max), "fee": RT.fmt_xmr(prep["fee"]),
                    "txs": prep["count"], "outputs_free": prep.get("outputs_free"), "outputs_locked": prep.get("outputs_locked"),
                    "balance": RT.fmt_xmr(prep["balance"] or 0), "unlocked": RT.fmt_xmr(prep["unlocked"] or 0),
                    "after": RT.fmt_xmr(max(0, (prep["balance"] or 0) - prep["fee"])), "expires_in": RT.TOKEN_TTL}
        self.rules.redeem(data.get("token"), params)
        prep = self.xmr_prepared.pop(str(data.get("token")), None)
        if not prep or "address" not in prep:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.ya_no_esta"))
        if wid == "asb":
            sw = self.active_swaps()
            if sw:
                self.xmr_pool.drop_prepared(prep["revision"])
                raise RT.WithdrawError(i18n.tr("wallets.srv.wd.swap_empezado", n=len(sw)))
        outs = parts * prep["count"]
        per = min(prep["amounts"]) // parts
        try:
            txids = self.xmr_pool.relay(wid, prep["revision"])
        except XR.XmrError as e:
            self.rules.record({"kind": "xmr_split", "ok": False, "from": key, "address": prep["address"], "atomic": prep["amount"],
                               "parts": parts, "error": str(e)[:300]})
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.no_enviar", error=str(e))) from None
        self.rules.record({"kind": "xmr_split", "ok": True, "from": key, "address": prep["address"], "atomic": prep["amount"],
                           "fee": prep["fee"], "parts": parts, "outputs": outs, "txid": txids[0] if txids else None, "txids": txids})
        self.log_change({"reparto_xmr": key, "partes": outs, "xmr": RT.fmt_xmr(prep["amount"]), "txids": txids})
        self.notify(AT.render("reparto_xmr", importe=f"{RT.fmt_xmr(prep['amount'])} XMR", desde=srcs[wid]["label"], partes=outs,
                              por_parte=RT.fmt_xmr(per), comision=RT.fmt_xmr(prep["fee"]), tx=", ".join(t or "?" for t in txids)))
        self.invalidate_status()
        return {"ok": True, "txids": txids, "amount": RT.fmt_xmr(prep["amount"]), "fee": RT.fmt_xmr(prep["fee"]),
                "parts": parts, "outputs": outs, "per_part": RT.fmt_xmr(per)}

    def _keep_xmr_review(self, tok, prep):
        """La copia Monero guarda una sola transacción preparada: la revisión nueva sustituye a la anterior.
        Se anulan también los códigos de las revisiones anteriores (retirada o reparto), así su «Enviar»
        falla al canjear el código, sin intentar enviar ni dejar un fallo falso en el historial."""
        with self.rules.lock:
            for t in list(self.xmr_prepared):
                self.rules.pending.pop(t, None)
        self.xmr_prepared.clear()
        self.xmr_prepared[tok] = prep

    def _asb_btc(self, preview, data, settings):
        if not settings["withdraw_btc"]:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.btc_off"))
        addr = RT.validate_btc(str(data.get("address") or ""), self.btc_network())
        sats = _units("btc", data)
        sw = self.active_swaps()
        if sw:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.swaps_retirar", n=len(sw)))
        bal = self.rpc_number("bitcoin_balance")
        if bal is None:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.saldo_btc"))
        if sats is not None and sats > bal:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.no_hay_tanto", btc=RT.fmt_btc(bal)))
        if sats is None and bal < RT.MIN_SATS:
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.sin_saldo"))
        s = self.rules.check("btc", addr, sats if sats is not None else bal)
        params = {"kind": "btc", "address": addr, "sats": sats}
        book = next((x["label"] for x in s["addresses"] if x["address"] == addr), None)
        if preview:
            return {"ok": True, "token": self.rules.issue(params), "address": addr, "label": book, "network": self.btc_network(),
                    "sats": sats, "amount": RT.fmt_btc(sats) if sats is not None else None, "all": sats is None,
                    "balance": RT.fmt_btc(bal), "after": RT.fmt_btc(bal - sats) if sats is not None else "0.00000000",
                    "expires_in": RT.TOKEN_TTL,
                    "fee_note": i18n.tr("wallets.srv.wd.fee_todo" if sats is None else "wallets.srv.wd.fee_aparte")}
        self.rules.redeem(data.get("token"), params)
        r = self.rpc_call("withdraw_btc", self.password_file.read_text().strip(), [addr, sats])
        if "error" in r:
            self.rules.record({"kind": "btc", "ok": False, "address": addr, "sats": sats, "error": r["error"][:300]})
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.asb_no", error=r["error"]))
        res = r.get("result") or {}
        sent, txid = int(res.get("amount") or sats or 0), res.get("txid")
        self.rules.record({"kind": "btc", "ok": True, "address": addr, "sats": sent, "txid": txid, "label": book})
        self.log_change({"retirada_btc": addr, "sats": sent, "txid": txid})
        self.notify(AT.render("retirada_btc_asb", importe=f"{RT.fmt_btc(sent)} BTC", hacia=f"{addr[:12]}…{addr[-6:]}",
                              etiqueta=f" ({book})" if book else "", tx=txid))
        self.invalidate_status()
        return {"ok": True, "txid": txid, "sats": sent, "amount": RT.fmt_btc(sent), "network": self.btc_network()}

    def _change_rules(self, a, data, settings):
        if a in ("add_address", "remove_address", "set_rules") and not (settings["withdraw_btc"] or settings["withdraw_xmr"]):
            raise RT.WithdrawError(i18n.tr("wallets.srv.wd.off"))
        if a == "add_address":
            kind = "xmr" if data.get("kind") == "xmr" else "btc"
            addr = (RT.validate_xmr(str(data.get("address") or ""), self.xmr_network()) if kind == "xmr"
                    else RT.validate_btc(str(data.get("address") or ""), self.btc_network()))
            self.rules.add_address(kind, addr, str(data.get("label") or ""))
            self.log_change({"libreta_añadida": addr})
            self.notify(AT.render("libreta_nueva", direccion=f"{addr[:12]}…{addr[-6:]}"))
            return {"ok": True}
        if a == "remove_address":
            self.rules.remove_address(str(data.get("address") or ""))
            self.log_change({"libreta_quitada": str(data.get("address"))})
            return {"ok": True}
        if a == "set_rules":
            before = self.rules.settings()
            s = self.rules.set_rules(data.get("allowlist_only"), data.get("daily_limit_btc", "keep"), data.get("daily_limit_xmr", "keep"))
            self.log_change({"reglas_retirada": {"solo_libreta": s["allowlist_only"], "limite_24h_btc": s["daily_limit_btc"], "limite_24h_xmr": s["daily_limit_xmr"]}})
            relaxed = before["allowlist_only"] and not s["allowlist_only"]
            for k in ("daily_limit_btc", "daily_limit_xmr"):
                relaxed |= (s[k] or 1e12) > (before[k] or 1e12) or (before[k] is not None and s[k] is None)
            if relaxed:
                self.notify(AT.render("reglas_relajadas", solo_libreta="sí" if s["allowlist_only"] else "no",
                                      limite_btc=s["daily_limit_btc"] or "sin límite", limite_xmr=s["daily_limit_xmr"] or "sin límite"))
            return {"ok": True, "rules": {k: s[k] for k in ("allowlist_only", "daily_limit_btc", "daily_limit_xmr")}}
        raise RT.WithdrawError(i18n.tr("wallets.srv.wd.accion"))
