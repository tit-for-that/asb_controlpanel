"""Red → Nym: nym-vpnc falso, ayudante root con descarga falsa y firma del borrado de dispositivos."""
import hashlib
import importlib.util
import io
import json
import os
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import nym as N  # noqa: E402

spec = importlib.util.spec_from_file_location("nym_helper", ROOT / "scripts" / "nym-helper.py")
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)

PHRASE = ("kiwi ketchup mix canvas curve ribbon congress method feel frozen act annual aunt comfort side joy "
          "mesh palace tennis cannon orange name tortoise piece")
GW1 = "8nZ3aKk5kqbdHGWGCbmjTVrkKoDPpLz9xN4FchQFDeMh"
GW2 = "2xU4CBE6QiiYt6EyBXSALwxkNvM7gqJfjHXaMkjiFmYW"
DEV1 = "BPq3mVFLkJ5dLz6SvAAS5AHGo7oQJwW8c6RQiAWXR1XN"
DEV2 = "5Cg1rS4sVv2dSmEcXzWm1PgU9WXGbDQHx8sJd3k5YbAo"

# nym-vpnc falso: apunta cada orden en calls.jsonl y contesta según state.json.
FAKE = r'''#!/usr/bin/env python3
import json, sys, os
d = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
if args[:2] == ["--table-style", "markdown"]:
    args = args[2:]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
st = json.load(open(os.path.join(d, "state.json")))
if st.get("down"):
    print("Error: Failed to create RPC client\n\nCaused by:\n    0: transport error", file=sys.stderr); sys.exit(1)
cmd = " ".join(args)
out = st.get("out", {}).get(cmd)
if out is None:
    if args[:2] == ["account", "set"]:
        out = "Account set successfully. Welcome to NymVPN!" if st.get("login_ok", True) else "Failed to set account: invalid mnemonic " + args[2].split()[0]
        if not st.get("login_ok", True):
            print(out); sys.exit(1)
    else:
        out = ""
print(out)
'''

STATUS_WG = "State: Connected wg to 51.15.1.2:51822 [%s] → 145.239.3.4:51822 [%s]" % (GW1, GW2)
GW_TABLE = f"""Gateways available for: Wg (2)
| ID | Name | Location | Performance | Exit IPv4 | Exit IPv6 | Build Version |
|----|------|----------|-------------|-----------|-----------|---------------|
| {GW1} | nym-exit-frankfurt-very-long-name-that- | Frankfurt, Hesse [DE] | High (98%) | 51.15.9.9 | N/A | 1.2.3 |
|  | wraps |  |  |  |  |  |
| {GW2} | paris-1 | Paris [FR-IDF] | Medium (61%) | N/A | N/A | 1.2.3 |
"""
DEVICES = f"""| Device ID | Created at | Updated at | Status |
|-----------|------------|------------|--------|
| {DEV1} | 2026-11-01T10:00:00Z | 2026-12-01T10:00:00Z | Active |
| {DEV2} | 2026-10-01T10:00:00Z | 2026-10-02T10:00:00Z | Inactive |
"""
SUMMARY = """NymVpnAccountSummary {
    account: NymVpnAccount { account_addr: "n18cjazlxu7t86s85wal3m7hnk8eq7pcfakhdq53", status: Active },
    subscription: NymVpnAccountSummarySubscription {
        is_active: true,
        active: Some(
            NymVpnSubscription {
                created_on_utc: "2026-01-01",
                valid_until_utc: "2027-01-01T00:00:00Z",
                status: Active,
                kind: OneMonth,
            },
        ),
    },
    devices: NymVpnAccountSummaryDevices {
        active: 2,
        max: 10,
        remaining: 8,
    },
    fair_usage: NymVpnAccountSummaryFairUsage { used_gb: 12, limit_gb: 200 },
}"""


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.dir / "nym-vpnc"
        self.bin.write_text(FAKE.replace("#!/usr/bin/env python3", "#!" + sys.executable))
        self.bin.chmod(0o755)
        self.state = self.dir / "helper"
        self.state.mkdir()
        (self.state / "request").write_text("")
        (self.state / "confirm").write_text("")
        self.tun = self.dir / "tun"
        self.tun.write_text("")
        for name, value in (("NYMVPNC", str(self.bin)), ("STATE", self.state), ("TUN", self.tun),
                            ("SETTINGS", self.dir / "nym.json"), ("UPDATER", self.dir / "updater"),
                            ("PROC", self.dir / "proc")):
            self.enterContext(patch.object(N, name, value))
        (self.dir / "updater").mkdir()
        (self.dir / "proc").mkdir()
        self.enterContext(patch.dict(N._setup, t=0.0))
        self.enterContext(patch.dict(N._asb, t=0.0))
        self.enterContext(patch.dict(N._sync, t=0.0))
        self.enterContext(patch.dict(N._confirm, t=0.0))
        # Ayudante falso: da por hecha al momento la última petición (sync con espera).
        self.enterContext(patch.object(N, "helper_job", self.helper_done))
        N._gw_cache.clear()
        self.fake({})

    def helper_done(self):
        try:
            return {"id": self.request()["id"], "phase": "done"}
        except (OSError, ValueError, KeyError):
            return {}

    def fake(self, st):
        st = dict(st, out={"lan get": "Local network policy: allow", **st.get("out", {})})
        (self.dir / "state.json").write_text(json.dumps(st))

    def calls(self):
        p = self.dir / "calls.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def request(self):
        return json.loads((self.state / "request").read_text())


class ParseTests(unittest.TestCase):
    def test_status_lines(self):
        d = N.parse_status(STATUS_WG)
        self.assertEqual((d["state"], d["mode"], d["entry_id"], d["exit_id"]), ("connected", "dvpn", GW1, GW2))
        self.assertEqual(d["entry_addr"], "51.15.1.2:51822")
        mix = N.parse_status(f"State: Connecting mix to 1.2.3.4 [{GW1}] → 5.6.7.8 [{GW2}], Starting, try #3")
        self.assertEqual((mix["state"], mix["mode"], mix["try"]), ("connecting", "mixnet", 3))
        self.assertEqual(N.parse_status("State: Disconnected")["state"], "disconnected")
        err = N.parse_status("State: Error state: TunDevice")
        self.assertEqual((err["state"], err["reason"]), ("error", "TunDevice"))
        self.assertEqual(N.parse_status("basura")["state"], "unknown")

    def test_points(self):
        self.assertEqual(N.parse_point('Some(Country { two_letter_iso_country_code: "DE" })'), "DE")
        self.assertEqual(N.parse_point("Random"), "")
        self.assertEqual(N.parse_point(f"Gateway {{ identity: {GW1} }}"), "node:" + GW1)

    def test_gateway_table_with_wrapped_names(self):
        gws = N.parse_gateways(GW_TABLE)
        self.assertEqual(len(gws), 2)
        self.assertEqual(gws[0]["name"], "nym-exit-frankfurt-very-long-name-that- wraps")
        self.assertEqual((gws[0]["city"], gws[0]["country"], gws[0]["score"], gws[0]["exit_ipv4"]),
                         ("Frankfurt", "DE", "High", "51.15.9.9"))
        self.assertEqual((gws[1]["country"], gws[1]["exit_ipv4"]), ("FR", ""))

    def test_devices_and_summary(self):
        devs = N.parse_devices(DEVICES)
        self.assertEqual([d["id"] for d in devs], [DEV1, DEV2])
        self.assertEqual(devs[1]["status"], "Inactive")
        s = N.parse_summary(SUMMARY)
        self.assertEqual((s["active"], s["devices_active"], s["devices_max"], s["devices_remaining"]), (True, 2, 10, 8))
        self.assertEqual((s["valid_until"], s["kind"], s["used_gb"], s["limit_gb"]),
                         ("2027-01-01T00:00:00Z", "OneMonth", 12, 200))


