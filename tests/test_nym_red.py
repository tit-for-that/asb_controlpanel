"""Red → Nym: que nunca deje a nadie fuera.

- Ayudante root: «sync» con el estado completo (bloqueo, reglas de rutas de la red local, marca del DNS de la red
  local), informe de lo que hay de verdad y vuelta atrás automática (revert/boot) con un sistema falso en memoria.
- Panel: confirmación del navegador, aviso de lo deshecho y vigilancia.
- Red de verdad (si se pueden crear espacios de nombres de red sin root, con `unshare -Urn`): las tablas y reglas
  del ayudante junto a una copia de la tabla «inet nym» y de las reglas de rutas de nym-vpnd 2026.17
  (nym-firewall/src/linux.rs, nym-routing/src/unix/linux.rs): la respuesta a otra 192.168.x sale por la red local,
  la pasarela privada del túnel sigue en el túnel, internet sigue por el túnel y el DNS de la red local pasa.
"""
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import nym as N  # noqa: E402

spec = importlib.util.spec_from_file_location("nym_helper_red", ROOT / "scripts" / "nym-helper.py")
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)


class FakeSystem:
    """nft, ip rule, systemctl, systemd-run y nym-vpnc de mentira, con estado."""

    def __init__(self):
        self.tables = set()
        self.rules = []  # (familia, pref, red, tabla); red None = regla de nym-vpnd (tabla 333: «not fwmark»)
        self.routes = {}  # familia → `ip -j route show table 333`
        self.no_ipv6 = False
        self.cmds = []
        self.nym_lan = True
        self.nym_sticks = False  # nym-vpnd no suelta su tabla al desconectar
        self.vpnc = []

    def __call__(self, cmd, check=True, timeout=120, input=None, **kw):
        self.cmds.append(cmd)
        code, out = 0, ""
        if cmd[0] == "nft":
            if cmd[1:3] == ["-f", "-"]:
                name = next(ln.split()[2] for ln in input.splitlines() if ln.startswith("table inet ") and ln.endswith("{"))
                self.tables.add(name)
            elif cmd[1:3] == ["delete", "table"]:
                code = 0 if cmd[4] in self.tables else 1
                self.tables.discard(cmd[4])
            elif cmd[1:3] == ["list", "table"]:
                code = 0 if cmd[4] in self.tables else 1
            elif cmd[1:3] == ["list", "tables"]:
                out = "".join(f"table inet {t}\n" for t in sorted(self.tables))
            elif cmd[1:3] == ["list", "chain"]:
                out = "ip saddr 192.168.0.0/16 accept\n" if self.nym_lan else "policy drop;\n"
        elif cmd[:2] == ["ip", "-j"] and cmd[3] == "rule":
            out = json.dumps([self.rule_json(r) for r in sorted(self.rules, key=lambda r: r[1]) if r[0] == cmd[2]])
        elif cmd[:2] == ["ip", "-j"] and cmd[3] == "route":
            out = json.dumps(self.routes.get(cmd[2], []))
        elif cmd[0] == "ip" and cmd[2] == "rule":
            fam, op = cmd[1], cmd[3]
            rule = (fam, int(cmd[5]), cmd[7], cmd[9]) if cmd[4] == "pref" else None
            if op == "add":
                code = 2 if rule in self.rules or (fam == "-6" and self.no_ipv6) else 0
                if not code:
                    self.rules.append(rule)
            elif op == "del" and cmd[4] == "pref":
                code = 0 if rule in self.rules else 2
                if rule in self.rules:
                    self.rules.remove(rule)
        elif cmd[0].endswith("nym-vpnc"):
            self.vpnc.append(cmd[1:])
            if cmd[1:] == ["disconnect"] and not self.nym_sticks:
                self.tables.discard("nym")
        elif cmd[:2] == ["systemctl", "stop"] and "nym-vpnd.service" in cmd:
            self.tables.discard("nym") if not self.nym_sticks else None
        if check and code:
            raise subprocess.CalledProcessError(code, cmd, "", "fallo")
        return type("R", (), {"returncode": code, "stdout": out, "stderr": ""})()

    @staticmethod
    def rule_json(r):
        fam, pref, net, table = r
        if net is None:  # las de nym-vpnd
            return ({"priority": pref, "not": None, "src": "all", "fwmark": "0x14d", "table": "333"} if table == "333"
                    else {"priority": pref, "src": "all", "table": "main", "suppress_prefixlen": 0})
        d = {"priority": pref, "src": "all", "dst": net.split("/")[0], "dstlen": int(net.split("/")[1]), "table": table}
        if table == "333":
            d["suppress_prefixlen"] = 0
        return d

    def nym_connects(self, fam="-4"):
        """Como el kernel con una regla sin prioridad: la de la primera regla (tras local) menos uno."""
        self.rules = [r for r in self.rules if not (r[0] == fam and r[2] is None)]
        for table in ("333", "main"):
            prefs = [r[1] for r in self.rules if r[0] == fam]
            self.rules.append((fam, (min(prefs) if prefs else 32766) - 1, None, table))

    def lan_rules(self):
        return sorted((f, p, n) for f, p, n, t in self.rules if n is not None)


class HelperBase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.st = self.dir / "state"
        self.st.mkdir()
        (self.st / "user").write_text("atomic-market\n")
        (self.st / "confirm").write_text("")
        self.sys = FakeSystem()
        self.enterContext(patch.object(H, "STATE", self.st))
        self.enterContext(patch.object(H, "BIN", self.dir / "bin"))
        self.enterContext(patch.object(H, "run", self.sys))
        self.enterContext(patch.object(H.shutil, "which", return_value="/usr/sbin/nft"))

    def fw(self):
        return json.loads((self.st / "firewall.json").read_text())


