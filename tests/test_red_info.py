"""Red → Información: parsers de la red local, comprobaciones externas (simuladas) y test de conexión."""
import http.client
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402
import red_info as RI  # noqa: E402

IP_ADDR = json.dumps([
    {"ifindex": 1, "ifname": "lo", "operstate": "UNKNOWN", "link_type": "loopback", "address": "00:00:00:00:00:00",
     "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8, "scope": "host"}]},
    {"ifindex": 2, "ifname": "eth0", "operstate": "UP", "link_type": "ether", "address": "bc:24:11:c2:b8:a6", "mtu": 1500,
     "addr_info": [
         {"family": "inet", "local": "192.168.1.183", "prefixlen": 24, "scope": "global", "dynamic": True,
          "valid_life_time": 84493, "preferred_life_time": 84493},
         {"family": "inet6", "local": "2a01:db8::5", "prefixlen": 64, "scope": "global", "dynamic": True,
          "valid_life_time": 1798},
         {"family": "inet6", "local": "fe80::be24:11ff:fec2:b8a6", "prefixlen": 64, "scope": "link",
          "valid_life_time": 4294967295}]},
    {"ifindex": 3, "ifname": "veth12ab", "operstate": "UP", "link_type": "ether", "address": "aa:bb:cc:dd:ee:ff", "addr_info": []},
    {"ifindex": 4, "ifname": "docker0", "operstate": "DOWN", "link_type": "ether", "address": "ae:88:c1:92:a7:21",
     "addr_info": [{"family": "inet", "local": "172.17.0.1", "prefixlen": 16, "scope": "global",
                    "valid_life_time": 4294967295}]},
])
ROUTES = json.dumps([
    {"dst": "default", "gateway": "192.168.1.1", "dev": "eth0", "protocol": "dhcp", "metric": 100, "flags": []},
    {"dst": "192.168.1.0/24", "dev": "eth0", "protocol": "kernel", "scope": "link"},
])
NETWORKD_LEASE = """# This is private data. Do not parse.
ADDRESS=10.0.3.57
NETMASK=255.255.255.0
ROUTER=10.0.3.1
SERVER_ADDRESS=10.0.3.1
NEXT_SERVER=10.0.3.1
T1=1800
T2=3150
LIFETIME=3600
DNS=10.0.3.1 9.9.9.9
DOMAINNAME=lxd
CLIENTID=ffb6220feb00020000ab11
"""
DHCLIENT = """lease {
  interface "eth0";
  fixed-address 10.0.0.20;
  option subnet-mask 255.255.255.0;
  option routers 10.0.0.1;
  option dhcp-lease-time 7200;
  option dhcp-server-identifier 10.0.0.1;
  option domain-name-servers 10.0.0.1, 1.1.1.1;
  renew 4 2026/12/03 09:00:00;
  expire 4 2026/12/03 10:00:00;
}
lease {
  interface "eth0";
  fixed-address 10.0.0.21;
  option routers 10.0.0.254;
  option dhcp-server-identifier 10.0.0.254;
  option domain-name-servers 10.0.0.254;
  expire 5 2026/12/04 12:30:00;
}
"""
NMCLI = """GENERAL.DEVICE:ens18
DHCP4.OPTION[1]:broadcast_address = 192.168.1.255
DHCP4.OPTION[3]:dhcp_lease_time = 86400
DHCP4.OPTION[4]:dhcp_server_identifier = 192.168.1.1
DHCP4.OPTION[6]:domain_name_servers = 192.168.1.53 9.9.9.9
DHCP4.OPTION[7]:expiry = 1796459516
DHCP4.OPTION[9]:ip_address = 192.168.1.183
DHCP4.OPTION[28]:routers = 192.168.1.1
GENERAL.DEVICE:lo
"""


class ParsersTest(unittest.TestCase):
    def test_ip_addr(self):
        ifs = RI.parse_ip_addr(IP_ADDR)
        self.assertEqual([i["name"] for i in ifs], ["eth0", "docker0"])  # sin lo ni veth*
        e = ifs[0]
        self.assertEqual((e["state"], e["mac"], e["index"]), ("UP", "bc:24:11:c2:b8:a6", 2))
        self.assertEqual(e["ipv4"][0], {"ip": "192.168.1.183", "prefix": 24, "scope": "global", "dynamic": True,
                                        "valid_secs": 84493, "mask": "255.255.255.0"})
        self.assertEqual([a["ip"] for a in e["ipv6"]], ["2a01:db8::5", "fe80::be24:11ff:fec2:b8a6"])
        self.assertNotIn("valid_secs", e["ipv6"][1])  # «para siempre»
        self.assertEqual(ifs[1]["ipv4"][0]["mask"], "255.255.0.0")
        self.assertEqual(RI.parse_ip_addr(""), [])
        self.assertEqual(RI.parse_ip_addr("no es json"), [])

    def test_routes(self):
        self.assertEqual(RI.parse_routes(ROUTES), [{"gateway": "192.168.1.1", "dev": "eth0", "protocol": "dhcp", "metric": 100}])
        self.assertEqual(RI.parse_routes("[]"), [])

    def test_resolv_conf(self):
        r = RI.parse_resolv("# generado\nnameserver 127.0.0.53\noptions edns0 trust-ad\nsearch r.m4k lan\n")
        self.assertEqual(r, {"nameservers": ["127.0.0.53"], "search": ["r.m4k", "lan"], "stub": True})
        r = RI.parse_resolv("nameserver 9.9.9.9 # quad9\nnameserver 2620:fe::fe\ndomain casa\n")
        self.assertEqual(r, {"nameservers": ["9.9.9.9", "2620:fe::fe"], "search": ["casa"], "stub": False})

    def test_resolvectl(self):
        out = "Global: 1.1.1.1#cloudflare-dns.com\nLink 3 (docker0):\nLink 2 (ens18): 192.168.1.53 fd00::53\n"
        self.assertEqual(RI.parse_resolvectl_dns(out), [{"link": "global", "servers": ["1.1.1.1"]},
                                                         {"link": "ens18", "servers": ["192.168.1.53", "fd00::53"]}])

    def test_networkd_lease(self):
        self.assertEqual(RI.parse_networkd_lease(NETWORKD_LEASE), {
            "address": "10.0.3.57", "router": "10.0.3.1", "server": "10.0.3.1", "dns": ["10.0.3.1", "9.9.9.9"],
            "lifetime": 3600, "domain": "lxd"})
        self.assertIsNone(RI.parse_networkd_lease("# vacío\n"))

    def test_dhclient_lease(self):
        r = RI.parse_dhclient_leases(DHCLIENT)
        self.assertEqual(r["eth0"]["address"], "10.0.0.21")  # la última
        self.assertEqual(r["eth0"]["server"], "10.0.0.254")
        self.assertEqual(r["eth0"]["expires"], 1796387400)  # 2026-12-04 12:30:00 UTC
        first = RI.parse_dhclient_leases(DHCLIENT.split("}\n")[0] + "}\n")["eth0"]
        self.assertEqual((first["dns"], first["lifetime"], first["router"]), (["10.0.0.1", "1.1.1.1"], 7200, "10.0.0.1"))

    def test_nmcli(self):
        r = RI.parse_nmcli_dhcp4(NMCLI)
        self.assertEqual(r, {"ens18": {"address": "192.168.1.183", "router": "192.168.1.1", "server": "192.168.1.1",
                                       "dns": ["192.168.1.53", "9.9.9.9"], "expires": 1796459516, "lifetime": 86400}})


class LocalInfoTest(unittest.TestCase):
    def fake_run(self, outputs):
        def run(cmd, timeout=5):
            return outputs.get(" ".join(cmd[:3]), "")
        return run

    def test_local_info_dhclient_and_stub(self):
        files = {"/etc/resolv.conf": "nameserver 127.0.0.53\nsearch lan\n",
                 "/run/systemd/resolve/resolv.conf": "nameserver 192.168.1.1\n", "/x/dhclient.eth0.leases": DHCLIENT}
        run = self.fake_run({"ip -j addr": IP_ADDR, "ip -j route": ROUTES})
        glob = lambda pat: ["/x/dhclient.eth0.leases"] if pat.startswith("/var/lib/dhcp/dhclient") else []  # noqa: E731
        with patch.object(RI, "_run", run), patch.object(RI, "_read", lambda p: files.get(str(p), "")), \
                patch.object(RI, "glob", glob), patch.object(RI, "_which", lambda c: False):
            d = RI.local_info()
        self.assertEqual(d["main"], "eth0")
        self.assertEqual(d["gateways4"][0]["gateway"], "192.168.1.1")
        eth0 = d["interfaces"][0]
        self.assertEqual((eth0["dhcp"]["dhcp"], eth0["dhcp"]["source"], eth0["dhcp"]["server"]), (True, "dhclient", "10.0.0.254"))
        self.assertEqual(d["interfaces"][1]["dhcp"]["dhcp"], False)  # docker0: fija
        self.assertTrue(d["dns"]["stub"])
        self.assertEqual(d["dns"]["servers"], ["192.168.1.1"])
        self.assertEqual(d["dns"]["upstream_source"], "/run/systemd/resolve/resolv.conf")

    def test_local_info_kernel_dynamic_and_no_ip(self):
        with patch.object(RI, "_run", self.fake_run({"ip -j addr": IP_ADDR, "ip -j route": ROUTES})), \
                patch.object(RI, "_read", lambda p: "nameserver 9.9.9.9\n" if str(p) == "/etc/resolv.conf" else ""), \
                patch.object(RI, "glob", lambda pat: []), patch.object(RI, "_which", lambda c: False):
            d = RI.local_info()
        dh = d["interfaces"][0]["dhcp"]
        self.assertTrue(dh["dhcp"])
        self.assertIn("kernel", dh["source"])
        self.assertAlmostEqual(dh["expires"], time.time() + 84493, delta=5)
        self.assertEqual(d["dns"]["servers"], ["9.9.9.9"])
        with patch.object(RI, "_run", lambda cmd, timeout=5: ""), patch.object(RI, "_read", lambda p: ""):
            d = RI.local_info()  # sin iproute2 ni resolv.conf: no revienta
        self.assertEqual((d["available"], d["interfaces"], d["main"], d["dns"]["servers"]), (False, [], None, []))


GEO = {"as_number": 48881, "isp_name": "DataNode DC SRL", "country_code": "RO", "country_name": "Romania",
       "region_name": None, "city_name": None, "ip": "80.97.27.98"}
RES_GEO = {"as_number": 25820, "isp_name": "IT7 Networks Inc", "country_code": "JP", "country_name": "Japan",
           "region_name": "Osaka", "city_name": "Osaka"}


def fake_get(routes):
    calls = []

    def get(url, timeout=RI.TIMEOUT, data=None, headers=None):
        calls.append(url)
        for prefix, v in routes.items():
            if url.startswith(prefix) or (prefix.startswith("*") and prefix[1:] in url):
                if isinstance(v, Exception):
                    raise v
                return v if isinstance(v, bytes) else json.dumps(v).encode()
        raise OSError("sin red en los tests")
    get.calls = calls
    return get


class ExternalTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(RI._ext, {"t": 0, "v": None}))
        self.enterContext(patch.object(RI, "dns_config", lambda: {"servers": ["192.168.1.53"]}))

    def test_public_ip_and_dns(self):
        get = fake_get({"https://ipv4.ipleak.net/json/": GEO, "https://ipv6.ipleak.net/json/": OSError("Network is unreachable"),
                        "https://ipleak.net/json/178.157.59.51": RES_GEO, "*.ipleak.net/dnsdetection/": {"ip": {"178.157.59.51": 2}}})
        with patch.object(RI, "_get", get):
            v = RI.external()
            again = RI.external()
        self.assertEqual((v["ipv4"]["ip"], v["ipv4"]["isp"], v["ipv4"]["asn"], v["ipv4"]["via"]),
                         ("80.97.27.98", "DataNode DC SRL", "AS48881", "ipleak.net"))
        self.assertIsNone(v["ipv6"]["ip"])
        self.assertIn("unreachable", v["ipv6"]["error"])
        r = v["dns"]["resolvers"]
        self.assertEqual([(x["ip"], x["queries"], x["country"]) for x in r], [("178.157.59.51", 6, "Japan")])
        self.assertEqual(v["dns"]["verdict"]["level"], "info")  # DNS configurado privado: reenvía
        self.assertFalse(v["cached"])
        self.assertTrue(again["cached"])
        n = len(get.calls)
        dns_urls = [u for u in get.calls if u.endswith("/dnsdetection/")]
        self.assertEqual(len(set(dns_urls)), 3)
        for u in dns_urls:
            self.assertRegex(u, r"^https://[0-9a-f]{40}\.ipleak\.net/dnsdetection/$")
        with patch.object(RI, "_get", get):
            RI.external(force=True)
        self.assertGreater(len(get.calls), n)

    def test_fallback_to_cloudflare_trace(self):
        get = fake_get({"https://ipv4.ipleak.net/json/": OSError("Name or service not known"),
                        "https://1.1.1.1/cdn-cgi/trace": b"fl=1\nip=80.97.27.98\nloc=RO\n",
                        "https://ipleak.net/json/80.97.27.98": GEO})
        with patch.object(RI, "_get", get):
            v = RI.public_ip()
        self.assertEqual((v["ipv4"]["ip"], v["ipv4"]["isp"]), ("80.97.27.98", "DataNode DC SRL"))
        self.assertIn("1.1.1.1", v["ipv4"]["via"])

    def test_everything_fails(self):
        with patch.object(RI, "_get", fake_get({})):
            v = RI.external()
        self.assertIsNone(v["ipv4"]["ip"])
        self.assertIn("1.1.1.1", v["ipv4"]["error"])
        self.assertEqual(v["dns"]["resolvers"], [])
        self.assertTrue(v["dns"]["error"])
        self.assertEqual(v["dns"]["verdict"]["level"], "warn")

    def test_verdict(self):
        res = [{"ip": "9.9.9.9", "isp": "Quad9"}]
        self.assertEqual(RI.dns_verdict(["9.9.9.9"], res)["level"], "ok")
        self.assertEqual(RI.dns_verdict(["192.168.1.1"], res)["level"], "info")
        w = RI.dns_verdict(["1.1.1.1"], [{"ip": "80.58.61.250", "isp": "Telefonica"}])
        self.assertEqual(w["level"], "warn")
        self.assertIn("Telefonica", w["text"])

    def test_no_proxy(self):
        """Nada sale por un proxy del entorno (p. ej. Tor): el opener no tiene ProxyHandler con proxies."""
        ph = [h for h in RI._OPENER.handlers if isinstance(h, RI.urllib.request.ProxyHandler) and h.proxies]
        self.assertEqual(ph, [])


