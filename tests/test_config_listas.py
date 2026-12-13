"""Configuración → listas (rendezvous, listen, Electrum…): lo que acepta /api/config al guardarlas."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402

PEER = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw"
RV = [f"/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/{PEER}",
      f"/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/{PEER}"]


def coerce(key, value):
    return app.coerce(key, value, app.SCHEMA[key])


class ListasTest(unittest.TestCase):
    def test_lists_are_saved_as_lists(self):
        self.assertEqual(coerce("network.rendezvous_point", [" " + RV[0], RV[1], ""]), RV)
        self.assertEqual(coerce("network.rendezvous_point", []), [])
        self.assertEqual(coerce("network.listen", ["/ip4/0.0.0.0/tcp/9939", "/ip6/::/tcp/9939"]), ["/ip4/0.0.0.0/tcp/9939", "/ip6/::/tcp/9939"])
        self.assertEqual(coerce("network.external_addresses", ["/ip4/203.0.113.5/tcp/9939"]), ["/ip4/203.0.113.5/tcp/9939"])
        urls = ["ssl://electrum.blockstream.info:50002", "tcp://bitcoin.lu.ke:50001", "ssl://[2001:db8::1]:50002"]
        self.assertEqual(coerce("bitcoin.electrum_rpc_urls", urls), urls)
        # el formato antiguo (texto, uno por línea) sigue valiendo
        self.assertEqual(coerce("network.rendezvous_point", "\n".join(RV)), RV)

    def test_rejects(self):
        bad = [
            ("network.rendezvous_point", [RV[0], RV[0]], "repetido"),
            ("network.rendezvous_point", ["/dns4/x.org/tcp/443/wss"], "/p2p/"),
            ("network.rendezvous_point", ["/dns4/x.org/tcp/443/p2p/hola"], "/p2p/"),
            ("network.rendezvous_point", ["dns4/x.org"], "empezar por /"),
            ("network.listen", ["/ip4/0.0.0.0/tcp/9939", "/ip4/0.0.0.0/tcp/9939"], "repetido"),
            ("bitcoin.electrum_rpc_urls", ["https://electrum.example.org:50002"], "tcp://"),
            ("bitcoin.electrum_rpc_urls", ["ssl://electrum.example.org"], "tcp://"),
            ("bitcoin.electrum_rpc_urls", ["ssl://a.org:50002", "ssl://a.org:50002"], "repetido"),
            ("bitcoin.electrum_rpc_urls", ['ssl://a"b.org:1'], ""),
        ]
        for key, value, msg in bad:
            with self.subTest(key=key, value=value):
                with self.assertRaises(app.EditError) as cm:
                    coerce(key, value)
                self.assertIn(msg, str(cm.exception))

    def test_default_lists_pass(self):
        import tomllib
        d = tomllib.loads((Path(__file__).resolve().parents[1] / "deploy" / "default.toml").read_text())
        for key in ("network.rendezvous_point", "network.listen", "bitcoin.electrum_rpc_urls"):
            sec, k = key.split(".")
            if k in d.get(sec, {}):
                self.assertEqual(coerce(key, d[sec][k]), d[sec][k])


if __name__ == "__main__":
    unittest.main()