class HelperSyncTests(HelperBase):
    def test_sync_applies_everything_and_reports_the_truth(self):
        msg = H.sync({"lockdown": True, "lan": True})
        self.assertIn("al día", msg)
        self.assertEqual(self.sys.tables, {H.TABLE, H.LAN_TABLE})
        want = sorted([("-4", H.RULE_TUNNEL, n) for n in H.LAN4] + [("-4", H.RULE_MAIN, n) for n in H.LAN4]
                      + [("-6", H.RULE_TUNNEL, n) for n in H.LAN6] + [("-6", H.RULE_MAIN, n) for n in H.LAN6])
        self.assertEqual(self.sys.lan_rules(), want)
        fw = self.fw()
        self.assertEqual((fw["lockdown"], fw["lan_dns_mark"], fw["lan_rules"], fw["nym"]), (True, True, 4, False))
        self.assertEqual((self.st / "lockdown").read_text(), "1\n")
        self.assertEqual((self.st / "lan").read_text(), "1\n")
        # Repetirlo no quita las reglas ni un instante
        self.sys.cmds.clear()
        H.sync({"lockdown": True, "lan": True})
        self.assertFalse(any(c[:4] == ["ip", "-4", "rule", "del"] for c in self.sys.cmds))
        # Kill switch fuera: la tabla se borra de verdad y el informe lo dice
        H.sync({"lockdown": False, "lan": True})
        self.assertNotIn(H.TABLE, self.sys.tables)
        self.assertFalse(self.fw()["lockdown"])
        H.sync({"lockdown": False, "lan": False})
        self.assertEqual((self.sys.tables, self.sys.rules, self.fw()["lan_rules"]), (set(), [], 0))

    def test_missing_rule_is_rebuilt(self):
        H.sync({"lockdown": False, "lan": True})
        self.sys.rules.remove(("-4", H.RULE_MAIN, "192.168.0.0/16", "main"))
        H.sync({"lockdown": False, "lan": True})
        self.assertEqual(self.fw()["lan_rules"], 4)
        self.assertEqual(len(self.sys.rules), 12)

    def test_rules_text(self):
        """Lo que se manda a nft y a ip: las reglas que arreglan lo de ismael."""
        rules = H.LOCKDOWN_RULES
        self.assertLess(rules.index("ct direction reply accept"), rules.index("counter reject"))
        self.assertIn("type route hook output priority -160", H.LAN_RULES)
        # Todo lo que va a la red local lleva la marca (no solo el DNS), salvo lo que va a lo
        self.assertIn("ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } meta mark set 0x14d",
                      H.LAN_RULES)
        self.assertIn("ip6 daddr { fc00::/7, fe80::/10 } meta mark set 0x14d", H.LAN_RULES)
        self.assertLess(H.LAN_RULES.index('oifname "lo" return'), H.LAN_RULES.index("meta mark set"))
        H.apply_lan(True)
        adds = [c for c in self.sys.cmds if c[:4] == ["ip", "-4", "rule", "add"]]
        self.assertIn(["ip", "-4", "rule", "add", "pref", "32700", "to", "192.168.0.0/16", "lookup", "333",
                       "suppress_prefixlength", "0"], adds)
        self.assertIn(["ip", "-4", "rule", "add", "pref", "32701", "to", "192.168.0.0/16", "lookup", "main"], adds)
        self.assertLess(H.RULE_MAIN, 32764)  # antes que «lookup main suppress_prefixlength 0» de nym-vpnd

    def test_guard_is_scheduled_once_with_systemd_run(self):
        H.sync({"lockdown": True, "lan": True, "guard": "ab12cd34ef56ab78", "guard_seconds": 150, "guard_kind": "connect"})
        runs = [c for c in self.sys.cmds if c[0] == "systemd-run"]
        self.assertEqual(len(runs), 1)
        self.assertIn("--on-active=150s", runs[0])
        self.assertEqual(runs[0][-3:], [H.HELPER, "revert", "ab12cd34ef56ab78"])
        g = json.loads((self.st / "guard.json").read_text())
        self.assertEqual((g["token"], g["kind"], g["deadline"] - g["t"]), ("ab12cd34ef56ab78", "connect", 150))
        # La vigilancia vuelve a mandar el mismo token: no se reprograma
        H.sync({"lockdown": True, "lan": True, "guard": "ab12cd34ef56ab78"})
        self.assertEqual(len([c for c in self.sys.cmds if c[0] == "systemd-run"]), 1)
        # Tiempos fuera de rango y tokens raros
        H.sync({"lockdown": True, "lan": True, "guard": "0011223344556677", "guard_seconds": 5})
        self.assertIn("--on-active=60s", [c for c in self.sys.cmds if c[0] == "systemd-run"][-1])
        n = len([c for c in self.sys.cmds if c[0] == "systemd-run"])
        H.sync({"lockdown": True, "lan": True, "guard": "; rm -rf /"})
        self.assertEqual(len([c for c in self.sys.cmds if c[0] == "systemd-run"]), n)