class PanelTests(Base):
    def test_defaults_allow_lan_and_kill_switch(self):
        s = N.settings()
        self.assertEqual((s["mode"], s["entry"], s["exit"], s["allow_lan"], s["killswitch"], s["asb_direct"],
                          s["enabled"]), ("dvpn", "", "", True, True, True, False))
        (self.dir / "nym.json").write_text('{"allow_lan": "no", "mode": "mixnet"}')  # tipos raros: se ignoran
        self.assertEqual((N.settings()["allow_lan"], N.settings()["mode"]), (True, "mixnet"))

    def test_connect_applies_defaults_and_asks_for_lockdown(self):
        self.fake({"out": {"status": "State: Disconnected"}})
        r = N.act({"action": "connect"})
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls(), [["lan", "set", "allow"], ["tunnel", "set", "--two-hop", "on"],
                                        ["gateway", "set", "--entry-random", "--exit-random"],
                                        ["dns", "custom", "get"], ["lan", "get"],
                                        ["auto-connect", "set", "on"], ["connect"]])
        req = self.request()
        self.assertEqual((req["action"], req["lockdown"], req["lan"], req["guard_kind"]), ("sync", True, True, "connect"))
        self.assertRegex(req["guard"], r"^[0-9a-f]{16}$")
        self.assertTrue(N.settings()["enabled"])

    def test_connect_without_kill_switch_does_not_lock(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, killswitch=False)))
        N.act({"action": "connect"})
        self.assertEqual((self.request()["lockdown"], self.request()["lan"]), (False, True))

    def test_connect_refuses_if_lan_not_verified(self):
        """Si nym-vpnd no dice «allow» tras «lan set allow», no se conecta (ni se pide nada al ayudante)."""
        self.fake({"out": {"status": "State: Disconnected", "lan get": "Local network policy: block"}})
        with self.assertRaises(N.NymError) as cm:
            N.act({"action": "connect"})
        self.assertIn("red local", str(cm.exception))
        self.assertNotIn(["connect"], self.calls())
        self.assertEqual((self.state / "request").read_text(), "")
        self.assertFalse(N.settings()["enabled"])

    def test_connect_refuses_without_helper_answer(self):
        """Sin respuesta del ayudante (reglas de la red local y vuelta atrás), no se conecta y se deja todo quitado."""
        self.fake({"out": {"status": "State: Disconnected"}})
        with patch.object(N, "helper_job", lambda: {}), patch.object(N.time, "sleep", lambda s: None), \
                patch.object(N.time, "time", side_effect=[1000.0 + i for i in range(400)]):
            with self.assertRaises(N.NymError) as cm:
                N.act({"action": "connect"})
        self.assertIn("no ha contestado", str(cm.exception))
        self.assertNotIn(["connect"], self.calls())
        self.assertIn(["auto-connect", "set", "off"], self.calls())
        self.assertFalse(N.settings()["enabled"])
        self.assertEqual((self.request()["lockdown"], self.request()["lan"]), (False, True))

    def test_failed_connect_removes_the_lock(self):
        """El fallo de v1.0.19: «connect» falla después de pedir el bloqueo y el bloqueo se quedaba puesto."""
        self.fake({"out": {"status": "State: Disconnected"}})
        real = N.must

        def must(*args, **kw):
            if args == ("connect",):
                raise N.NymError("nym-vpnd no ha contestado a tiempo")
            return real(*args, **kw)
        with patch.object(N, "must", must):
            with self.assertRaises(N.NymError):
                N.act({"action": "connect"})
        self.assertFalse(N.settings()["enabled"])
        self.assertEqual((self.request()["lockdown"], self.request()["lan"], self.request()["guard"]), (False, True, ""))

    def test_kill_switch_off_while_disabled_still_removes_lock(self):
        """Con Nym desactivado, quitar el kill switch también quita un bloqueo que se hubiera quedado puesto."""
        (self.state / "lockdown").write_text("1\n")
        self.fake({"out": {"status": "State: Disconnected"}})
        N.act({"action": "config", "killswitch": False})
        self.assertEqual((self.request()["action"], self.request()["lockdown"], self.request()["guard"]), ("sync", False, ""))

    def test_lan_dns(self):
        self.fake({"out": {"status": "State: Disconnected"}})
        N.act({"action": "config", "lan_dns": "192.168.1.1, 10.0.0.53"})
        self.assertIn(["dns", "custom", "set", "--plain", "192.168.1.1", "--plain", "10.0.0.53"], self.calls())
        self.assertIn(["dns", "custom", "enable"], self.calls())
        self.assertEqual(N.settings()["lan_dns"], "192.168.1.1 10.0.0.53")
        for bad in ("9.9.9.9", "127.0.0.1", "nombre", "10.0.0.1 10.0.0.2 10.0.0.3 10.0.0.4"):
            with self.subTest(bad=bad), self.assertRaises(N.NymError):
                N.act({"action": "config", "lan_dns": bad})
        self.fake({"out": {"status": "State: Disconnected", "dns custom get": "Custom DNS: enabled\nudp://192.168.1.1:53"}})
        N.act({"action": "config", "lan_dns": ""})
        self.assertIn(["dns", "custom", "disable"], self.calls())
        resolv = self.dir / "resolv.conf"
        resolv.write_text("search lan\nnameserver 192.168.1.1\nnameserver 9.9.9.9\nnameserver 127.0.0.53\n")
        with patch.object(N, "RESOLV", resolv):
            self.assertEqual(N.lan_dns_suggest(), "192.168.1.1")

    def test_config_country_node_and_mixnet(self):
        self.fake({"out": {"status": "State: Disconnected"}})
        r = N.act({"action": "config", "mode": "mixnet", "entry": "CH", "exit": "node:" + GW2,
                   "allow_lan": True, "killswitch": True})
        self.assertIn("guardada", r["message"])
        self.assertIn(["tunnel", "set", "--two-hop", "off"], self.calls())
        self.assertIn(["gateway", "set", "--entry-country", "CH", "--exit-id", GW2], self.calls())
        self.assertEqual(N.settings()["exit"], "node:" + GW2)
        for bad in ({"entry": "Alemania"}, {"exit": "node:../../etc"}, {"mode": "tor"}, {"entry": "de"}):
            with self.subTest(bad=bad), self.assertRaises(N.NymError):
                N.act({"action": "config", **bad})

    def test_config_change_while_connected_reconnects(self):
        self.fake({"out": {"status": STATUS_WG}})
        N.act({"action": "config", "entry": "DE"})
        self.assertEqual(self.calls()[-1], ["reconnect"])

    def test_kill_switch_off_while_enabled_removes_lock(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "lockdown").write_text("1\n")
        self.fake({"out": {"status": STATUS_WG}})
        N.act({"action": "config", "killswitch": False})
        req = self.request()
        self.assertEqual((req["action"], req["lockdown"], req["lan"], req["guard_kind"]), ("sync", False, True, "config"))
        self.assertTrue(req["guard"])

    def test_disconnect_turns_everything_off(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "lockdown").write_text("1\n")
        self.fake({"out": {"status": STATUS_WG}})
        N.act({"action": "disconnect"})
        self.assertEqual(self.calls()[1:], [["auto-connect", "set", "off"], ["disconnect"]])
        # Sin bloqueo; las reglas de la red local se quedan (sin Nym no cambian nada)
        self.assertEqual((self.request()["lockdown"], self.request()["lan"]), (False, True))
        self.assertFalse(N.settings()["enabled"])

    def test_state_reads_daemon(self):
        self.fake({"out": {"status": STATUS_WG, "lan get": "Local network policy: allow",
                           "tunnel get": "IPv6: off\nTwo-hop: on\nNetstack: off",
                           "gateway get": 'Entry point: Random\nExit point: Country { two_letter_iso_country_code: "DE" }',
                           "auto-connect get": "Auto-connect: on",
                           "account get": "Account identity: n1abc\nAccount state: ReadyToConnect",
                           "device get": f"Device identity: {DEV1}"}})
        d = N.state()
        self.assertTrue(d["daemon"] and d["tun"] and d["helper"])
        self.assertEqual(d["live"], {"allow_lan": True, "mode": "dvpn", "entry": "", "exit": "DE", "auto_connect": True,
                                     "lan_dns": None})
        self.assertEqual(d["account"], {"id": "n1abc", "state": "ReadyToConnect", "device": DEV1})
        self.assertEqual(d["status"]["exit_id"], GW2)

    def test_daemon_down_and_tun_missing(self):
        self.fake({"down": True})
        self.tun.unlink()
        d = N.state()
        self.assertFalse(d["daemon"] or d["tun"])
        self.assertIn("nym-vpnd no está en marcha", d["error"])
        with self.assertRaises(N.NymError) as cm:
            N.act({"action": "connect"})
        self.assertIn("/dev/net/tun", str(cm.exception))

    def test_not_installed_and_no_helper(self):
        self.bin.unlink()
        self.assertFalse(N.state()["installed"])
        (self.state / "request").unlink()
        with self.assertRaises(N.NymError) as cm:
            N.act({"action": "install"})
        self.assertIn("ayudante", str(cm.exception))

    def test_install_is_a_request_to_the_helper(self):
        r = N.act({"action": "install"})
        self.assertEqual(self.request(), {"action": "install", "id": r["id"]})

    def test_gateways_cached(self):
        self.fake({"out": {"gateway list wg": GW_TABLE}})
        g = N.gateways("dvpn")
        self.assertEqual([x["id"] for x in g["entry"]], [GW1, GW2])
        N.gateways("dvpn")
        self.assertEqual(self.calls(), [["gateway", "list", "wg"]])
        self.fake({"out": {"gateway list mixnet-entry": GW_TABLE, "gateway list mixnet-exit": ""}})
        g = N.gateways("mixnet")
        self.assertEqual((len(g["entry"]), g["exit"]), (2, []))

    def test_login_never_echoes_the_phrase(self):
        r = N.act({"action": "login", "mnemonic": "  " + PHRASE.upper().replace(" ", "   ") + "\n"})
        self.assertIn("Sesión iniciada", r["message"])
        # nym-vpnc solo la acepta como argumento: se le pasa normalizada (es lo único que la ve)
        self.assertEqual(self.calls()[-1], ["account", "set", PHRASE])
        self.assertFalse((self.dir / "nym.json").exists() and PHRASE.split()[0] in (self.dir / "nym.json").read_text())
        self.fake({"login_ok": False})
        with self.assertRaises(N.NymError) as cm:
            N.act({"action": "login", "mnemonic": PHRASE})
        self.assertNotIn("kiwi", str(cm.exception))
        self.assertIn("•••", str(cm.exception))
        for bad in ("", "una frase corta", PHRASE + " extra", PHRASE.replace("kiwi", "k1wi")):
            with self.subTest(bad=bad), self.assertRaises(N.NymError):
                N.act({"action": "login", "mnemonic": bad})

    def test_logout_needs_disconnect(self):
        self.fake({"out": {"status": STATUS_WG}})
        with self.assertRaises(N.NymError):
            N.act({"action": "logout"})
        self.fake({"out": {"status": "State: Disconnected", "account forget": "Account forgotten successfully"}})
        self.assertTrue(N.act({"action": "logout"})["ok"])

    def test_account_info(self):
        self.fake({"out": {"account summary": SUMMARY, "device list": DEVICES, "device get": f"Device identity: {DEV1}"}})
        d = N.account_info()
        self.assertEqual((d["summary"]["devices_max"], len(d["devices"]), d["this_device"]), (10, 2, DEV1))