class SpeedTestTest(unittest.TestCase):
    def test_single_flight(self):
        gate, started, runs = threading.Event(), threading.Event(), []

        def runner(progress):
            runs.append(1)
            progress("download")
            started.set()
            gate.wait(5)
            return {"download": {"mbps": 42.0}}

        st = RI.SpeedTest(runner)
        self.assertEqual(st.start(), {"ok": True, "running": True})
        self.assertTrue(started.wait(5))
        busy = st.start()
        self.assertFalse(busy["ok"])
        self.assertTrue(busy["running"])
        s = st.status()
        self.assertEqual((s["running"], s["phase"]), (True, "download"))
        gate.set()
        for _ in range(100):
            if not st.status()["running"]:
                break
            time.sleep(0.02)
        s = st.status()
        self.assertEqual((s["running"], s["result"], s["error"], len(runs)), (False, {"download": {"mbps": 42.0}}, None, 1))
        self.assertIsNotNone(s["finished"])

    def test_error_keeps_previous_result(self):
        results = [{"x": 1}]

        def runner(progress):
            if results:
                return results.pop()
            raise RuntimeError("se cortó")

        st = RI.SpeedTest(runner)
        for _ in range(2):
            st.start()
            for _ in range(100):
                if not st.status()["running"]:
                    break
                time.sleep(0.02)
        s = st.status()
        self.assertEqual((s["result"], s["error"]), ({"x": 1}, "se cortó"))

    def test_run_test_collects_errors(self):
        phases = []
        with patch.object(RI, "latency", lambda: [{"host": "1.1.1.1", "min": 10.0, "avg": 11.0}]), \
                patch.object(RI, "download", side_effect=OSError("timed out")), \
                patch.object(RI, "upload", lambda: {"mbps": 5.0, "bytes": 1, "secs": 1}):
            r = RI.run_test(phases.append)
        self.assertEqual(phases, ["latency", "download", "upload"])
        self.assertEqual(r["download"], {"error": "timed out"})
        self.assertEqual(r["upload"]["mbps"], 5.0)


class EndpointsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(app.Handler, "_session", lambda h: True))
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        h = {"X-Panel": "1", "Content-Type": "application/json"} if headers is None else headers
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = c.getresponse()
        raw = r.read()
        data = json.loads(raw) if "json" in (r.getheader("Content-Type") or "") else raw
        c.close()
        return r.status, data

    def test_info(self):
        with patch.object(RI, "local_info", return_value={"hostname": "h", "interfaces": []}):
            self.assertEqual(self.req("GET", "/api/red/info", headers={}), (200, {"hostname": "h", "interfaces": []}))

    def test_externo_post_only_with_panel_header(self):
        with patch.object(RI, "external", return_value={"ipv4": {"ip": "1.2.3.4"}}) as ext:
            st, d = self.req("POST", "/api/red/externo", {"force": True})
            self.assertEqual((st, d["ipv4"]["ip"]), (200, "1.2.3.4"))
            ext.assert_called_once_with(True)
            st, _ = self.req("POST", "/api/red/externo", {}, headers={"Content-Type": "application/json"})  # sin X-Panel
            self.assertEqual(st, 403)
            st, _ = self.req("GET", "/api/red/externo", headers={})
            self.assertEqual(st, 404)
            self.assertEqual(ext.call_count, 1)

    def test_externo_needs_session(self):
        with patch.object(app.Handler, "_session", lambda h: False), patch.object(RI, "external") as ext:
            st, d = self.req("POST", "/api/red/externo", {})
        self.assertEqual(st, 401)
        ext.assert_not_called()

    def test_speed_test_endpoints(self):
        gate = threading.Event()
        st_obj = RI.SpeedTest(lambda progress: (gate.wait(5), {"ok": 1})[1])
        with patch.object(RI, "SPEED", st_obj):
            self.assertEqual(self.req("POST", "/api/red/test", {}), (200, {"ok": True, "running": True}))
            st, d = self.req("POST", "/api/red/test", {})
            self.assertEqual((st, d["ok"], d["running"]), (200, False, True))
            st, d = self.req("GET", "/api/red/test", headers={})
            self.assertTrue(d["running"])
            gate.set()
            for _ in range(100):
                st, d = self.req("GET", "/api/red/test", headers={})
                if not d["running"]:
                    break
                time.sleep(0.02)
            self.assertEqual(d["result"], {"ok": 1})


if __name__ == "__main__":
    unittest.main()
