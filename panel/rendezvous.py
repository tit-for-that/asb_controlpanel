"""Rendezvous: activar o desactivar cada punto de encuentro sin reiniciar el atomic_xmr.

- config.toml (network.rendezvous_point) sigue teniendo todos los puntos: desactivar no es quitar.
  Cada nodo suele tener dos direcciones (web /wss y .onion) con el mismo peer ID: se desactiva el nodo
  entero, por peer ID.
- La lista de desactivados va en rendezvous-desactivados.json, junto a config.toml:
  {"disabled": ["12D3Koo…", …]}. El atomic_xmr la vuelve a leer cada 10 s: deja de registrarse en esos
  nodos, se da de baja (Unregister) y cierra la conexión; al reactivar uno, lo llama y se registra otra vez.
- Los desactivados se comprueban desde el panel (sin el atomic_xmr, así no se registra) al desactivarlos y
  luego cada hora: /wss y /ws por conexión directa con saludo TLS + WebSocket (como el atomic_xmr), /tcp con
  nombre y .onion por el Tor del panel (SOCKS, igual que los precios), /ip4|/ip6 /tcp por TCP directo.
  No es una prueba libp2p completa (Noise, Yamux, protocolo rendezvous): basta para saber si el nodo
  vuelve a contestar. Cuando un nodo pasa de no responder a responder, se avisa una vez (panel y SimpleX).
- Aparte, el atomic_xmr se pone en pausa solo mientras no tiene XMR que ofrecer (cotización con máximo 0):
  se da de baja de todos los nodos y vuelve a registrarse cuando hay XMR, sin tocar la lista de
  desactivados ni config.toml. Lo apunta en rendezvous-pausa.json, junto a config.toml (lo lee pause()).
  Los nodos en pausa no se comprueban desde el panel ni dan avisos: no están caídos.
- «Sólo rendezvous .onion» (Configuración → atomic_xmr): se guarda en ajustes.json, que va en los backups, y de ahí se
  copia a rendezvous-solo-onion.json, junto a config.toml, que el atomic_xmr lee cada 10 s (v1.0.93+). Va en un archivo
  aparte porque los atomic_xmr anteriores rechazan claves nuevas en el de desactivados. Los nodos sin .onion se ignoran
  (baja y conexión cerrada) y los que tienen las dos direcciones se usan solo por la .onion. Los ignorados no se
  comprueban ni dan avisos, y de los desactivados a mano solo se prueba la .onion.
"""
import base64
import json
import os
import socket
import ssl
import tempfile
import threading
import time
from pathlib import Path

import avisos_textos as AT
import i18n
import precios as PR

FILE_NAME = "rendezvous-desactivados.json"
PAUSE_FILE = "rendezvous-pausa.json"
ONION_FILE = "rendezvous-solo-onion.json"
PAUSE_FRESH = 300        # el atomic_xmr lo reescribe cada minuto; más viejo, no vale (parado o versión anterior)
CHECK_EVERY = 3600       # los desactivados, cada hora
DIRECT_TIMEOUT = 20
TOR_TIMEOUT = 60
UA = "Mozilla/5.0"


class RendezvousError(Exception):
    pass


def peer_of(address):
    p = str(address).split("/")
    return p[p.index("p2p") + 1] if "p2p" in p and p.index("p2p") + 1 < len(p) else None


def is_onion(address):
    return str(address).startswith("/onion3/")


def label_of(addresses):
    """Nombre para mostrar: el host de la dirección web (si no, el .onion acortado)."""
    for a in addresses:
        p = a.split("/")
        if len(p) > 2 and p[1] in ("dns", "dns4", "dns6", "ip4", "ip6"):
            return p[2]
    for a in addresses:
        p = a.split("/")
        if len(p) > 2 and p[1] == "onion3":
            h = p[2].split(":")[0]
            return h[:10] + "…" + h[-6:] + ".onion"
    return addresses[0] if addresses else "?"


def parse_target(address):
    """multiaddr → (host, puerto, modo) con modo en direct-tcp, tor-tcp, ws, wss, onion."""
    p = str(address).strip("/").split("/")
    if len(p) >= 2 and p[0] == "onion3":
        host, _, port = p[1].partition(":")
        if not port.isdigit():
            raise RendezvousError(i18n.tr("estado.srv.rv.onion_sin_puerto", address=address))
        return host + ".onion", int(port), "onion"
    if len(p) >= 4 and p[0] in ("dns", "dns4", "dns6", "ip4", "ip6") and p[2] == "tcp" and p[3].isdigit():
        host, port, rest = p[1], int(p[3]), p[4:]
        if rest[:1] == ["wss"] or rest[:2] == ["tls", "ws"]:
            return host, port, "wss"
        if rest[:1] == ["ws"]:
            return host, port, "ws"
        # Sin WebSocket el atomic_xmr llama por Tor a los nombres (AddressConversion::DnsOnly) y directo a las IP
        return host, port, "tor-tcp" if p[0].startswith("dns") else "direct-tcp"
    raise RendezvousError(i18n.tr("estado.srv.rv.tipo", address=address))


