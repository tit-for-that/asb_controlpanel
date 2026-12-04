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
        self.rules = []  # (familia, pref, red)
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
        elif cmd[0] == "ip" and cmd[2] == "rule":
            fam, op = cmd[1], cmd[3]
            if op == "add":
                self.rules.append((fam, int(cmd[5]), cmd[7]))
            elif op == "del" and cmd[4] == "pref":
                hit = next((r for r in self.rules if r[0] == fam and r[1] == int(cmd[5])), None)
                code = 0 if hit else 2
                if hit:
                    self.rules.remove(hit)
            elif op == "list":
                out = "".join(f"{p}:\tfrom all to {n} lookup main\n" for f, p, n in self.rules
                              if f == fam and p == int(cmd[5]))
        elif cmd[0].endswith("nym-vpnc"):
            self.vpnc.append(cmd[1:])
            if cmd[1:] == ["disconnect"] and not self.nym_sticks:
                self.tables.discard("nym")
        elif cmd[:2] == ["systemctl", "stop"] and "nym-vpnd.service" in cmd:
            self.tables.discard("nym") if not self.nym_sticks else None
        if check and code:
            raise subprocess.CalledProcessError(code, cmd, "", "fallo")
        return type("R", (), {"returncode": code, "stdout": out, "stderr": ""})()

    def lan_rules(self):
        return sorted((f, p, n) for f, p, n in self.rules)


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
        self.sys.rules.remove(("-4", H.RULE_MAIN, "192.168.0.0/16"))
        H.sync({"lockdown": False, "lan": True})
        self.assertEqual(self.fw()["lan_rules"], 4)
        self.assertEqual(len(self.sys.rules), 12)

    def test_rules_text(self):
        """Lo que se manda a nft y a ip: las reglas que arreglan lo de ismael."""
        rules = H.LOCKDOWN_RULES
        self.assertLess(rules.index("ct direction reply accept"), rules.index("counter reject"))
        self.assertIn("type route hook output priority -160", H.LAN_RULES)
        self.assertIn("ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } meta l4proto "
                      "{ tcp, udp } th dport 53 meta mark set 0x14d", H.LAN_RULES)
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


if __name__ == "__main__":
    unittest.main()