class DeleteDeviceTests(Base):
    def test_jwt_matches_nym_snapshot(self):
        # Vector de nym-vpn-api-client/src/jwt.rs (secp256k1_jwt_matches_javascript)
        k = N.account_key(PHRASE)
        addr = N.account_address(k)
        self.assertEqual(addr, "n18cjazlxu7t86s85wal3m7hnk8eq7pcfakhdq53")
        jwt = N.account_jwt(k, addr, 1722535718)
        expected = ("eyJhbGciOiJFUzI1NksiLCJ0eXAiOiJKV1QifQ.eyJleHAiOjMwLCJpYXQiOjE3MjI1MzU3MTgsInB1YmtleSI6IndneFpTM25"
                    "CbWJBd2Nud0FpTnlDTjE5dWNTZHo5cVdkUXlidDJyYWtQVUhyIiwic3ViIjoibjE4Y2phemx4dTd0ODZzODV3YWwzbTdobms4"
                    "ZXE3cGNmYWtoZHE1MyJ9")
        self.assertEqual(jwt.rsplit(".", 1)[0], expected)
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        import base64
        raw = base64.urlsafe_b64decode(jwt.rsplit(".", 1)[1] + "==")
        sig = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256K1(), N._pub33(k))
        pub.verify(sig, expected.encode(), ec.ECDSA(hashes.SHA256()))

    def test_delete_patches_the_api(self):
        self.fake({"out": {"device get": f"Device identity: {DEV1}",
                           "account get": "Account identity: n18cjazlxu7t86s85wal3m7hnk8eq7pcfakhdq53"}})
        seen = []
        r = N.delete_device({"id": DEV2, "mnemonic": PHRASE}, patch=lambda url, jwt: seen.append((url, jwt)),
                            clock=lambda: 1722535718)
        self.assertTrue(r["ok"])
        self.assertEqual(seen[0][0], f"https://nymvpn.com/api/public/v1/account/n18cjazlxu7t86s85wal3m7hnk8eq7pcfakhdq53/device/{DEV2}")
        self.assertTrue(seen[0][1].startswith("eyJhbGciOiJFUzI1NksiLCJ0eXAiOiJKV1QifQ."))

    def test_delete_refuses_this_server_and_other_accounts(self):
        self.fake({"out": {"device get": f"Device identity: {DEV1}", "account get": "Account identity: n1otra"}})
        with self.assertRaises(N.NymError) as cm:
            N.delete_device({"id": DEV1, "mnemonic": PHRASE}, patch=lambda *a: None)
        self.assertIn("Cerrar sesión", str(cm.exception))
        with self.assertRaises(N.NymError) as cm:
            N.delete_device({"id": DEV2, "mnemonic": PHRASE}, patch=lambda *a: self.fail("no debe llamar"))
        self.assertIn("otra cuenta", str(cm.exception))
        with self.assertRaises(N.NymError):
            N.delete_device({"id": "../x", "mnemonic": PHRASE}, patch=lambda *a: None)

    def test_delete_retries_with_server_clock(self):
        self.fake({"out": {"device get": f"Device identity: {DEV1}"}})
        times = []

        def patch_(url, jwt):
            payload = json.loads(__import__("base64").urlsafe_b64decode(jwt.split(".")[1] + "=="))
            times.append(payload["iat"])
            if len(times) == 1:
                raise urllib.error.HTTPError(url, 401, "jwt", {"Date": "Wed, 02 Dec 2026 10:00:00 GMT"}, io.BytesIO())
        N.delete_device({"id": DEV2, "mnemonic": PHRASE}, patch=patch_, clock=lambda: 1000)
        self.assertEqual(times, [1000, 1796205600])


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.st = self.dir / "state"
        self.st.mkdir()
        (self.st / "user").write_text("atomic-market\n")
        (self.dir / "bin").mkdir()
        (self.dir / "tun").write_text("")
        for name, value in (("STATE", self.st), ("BIN", self.dir / "bin"), ("UNIT", self.dir / "nym-vpnd.service"),
                            ("TUN", self.dir / "tun")):
            self.enterContext(patch.object(H, name, value))
        self.cmds = []

    def tarball(self, extra=None):
        buf = io.BytesIO()
        prefix = f"nym-vpn-core-v{H.VERSION}_linux_x86_64/"
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, data in {"nym-vpnd": b"daemon", "nym-vpnc": b"client", "nym-diagnostic": b"x", **(extra or {})}.items():
                info = tarfile.TarInfo(prefix + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def fake_run(self, cmd, check=True, timeout=120, **kw):
        self.cmds.append(cmd)
        out = "nym-vpnd 2026.17.0" if cmd[-1] == "--version" else ""
        code = 1 if cmd[:2] == ["getent", "group"] or cmd[:2] == ["systemctl", "is-active"] else 0
        return type("R", (), {"returncode": code, "stdout": out, "stderr": ""})()

    def test_download_checks_sha256(self):
        data = self.tarball()

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with patch.object(H.urllib.request, "urlopen", return_value=Resp(data)), \
                patch.object(H, "SHA256", hashlib.sha256(b"otra cosa").hexdigest()):
            with self.assertRaises(ValueError) as cm:
                H.download(self.dir / "a.tgz")
            self.assertIn("SHA-256", str(cm.exception))
        with patch.object(H.urllib.request, "urlopen", return_value=Resp(data)), \
                patch.object(H, "SHA256", hashlib.sha256(data).hexdigest()):
            H.download(self.dir / "a.tgz")
        self.assertEqual((self.dir / "a.tgz").read_bytes(), data)

    def test_install_only_copies_the_two_binaries(self):
        data = self.tarball()

        def fake_download(dest):
            Path(dest).write_bytes(data)
        with patch.object(H, "download", fake_download), patch.object(H, "run", self.fake_run), \
                patch.object(H.shutil, "which", return_value="/usr/sbin/nft"):
            msg = H.install()
        self.assertIn("2026.17.0", msg)
        self.assertEqual(sorted(p.name for p in (self.dir / "bin").iterdir()), ["nym-vpnc", "nym-vpnd"])
        self.assertEqual((self.dir / "bin" / "nym-vpnd").read_bytes(), b"daemon")
        self.assertTrue(os.access(self.dir / "bin" / "nym-vpnc", os.X_OK))
        self.assertIn(["groupadd", "--system", "nym-vpn"], self.cmds)
        self.assertIn(["usermod", "-aG", "nym-vpn", "atomic-market"], self.cmds)
        self.assertIn(["systemctl", "restart", "nym-vpnd.service"], self.cmds)
        self.assertIn("run-as-service", (self.dir / "nym-vpnd.service").read_text())
        self.assertEqual(json.loads((self.st / "installed.json").read_text())["version"], H.VERSION)

    def test_install_rejects_links_and_missing_tun(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo(f"nym-vpn-core-v{H.VERSION}_linux_x86_64/nym-vpnd")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/shadow"
            tar.addfile(info)
        (self.dir / "x.tgz").write_bytes(buf.getvalue())
        with self.assertRaises(ValueError):
            H.extract(self.dir / "x.tgz", self.dir)
        (self.dir / "tun").unlink()
        with self.assertRaises(ValueError) as cm:
            H.install()
        self.assertIn("lxc.mount.entry: /dev/net/tun", str(cm.exception))

    def test_lockdown_rules_keep_lan_and_root(self):
        rules = H.LOCKDOWN_RULES
        for want in ("meta skuid 0 accept", 'oifname "tun*" accept', "192.168.0.0/16", "10.0.0.0/8",
                     "172.16.0.0/12", "fe80::/10", "counter reject", f"delete table inet {H.TABLE}"):
            self.assertIn(want, rules)
        with patch.object(H, "run", self.fake_run), patch.object(H.shutil, "which", return_value="/usr/sbin/nft"):
            H.lockdown(True)
            self.assertIn(["nft", "-f", "-"], self.cmds)
            self.assertEqual((self.st / "lockdown").read_text(), "1\n")
            self.cmds.clear()
            H.lockdown(False)
            self.assertEqual(self.cmds[0], ["nft", "delete", "table", "inet", H.TABLE])
            self.cmds.clear()
            H.boot()
            self.assertEqual(self.cmds, [])

    def test_request_validates_action(self):
        (self.st / "request").write_text('{"action": "rm -rf", "id": "x"}')
        with self.assertRaises(SystemExit):
            H.request()
        self.assertEqual(json.loads((self.st / "status.json").read_text())["phase"], "error")
        with patch.object(H, "run", self.fake_run), patch.object(H.shutil, "which", return_value="/usr/sbin/nft"):
            (self.st / "request").write_text('{"action": "lockdown", "on": true, "id": "y"}')
            H.request()
        st = json.loads((self.st / "status.json").read_text())
        self.assertEqual((st["id"], st["phase"]), ("y", "done"))

    def test_bad_user_file(self):
        (self.st / "user").write_text("root; rm -rf /\n")
        with self.assertRaises(ValueError):
            H.panel_user()


class AutoSetupTests(Base):
    """En el LXC, el panel pide al actualizador (root) que prepare el ayudante: nadie ejecuta comandos."""

    def setUp(self):
        super().setUp()
        (self.state / "request").unlink()  # ayudante sin preparar
        self.upd = self.dir / "updater" / "request"
        self.upd.write_text("")

    def test_missing_helper_asks_the_updater_once_a_minute(self):
        d = N.state()
        self.assertEqual(self.upd.read_text(), "nym\n")
        self.assertTrue(d["auto_setup"] and d["preparing"] and not d["helper"])
        self.upd.write_text("")
        N.state()
        self.assertEqual(self.upd.read_text(), "")
        self.assertTrue(N.ask_setup(now=time.time() + 61))

    def test_ready_helper_or_docker_or_no_updater_never_asks(self):
        (self.state / "request").write_text("")
        self.assertFalse(N.ask_setup())
        (self.state / "request").unlink()
        with patch.object(N, "auto_setup", return_value=False):
            d = N.state()
        self.assertFalse(d["auto_setup"] or d["preparing"])
        self.assertEqual(self.upd.read_text(), "")
        self.upd.unlink()
        self.assertFalse(N.auto_setup())

    def test_does_not_overwrite_an_update_in_progress(self):
        st = self.dir / "updater" / "status.json"
        self.upd.write_text("v1.0.20\n")
        self.assertFalse(N.ask_setup())  # pedida, sin estado aún
        st.write_text(json.dumps({"phase": "downloading"}))
        self.assertFalse(N.ask_setup())
        st.write_text(json.dumps({"phase": "done"}))
        os.utime(self.upd, (time.time() - 5, time.time() - 5))
        self.assertTrue(N.ask_setup())
        self.assertEqual(self.upd.read_text(), "nym\n")

    def test_updater_failure_is_shown(self):
        report = self.dir / "updater" / "nym-setup.json"
        N._setup["t"] = time.time() - 30
        report.write_text(json.dumps({"ok": False, "t": int(N._setup["t"]) - 100, "message": "viejo"}))
        self.assertTrue(N.state()["preparing"])  # el actualizador aún no ha contestado a esta petición
        report.write_text(json.dumps({"ok": False, "t": int(time.time()), "message": "Hace falta systemd."}))
        d = N.state()
        self.assertFalse(d["preparing"])
        self.assertEqual(d["setup_error"], "Hace falta systemd.")

    def test_setup_loop_stops_once_ready(self):
        calls = []
        def ready_after_first(_w):
            calls.append(_w)
            if len(calls) == 2:
                (self.state / "request").write_text("")
        with patch("time.sleep", side_effect=ready_after_first):
            N.setup_loop((1, 2, 3))
        self.assertEqual(calls, [1, 2])
        self.assertEqual(self.upd.read_text(), "nym\n")


def fake_proc(root, pid, argv, cgroup, uid_ok=True):
    d = Path(root) / str(pid)
    d.mkdir(parents=True)
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (d / "cgroup").write_text(f"0::/{cgroup}\n")
    return d


class AsbHelperTests(unittest.TestCase):
    """Ayudante root: «asb fuera de Nym» con /proc, cgroups y nft falsos."""

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.st, self.proc, self.cg = self.dir / "state", self.dir / "proc", self.dir / "cgroup"
        for d in (self.st, self.proc, self.cg / "system.slice/atomic-market.service"):
            d.mkdir(parents=True)
        (self.st / "user").write_text("atomic-market\n")
        for name, value in (("STATE", self.st), ("PROC", self.proc), ("CGROOT", self.cg)):
            self.enterContext(patch.object(H, name, value))
        self.enterContext(patch.object(H.pwd, "getpwnam", return_value=type("P", (), {"pw_uid": os.getuid()})()))
        self.enterContext(patch.object(H.shutil, "which", return_value="/usr/sbin/nft"))
        self.cmds, self.inputs, self.nym_table = [], [], None
        self.enterContext(patch.object(H, "run", self.fake_run))

    def fake_run(self, cmd, check=True, timeout=120, input=None, **kw):
        self.cmds.append(cmd)
        if input is not None:
            self.inputs.append(input)
        if cmd[:4] == ["nft", "list", "table", "inet"]:
            code, out = (1, "") if self.nym_table is None else (0, self.nym_table)
        else:
            code, out = 0, ""
        return type("R", (), {"returncode": code, "stdout": out, "stderr": ""})()

    def report(self):
        return json.loads((self.st / "asb-direct.json").read_text())

    def test_is_asb(self):
        self.assertTrue(H.is_asb(["/usr/local/bin/asb", "--config", "c.toml", "start", "--rpc-bind-port", "9944"]))
        self.assertTrue(H.is_asb(["/bin/sh", "/opt/atomic-market/deploy/asb-start"]))
        # nombre nuevo (v1.0.24) y el lanzador nuevo; los de antes siguen valiendo hasta que se reinicia
        self.assertTrue(H.is_asb(["/opt/atomic-market/bin/atomic_xmr", "--config", "c.toml", "start"]))
        self.assertTrue(H.is_asb(["/bin/sh", "/opt/atomic-market/deploy/atomic_xmr-start"]))
        for helper in (H, N):
            self.assertTrue(helper.is_asb(["/usr/local/bin/asb", "start"]))
            self.assertTrue(helper.is_asb(["/opt/atomic-market/bin/atomic_xmr", "start"]))
            self.assertTrue(helper.is_asb(["sh", "/opt/atomic-market/deploy/atomic_xmr-start"]))
            self.assertFalse(helper.is_asb(["/opt/atomic-market/bin/atomic_btc", "start"]))
        for argv in ([], ["/usr/local/bin/asb", "export-bitcoin-wallet"], ["python3", "asb-start"],
                     ["/opt/atomic-market/bin/atomic_xmr", "config"], ["/usr/bin/xatomic_xmr", "start"],
                     ["/bin/sh", "-c", "deploy/asb-start; rm -rf /"], ["/usr/bin/basb", "start"]):
            self.assertFalse(H.is_asb(argv), argv)

    def test_rules_mark_with_nym_fwmark_except_dns_and_loopback(self):
        rules = H.asb_rules(["system.slice/atomic-market.service/asb-direct"])
        for want in ("type route hook output priority -160", 'oifname "lo" return',
                     "meta l4proto { tcp, udp } th dport 53 return", f"delete table inet {H.ASB_TABLE}",
                     'socket cgroupv2 level 3 "system.slice/atomic-market.service/asb-direct" meta mark set 0x14d',
                     'socket cgroupv2 level 9 "system.slice/atomic-market.service/asb-direct" meta mark set 0x14d'):
            self.assertIn(want, rules)
        self.assertNotIn("level 2 ", rules)
        self.assertIn("meta mark 0x14d accept", H.LOCKDOWN_RULES)
        ks = H.LOCKDOWN_RULES
        self.assertLess(ks.index("meta mark 0x14d accept"), ks.index("counter reject"))

    def test_on_moves_the_asb_and_loads_the_marks(self):
        fake_proc(self.proc, 4321, ["/usr/local/bin/asb", "--config", "x", "start"], "system.slice/atomic-market.service")
        fake_proc(self.proc, 99, ["/usr/bin/python3", "firstboot.py"], "system.slice/atomic-market.service")
        (self.st / "lockdown").write_text("1\n")
        self.nym_table = ("table inet nym {\n chain mangle {\n  meta mark 0x0000014d ct mark set 0x00000f42\n }\n"
                          " chain output {\n  ct mark 0x00000f42 accept\n }\n}\n")
        (self.st / "asb-request").write_text('{"on": true}')
        msg = H.asb_request()
        self.assertIn("aplicado", msg)
        self.assertEqual((self.st / "asb_direct").read_text(), "1\n")
        target = self.cg / "system.slice/atomic-market.service/asb-direct"
        self.assertEqual((target / "cgroup.procs").read_text(), "4321")
        self.assertIn(["nft", "-f", "-"], self.cmds)
        self.assertIn('"system.slice/atomic-market.service/asb-direct"', self.inputs[0])
        self.assertIn("meta mark 0x14d accept", self.inputs[-1])  # el bloqueo se vuelve a poner con la marca
        rep = self.report()
        self.assertEqual((rep["on"], rep["pids"], rep["nym_split"], rep["applied"]), (True, [4321], True, True))

    def test_old_and_new_process_names_are_both_moved(self):
        """Al actualizar desde v1.0.23 el asb viejo sigue en marcha hasta el reinicio; después es atomic_xmr."""
        fake_proc(self.proc, 4321, ["/usr/local/bin/asb", "--config", "x", "start"], "system.slice/atomic-market.service")
        fake_proc(self.proc, 4322, ["/opt/atomic-market/bin/atomic_xmr", "--config", "x", "start"],
                  "system.slice/atomic-market.service")
        self.assertEqual(H.find_asb(os.getuid()), [4321, 4322])

    def test_already_in_its_cgroup_is_not_moved_again(self):
        fake_proc(self.proc, 7, ["/bin/sh", "/opt/atomic-market/deploy/asb-start"],
                  "system.slice/atomic-market.service/asb-direct")
        (self.cg / "system.slice/atomic-market.service/asb-direct").mkdir()
        (self.st / "asb_direct").write_text("1\n")
        H.asb_sync()
        self.assertFalse((self.cg / "system.slice/atomic-market.service/asb-direct/cgroup.procs").exists())
        self.assertEqual(self.report()["cgroups"], ["system.slice/atomic-market.service/asb-direct"])
        self.assertIsNone(self.report()["nym_split"])  # Nym desconectado: sin su tabla

    def test_without_nym_split_tunnel_nothing_is_marked(self):
        fake_proc(self.proc, 5, ["/usr/local/bin/asb", "start"], "system.slice/asb.service")
        (self.cg / "system.slice/asb.service").mkdir()
        self.nym_table = "table inet nym {\n chain output {\n  oifname \"nym0\" accept\n }\n}\n"
        (self.st / "asb_direct").write_text("1\n")
        self.assertIn("túnel dividido", H.asb_sync())
        self.assertEqual(self.inputs, [])
        self.assertIn(["nft", "delete", "table", "inet", H.ASB_TABLE], self.cmds)
        self.assertEqual((self.report()["nym_split"], self.report()["applied"]), (False, False))

    def test_off_removes_the_table(self):
        (self.st / "asb_direct").write_text("1\n")
        (self.st / "asb-request").write_text('{"on": false}')
        H.asb_request()
        self.assertEqual((self.st / "asb_direct").read_text(), "0\n")
        self.assertEqual(self.cmds, [["nft", "delete", "table", "inet", H.ASB_TABLE]])
        self.assertFalse(self.report()["on"])

    def test_bad_request_keeps_the_flag_and_odd_cgroup_paths_are_refused(self):
        (self.st / "asb_direct").write_text("0\n")
        (self.st / "asb-request").write_text('{"on": "yes"}')
        H.asb_request()
        self.assertEqual((self.st / "asb_direct").read_text(), "0\n")
        fake_proc(self.proc, 8, ["/usr/local/bin/asb", "start"], 'system.slice/a"b.service')
        (self.st / "asb_direct").write_text("1\n")
        with self.assertRaises(ValueError):
            H.asb_sync()
        self.assertEqual(self.inputs, [])
        self.assertTrue(self.report()["errors"])

    SPLIT = ("table inet nym {\n chain mangle {\n  meta mark 0x0000014d ct mark set 0x00000f42\n }\n"
             " chain output {\n  ct mark 0x00000f42 accept\n }\n}\n")

    def test_running_maker_moved_is_reported_but_the_launcher_is_not(self):
        fake_proc(self.proc, 4321, ["/opt/atomic-market/bin/atomic_xmr", "start"], "system.slice/atomic-market.service")
        (self.st / "asb_direct").write_text("1\n")
        H.asb_sync()
        self.assertEqual(self.report()["moved_running"], [4321])
        H.asb_sync()  # sigue siendo el mismo proceso con sus conexiones de antes
        self.assertEqual(self.report()["moved_running"], [4321])
        fake_proc(self.proc, 4400, ["/bin/sh", "/opt/atomic-market/deploy/atomic_xmr-start"],
                  "system.slice/atomic-market.service")
        import shutil as sh
        sh.rmtree(self.proc / "4321")
        H.asb_sync()
        self.assertEqual(self.report()["moved_running"], [])  # el lanzador se mueve antes del exec: nace dentro

    def test_table_stays_while_the_asb_restarts(self):
        """Antes se borraba la tabla si el atomic_xmr no estaba en marcha (p. ej. a mitad de un reinicio)."""
        fake_proc(self.proc, 4321, ["/opt/atomic-market/bin/atomic_xmr", "start"], "system.slice/atomic-market.service")
        (self.st / "asb_direct").write_text("1\n")
        self.nym_table = self.SPLIT
        H.asb_sync()
        import shutil as sh
        sh.rmtree(self.proc / "4321")
        self.inputs.clear()
        H.asb_sync()
        self.assertTrue(self.inputs and '"system.slice/atomic-market.service/asb-direct"' in self.inputs[0])
        self.assertNotIn(["nft", "delete", "table", "inet", H.ASB_TABLE], self.cmds)
        self.assertEqual(self.report()["cgroups"], ["system.slice/atomic-market.service/asb-direct"])

    def test_watch_only_acts_when_something_is_off(self):
        fake_proc(self.proc, 4321, ["/opt/atomic-market/bin/atomic_xmr", "start"], "system.slice/atomic-market.service")
        (self.st / "asb_direct").write_text("1\n")
        self.nym_table = self.SPLIT
        self.assertTrue(H.asb_needs_sync())  # sin informe
        H.asb_sync()
        (self.proc / "4321" / "cgroup").write_text("0::/system.slice/atomic-market.service/asb-direct\n")
        table = ('table inet atomic_market_asb {\n chain output {\n'
                 '  socket cgroupv2 level 3 "system.slice/atomic-market.service/asb-direct" meta mark set 0x0000014d\n'
                 ' }\n}\n')
        real = self.fake_run

        def run(cmd, check=True, timeout=120, input=None, **kw):
            if cmd == ["nft", "list", "table", "inet", H.ASB_TABLE]:
                out = table if table else ""
                return type("R", (), {"returncode": 0 if out else 1, "stdout": out, "stderr": ""})()
            return real(cmd, check, timeout, input, **kw)
        with patch.object(H, "run", run):
            self.assertFalse(H.asb_needs_sync())
            self.assertIn("al día", H.asb_watch())
            table = ""  # nym-vpnd o alguien la ha quitado
            self.assertTrue(H.asb_needs_sync())
            table = ('table inet atomic_market_asb {\n chain output {\n'
                     '  socket cgroupv2 level 3 "system.slice/atomic-market.service/asb-direct" meta mark set 0x0000014d\n'
                     ' }\n}\n')
            self.nym_table = "table inet nym {\n}\n"  # nym-vpnd sin túnel dividido: la tabla sobra
            self.assertTrue(H.asb_needs_sync())
            self.nym_table = self.SPLIT
            (self.proc / "4321" / "cgroup").write_text("0::/system.slice/atomic-market.service\n")  # reiniciado fuera
            self.assertTrue(H.asb_needs_sync())
            (self.st / "asb_direct").write_text("0\n")
            self.assertTrue(H.asb_needs_sync())  # desactivado pero con la tabla: hay que quitarla
            table = ""
            self.assertFalse(H.asb_needs_sync())  # desactivado y sin tabla

    def test_a_request_arriving_meanwhile_is_handled(self):
        (self.st / "asb_direct").write_text("0\n")
        (self.st / "asb-request").write_text('{"on": false}')
        calls = []

        def once():
            calls.append(1)
            if len(calls) == 1:
                time.sleep(0.01)
                (self.st / "asb-request").write_text('{"on": true}')  # atomic_xmr-start, a la vez
            return "x"
        with patch.object(H, "asb_request_once", once):
            H.asb_request()
        self.assertEqual(len(calls), 2)

    def test_units_have_no_start_limit_and_a_watch_timer(self):
        sh = (ROOT / "scripts" / "instalar-nym.sh").read_text()
        self.assertEqual(sh.count("StartLimitIntervalSec=0"), 3)
        self.assertIn("OnUnitActiveSec=20s", sh)
        self.assertIn("$helper watch", sh)
        self.assertIn("systemctl enable --now atomic-market-nym-asb-watch.timer", sh)
        self.assertIn("systemctl reset-failed atomic-market-nym.path atomic-market-nym-asb.path", sh)
        start = (ROOT / "deploy" / "atomic_xmr-start").read_text()
        self.assertLess(start.index("asb-request"), start.index("exec /opt/atomic-market/bin/atomic_xmr"))

    def test_boot_with_the_option_on(self):
        (self.st / "asb_direct").write_text("1\n")
        H.boot()
        self.assertFalse(self.report()["applied"])  # el asb aún no corre


class AsbPanelTests(Base):
    """Panel: la casilla «asb fuera de Nym» (por defecto activada) y su vigilancia."""

    def setUp(self):
        super().setUp()
        (self.state / "asb-request").write_text("")

    def asb_req(self):
        return json.loads((self.state / "asb-request").read_text())

    def test_connect_asks_for_asb_direct_by_default(self):
        self.fake({"out": {"status": "State: Disconnected"}})
        N.act({"action": "connect"})
        self.assertEqual(self.asb_req()["on"], True)

    def test_disconnect_and_unchecking_put_it_back(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "asb_direct").write_text("1\n")
        self.fake({"out": {"status": STATUS_WG}})
        N.act({"action": "config", "asb_direct": False})
        self.assertEqual(self.asb_req()["on"], False)
        self.assertFalse(N.settings()["asb_direct"])
        (self.state / "asb-request").write_text("")
        N.act({"action": "disconnect"})
        self.assertEqual(self.asb_req()["on"], False)

    def test_without_the_client_never_asks(self):
        self.bin.unlink()
        N.act({"action": "config", "asb_direct": True})
        self.assertEqual((self.state / "asb-request").read_text(), "")
        self.assertFalse(N.asb_check(now=1e9))

    def test_installed_but_disconnected_still_asks(self):
        """v1.0.63: el atomic_xmr nace en asb-direct aunque Nym esté desconectado (el cgroup de un socket se fija al
        crearlo): al conectar Nym después, sus conexiones ya llevan la marca."""
        N.act({"action": "config", "asb_direct": True})
        self.assertEqual(self.asb_req()["on"], True)
        self.assertFalse(N.settings()["enabled"])

    def test_watch_reapplies_when_the_asb_restarted_outside_its_cgroup(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "asb_direct").write_text("1\n")
        (self.state / "asb-direct.json").write_text(json.dumps({"t": 1e9, "nym_split": True}))
        fake_proc(self.dir / "proc", 50, ["/usr/local/bin/asb", "start"], "system.slice/asb.service/asb-direct")
        self.assertFalse(N.asb_check(now=1e9 + 100))
        self.assertTrue(N.state()["asb"]["direct"])
        fake_proc(self.dir / "proc", 51, ["/usr/local/bin/asb", "start"], "system.slice/asb.service")
        self.assertTrue(N.asb_check(now=1e9 + 200))
        self.assertEqual(self.asb_req()["on"], True)
        self.assertFalse(N.asb_check(now=1e9 + 230))  # como mucho una vez por minuto

    def test_watch_checks_nym_split_once_connected(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "asb_direct").write_text("1\n")
        (self.state / "asb-direct.json").write_text(json.dumps({"t": 1000, "nym_split": None}))
        self.assertFalse(N.asb_check(now=2000, connected=False))
        self.assertTrue(N.asb_check(now=2000, connected=True))

    def test_watch_turns_it_off_when_settings_say_so(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, asb_direct=False)))
        (self.state / "asb_direct").write_text("1\n")
        self.assertTrue(N.asb_check(now=1e9))
        self.assertEqual(self.asb_req()["on"], False)

    def test_disconnect_keeps_it_on(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        (self.state / "asb_direct").write_text("1\n")
        self.fake({"out": {"status": STATUS_WG}})
        N.act({"action": "disconnect"})
        self.assertEqual((self.state / "asb-request").read_text(), "")  # sigue como estaba: dentro de asb-direct

    def test_page_has_the_checkbox(self):
        html = (ROOT / "panel" / "conexiones.html").read_text()
        self.assertIn('id="nym-asb"', html)
        self.assertIn("asb_direct: f.asb_direct", html)
        self.assertIn('R("nym.cfg.asb")', html)   # el texto, en panel/i18n/*.json
        es = json.loads((ROOT / "panel" / "i18n" / "es.json").read_text(encoding="utf-8"))
        self.assertEqual(es["red"]["nym"]["cfg"]["asb"], "atomic_xmr fuera de Nym (Tor directo)")


class RestartTests(Base):
    """Reinicio del atomic_xmr cuando se asienta un cambio de Nym (sus conexiones de Tor de antes se atascan)."""

    def setUp(self):
        super().setUp()
        (self.state / "asb-request").write_text("")
        self.enterContext(patch.dict(N._restart, pending=None, since=0.0, auto=False, last=0.0, notice="",
                                     result=None))
        self.enterContext(patch.dict(N._watch, key=None))
        self.hook_calls, self.answer = [], ("ok", "reiniciado")
        self.enterContext(patch.object(N, "restart_hook", self.hook))
        self.enterContext(patch.object(N, "log_change", lambda e: self.hook_calls.append(("log", e))))
        self.started = 100.0  # el atomic_xmr arrancó en t=100
        self.enterContext(patch.object(N, "proc_start", lambda pid, proc=None: self.started))
        fake_proc(self.dir / "proc", 70, ["/opt/atomic-market/bin/atomic_xmr", "start"],
                  "system.slice/atomic-market.service/asb-direct")

    def hook(self):
        self.hook_calls.append("restart")
        return self.answer

    def restarts(self):
        return self.hook_calls.count("restart")

    def test_state_change_restarts_once_after_it_settles(self):
        N.want_restart("Conectar Nym", now=1000)
        self.assertIsNone(N.restart_tick({"state": "connected"}, now=1010))   # aún no se ha asentado
        self.assertIsNone(N.restart_tick({"state": "connecting"}, now=1030))  # sigue conectando
        self.assertEqual(N.restart_tick({"state": "connected"}, now=1031), "ok")
        self.assertEqual(self.restarts(), 1)
        self.assertIsNone(N.restart_tick({"state": "connected"}, now=1100))
        self.assertEqual(self.restarts(), 1)
        self.assertIn(("log", {"nym": "reinicio del atomic_xmr", "motivo": "Conectar Nym"}), self.hook_calls)

    def test_swaps_defer_with_a_notice_and_it_happens_later(self):
        self.answer = ("swaps", "1 swap(s) sin terminar")
        N.want_restart("Nueva ruta de Nym", now=1000)
        self.assertEqual(N.restart_tick({"state": "connected"}, now=1030), "swaps")
        pub = N.restart_public()
        self.assertIn("Reinicia el atomic_xmr cuando termine el swap", pub["notice"])
        self.assertIn("Reinicia el atomic_xmr cuando termine el swap", N.tor_route(dict(N.DEFAULTS, enabled=True),
                                                                                    {}, [])["text"])
        self.answer = ("ok", "reiniciado")
        self.assertEqual(N.restart_tick({"state": "connected"}, now=1050), "ok")
        self.assertEqual(self.restarts(), 2)
        self.assertEqual(N.restart_public()["notice"], "")

    def test_stopped_by_hand_is_not_restarted(self):
        self.answer = ("held", "detenido a mano")
        N.want_restart("Desconectar Nym", now=1000)
        self.assertEqual(N.restart_tick({"state": "disconnected"}, now=1030), "held")
        self.assertIsNone(N.restart_public()["pending"])
        self.assertIsNone(N.restart_tick({"state": "disconnected"}, now=1100))
        self.assertEqual(self.restarts(), 1)

    def test_started_after_the_change_needs_nothing(self):
        self.started = 2000.0
        N.want_restart("Conectar Nym", now=1000)
        self.assertEqual(N.restart_tick({"state": "connected"}, now=2100), "fresh")
        self.assertEqual(self.restarts(), 0)

    def test_nym_changing_by_itself_restarts_with_cooldown(self):
        wg2 = STATUS_WG.replace(GW1, GW1[::-1])
        self.assertFalse(N.nym_watch(N.parse_status(STATUS_WG), now=1000))  # primera vista: referencia
        self.assertFalse(N.nym_watch(N.parse_status("State: Connecting wg to x"), now=1010))
        self.assertFalse(N.nym_watch(N.parse_status(STATUS_WG), now=1020))  # vuelve a lo mismo: nada
        self.assertTrue(N.nym_watch(N.parse_status(wg2), now=1100))  # reconectó por otra entrada
        self.assertEqual(N.restart_tick({"state": "connected"}, now=1130), "ok")
        self.assertTrue(N.nym_watch(N.parse_status("State: Disconnected"), now=1200))  # se cae
        self.assertIsNone(N.restart_tick({"state": "disconnected"}, now=1300))  # enfriamiento de 10 min
        self.assertEqual(self.restarts(), 1)
        self.assertEqual(N.restart_tick({"state": "disconnected"}, now=1131 + N.RESTART_COOLDOWN), "ok")
        self.assertEqual(self.restarts(), 2)

    def test_panel_changes_have_no_cooldown(self):
        N.want_restart("Conectar Nym", now=1000)
        N.restart_tick({"state": "connected"}, now=1030)
        N.want_restart("Nueva ruta de Nym", now=1040)
        self.assertEqual(N.restart_tick({"state": "connected"}, now=1070), "ok")
        self.assertEqual(self.restarts(), 2)

    def test_actions_ask_for_it(self):
        self.fake({"out": {"status": "State: Disconnected"}})
        N.act({"action": "connect"})
        self.assertEqual(N._restart["pending"], "Conectar Nym")
        N._restart["pending"] = None
        self.fake({"out": {"status": STATUS_WG}})
        N.act({"action": "disconnect"})
        self.assertEqual(N._restart["pending"], "Desconectar Nym")
        N._restart["pending"] = None
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        N.act({"action": "config", "killswitch": False})
        self.assertEqual(N._restart["pending"], "Configuración de Nym")

    def test_disconnect_when_already_down_does_not(self):
        self.fake({"out": {"status": "State: Disconnected"}})
        N.act({"action": "disconnect"})
        self.assertIsNone(N._restart["pending"])

    def test_asb_moved_while_running_is_restarted_with_nym_on(self):
        (self.state / "asb-direct.json").write_text(json.dumps({"t": 1, "moved_running": [70]}))
        self.assertFalse(N.moved_check())  # Nym desactivado: al conectar ya se reinicia
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))
        self.assertTrue(N.moved_check())
        self.assertIn("asb-direct", N._restart["pending"])

    def test_tor_route_text(self):
        on = dict(N.DEFAULTS, enabled=True)
        self.assertIsNone(N.tor_route(dict(N.DEFAULTS), {}, []))
        ok = {"applied": True, "nym_split": True, "table": ["a/asb-direct"]}
        self.assertTrue(N.tor_route(on, ok, [(70, True)])["direct"])
        r = N.tor_route(on, dict(ok, nym_split=False), [(70, True)])
        self.assertEqual((r["direct"], r["text"][:18]), (False, "Tor pasa por Nym: "))
        self.assertIn("asb-direct", N.tor_route(on, ok, [(70, False)])["text"])
        self.assertIn("marca", N.tor_route(on, dict(ok, table=[]), [(70, True)])["text"])
        self.bin.unlink()
        self.assertIn("desactivado", N.tor_route(on, ok, [(70, True)])["text"])

    def test_proc_start_reads_proc(self):
        proc = self.dir / "p2"
        (proc / "5").mkdir(parents=True)
        (proc / "stat").write_text("cpu 1 2\nbtime 1000\n")
        tck = os.sysconf("SC_CLK_TCK")
        fields = ["S"] + ["0"] * 18 + [str(50 * tck)]
        (proc / "5" / "stat").write_text("5 (atomic xmr) " + " ".join(fields) + "\n")
        self.assertEqual(REAL_PROC_START(5, proc), 1050)