def ws_handshake(sock, host):
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: {UA}\r\n\r\n").encode())
    buf = b""
    while b"\r\n" not in buf and len(buf) < 4096:
        c = sock.recv(1024)
        if not c:
            break
        buf += c
    line = buf.split(b"\r\n", 1)[0].decode(errors="replace")
    if not line.startswith("HTTP/1.1 101"):
        raise RendezvousError(i18n.tr("estado.srv.rv.no_ws", line=line[:60] or i18n.tr("estado.srv.rv.sin_respuesta")))


TOR_DOWN = "Tor del panel no disponible"


def probe(address, proxy):
    """Comprueba una dirección. Devuelve (ok, detalle)."""
    host, port, mode = parse_target(address)
    if mode in ("onion", "tor-tcp") and not (proxy and PR.tor_up(proxy)):
        return None, TOR_DOWN
    t0 = time.monotonic()
    try:
        if mode in ("onion", "tor-tcp"):
            sock = PR.socks5_connect(proxy, host, port, timeout=TOR_TIMEOUT)
        else:
            sock = socket.create_connection((host, port), timeout=DIRECT_TIMEOUT)
        try:
            if mode == "wss":
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            if mode in ("ws", "wss"):
                ws_handshake(sock, host)
        finally:
            sock.close()
    except (OSError, PR.FetchError, RendezvousError) as e:
        return False, str(e) or e.__class__.__name__
    return True, f"{int((time.monotonic() - t0) * 1000)} ms"