class HelperRevertTests(HelperBase):
    def setUp(self):
        super().setUp()
        self.sys.tables.add("nym")
        H.set_flag("asb_direct", True)
        self.sys.tables.add(H.ASB_TABLE)
        H.sync({"lockdown": True, "lan": True, "guard": "feedfacecafebeef", "guard_kind": "connect"})

    def test_unconfirmed_change_is_undone(self):
        msg = H.revert("feedfacecafebeef", sleep=lambda s: None)
        self.assertIn("deshecho", msg)
        self.assertIn(["auto-connect", "set", "off"], self.sys.vpnc)
        self.assertIn(["disconnect"], self.sys.vpnc)
        self.assertEqual((self.sys.tables, self.sys.rules), (set(), []))
        for f in ("lockdown", "lan", "asb_direct"):
            self.assertEqual((self.st / f).read_text(), "0\n")
        self.assertFalse((self.st / "guard.json").exists())
        self.assertEqual(json.loads((self.st / "revert.json").read_text())["token"], "feedfacecafebeef")
        self.assertFalse(self.fw()["lockdown"] or self.fw()["nym"])

    def test_confirmed_change_stays(self):
        (self.st / "confirm").write_text('{"token": "feedfacecafebeef"}')
        self.assertIn("confirmado", H.revert("feedfacecafebeef"))
        self.assertEqual(self.sys.vpnc, [])
        self.assertIn(H.TABLE, self.sys.tables)
        self.assertFalse((self.st / "guard.json").exists())
        self.assertFalse((self.st / "revert.json").exists())

    def test_old_token_does_nothing(self):
        self.assertIn("Nada", H.revert("0000000000000000"))
        self.assertEqual(self.sys.vpnc, [])

    def test_stuck_nym_firewall_is_removed_by_force(self):
        """Si nym-vpnd no suelta su cortafuegos (colgado), se para y se borran su tabla y sus reglas de rutas."""
        self.sys.nym_sticks = True
        H.revert("feedfacecafebeef", sleep=lambda s: None)
        self.assertIn(["systemctl", "stop", "nym-vpnd.service"], self.sys.cmds)
        self.assertIn(["nft", "delete", "table", "inet", "nym"], self.sys.cmds)
        self.assertIn(["ip", "-4", "rule", "del", "not", "fwmark", "0x14d", "table", "333"], self.sys.cmds)
        self.assertNotIn("nym", self.sys.tables)

    def test_reboot_in_the_middle_reverts_after_boot(self):
        self.sys.tables.clear()
        self.sys.rules.clear()
        self.sys.cmds.clear()
        H.boot()
        self.assertEqual(self.sys.tables, set())  # ni bloqueo ni reglas
        self.assertEqual((self.st / "lockdown").read_text(), "0\n")
        run = [c for c in self.sys.cmds if c[0] == "systemd-run"]
        self.assertEqual((len(run), run[0][-1]), (1, "feedfacecafebeef"))
        self.assertIn("--on-active=60s", run[0])

    def test_boot_without_guard_restores_lockdown_and_lan(self):
        (self.st / "confirm").write_text('{"token": "feedfacecafebeef"}')
        H.set_flag("asb_direct", False)
        self.sys.tables.clear()
        self.sys.rules.clear()
        H.boot()
        self.assertEqual(self.sys.tables, {H.TABLE, H.LAN_TABLE})
        self.assertEqual(len(self.sys.rules), 12)


class HelperRequestTests(HelperBase):
    def test_request_follows_a_newer_request(self):
        """Si mientras se atiende una petición llega otra (systemd no relanza la unidad), se atiende también."""
        (self.st / "request").write_text(json.dumps({"action": "sync", "id": "a", "lockdown": True, "lan": True}))
        real = H.sync

        def sync_then_new(req):
            out = real(req)
            if req["id"] == "a":
                (self.st / "request").write_text(json.dumps({"action": "sync", "id": "b", "lockdown": False, "lan": False}))
            return out
        with patch.object(H, "sync", sync_then_new):
            H.request()
        self.assertEqual(json.loads((self.st / "status.json").read_text())["id"], "b")
        self.assertEqual(self.sys.tables, set())

    def test_old_panel_lockdown_request_still_works(self):
        (self.st / "request").write_text(json.dumps({"action": "lockdown", "on": True, "id": "x"}))
        H.request()
        self.assertIn(H.TABLE, self.sys.tables)
        self.assertTrue(self.fw()["lockdown"])


class PanelGuardTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.dir / "helper"
        self.state.mkdir()
        for f in ("request", "confirm"):
            (self.state / f).write_text("")
        for name, value in (("STATE", self.state), ("SETTINGS", self.dir / "nym.json"),
                            ("NYMVPNC", str(self.dir / "no-nym-vpnc"))):
            self.enterContext(patch.object(N, name, value))
        self.enterContext(patch.dict(N._confirm, t=0.0))
        self.enterContext(patch.dict(N._sync, t=0.0))

    def guard(self, kind, age):
        (self.state / "guard.json").write_text(json.dumps({"token": "abcdabcdabcdabcd", "t": int(time.time() - age),
                                                           "deadline": int(time.time() + 100), "kind": kind}))

    def confirmed(self):
        return (self.state / "confirm").read_text().strip() and json.loads((self.state / "confirm").read_text())["token"]

    def test_config_change_is_confirmed_by_the_next_request(self):
        self.guard("config", age=2)
        self.assertFalse(N.try_confirm())  # recién aplicado: aún no vale
        self.guard("config", age=N.CONFIRM_AFTER + 1)
        self.assertTrue(N.try_confirm())
        self.assertEqual(self.confirmed(), "abcdabcdabcdabcd")
        self.assertFalse(N.try_confirm(now=time.time() + 10))  # ya confirmado

    def test_connect_is_confirmed_only_once_connected(self):
        self.guard("connect", age=30)
        self.assertFalse(N.try_confirm(status_fn=lambda: (0, "State: Connecting wg to x")))
        self.assertFalse(self.confirmed())
        N._confirm["t"] = 0
        self.assertTrue(N.try_confirm(status_fn=lambda: (0, "State: Connected wg to 1.2.3.4:1 [a] → 5.6.7.8:1 [b]")))
        self.assertEqual(self.confirmed(), "abcdabcdabcdabcd")

    def test_browser_seen_never_breaks_a_request(self):
        (self.state / "guard.json").write_text("basura")
        N.browser_seen()
        with patch.object(N, "try_confirm", side_effect=RuntimeError("x")):
            N.browser_seen()

    def test_reverted_change_turns_nym_off_once(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "revert.json").write_text(json.dumps({"t": 1700000000, "reason": "sin confirmar"}))
        r = N.reverted()
        self.assertEqual(r["reason"], "sin confirmar")
        s = N.settings()
        self.assertEqual((s["enabled"], s["reverted_seen"]), (False, 1700000000))
        (self.dir / "nym.json").write_text(json.dumps(dict(s, enabled=True)))  # se vuelve a conectar después
        N.reverted()
        self.assertTrue(N.settings()["enabled"])

    def test_disconnect_confirms_the_pending_guard(self):
        """Desconectar ya es lo seguro: no tiene que salir luego «se deshizo solo»."""
        self.guard("connect", age=1)
        with patch.object(N, "helper_job", lambda: {}):
            N.disconnect()
        self.assertEqual(self.confirmed(), "abcdabcdabcdabcd")
        req = json.loads((self.state / "request").read_text())
        self.assertEqual((req["lockdown"], req["lan"], req["guard"]), (False, True, "abcdabcdabcdabcd"))

    def test_watch_resyncs_when_reality_differs(self):
        self.enterContext(patch.object(N, "lan_live", lambda: {"order": True, "tunnel": []}))
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        now = time.time()
        (self.state / "firewall.json").write_text(json.dumps({"t": int(now), "lockdown": True, "lan_rules": 4}))
        self.assertFalse(N.net_check(now=now + 61))
        (self.state / "firewall.json").write_text(json.dumps({"t": int(now), "lockdown": True, "lan_rules": 0}))
        self.assertTrue(N.net_check(now=now + 61))
        req = json.loads((self.state / "request").read_text())
        self.assertEqual((req["action"], req["lockdown"], req["lan"]), ("sync", True, True))
        # Nym desactivado y el bloqueo sigue puesto: se quita (las reglas de la red local se quedan)
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=False)))
        (self.state / "firewall.json").write_text(json.dumps({"t": int(now), "lockdown": True, "lan_rules": 4}))
        N._sync["t"] = 0
        self.assertTrue(N.net_check(now=now + 61))
        req = json.loads((self.state / "request").read_text())
        self.assertEqual((req["lockdown"], req["lan"]), (False, True))
        # Sin «Permitir la red local», las reglas sobran: se quitan
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, allow_lan=False)))
        (self.state / "firewall.json").write_text(json.dumps({"t": int(now), "lockdown": False, "lan_rules": 4}))
        N._sync["t"] = 0
        self.assertTrue(N.net_check(now=now + 61))
        self.assertEqual(json.loads((self.state / "request").read_text())["lan"], False)

    def test_watch_resyncs_after_a_nym_reconnect(self):
        """Tras reconectar, las reglas de nym-vpnd quedan delante o cambian las rutas del túnel: se repasa."""
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        now = time.time()
        fw = {"t": int(now), "lockdown": True, "lan_rules": 4, "lan_order": True, "lan_tunnel": ["10.1.0.1/32"]}
        (self.state / "firewall.json").write_text(json.dumps(fw))
        self.assertFalse(N.net_check(now=now + 61, live={"order": True, "tunnel": ["10.1.0.1/32"]}))
        self.assertTrue(N.net_check(now=now + 61, live={"order": False, "tunnel": ["10.1.0.1/32"]}))
        N._sync["t"] = 0
        self.assertTrue(N.net_check(now=now + 61, live={"order": True, "tunnel": ["10.1.13.120/32"]}))

    def test_lan_live_reads_rule_order_and_tunnel_routes(self):
        rules = [{"priority": 0, "src": "all", "table": "local"},
                 {"priority": 32698, "src": "all", "table": "main", "suppress_prefixlen": 0},
                 {"priority": 32699, "not": None, "src": "all", "fwmark": "0x14d", "table": "333"},
                 {"priority": 32700, "src": "all", "dst": "10.0.0.0", "dstlen": 8, "table": "333",
                  "suppress_prefixlen": 0},
                 {"priority": 32701, "src": "all", "dst": "10.0.0.0", "dstlen": 8, "table": "main"},
                 {"priority": 32766, "src": "all", "table": "main"}]
        routes = [{"dst": "default", "dev": "tun1"}, {"dst": "10.1.13.120", "dev": "tun1"}]
        fake = lambda *a: rules if "rule" in a else routes  # noqa: E731
        self.assertEqual(N.lan_live(fake), {"order": False, "tunnel": ["10.1.13.120/32"]})
        rules[1]["priority"], rules[2]["priority"] = 32764, 32765
        self.assertTrue(N.lan_live(fake)["order"])
        self.assertIsNone(N.lan_live(lambda *a: None))