REAL_PROC_START = N.proc_start
GW3 = "MASi45ub7Qe4ZE36UT5G6cU4ud8Fhhe4deS4F3cw9KTA"
GW4 = "b8dLcukC7edhDQ7cn5d4gEYkbUrMWeWQLGsCmrG6dLaY"
GW5 = "yNoVKf58ZTBqNAYT3j5qcdsyuMNmPfYetW5v6JXmj54o"
GW_MANY = GW_TABLE + f"""| {GW3} | zurich-1 | Zurich [CH] | High (90%) | 1.1.1.3 | N/A | 1.2.3 |
| {GW4} | vienna-1 | Vienna [AT] | Medium (70%) | 1.1.1.4 | N/A | 1.2.3 |
| {GW5} | dead-1 | Oslo [NO] | Offline | N/A | N/A | 1.2.3 |
"""
STATUS_NEW = "State: Connected wg to 9.9.9.3:51822 [%s] → 9.9.9.4:51822 [%s]" % (GW3, GW4)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class NewRouteTests(Base):
    """«Nueva ruta»: otra entrada y otra salida al azar, distintas de las de ahora, como la nueva identidad de Tor."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(N, "HERE", self.dir))
        N._route.clear()
        self.addCleanup(N._route.clear)
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True)))

    def connected(self, **out):
        self.fake({"out": {"status": STATUS_WG, "gateway list wg": GW_MANY, **out}})

    def log(self):
        p = self.dir / "backups" / "cambios.log"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_picks_other_nodes_and_reconnects_with_guard(self):
        self.connected()
        for seed in range(20):
            with self.subTest(seed=seed):
                N._route.clear()
                (self.dir / "calls.jsonl").unlink(missing_ok=True)
                r = N.new_route(rng=__import__("random").Random(seed), watch=False)
                self.assertIn("Cambiando de ruta", r["message"])
                calls = self.calls()
                gw = next(c for c in calls if c[:2] == ["gateway", "set"])
                self.assertEqual((gw[2], gw[4]), ("--entry-id", "--exit-id"))
                entry, exit_ = gw[3], gw[5]
                self.assertNotIn(entry, (GW1, GW2, GW5))   # ni los de ahora ni uno caído
                self.assertNotIn(exit_, (GW1, GW2, GW5))
                self.assertNotEqual(entry, exit_)
                self.assertEqual(calls[-1], ["reconnect"])
                # mismos ajustes que al conectar: red local, modo, comprobación de la red local
                self.assertIn(["lan", "set", "allow"], calls)
                self.assertIn(["tunnel", "set", "--two-hop", "on"], calls)
                self.assertLess(calls.index(["lan", "get"]), calls.index(["reconnect"]))
                req = self.request()
                self.assertEqual((req["action"], req["lockdown"], req["lan"], req["guard_kind"]),
                                 ("sync", True, True, "connect"))
                self.assertRegex(req["guard"], r"^[0-9a-f]{16}$")
                rt = N.state()["route"]
                self.assertEqual((rt["phase"], rt["from"]["entry_id"], rt["to"]["entry"]["id"], rt["to"]["exit"]["id"]),
                                 ("running", GW1, entry, exit_))
        self.assertEqual(N.settings()["entry"], "")  # los ajustes no cambian: la ruta es solo para esta conexión

    def test_only_while_connected(self):
        for status in ("State: Disconnected", "State: Error state: TunDevice"):
            with self.subTest(status=status):
                self.fake({"out": {"status": status, "gateway list wg": GW_MANY}})
                with self.assertRaises(N.NymError) as cm:
                    N.new_route(watch=False)
                self.assertIn("no está conectado", str(cm.exception))
                self.assertNotIn(["reconnect"], self.calls())
        self.assertEqual((self.state / "request").read_text(), "")

    def test_connecting_counts(self):
        self.fake({"out": {"status": f"State: Connecting wg to 1.2.3.4 [{GW1}] → 5.6.7.8 [{GW2}], try #2",
                           "gateway list wg": GW_MANY}})
        N.new_route(watch=False)
        self.assertEqual(self.calls()[-1], ["reconnect"])

    def test_country_from_settings_is_kept(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True, entry="CH")))
        self.connected()
        N.new_route(watch=False)
        gw = next(c for c in self.calls() if c[:2] == ["gateway", "set"])
        self.assertEqual(gw[3], GW3)
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True, exit="FR")))  # solo GW2, el actual
        N._route.clear()
        with self.assertRaises(N.NymError) as cm:
            N.new_route(watch=False)
        self.assertIn("FR", str(cm.exception))

    def test_no_free_nodes(self):
        self.fake({"out": {"status": STATUS_WG, "gateway list wg": GW_TABLE}})
        with self.assertRaises(N.NymError):
            N.new_route(watch=False)
        self.assertNotIn(["reconnect"], self.calls())

    def test_mixnet_uses_mixnet_lists(self):
        (self.dir / "nym.json").write_text(json.dumps(dict(N.DEFAULTS, enabled=True, mode="mixnet")))
        self.fake({"out": {"status": STATUS_WG.replace(" wg ", " mix "), "gateway list mixnet-entry": GW_MANY,
                           "gateway list mixnet-exit": GW_MANY}})
        N.new_route(watch=False)
        self.assertIn(["gateway", "list", "mixnet-entry"], self.calls())
        self.assertIn(["tunnel", "set", "--two-hop", "off"], self.calls())

    def test_one_at_a_time(self):
        self.connected()
        N.new_route(watch=False)
        with self.assertRaises(N.NymError) as cm:
            N.act({"action": "new_route"})
        self.assertIn("Ya se está", str(cm.exception))

    def run_watch(self, statuses):
        clock, seq = Clock(), iter(statuses)
        N._route.update(t=clock())
        N.route_watch(clock(), status_fn=lambda: (0, next(seq, statuses[-1])), sleep=clock.sleep, clock=clock)
        return clock

    def test_watch_waits_for_the_new_route_then_fixes_rules_and_logs(self):
        self.connected()
        N.new_route(rng=__import__("random").Random(1), watch=False)
        self.run_watch([STATUS_WG, f"State: Connecting wg to 9.9.9.3 [{GW3}] → 9.9.9.4 [{GW4}]", STATUS_NEW])
        rt = N.route_public()
        self.assertEqual(rt["phase"], "done")
        self.assertEqual((rt["to"]["live"]["entry_id"], rt["to"]["live"]["exit_id"]), (GW3, GW4))
        self.assertIn("9.9.9.3:51822 → 9.9.9.4:51822", rt["message"])
        req = self.request()  # el ayudante vuelve a poner nuestras reglas por delante (sin nueva vuelta atrás)
        self.assertEqual((req["action"], req["lan"]), ("sync", True))
        log = self.log()
        self.assertEqual(len(log), 1)
        self.assertEqual((log[0]["nym"], log[0]["antes"], log[0]["ahora"]),
                         ("nueva ruta", f"{GW1} → {GW2}", f"{GW3} → {GW4}"))

    def test_watch_does_not_take_the_old_route_as_done(self):
        self.connected()
        N.new_route(watch=False)
        clock = self.run_watch([STATUS_WG] * 5 + [STATUS_NEW])
        self.assertEqual(N.route_public()["phase"], "done")
        self.assertGreaterEqual(clock.t - 1000, 18)

    def test_watch_falls_back_to_settings_then_gives_up(self):
        self.connected()
        N.new_route(watch=False)
        n = len(self.calls())
        self.run_watch(["State: Connecting wg to 9.9.9.3 [%s] → 9.9.9.4 [%s]" % (GW3, GW4)])
        later = self.calls()[n:]
        self.assertIn(["gateway", "set", "--entry-random", "--exit-random"], later)
        self.assertEqual(later.count(["reconnect"]), 1)
        rt = N.route_public()
        self.assertEqual(rt["phase"], "error")
        self.assertIn("vuelta atrás", rt["message"])
        self.assertEqual(self.log()[0]["resultado"], "no conectó")

    def test_watch_fallback_connects(self):
        self.connected()
        N.new_route(watch=False)
        connecting = "State: Connecting wg to 9.9.9.3 [%s] → 9.9.9.4 [%s]" % (GW3, GW4)
        self.run_watch([connecting] * 21 + [connecting, STATUS_WG])  # vuelve a una ruta de los ajustes (al azar)
        rt = N.route_public()
        self.assertEqual(rt["phase"], "done")
        self.assertIn("ajustes", rt["message"])
        self.assertEqual(self.log()[0]["nota"], "ruta de los ajustes")

    def test_disconnect_stops_the_watch(self):
        self.connected()
        N.new_route(watch=False)
        started = N._route["t"]
        N.act({"action": "disconnect"})
        n = len(self.calls())
        clock = Clock()
        clock.t = started
        N.route_watch(started, status_fn=lambda: (0, "State: Disconnected"), sleep=clock.sleep, clock=clock)
        self.assertEqual(self.calls()[n:], [])  # no reconecta por su cuenta
        self.assertIsNone(N.route_public())

    def test_connect_and_save_restore_settings_route(self):
        self.connected()
        N.new_route(watch=False)
        N.act({"action": "config", "entry": "", "exit": ""})
        self.assertIn(["gateway", "set", "--entry-random", "--exit-random"], self.calls())
        self.assertIsNone(N.route_public())

    def test_page_has_the_button(self):
        html = (ROOT / "panel" / "conexiones.html").read_text()
        self.assertIn('data-nact="new_route"', html)
        self.assertIn("Cambiando de ruta…", html)


class PolicyTests(unittest.TestCase):
    """Red → Nym no pide nunca contraseña: basta con la sesión del panel."""
    ACTIONS = ({"action": "install"}, {"action": "connect"}, {"action": "disconnect"}, {"action": "new_route"},
               {"action": "config", "mode": "dvpn", "allow_lan": True, "killswitch": False},
               {"action": "login", "mnemonic": PHRASE}, {"action": "logout"},
               {"action": "delete_device", "id": DEV1, "mnemonic": PHRASE})

    def setUp(self):
        import http.client
        import threading
        import panel as app
        self.app, self.http = app, http.client
        self.session = True
        self.enterContext(patch.object(app.Handler, "_session", lambda h: self.session))
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, body, headers=None):
        c = self.http.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        h = {"X-Panel": "1", "Content-Type": "application/json"} if headers is None else headers
        c.request("POST", "/api/red/nym", body=json.dumps(body).encode(), headers=h)
        r = c.getresponse()
        d = json.loads(r.read() or b"{}")
        c.close()
        return r.status, d

    def test_no_password_needed(self):
        for body in self.ACTIONS:
            self.assertFalse(self.app.needs_panel_password("/api/red/nym", body))

    def test_every_action_works_without_password(self):
        with patch.object(self.app.NYM, "act", side_effect=lambda d: {"ok": True, "message": d["action"]}) as act, \
                patch.object(self.app, "login_ok", side_effect=AssertionError("no debe mirarse")):
            for body in self.ACTIONS:
                self.assertEqual(self.post(body), (200, {"ok": True, "message": body["action"]}))
        self.assertEqual([c.args[0] for c in act.call_args_list], list(self.ACTIONS))

    def test_not_blocked_by_failed_password_attempts(self):
        with patch.object(self.app, "blocked", return_value=True), \
                patch.object(self.app.NYM, "act", return_value={"ok": True}):
            self.assertEqual(self.post({"action": "connect"})[0], 200)

    def test_nym_errors_are_400(self):
        with patch.object(self.app.NYM, "act", side_effect=N.NymError("mal")):
            self.assertEqual(self.post({"action": "connect"}), (400, {"error": "mal"}))

    def test_still_needs_panel_session_and_same_origin(self):
        with patch.object(self.app.NYM, "act") as act:
            self.session = False
            st, d = self.post({"action": "connect"})
            self.assertEqual((st, d.get("login")), (401, True))
            self.session = True
            st, _ = self.post({"action": "connect"}, headers={"Content-Type": "application/json"})  # sin X-Panel
            self.assertEqual(st, 403)
        act.assert_not_called()

    def test_page_does_not_ask_for_a_password(self):
        html = (ROOT / "panel" / "conexiones.html").read_text()
        js = html[html.index("// ------------------------------------------------------------------- Nym ---"):html.index("function show()")]
        self.assertNotIn("askRpcPassword", js)
        self.assertNotIn("password:", js)
        self.assertIn('POSTJ("/api/red/nym", body)', js)

if __name__ == "__main__":
    unittest.main()