class Rendezvous:
    def __init__(self, config_file, state_file, points, notify, proxy=PR.tor_proxy, probe=probe, clock=time.time,
                 tor_problem=None, only_onion=lambda: False):
        self.file = Path(config_file).with_name(FILE_NAME)
        self.pause_file = Path(config_file).with_name(PAUSE_FILE)
        self.onion_file = Path(config_file).with_name(ONION_FILE)
        self.only_onion = only_onion  # () -> bool: el ajuste del panel
        self.state_file = Path(state_file)
        self.points_src = points      # () -> lista de multiaddrs de config.toml
        self.notify = notify          # (texto) -> None: SimpleX
        self.proxy, self.probe, self.clock = proxy, probe, clock
        self.tor_problem = tor_problem  # (proxy) -> por qué no hay Tor del panel y qué hacer (tor_panel.problem)
        self.lock = threading.RLock()
        self.running = set()
        self.checks = self._load()

    # ------------------------------------------------------------------ persistencia
    def _load(self):
        try:
            v = json.loads(self.state_file.read_text())
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        with self.lock:
            data = json.dumps(self.checks)
        tmp = self.state_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(data)
        os.replace(tmp, self.state_file)

    def nodes(self):
        """{peer_id: [direcciones]} en el orden de config.toml."""
        out = {}
        for a in self.points_src() or []:
            peer = peer_of(a)
            if peer:
                out.setdefault(peer, []).append(str(a))
        return out

    def disabled(self):
        try:
            data = json.loads(self.file.read_text())
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            raise RendezvousError(i18n.tr("estado.srv.rv.no_leer", file=self.file.name, error=e)) from None
        lst = data.get("disabled") if isinstance(data, dict) else None
        if not isinstance(lst, list):
            raise RendezvousError(i18n.tr("estado.srv.rv.sin_lista", file=self.file.name))
        return [str(p) for p in lst]

    def _write_disabled(self, peers):
        self._write(self.file, {"disabled": sorted(peers)})

    @staticmethod
    def _write(path, data):
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
                tmp = f.name
                json.dump(data, f)
            os.replace(tmp, path)
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    def check_only_onion(self, points=None):
        """Con «Sólo rendezvous .onion» tiene que quedar alguno en la lista (points; por defecto, la de config.toml)."""
        if not any(is_onion(a) and peer_of(a) for a in (self.points_src() or [] if points is None else points)):
            raise RendezvousError(i18n.tr("estado.srv.rv.sin_onion"))

    def sync_only_onion(self):
        """Pone rendezvous-solo-onion.json como el ajuste del panel (también tras restaurar un backup)."""
        with self.lock:
            want = bool(self.only_onion())
            try:
                have = json.loads(self.onion_file.read_text()).get("only_onion")
            except FileNotFoundError:
                have = False
            except (OSError, ValueError, AttributeError):
                have = None
            if have is not want:
                self._write(self.onion_file, {"only_onion": want})

    def ignored(self, addresses):
        return bool(self.only_onion()) and not any(map(is_onion, addresses))

    # ------------------------------------------------------------------ acciones
    def set_enabled(self, peer, enabled):
        peer = str(peer or "").strip()
        nodes = self.nodes()
        if peer not in nodes:
            raise RendezvousError(i18n.tr("estado.srv.rv.no_nodo"))
        with self.lock:
            cur = set(self.disabled())
            new = cur - {peer} if enabled else cur | {peer}
            if new != cur:
                self._write_disabled(new)
            if enabled:
                self.checks.pop(peer, None)
        self._save()
        if not enabled:
            self.check_async(peer)
        return self.state()

    def dismiss(self, peer):
        with self.lock:
            c = self.checks.get(str(peer))
            if c:
                c["back"] = None
        self._save()
        return self.state()

    def check(self, peer):
        addresses = self.nodes().get(peer) or []
        if self.ignored(addresses):
            return None
        probed = [a for a in addresses if is_onion(a)] if self.only_onion() else addresses
        results = []
        proxy = self.proxy() if callable(self.proxy) else self.proxy
        for a in probed:
            try:
                ok, detail = self.probe(a, proxy)
            except RendezvousError as e:
                ok, detail = None, str(e)
            if ok is None and detail == TOR_DOWN and self.tor_problem:
                try:
                    detail = self.tor_problem(proxy) or detail
                except Exception:  # noqa: BLE001
                    pass
            results.append({"address": a, "ok": ok, "detail": detail})
        oks = [r["ok"] for r in results]
        ok = True if True in oks else False if False in oks else None
        name = label_of(addresses)
        with self.lock:
            if peer not in self.disabled():  # se reactivó mientras se comprobaba
                return None
            prev = self.checks.get(peer) or {}
            back = prev.get("back")
            notify = ok is True and prev.get("ok") is False
            if notify:
                back = int(self.clock())
            elif ok is False:
                back = None
            self.checks[peer] = {"t": int(self.clock()), "ok": ok, "results": results, "back": back}
        self._save()
        if notify:
            try:
                self.notify(AT.render("rendezvous_back", nombre=name))
            except Exception as e:  # noqa: BLE001
                print("rendezvous: no se pudo avisar:", e, flush=True)
        return self.checks[peer]

    def check_async(self, peer):
        with self.lock:
            if peer in self.running:
                return False
            self.running.add(peer)

        def run():
            try:
                self.check(peer)
            except Exception as e:  # noqa: BLE001
                print("rendezvous: error al comprobar", peer, e, flush=True)
            finally:
                with self.lock:
                    self.running.discard(peer)
        threading.Thread(target=run, daemon=True).start()
        return True

    def check_now(self, peer):
        peer = str(peer or "").strip()
        if peer not in self.nodes():
            raise RendezvousError(i18n.tr("estado.srv.rv.no_nodo"))
        if peer not in self.disabled():
            raise RendezvousError(i18n.tr("estado.srv.rv.solo_desactivados"))
        self.check_async(peer)
        return self.state()

    def due(self):
        """Desactivados sin comprobar en la última hora."""
        try:
            dis = self.disabled()
        except RendezvousError:
            return []
        now = self.clock()
        nodes = self.nodes()
        return [p for p in dis if p in nodes and not self.ignored(nodes[p]) and now - (self.checks.get(p) or {}).get("t", 0) >= CHECK_EVERY]

    def loop(self):
        time.sleep(30)
        while True:
            try:
                self.sync_only_onion()
            except OSError as e:
                print("rendezvous: no se pudo escribir", self.onion_file.name, e, flush=True)
            for peer in self.due():
                self.check_async(peer)
            time.sleep(60)

    def pause(self):
        """Pausa automática del atomic_xmr (sin XMR que ofrecer): {paused, since, checked_at, fresh} o None."""
        try:
            v = json.loads(self.pause_file.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(v, dict):
            return None
        checked = v.get("checked_at") if isinstance(v.get("checked_at"), (int, float)) else None
        fresh = checked is not None and 0 <= self.clock() - checked <= PAUSE_FRESH
        return {"paused": v.get("paused") is True, "reason": v.get("reason"), "since": v.get("since"),
                "checked_at": checked, "fresh": fresh}

    def state(self):
        out = {"file": self.file.name, "check_every": CHECK_EVERY, "nodes": [], "pause": self.pause(),
               "only_onion": bool(self.only_onion())}
        try:
            dis = set(self.disabled())
        except RendezvousError as e:
            dis, out["error"] = set(), str(e)
        with self.lock:
            for peer, addresses in self.nodes().items():
                ignored = self.ignored(addresses)
                c = self.checks.get(peer) if peer in dis and not ignored else None
                check = {k: c.get(k) for k in ("t", "ok", "results", "back")} if c else None
                if check and check.get("results"):   # «Tor del panel no disponible»: se guarda así, sale traducido
                    check["results"] = [dict(r, detail=i18n.tr("red.srv.rv.tor_down")) if r.get("detail") == TOR_DOWN else r
                                        for r in check["results"]]
                out["nodes"].append({"peer_id": peer, "name": label_of(addresses), "addresses": addresses,
                                     "disabled": peer in dis, "ignored": ignored, "checking": peer in self.running, "check": check})
        return out