class HelperOrderTests(HelperBase):
    """nym-vpnd añade sus reglas sin prioridad: al reconectar quedan delante de las nuestras (lo de ismael)."""

    def test_rules_are_moved_ahead_of_nym_after_a_reconnect(self):
        self.sys.nym_connects()
        H.sync({"lockdown": False, "lan": True})
        self.assertTrue(self.fw()["lan_order"])
        self.sys.nym_connects()  # reconexión (p. ej. al poner el DNS de la red local)
        nym = [p for f, p, n, t in self.sys.rules if f == "-4" and n is None]
        self.assertEqual(sorted(nym), [32698, 32699])  # justo delante de las nuestras (32700)
        H.report()
        self.assertFalse(self.fw()["lan_order"])
        self.sys.cmds.clear()
        H.sync({"lockdown": False, "lan": True})
        fw = self.fw()
        self.assertEqual((fw["lan_order"], fw["lan_rules"]), (True, 4))
        ours = [(p, t) for f, p, n, t in self.sys.rules if f == "-4" and n is not None]
        self.assertEqual(sorted(set(ours)), [(32696, "333"), (32697, "main")])
        self.assertEqual(len(ours), 8)
        # Las nuevas se ponen antes de quitar las viejas: nunca falta ninguna
        cmds = [c for c in self.sys.cmds if c[:3] == ["ip", "-4", "rule"]]
        self.assertLess(max(i for i, c in enumerate(cmds) if c[3] == "add"),
                        min(i for i, c in enumerate(cmds) if c[3] == "del"))
        # Repetirlo con todo en orden no toca nada
        self.sys.cmds.clear()
        H.sync({"lockdown": False, "lan": True})
        self.assertFalse([c for c in self.sys.cmds if c[:3] == ["ip", "-4", "rule"] and c[3] != "show"])
        # Quitar la red local quita las nuestras estén donde estén, y deja las de nym-vpnd
        H.sync({"lockdown": False, "lan": False})
        self.assertEqual(self.sys.lan_rules(), [])
        self.assertEqual(len([r for r in self.sys.rules if r[0] == "-4"]), 2)

    def test_tunnel_routes_are_not_marked(self):
        self.sys.routes["-4"] = [{"dst": "default", "dev": "tun1"}, {"dst": "10.1.13.120", "dev": "tun1"},
                                 {"dst": "10.1.13.121", "dev": "tun1"}, {"dst": "8.8.8.8", "dev": "tun1"}]
        self.sys.routes["-6"] = [{"dst": "fd00::1", "dev": "tun1"}]
        texts = []
        real = self.sys.__call__

        def spy(cmd, **kw):
            if cmd[:3] == ["nft", "-f", "-"]:
                texts.append(kw.get("input"))
            return real(cmd, **kw)
        with patch.object(H, "run", spy):
            H.sync({"lockdown": False, "lan": True})
        lan = next(t for t in texts if H.LAN_TABLE in t)
        self.assertIn("ip daddr { 10.1.13.120/31 } return", lan)
        self.assertIn("ip6 daddr { fd00::1/128 } return", lan)
        self.assertLess(lan.index("return"), lan.index("meta mark set"))
        self.assertEqual(self.fw()["lan_tunnel"], ["10.1.13.120/31", "fd00::1/128"])

    def test_without_ipv6_ipv4_still_works(self):
        self.sys.no_ipv6 = True
        H.sync({"lockdown": False, "lan": True})
        self.assertEqual(self.fw()["lan_rules"], 4)
        self.assertEqual({f for f, p, n in self.sys.lan_rules()}, {"-4"})


# ----------------------------------------------------------------- red de verdad ---
def userns_ok():
    if not (shutil.which("unshare") and shutil.which("nft") and shutil.which("ip")):
        return False
    r = subprocess.run(["unshare", "-Urn", "sh", "-c", "ip link add d0 type dummy && nft add table inet t"],
                       capture_output=True)
    return r.returncode == 0


# Copia reducida de la tabla de nym-vpnd conectado con «allow LAN» (orden de nym-firewall/src/linux.rs): lo, túnel
# dividido (ct mark 0xf42), DNS solo por el túnel, el túnel, la red local y rechazo del resto.
NYM_TABLE = """table inet nym {
  chain mangle { type route hook output priority mangle; policy accept;
    meta mark 0x14d ct mark set 0xf42
  }
  chain input { type filter hook input priority 0; policy drop;
    iifname "lo" accept
    ct mark 0xf42 accept
    iifname "tun1" accept
    ip saddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } accept
  }
  chain output { type filter hook output priority 0; policy drop;
    oifname "lo" accept
    ct mark 0xf42 accept
    oifname "tun1" ip daddr 9.9.9.9 udp dport 53 accept
    udp dport 53 reject
    tcp dport 53 reject with tcp reset
    oifname "tun1" accept
    ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } accept
    reject
  }
  chain nat { type nat hook postrouting priority srcnat; policy accept;
    oifname != "lo" ct mark 0xf42 masquerade
  }
}
"""

NET_SCRIPT = r"""set -e
ip link set lo up
ip link add eth0 type dummy; ip link set eth0 up; ip addr add 192.168.1.10/24 dev eth0
ip route add default via 192.168.1.1 dev eth0
ip link add tun1 type dummy; ip link set tun1 up; ip addr add 10.1.0.2/32 dev tun1
ip route add default dev tun1 table 333
ip route add 10.1.0.1/32 dev tun1 table 333
ip rule add pref 32764 lookup main suppress_prefixlength 0
ip rule add pref 32765 not fwmark 0x14d lookup 333
nft -f "$1"
"""


@unittest.skipUnless(userns_ok(), "sin espacios de nombres de red sin root (unshare -Urn)")
class NetnsTests(unittest.TestCase):
    """En un espacio de nombres de red propio (no toca la red de este equipo)."""

    def run_ns(self, body, with_ours):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "nym.nft").write_text(NYM_TABLE)
        (d / "lock.nft").write_text(H.LOCKDOWN_RULES)
        (d / "lan.nft").write_text(H.LAN_RULES)
        rules = "".join(f"ip -4 rule add pref {H.RULE_TUNNEL} to {n} lookup 333 suppress_prefixlength 0\n"
                        f"ip -4 rule add pref {H.RULE_MAIN} to {n} lookup main\n" for n in H.LAN4)
        ours = (f'nft -f {d}/lock.nft\nnft -f {d}/lan.nft\n{rules}' if with_ours else "")
        script = NET_SCRIPT + ours + body
        r = subprocess.run(["unshare", "-Urn", "sh", "-c", script, "sh", str(d / "nym.nft")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def route(self, out, dst):
        line = next(ln for ln in out.splitlines() if ln.startswith(dst))
        return line

    def test_routing_lan_tunnel_and_internet(self):
        body = "for d in 192.168.1.50 192.168.5.7 10.20.0.9 172.20.1.1 10.1.0.1 8.8.8.8; do ip route get $d; done\n"
        before = self.run_ns(body, with_ours=False)
        # El fallo de ismael: otra 192.168.x se iba por el túnel
        self.assertIn("dev tun1", self.route(before, "192.168.5.7"))
        after = self.run_ns(body, with_ours=True)
        self.assertIn("dev eth0", self.route(after, "192.168.1.50"))
        self.assertIn("via 192.168.1.1 dev eth0", self.route(after, "192.168.5.7"))
        self.assertIn("via 192.168.1.1 dev eth0", self.route(after, "10.20.0.9"))
        self.assertIn("via 192.168.1.1 dev eth0", self.route(after, "172.20.1.1"))
        self.assertIn("dev tun1", self.route(after, "10.1.0.1"))  # la pasarela privada del túnel sigue en el túnel
        self.assertIn("dev tun1", self.route(after, "8.8.8.8"))   # internet, por Nym

    def test_lan_dns_passes_nym_firewall_and_public_dns_does_not(self):
        send = ("python3 -c \"import socket,sys\n"
                "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
                "try:\n s.sendto(b'x',(sys.argv[1],53)); print('sent', sys.argv[1])\n"
                "except OSError as e: print('blocked', sys.argv[1], e.errno)\" ")
        body = (send + "192.168.1.1\n" + send + "192.168.7.1\n" + send + "8.8.8.8\n"
                "nft list chain inet nym output\n")
        without = self.run_ns(body, with_ours=False)
        self.assertIn("blocked 192.168.1.1", without)  # sin la marca, nym-vpnd rechaza el DNS de la red local
        out = self.run_ns(body, with_ours=True)
        self.assertIn("sent 192.168.1.1", out)
        self.assertIn("sent 192.168.7.1", out)
        self.assertIn("blocked 8.8.8.8", out)  # el DNS de internet sigue sin salir fuera del túnel

    def test_kill_switch_loads_and_is_really_removed(self):
        """Las tablas del ayudante cargan en nftables de verdad junto a la de nym-vpnd, y quitar el bloqueo lo quita."""
        body = ("nft list table inet atomic_market_nym >/dev/null && echo lock-on\n"
                "nft delete table inet atomic_market_nym && echo lock-off\n"
                "nft list table inet atomic_market_nym >/dev/null 2>&1 || echo lock-gone\n")
        out = self.run_ns(body, with_ours=True)
        self.assertIn("lock-on", out)
        self.assertIn("lock-gone", out)


# Lo que había hasta v1.0.22: solo el DNS hacia la red local llevaba la marca.
OLD_LAN_RULES = """table inet atomic_market_lan {
  chain output {
    type route hook output priority -160; policy accept;
    ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } meta l4proto { tcp, udp } th dport 53 meta mark set 0x14d
  }
}
"""

# Por dónde sale cada paquete de verdad (tras el NAT de nym-vpnd): interfaz . origen . destino.
PROBE = """table inet probe {
  set seen { type ifname . ipv4_addr . ipv4_addr; flags dynamic; }
  chain post { type filter hook postrouting priority 300; policy accept;
    meta nfproto ipv4 add @seen { oifname . ip saddr . ip daddr }
  }
}
"""

BASE = r"""set -e
ip link set lo up
ip link add eth0 type dummy; ip link set eth0 up; ip addr add 192.168.1.10/24 dev eth0
ip route add default via 192.168.1.1 dev eth0
ip link add tun1 type dummy; ip link set tun1 up; ip addr add 10.1.0.2/32 dev tun1
ip route add default dev tun1 table 333
ip route add 10.1.0.1/32 dev tun1 table 333
nft -f "$1/probe.nft"
"""
# nym-vpnd conecta: sus reglas SIN prioridad (el kernel les da la de la primera regla menos uno) y su cortafuegos.
NYM_CONNECT = """ip rule add not fwmark 0x14d lookup 333
ip rule add lookup main suppress_prefixlength 0
nft -f "$1/nym.nft"
"""
NYM_DISCONNECT = """ip rule del not fwmark 0x14d lookup 333
ip rule del lookup main suppress_prefixlength 0
"""
SEND = r"""python3 - <<'PY'
import socket
for dst, port, src in (("192.168.1.50", 9, None), ("192.168.5.7", 9, None), ("192.168.5.7", 9, "192.168.1.10"),
                       ("10.20.0.9", 9, None), ("172.20.1.1", 9, None), ("10.1.0.1", 9, None),
                       ("8.8.8.8", 443, None), ("192.168.1.53", 53, None), ("192.168.7.1", 53, None),
                       ("8.8.8.8", 53, None)):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if src:
        s.bind((src, 0))
    try:
        s.sendto(b"x", (dst, port)); print("sent", dst, port, src or "")
    except OSError as e:
        print("blocked", dst, port, src or "", e.errno)
PY
ip rule
nft list set inet probe seen
"""


@unittest.skipUnless(userns_ok(), "sin espacios de nombres de red sin root (unshare -Urn)")
class NetnsReconnectTests(unittest.TestCase):
    """Paquetes de verdad (UDP) con las reglas de nym-vpnd añadidas como lo hace nym-vpnd (sin prioridad), antes y
    después de las nuestras: la reconexión deja las suyas delante."""

    def run_ns(self, steps, lan_nft):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "nym.nft").write_text(NYM_TABLE)
        (d / "probe.nft").write_text(PROBE)
        (d / "lan.nft").write_text(lan_nft)
        ours = f'nft -f "$1/lan.nft"\n' + "".join(
            f"ip -4 rule add pref {H.RULE_TUNNEL} to {n} lookup 333 suppress_prefixlength 0\n"
            f"ip -4 rule add pref {H.RULE_MAIN} to {n} lookup main\n" for n in H.LAN4)
        script = BASE + "".join({"nym": NYM_CONNECT, "ours": ours, "off": NYM_DISCONNECT}[x] for x in steps) + SEND
        r = subprocess.run(["unshare", "-Urn", "sh", "-c", script, "sh", str(d)], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def out(self, text, dst, src="192.168.1.10"):
        """Interfaz por la que salió el paquete hacia dst (con ese origen)."""
        hits = re.findall(rf'"(\w+)" \. ([\d.]+) \. {re.escape(dst)}\b', text)
        return sorted({f"{i} {s}" for i, s in hits})

    def test_a_reconnect_breaks_the_old_approach(self):
        first = self.run_ns(["nym", "ours"], OLD_LAN_RULES)
        self.assertEqual(self.out(first, "192.168.5.7"), ["eth0 192.168.1.10"])  # recién puesto: bien
        out = self.run_ns(["nym", "ours", "off", "nym"], OLD_LAN_RULES)  # reconexión
        self.assertRegex(out, r"32698:\s+from all lookup main suppress_prefixlength 0")
        self.assertRegex(out, r"32699:\s+not from all fwmark 0x14d lookup 333")
        self.assertIn("eth0 192.168.1.10", self.out(out, "192.168.1.50"))  # su propia subred sigue
        self.assertNotIn("eth0 192.168.1.10", self.out(out, "192.168.5.7"))  # otra 192.168.x: al túnel (el fallo)

    def assert_lan_and_tunnel(self, out):
        for dst in ("192.168.1.50", "192.168.5.7", "10.20.0.9", "172.20.1.1", "192.168.1.53", "192.168.7.1"):
            self.assertEqual(self.out(out, dst), ["eth0 192.168.1.10"], dst)
        self.assertIn("sent 192.168.5.7 9 192.168.1.10", out)  # como la respuesta del panel a otra subred
        self.assertEqual(self.out(out, "10.1.0.1"), ["tun1 10.1.0.2"])  # el otro extremo del túnel, en el túnel
        self.assertEqual(self.out(out, "8.8.8.8"), ["tun1 10.1.0.2"])   # internet, por Nym
        self.assertIn("blocked 8.8.8.8 53", out)  # el DNS de internet no sale fuera del túnel
        self.assertIn("sent 192.168.1.53 53", out)  # el DNS de la red local sí, por eth0

    def test_b_new_approach_works_in_any_order(self):
        for steps in (["nym", "ours"], ["nym", "ours", "off", "nym"], ["ours", "nym"],
                      ["nym", "ours", "off", "nym", "off", "nym"]):
            with self.subTest(steps=steps):
                self.assert_lan_and_tunnel(self.run_ns(steps, H.lan_rules_text(["10.1.0.1/32"])))

    def test_c_tunnel_end_stays_in_the_tunnel_even_without_the_exclusion(self):
        """Aunque la ruta del túnel aún no esté excluida de la marca (reconexión con direcciones nuevas), nuestra regla
        «lookup 333 suppress_prefixlength 0» la mantiene en el túnel."""
        self.assert_lan_and_tunnel(self.run_ns(["nym", "ours", "off", "nym"], H.lan_rules_text()))

    def test_d_without_nym_nothing_changes(self):
        out = self.run_ns(["ours"], H.lan_rules_text())
        for dst in ("192.168.5.7", "8.8.8.8", "192.168.1.53"):
            self.assertEqual(self.out(out, dst), ["eth0 192.168.1.10"], dst)

    def test_helper_with_the_real_ip_and_nft(self):
        """El ayudante de verdad (ip -j, nft) en el espacio de nombres: pone, ve la reconexión, reordena y quita."""
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "nym.nft").write_text(NYM_TABLE)
        (d / "probe.nft").write_text(PROBE)
        code = f"""
import importlib.util, json, subprocess
spec = importlib.util.spec_from_file_location("h", {str(ROOT / "scripts" / "nym-helper.py")!r})
H = importlib.util.module_from_spec(spec); spec.loader.exec_module(H)
sh = lambda c: subprocess.run(c, shell=True, check=True)
H.apply_lan(True)
print("order1", H.lan_order(), H.lan_rule_count())
sh("ip rule del not fwmark 0x14d lookup 333; ip rule del lookup main suppress_prefixlength 0; "
   "ip rule add not fwmark 0x14d lookup 333; ip rule add lookup main suppress_prefixlength 0")
print("order2", H.lan_order())
H.apply_lan(True)
print("order3", H.lan_order(), H.lan_rule_count(), json.dumps(H.tunnel_routes()))
sh("ip -4 rule; nft list table inet atomic_market_lan")
H.apply_lan(False)
sh("echo AFTER; ip -4 rule")
"""
        script = BASE + NYM_CONNECT + f"python3 -I -u -c {shlex.quote(code)}\n"
        r = subprocess.run(["unshare", "-Urn", "sh", "-c", script, "sh", str(d)], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out, after = r.stdout.split("AFTER")
        self.assertIn("order1 True 4", out)
        self.assertIn("order2 False", out)
        self.assertIn('order3 True 4 [["10.1.0.1/32"], []]', out)
        self.assertRegex(out, r"32696:\s+from all to 192.168.0.0/16 lookup 333 suppress_prefixlength 0")
        self.assertRegex(out, r"32697:\s+from all to 192.168.0.0/16 lookup main")
        self.assertNotIn("32700:", out)
        self.assertIn("ip daddr 10.1.0.1 return", out)
        self.assertNotIn(" to ", after)  # quitadas todas las nuestras
        self.assertIn("not from all fwmark 0x14d lookup 333", after)  # las de nym-vpnd, intactas


def own_cgroup():
    """El cgroup v2 de este proceso si se pueden crear hijos en él (p. ej. el delegado de la sesión de usuario)."""
    try:
        cg = next(ln[3:].strip() for ln in Path("/proc/self/cgroup").read_text().splitlines() if ln.startswith("0::"))
        path = Path("/sys/fs/cgroup") / cg.lstrip("/")
        probe = path / f"amtest-probe-{os.getpid()}"
        probe.mkdir()
        probe.rmdir()
        return path if os.access(path / "cgroup.procs", os.W_OK) else None
    except (OSError, StopIteration):
        return None


# Un «atomic_xmr» con una conexión abierta antes de que Nym conecte (A) y otra después (B); luego Nym conecta con su
# tabla (túnel dividido) y la nuestra. Sale por la sonda: interfaz . origen . destino.
CG_PROG = r"""
import os, socket, subprocess, sys
base, d, mode = sys.argv[1], sys.argv[2], sys.argv[3]
def move(rel):
    open(f"{base}/{rel}/cgroup.procs", "w").write(str(os.getpid()))
sh = lambda c: subprocess.run(c, shell=True, check=True)
move("svc/asb-direct" if mode == "new" else "svc")       # nuevo: nace dentro (atomic_xmr-start antes del exec)
a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); a.connect(("8.8.8.8", 443))   # abierta sin Nym
if mode == "old":
    move("svc/asb-direct")                               # antes: el ayudante lo movía al conectar Nym
sh(f'nft -f {d}/asb.nft')
sh('ip rule add not fwmark 0x14d lookup 333; ip rule add lookup main suppress_prefixlength 0; nft -f ' + d + '/nym.nft')
b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); b.connect(("8.8.4.4", 443))   # abierta con Nym
for s in (a, b):
    s.send(b"x")
move("..")                                               # fuera, para poder borrar los cgroups de la prueba
p = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); p.connect(("1.0.0.1", 443)); p.send(b"x")  # el panel: por Nym
sh("nft list set inet probe seen")
"""


@unittest.skipUnless(userns_ok() and own_cgroup(), "sin espacios de nombres de red ni cgroup propio sin root")
class NetnsCgroupTests(unittest.TestCase):
    """Con un cgroup de verdad (hijo del de esta prueba) y nftables de verdad en un espacio de nombres de red propio:
    el kernel fija el cgroup de un socket al crearlo. El fallo de 117: el atomic_xmr se movía a asb-direct con sus
    conexiones de Tor ya abiertas; al conectar Nym, esas salían por el túnel con la IP de la red local y morían."""

    def run_case(self, mode):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        base = own_cgroup() / f"amtest-{os.getpid()}-{mode}"
        (base / "svc" / "asb-direct").mkdir(parents=True)
        self.addCleanup(lambda: [p.rmdir() for p in (base / "svc" / "asb-direct", base / "svc", base) if p.exists()])
        rel = str(base.relative_to("/sys/fs/cgroup"))
        (d / "nym.nft").write_text(NYM_TABLE)
        (d / "probe.nft").write_text(PROBE)
        (d / "asb.nft").write_text(H.asb_rules([rel + "/svc/asb-direct"]))
        (d / "prog.py").write_text(CG_PROG.replace('move("..")', f'open("{base.parent}/cgroup.procs", "w").write(str(os.getpid()))'))
        script = BASE + f"python3 -I {d}/prog.py {base} {d} {mode}\n"
        r = subprocess.run(["unshare", "-Urn", "sh", "-c", script, "sh", str(d)], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def out(self, text, dst):
        return sorted({f"{i} {s}" for i, s in re.findall(rf'"(\w+)" \. ([\d.]+) \. {re.escape(dst)}\b', text)})

    def test_old_flow_strands_connections_opened_before_nym(self):
        out = self.run_case("old")
        self.assertEqual(self.out(out, "8.8.8.8"), ["tun1 192.168.1.10"])  # al túnel con la IP de la LAN: muerta
        self.assertEqual(self.out(out, "8.8.4.4"), ["eth0 192.168.1.10"])  # las nuevas, bien

    def test_new_flow_born_inside_asb_direct(self):
        out = self.run_case("new")
        self.assertEqual(self.out(out, "8.8.8.8"), ["eth0 192.168.1.10"])  # abierta antes de Nym: sigue directa
        self.assertEqual(self.out(out, "8.8.4.4"), ["eth0 192.168.1.10"])
        self.assertEqual(self.out(out, "1.0.0.1"), ["tun1 10.1.0.2"])     # el resto del servidor, por Nym

    def test_helper_reads_real_nft_listings(self):
        """nym_split() y asb_table() con la salida de verdad de `nft list` (no la de las pruebas falsas)."""
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "nym.nft").write_text(NYM_TABLE)
        (d / "asb.nft").write_text(H.asb_rules(["user.slice"]))
        code = f"""
import importlib.util
spec = importlib.util.spec_from_file_location("h", {str(ROOT / "scripts" / "nym-helper.py")!r})
H = importlib.util.module_from_spec(spec); spec.loader.exec_module(H)
print("before", H.nym_split(), H.asb_table())
import subprocess; subprocess.run(["nft", "-f", {str(d / "nym.nft")!r}], check=True)
subprocess.run(["nft", "-f", {str(d / "asb.nft")!r}], check=True)
print("after", H.nym_split(), H.asb_table())
"""
        r = subprocess.run(["unshare", "-Urn", "python3", "-I", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("before None None", r.stdout)
        self.assertIn("after True ['user.slice']", r.stdout)


if __name__ == "__main__":
    unittest.main()
