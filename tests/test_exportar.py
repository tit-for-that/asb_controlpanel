"""Wallets → Exportar: wallet.dat de Bitcoin Core, zips de Monero, autenticación y que no se registren secretos.

Todas las claves son de usar y tirar (os.urandom). La prueba con Bitcoin Core de verdad solo corre si encuentra
bitcoind y bitcoin-cli (en el PATH o en la carpeta de BITCOIN_CORE_BIN); si no, se salta.
"""
import hashlib
import http.client
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import exportar as XE  # noqa: E402
import panel as app  # noqa: E402
import vanity_core as VC  # noqa: E402
import wallet_export as WE  # noqa: E402


def throwaway():
    seed = os.urandom(32)
    k = int.from_bytes(os.urandom(32), "big") % (WE.N - 1) + 1
    return seed, k


class PrimitivesTest(unittest.TestCase):
    def test_bip32_vector_1(self):
        m = WE.XPriv.master(bytes.fromhex("000102030405060708090a0b0c0d0e0f"))
        self.assertEqual(m.xprv(), "xprv9s21ZrQH143K3QTDL4LXw2F7HEK3wJUD2nW2nRk4stbPy6cq3jPPqjiChkVvvNKmPGJxWUtg6LnF5kejMRNNU3TGtRBeJgk33yuGBxrMPHi")
        self.assertEqual(m.xpub(), "xpub661MyMwAqRbcFtXgS5sYJABqqG9YLmC4Q1Rdap9gSE8NqtwybGhePY2gZ29ESFjqJoCu1Rupje8YtGqsefD265TMg7usUDFdp6W1EGMcet8")
        c = m.derive((WE.HARD, 1))
        self.assertEqual(c.xprv(), "xprv9wTYmMFdV23N2TdNG573QoEsfRrWKQgWeibmLntzniatZvR9BmLnvSxqu53Kw1UmYPxLgboyZQaXwTCg8MSY3H2EU4pWcQDnRnrVA1xe8fs")
        self.assertEqual(c.xpub(), "xpub6ASuArnXKPbfEwhqN6e3mwBcDTgzisQN1wXN9BJcM47sSikHjJf3UFHKkNAWbWMiGj7Wf5uMash7SyYq527Hqck2AxYysAA7xmALppuCkwQ")
        # derivación pública = pública de la privada derivada
        pk, cc = WE.pub_ckd(WE.pub(m.k), m.c, 7)
        self.assertEqual(pk, WE.pub(m.ckd(7).k))

    def test_descriptor_checksum_and_wif(self):
        wif = "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn"   # clave pública de ejemplo (k = 1)
        self.assertEqual(WE.desc_checksum(f"wpkh({wif})"), "gul0776m")
        k, comp, net = WE.wif_decode(wif)
        self.assertEqual((k, comp, net), (1, True, "main"))
        self.assertEqual(WE.wif_encode(k), wif)
        with self.assertRaises(WE.ExportError):
            WE.wif_decode(wif[:-1] + ("o" if wif[-1] != "o" else "p"))

    def test_swap_seed_derivation(self):
        seed, _ = throwaway()
        m = WE.swap_btc_master(seed)
        self.assertEqual(m.xprv(), WE.XPriv.master(hashlib.sha256(seed + b"BITCOIN_EXTENDED_PRIVATE_KEY").digest()).xprv())
        ext, inn = WE.asb_descriptors(seed, "asb", 1700000000)
        self.assertTrue(ext.string(False).startswith(f"wpkh([{m.fp_master.hex()}/84h/0h/0h]xpub"))
        self.assertIn("/0/*)#", ext.string(False))
        self.assertIn("/1/*)#", inn.string(False))
        bdk = ext.string(False, "'").split("#")[0], inn.string(False, "'")
        self.assertTrue(WE.bdk_public_matches([ext, inn], *bdk))
        other = WE.asb_descriptors(os.urandom(32), "x", 0)
        self.assertFalse(WE.bdk_public_matches(other, *bdk))


class WalletDatTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        seed, k = throwaway()
        self.descs = WE.asb_descriptors(seed, "asb", 1700000000) + [WE.Desc("mined", 1710000000, key=k, label="vanity x")]

    def test_plain_round_trip(self):
        f = self.root / "wallet.dat"
        WE.write_wallet_dat(str(f), self.descs)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        con = sqlite3.connect(f)
        self.assertEqual(con.execute("pragma application_id").fetchone()[0], -104942375)  # f9beb4d9
        self.assertEqual(con.execute("pragma user_version").fetchone()[0], 0)
        con.close()
        recs = WE.read_wallet_dat(str(f))
        names = sorted({k[1:1 + k[0]].decode() for k in recs})
        self.assertEqual(names, ["activeexternalspk", "activeinternalspk", "bestblock", "bestblock_nomerkle", "flags", "name",
                                 "purpose", "version", "walletdescriptor", "walletdescriptorcache", "walletdescriptorkey"])
        self.assertTrue(WE.check_written(str(f), self.descs))
        # el descriptor guardado es el público, con su fecha y su rango
        wd = {k[-32:]: v for k, v in recs.items() if k.startswith(WE.ser_str("walletdescriptor"))
              and not k.startswith(WE.ser_str("walletdescriptorkey")) and not k.startswith(WE.ser_str("walletdescriptorcache"))}
        for d in self.descs:
            v = wd[d.desc_id()]
            s = d.string(False)
            self.assertEqual(v[1:1 + v[0]].decode(), s)
            self.assertEqual(v[1 + v[0]:], WE.struct.pack("<Qiii", d.birth, 0, 0, WE.KEYPOOL if d.ranged else 1))
        self.assertEqual(recs[WE.ser_str("activeexternalspk") + b"\x02"], self.descs[0].desc_id())
        self.assertEqual(recs[WE.ser_str("activeinternalspk") + b"\x02"], self.descs[1].desc_id())
        with self.assertRaises(FileExistsError):
            WE.write_wallet_dat(str(f), self.descs)

    def test_encrypted_round_trip(self):
        f = self.root / "wallet.dat"
        WE.write_wallet_dat(str(f), self.descs, "contraseña larga", iterations=30000)
        recs = WE.read_wallet_dat(str(f))
        raw = b"".join(k + v for k, v in recs.items())
        self.assertFalse(any(k.startswith(WE.ser_str("walletdescriptorkey")) for k in recs))
        for d in self.descs:
            self.assertNotIn(d.secret().to_bytes(32, "big"), raw)
        self.assertTrue(WE.check_written(str(f), self.descs, "contraseña larga"))
        with self.assertRaises(Exception):
            WE.check_written(str(f), self.descs, "otra contraseña")


def _core_bins():
    d = os.environ.get("BITCOIN_CORE_BIN")
    found = [str(Path(d) / n) if d else shutil.which(n) for n in ("bitcoind", "bitcoin-cli")]
    return found if all(x and Path(x).exists() for x in found) else None


@unittest.skipUnless(_core_bins(), "sin bitcoind/bitcoin-cli (BITCOIN_CORE_BIN)")
class BitcoinCoreTest(unittest.TestCase):
    """Bitcoin Core carga el wallet.dat y da los mismos descriptores privados que importdescriptors."""

    @classmethod
    def setUpClass(cls):
        cls.bitcoind, cls.cli = _core_bins()
        cls.dd = Path(tempfile.mkdtemp())
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        (cls.dd / "bitcoin.conf").write_text(f"server=1\nlisten=0\nconnect=0\ndnsseed=0\nfixedseeds=0\nrpcport={port}\n"
                                            "rpcbind=127.0.0.1\nrpcallowip=127.0.0.1\nrpcuser=t\nrpcpassword=t\nprune=550\n")
        subprocess.run([cls.bitcoind, f"-datadir={cls.dd}", "-daemon"], check=True, capture_output=True)
        for _ in range(100):
            if cls.rpc("getblockcount", check=False).returncode == 0:
                break
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.rpc("stop", check=False)
        for _ in range(100):
            if not (cls.dd / "bitcoind.pid").exists():
                break
            time.sleep(0.2)
        shutil.rmtree(cls.dd, ignore_errors=True)

    @classmethod
    def rpc(cls, *args, wallet=None, check=True):
        cmd = [cls.cli, f"-datadir={cls.dd}"] + ([f"-rpcwallet={wallet}"] if wallet else []) + list(args)
        r = subprocess.run(cmd, capture_output=True, text=True)
        if check and r.returncode:
            raise AssertionError(r.stderr)
        return r

    def descs(self, wallet):
        out = json.loads(self.rpc("listdescriptors", "true", wallet=wallet).stdout)["descriptors"]
        return sorted((d["desc"].split("#")[0].replace("'", "h"), d["timestamp"], d["active"], d.get("internal")) for d in out)

    def test_core_loads_plain_and_encrypted(self):
        seed, k = throwaway()
        descs = WE.asb_descriptors(seed, "asb", 1700000000) + [WE.Desc("mined", 1710000000, key=k, label="vanity")]
        want = sorted((d.string(True).split("#")[0], d.birth, d.ranged, (d.chain == 1) if d.ranged else None) for d in descs)
        req = [{"desc": d.string(True), "timestamp": d.birth, **({"active": True, "internal": d.chain == 1, "range": [0, 999]}
                                                                 if d.ranged else {"label": "vanity"})} for d in descs]
        self.rpc("-named", "createwallet", "wallet_name=ref", "blank=true")
        self.assertTrue(all(r["success"] for r in json.loads(self.rpc("importdescriptors", json.dumps(req), wallet="ref").stdout)))
        self.assertEqual(self.descs("ref"), want)
        for name, pw in (("plain", None), ("enc", "contraseña de prueba")):
            (self.dd / name).mkdir()
            WE.write_wallet_dat(str(self.dd / name / "wallet.dat"), descs, pw)
            self.rpc("loadwallet", name)
            if pw:
                self.assertNotEqual(self.rpc("walletpassphrase", "mala", "10", wallet=name, check=False).returncode, 0)
                # bloqueada: sigue dando direcciones (caché de la clave pública extendida)
                self.assertEqual(self.rpc("getnewaddress", "", "bech32", wallet=name).stdout.strip(), descs[0].address(0))
                self.rpc("walletpassphrase", pw, "60", wallet=name)
            self.assertEqual(self.descs(name), want)
            for d in descs:
                info = json.loads(self.rpc("getaddressinfo", d.address(0), wallet=name).stdout)
                self.assertTrue(info["ismine"] and info["solvable"])
            ver = json.loads(self.rpc("getnetworkinfo").stdout)["version"]
            if not pw and ver >= 320000:
                # mismos registros que la cartera que crea ese Bitcoin Core (salvo el bloque en el que estaba). Las
                # versiones anteriores escriben además «minversion» y el endurecido con «'»: ahí basta lo de arriba.
                self.rpc("unloadwallet", "ref")   # Bitcoin Core tiene el archivo bloqueado mientras está cargada
                ref = self.dd / "ref" / "wallet.dat"
                skip = {WE.ser_str("bestblock"), WE.ser_str("bestblock_nomerkle"), WE.ser_str("version")}
                a = {k: v for k, v in WE.read_wallet_dat(str(ref)).items() if k not in skip}
                b = {k: v for k, v in WE.records(descs).items() if k not in skip}
                nm = lambda k: k[1:1 + k[0]].decode()  # noqa: E731
                self.assertEqual({(nm(k), k.hex()) for k in a if a[k] != b.get(k)}, set())
                self.assertEqual({(nm(k), k.hex()) for k in b if b[k] != a.get(k)}, set())


def make_bdk(db, descs):
    db.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE bdk_wallet (id INTEGER PRIMARY KEY NOT NULL CHECK (id = 0), descriptor TEXT, change_descriptor TEXT, network TEXT)")
    c.execute("CREATE TABLE bdk_anchors (txid TEXT, block_height INTEGER, block_hash TEXT, confirmation_time INTEGER DEFAULT -1)")
    c.execute("CREATE TABLE bdk_txs (txid TEXT PRIMARY KEY, raw_tx BLOB, last_seen INTEGER, last_evicted INTEGER, first_seen INTEGER)")
    c.execute("insert into bdk_wallet values (0, ?, ?, 'bitcoin')", (descs[0].string(False, "'"), descs[1].string(False, "'")))
    c.execute("insert into bdk_anchors values ('t', 1, 'h', 1750000000)")
    c.commit()
    c.close()


class FakePool:
    def __init__(self, d):
        self.dir = Path(d)
        self.lock = threading.RLock()
        self.open_id = None
        self.calls = []

    def call(self, method, params=None, timeout=60):
        self.calls.append(method)
        return {}


class Env:
    """Un panel de mentira: asb con seed.pem y BDK, atomic_btc, una BTC minada y tres Monero."""

    def __init__(self, root):
        self.root = Path(root)
        self.data = self.root / "asb" / "data"
        self.data.mkdir(parents=True)
        self.seed, self.k = throwaway()
        self.cseed = os.urandom(32)
        (self.data / "seed.pem").write_text(VC.seed_to_pem(self.seed))
        self.asb_descs = WE.asb_descriptors(self.seed, "atomic_xmr", 0)
        make_bdk(self.data / "wallet" / "wallet-post-bdk-1.0" / "wallet-db.sqlite", self.asb_descs)
        cd = self.root / "panel" / "compra-xmr" / "datos" / "mainnet"
        cd.mkdir(parents=True)
        (cd / "seed.pem").write_text(VC.seed_to_pem(self.cseed))
        self.wallets = self.root / "wallets"
        b = self.wallets / "btc" / "20261130-001956-m0ner0"
        b.mkdir(parents=True)
        self.addr = VC.btc_address(self.k)
        self.wif = VC.btc_wif(self.k)
        (b / "info.json").write_text(json.dumps({"id": b.name, "kind": "btc", "address": self.addr, "label": "m0ner0", "created": 1790000000}))
        (b / "key.json").write_text(json.dumps({"address": self.addr, "wif": self.wif, "descriptor": f"wpkh({self.wif})"}))
        # Monero: la del asb (viva), una de la colección con archivos y otra minada sin archivos
        self.live = self.data / "monero" / "wallets"
        self.live.mkdir(parents=True)
        (self.live / "asb-wallet.keys").write_bytes(b"live-keys")
        (self.live / "asb-wallet").write_bytes(b"live-cache-being-written")
        self.coll = self.wallets / "xmr" / "20261129-025903-AXMR"
        self.coll.mkdir(parents=True)
        (self.coll / "info.json").write_text(json.dumps({"id": self.coll.name, "address": "4AXMRexample", "label": "AXMR", "restore_height": 3816659}))
        (self.coll / "asb-wallet.keys").write_bytes(b"axmr-keys")
        (self.coll / "asb-wallet").write_bytes(b"axmr-cache-old")
        self.xspend = VC.sc_reduce(os.urandom(32))
        self.xaddr = VC.xmr_address(self.xspend)
        nf = self.wallets / "xmr" / "20261201-000000-nofiles"
        nf.mkdir(parents=True)
        (nf / "info.json").write_text(json.dumps({"id": nf.name, "address": self.xaddr, "label": "nofiles", "restore_height": 3818000}))
        (nf / "keys.json").write_text(json.dumps({"address": self.xaddr, "spend_key": self.xspend.hex(), "view_key": "00" * 32, "restore_height": 3818000}))
        self.pool = FakePool(self.root / "panel" / "xmr-sync")
        (self.pool.dir / "w").mkdir(parents=True)
        self.state = {"xmr_active": "20261130-002002-monero"}

    def sources(self):
        out = {"asb": {"dir": self.live, "address": "47Qvexample", "label": "Wallet del atomic_xmr"}}
        out[self.coll.name] = {"dir": self.coll, "address": "4AXMRexample", "label": "AXMR"}
        return out

    def exporter(self, xmr_files=None, **kw):
        def no_cli(*_a):
            raise RuntimeError("sin monero-wallet-cli")
        return XE.Exporter(wallets_dir=self.wallets, xmr_pool=self.pool, xmr_sources=self.sources, wallets_state=lambda: self.state,
                           asb_data_dir=lambda: self.data, compra_dir=self.root / "panel" / "compra-xmr", btc_network=lambda: "mainnet",
                           xmr_wallet_files=xmr_files or no_cli, external_address=lambda: "bc1qexternaexample", **kw)

    def secrets(self):
        acct = WE.swap_btc_master(self.seed).derive((84 | WE.HARD, WE.HARD, WE.HARD))
        cacct = WE.swap_btc_master(self.cseed).derive((84 | WE.HARD, WE.HARD, WE.HARD))
        return [acct.xprv(), cacct.xprv(), self.wif, self.xspend.hex(), self.seed.hex(), self.cseed.hex()]


class ExporterTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = Env(self.root / "env")
        self.work = self.root / "work"
        self.work.mkdir(mode=0o700)

    def test_btc_listing_has_no_secrets(self):
        items = self.env.exporter().btc_items()
        self.assertEqual([i["id"] for i in items], ["atomic_xmr", "atomic_btc", "20261130-001956-m0ner0", "externa"])
        self.assertEqual([i["included"] for i in items], [True, True, True, False])
        self.assertEqual(items[0]["birth"], 1750000000 - XE.BIRTH_MARGIN)   # la primera tx que vio BDK, menos el margen
        self.assertEqual(items[2]["birth"], 1790000000 - XE.MINED_MARGIN)
        blob = json.dumps(items)
        for s in self.env.secrets():
            self.assertNotIn(s, blob)

    def test_btc_encrypted_zip(self):
        f, name, summary = self.env.exporter().build_btc("contraseña-larga", self.work)
        self.assertTrue(name.startswith("bitcoin-core-atomic_market-") and name.endswith(".zip"))
        self.assertEqual(summary["descriptores"], 5)
        self.assertTrue(summary["cifrado"])
        with zipfile.ZipFile(f) as z:
            self.assertEqual(sorted(z.namelist()), ["README.txt", "atomic_market/wallet.dat", "descriptores-publicos.txt"])
            raw = b"".join(z.read(n) for n in z.namelist())
            readme = z.read("README.txt").decode()
            pubs = json.loads(z.read("descriptores-publicos.txt"))
            wd = self.root / "w.dat"
            wd.write_bytes(z.read("atomic_market/wallet.dat"))
        for s in self.env.secrets():
            self.assertNotIn(s.encode(), raw)
        self.assertIn(self.env.addr, readme)
        self.assertIn("CIFRADA", readme)
        self.assertEqual(len(pubs), 5)
        self.assertFalse(any("prv" in p["desc"] for p in pubs))
        descs = [d for d, _ in self.env.exporter().btc_descriptors()]
        self.assertTrue(WE.check_written(str(wd), descs, "contraseña-larga"))
        # la principal (la del atomic_xmr) es la activa
        recs = WE.read_wallet_dat(str(wd))
        self.assertEqual(recs[WE.ser_str("activeexternalspk") + b"\x02"], self.env.asb_descs[0].desc_id())

    def test_btc_plain_zip_has_import_descriptors(self):
        f, _name, summary = self.env.exporter().build_btc(None, self.work)
        self.assertFalse(summary["cifrado"])
        with zipfile.ZipFile(f) as z:
            req = json.loads(z.read("descriptors.txt"))
            self.assertIn("SIN CIFRAR", z.read("README.txt").decode())
        self.assertEqual(sum(1 for r in req if r.get("active")), 2)
        self.assertTrue(all(r["desc"] == WE.with_checksum(r["desc"].split("#")[0]) for r in req))
        self.assertIn(f"wpkh({self.env.wif})", [r["desc"].split("#")[0] for r in req])

    def test_btc_refuses_seed_not_matching_bdk(self):
        db = self.env.data / "wallet" / "wallet-post-bdk-1.0" / "wallet-db.sqlite"
        db.unlink()
        make_bdk(db, WE.asb_descriptors(os.urandom(32), "x", 0))
        with self.assertRaises(XE.ExportError):
            self.env.exporter().build_btc("contraseña-larga", self.work)

    def test_btc_refuses_mined_key_not_matching_address(self):
        kf = self.env.wallets / "btc" / "20261130-001956-m0ner0" / "key.json"
        kf.write_text(json.dumps({"wif": VC.btc_wif(throwaway()[1])}))
        with self.assertRaises(XE.ExportError):
            self.env.exporter().btc_descriptors()

    def test_xmr_items(self):
        items = {i["id"]: i for i in self.env.exporter().xmr_items()}
        self.assertEqual(set(items), {"asb", "20261129-025903-AXMR", "20261201-000000-nofiles"})
        self.assertEqual(items["20261201-000000-nofiles"]["source"], "claves")
        self.assertEqual(items["20261129-025903-AXMR"]["restore_height"], 3816659)

    def test_xmr_prefers_panel_copy_and_stores_open_wallet(self):
        w = self.env.pool.dir / "w"
        (w / "20261129-025903-AXMR.keys").write_bytes(b"axmr-keys")
        (w / "20261129-025903-AXMR").write_bytes(b"axmr-cache-synced")
        self.env.pool.open_id = "20261129-025903-AXMR"
        f, name, summary = self.env.exporter().build_xmr("20261129-025903-AXMR", self.work)
        self.assertEqual(summary, [{"id": "20261129-025903-AXMR", "label": "AXMR", "como": "copia"}])
        self.assertEqual(self.env.pool.calls, ["store"])
        with zipfile.ZipFile(f) as z:
            n = sorted(z.namelist())
            self.assertEqual(n, ["xmr-AXMR-4AXMRexa/README.txt", "xmr-AXMR-4AXMRexa/xmr-AXMR", "xmr-AXMR-4AXMRexa/xmr-AXMR.keys"])
            self.assertEqual(z.read("xmr-AXMR-4AXMRexa/xmr-AXMR"), b"axmr-cache-synced")
            readme = z.read("xmr-AXMR-4AXMRexa/README.txt").decode()
        self.assertIn("3.816.659", readme)
        self.assertIn("monero-wallet-cli --wallet-file xmr-AXMR", readme)

    def test_xmr_copy_with_other_keys_is_not_used(self):
        w = self.env.pool.dir / "w"
        (w / "20261129-025903-AXMR.keys").write_bytes(b"otras")
        (w / "20261129-025903-AXMR").write_bytes(b"otra-cache")
        _f, _n, summary = self.env.exporter().build_xmr("20261129-025903-AXMR", self.work)
        self.assertEqual(summary[0]["como"], "archivos")
        self.assertEqual(self.env.pool.calls, [])

    def test_xmr_live_wallet_without_copy_only_keys(self):
        f, _n, summary = self.env.exporter().build_xmr("asb", self.work)
        self.assertEqual(summary[0]["como"], "solo_keys")
        with zipfile.ZipFile(f) as z:
            files = {Path(n).name: z.read(n) for n in z.namelist()}
        self.assertEqual(files["atomic_xmr.keys"], b"live-keys")
        self.assertNotIn("atomic_xmr", files)   # la caché viva no se copia
        self.assertIn("AHORA el atomic_xmr", files["README.txt"].decode())

    def test_xmr_busy_pool_falls_back(self):
        w = self.env.pool.dir / "w"
        (w / "asb.keys").write_bytes(b"live-keys")
        (w / "asb").write_bytes(b"synced")
        held = threading.Event()
        release = threading.Event()

        def hold():
            with self.env.pool.lock:
                held.set()
                release.wait(5)
        t = threading.Thread(target=hold)
        t.start()
        held.wait(2)
        try:
            with patch.object(XE, "XMR_LOCK_WAIT", 0.1):
                _f, _n, summary = self.env.exporter().build_xmr("asb", self.work)
        finally:
            release.set()
            t.join()
        self.assertEqual(summary[0]["como"], "solo_keys")

    def test_xmr_all_and_keys_only(self):
        def make(d, spend, h):
            (Path(d) / "asb-wallet.keys").write_bytes(b"gen-keys")
            (Path(d) / "asb-wallet").write_bytes(b"gen-cache")
        f, name, summary = self.env.exporter(make).build_xmr("all", self.work)
        self.assertTrue(name.startswith("monero-todas-"))
        self.assertEqual({s["id"]: s["como"] for s in summary},
                         {"asb": "solo_keys", "20261129-025903-AXMR": "archivos", "20261201-000000-nofiles": "creados"})
        with zipfile.ZipFile(f) as z:
            raw = b"".join(z.read(n) for n in z.namelist())
        self.assertNotIn(self.env.xspend.hex().encode(), raw)
        # sin monero-wallet-cli: la clave en texto, con instrucciones
        work2 = self.root / "work2"
        work2.mkdir()
        f2, _n, summary = self.env.exporter().build_xmr("20261201-000000-nofiles", work2)
        self.assertEqual(summary[0]["como"], "claves")
        with zipfile.ZipFile(f2) as z:
            names = {Path(n).name: z.read(n).decode() for n in z.namelist()}
        self.assertIn(self.env.xspend.hex(), names["claves.txt"])
        self.assertIn("--generate-from-spend-key", names["README.txt"])

    def test_unknown_xmr_wallet(self):
        with self.assertRaises(XE.ExportError):
            self.env.exporter().build_xmr("nada", self.work)


def _find_cli():
    for c in (os.environ.get("MONERO_WALLET_CLI"), shutil.which("monero-wallet-cli"), str(Path.home() / "monero-cli" / "monero-wallet-cli")):
        if c and Path(c).exists():
            return c
    return None


class XmrHeightTest(unittest.TestCase):
    """Altura de inicio de las carteras Monero en Exportar: de la wallet, del atomic_xmr, del panel o aproximada."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = Env(self.root / "env")
        self.work = self.root / "work"
        self.work.mkdir(mode=0o700)
        self.read = []

    def heights(self, table):
        def f(keys):
            self.read.append(Path(keys).read_bytes())
            return table.get(Path(keys).read_bytes())
        return f

    def test_own_asb_wallet_reads_height_from_wallet(self):
        self.env.state = {}     # el atomic_xmr usa su wallet de siempre: el panel no tiene nada anotado de ella
        ex = self.env.exporter(wallet_height=self.heights({b"live-keys": 3795199}), height_estimate=lambda ts: 1)
        it = {i["id"]: i for i in ex.xmr_items()}["asb"]
        self.assertEqual((it["restore_height"], it["height_source"], it["height_zero"]), (3795199, "wallet", False))
        f, _n, _s = ex.build_xmr("asb", self.work)
        with zipfile.ZipFile(f) as z:
            readme = next(z.read(n).decode() for n in z.namelist() if n.endswith("README.txt"))
        self.assertIn("Altura de inicio (restore height): 3.795.199 (exacta: la que tiene guardada la propia wallet)", readme)
        self.assertIn("pon 3795199", readme)
        self.assertIn("--restore-height 3795199", readme)
        self.assertNotIn("OJO: esta wallet tiene guardada altura de inicio 0", readme)
        # la lectura (unos segundos con monero-wallet-cli) va en caché por el contenido del .keys
        ex.xmr_items()
        self.assertEqual(self.read.count(b"live-keys"), 1)
        (self.env.live / "asb-wallet.keys").write_bytes(b"live-keys-2")
        ex.xmr_items()
        self.assertEqual(self.read.count(b"live-keys-2"), 1)

    def test_zero_in_wallet_uses_panel_record_and_warns(self):
        ex = self.env.exporter(wallet_height=self.heights({b"axmr-keys": 0}))
        it = {i["id"]: i for i in ex.xmr_items()}["20261129-025903-AXMR"]
        self.assertEqual((it["restore_height"], it["height_source"], it["wallet_height"], it["height_zero"]), (3816659, "panel", 0, True))
        f, _n, _s = ex.build_xmr("20261129-025903-AXMR", self.work)
        with zipfile.ZipFile(f) as z:
            readme = next(z.read(n).decode() for n in z.namelist() if n.endswith("README.txt"))
        self.assertIn("guardada altura de inicio 0", readme)
        self.assertIn('monero-wallet-cli --offline --wallet-file xmr-AXMR --password "" set refresh-from-block-height 3816659', readme)

    def test_wallet_later_than_record_keeps_record(self):
        ex = self.env.exporter(wallet_height=self.heights({b"axmr-keys": 3817000}))
        it = {i["id"]: i for i in ex.xmr_items()}["20261129-025903-AXMR"]
        self.assertEqual((it["restore_height"], it["height_source"]), (3816659, "panel"))

    def test_asb_rpc_when_no_cli(self):
        self.env.state = {}
        ex = self.env.exporter(wallet_height=lambda k: None, asb_height=lambda: 3790000)
        items = {i["id"]: i for i in ex.xmr_items()}
        self.assertEqual((items["asb"]["restore_height"], items["asb"]["height_source"]), (3790000, "asb"))
        self.assertIsNone(items["20261129-025903-AXMR"]["wallet_height"])   # el RPC solo vale para la del atomic_xmr
        self.assertEqual(items["20261129-025903-AXMR"]["height_source"], "panel")

    def test_approximate_from_oldest_file_and_seed(self):
        self.env.state = {}
        old = 1793000000
        os.utime(self.env.data / "seed.pem", (old, old))
        seen = []
        ex = self.env.exporter(wallet_height=lambda k: None, asb_height=lambda: None,
                               height_estimate=lambda ts: seen.append(ts) or 3800000)
        it = {i["id"]: i for i in ex.xmr_items()}["asb"]
        self.assertEqual((it["restore_height"], it["height_source"]), (3800000, "aprox"))
        self.assertEqual(seen, [old - XE.APPROX_MARGIN])
        f, _n, _s = ex.build_xmr("asb", self.work)
        with zipfile.ZipFile(f) as z:
            readme = next(z.read(n).decode() for n in z.namelist() if n.endswith("README.txt"))
        self.assertIn("3.800.000 (aproximada", readme)
        self.assertIn("APROXIMADA", readme)

    def test_failing_reader_is_not_fatal(self):
        def boom(_k):
            raise RuntimeError("x")
        ex = self.env.exporter(wallet_height=boom, asb_height=boom)
        items = {i["id"]: i for i in ex.xmr_items()}
        self.assertIsNone(items["asb"]["restore_height"])
        self.assertEqual(items["20261129-025903-AXMR"]["restore_height"], 3816659)

    def test_keys_reader_uses_a_copy(self):
        keys = self.root / "asb-wallet.keys"
        keys.write_bytes(b"original")
        fake = self.root / "fake-cli"
        log = self.root / "args"
        fake.write_text(f"#!/bin/sh\necho \"$@\" > {log}\nprintf '\\033[1;32mrefresh-from-block-height = 3812345\\033[0m\\nsegregation-height = 0\\n'\n")
        fake.chmod(0o755)
        self.assertEqual(XE.keys_refresh_height(str(fake), keys), 3812345)
        args = log.read_text()
        self.assertIn("--offline", args)
        self.assertNotIn(str(self.root / "asb-wallet"), args)
        self.assertEqual(keys.read_bytes(), b"original")
        self.assertIsNone(XE.keys_refresh_height(str(self.root / "no-existe"), keys))
        self.assertIsNone(XE.keys_refresh_height(str(fake), self.root / "nada.keys"))

    @unittest.skipUnless(_find_cli(), "sin monero-wallet-cli (MONERO_WALLET_CLI)")
    def test_keys_reader_with_real_cli(self):
        cli = _find_cli()
        d = self.root / "real"
        d.mkdir(mode=0o700)
        spend = VC.sc_reduce(os.urandom(32)).hex()
        subprocess.run([cli, "--offline", "--generate-from-spend-key", str(d / "w"), "--password", "", "--log-file", str(d / "l"),
                        "--mnemonic-language", "English", "--restore-height", "3700000"],
                       input=f"{spend}\ny\n", capture_output=True, text=True, timeout=120)
        before = (d / "w.keys").read_bytes()
        self.assertEqual(XE.keys_refresh_height(cli, d / "w.keys"), 3700000)
        self.assertEqual((d / "w.keys").read_bytes(), before)

    def test_panel_asb_height_keeps_only_height(self):
        pwf = self.root / "pw"
        pwf.write_text("x\n")
        with patch.object(app, "PASSWORD_FILE", pwf), \
                patch.object(app, "rpc_call", lambda m, pw, params=None: {"result": {"seed": "palabras secretas", "restore_height": 3795199}}):
            self.assertEqual(app._asb_restore_height(), 3795199)
        with patch.object(app, "PASSWORD_FILE", pwf), patch.object(app, "rpc_call", lambda m, pw, params=None: {"error": "no"}):
            self.assertIsNone(app._asb_restore_height())


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = Env(self.root / "env")
        self.here = self.root / "panel"
        (self.here / "backups").mkdir(parents=True, mode=0o700)
        self.pwf = self.here / "rpc-password"
        self.pwf.write_text("clave-interna-rpc\n")
        self.ppf = self.here / "panel-password"
        self.ppf.write_text("clave-del-panel\n")
        self.notes = []
        for p in (patch.object(app, "HERE", self.here), patch.object(app, "PASSWORD_FILE", self.pwf),
                  patch.object(app, "PANEL_PASSWORD_FILE", self.ppf),
                  patch.object(app, "EXPORT", self.env.exporter()), patch.object(app, "_notify", self.notes.append),
                  patch.object(app, "btc_network", lambda: "mainnet"), patch.object(app.Handler, "_session", lambda h: True),
                  patch.object(app, "blocked", lambda ip: False)):
            self.enterContext(p)
        app._fails.clear()
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=30)
        h = {"X-Panel": "1", "Content-Type": "application/json"}
        c.request(method, "/api/wallets/export", body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = c.getresponse()
        raw = r.read()
        hdr = dict(r.getheaders())
        c.close()
        return r.status, hdr, (json.loads(raw) if "json" in hdr.get("Content-Type", "") else raw)

    def assertNoWork(self):
        """La carpeta de trabajo se borra en cuanto termina de enviarse (el cliente puede acabar de leer antes)."""
        for _ in range(100):
            left = list((self.here / "backups" / ".tmp").glob("export-*"))
            if not left:
                return
            time.sleep(0.02)
        self.assertEqual(left, [])

    def log(self):
        f = self.here / "backups" / "cambios.log"
        return f.read_text() if f.exists() else ""

    def test_listing(self):
        st, _h, d = self.req("GET")
        self.assertEqual(st, 200)
        self.assertEqual([i["id"] for i in d["btc"]][:3], ["atomic_xmr", "atomic_btc", "20261130-001956-m0ner0"])
        self.assertEqual(len(d["xmr"]), 3)
        self.assertNotIn("dir", d["xmr"][0])
        axmr = next(i for i in d["xmr"] if i["id"] == "20261129-025903-AXMR")
        self.assertEqual((axmr["restore_height"], axmr["height_source"]), (3816659, "panel"))
        self.assertIn("height_zero", axmr)
        for s in self.env.secrets():
            self.assertNotIn(s, json.dumps(d))

    def test_needs_session(self):
        with patch.object(app.Handler, "_session", lambda h: False):
            self.assertEqual(self.req("GET")[0], 401)
            self.assertEqual(self.req("POST", {"kind": "xmr", "id": "all", "password": "clave-del-panel"})[0], 401)
        self.assertEqual(self.log(), "")

    def test_needs_panel_password_always(self):
        self.assertTrue(app.needs_panel_password("/api/wallets/export", {}))
        # la interna del RPC (la antigua de asb-controller) ya no vale: solo la del panel
        for pw in (None, "mala", app.NO_PW, "clave-interna-rpc"):
            body = {"kind": "btc", "passphrase": "contraseña-larga"} | ({"password": pw} if pw else {})
            st, _h, d = self.req("POST", body)
            self.assertEqual(st, 401, pw)
        self.assertEqual(self.log(), "")
        self.assertEqual(self.notes, [])

    def test_btc_download(self):
        st, h, body = self.req("POST", {"kind": "btc", "passphrase": "contraseña-larga", "password": "clave-del-panel"})
        self.assertEqual(st, 200)
        self.assertEqual(h["Content-Type"], "application/zip")
        self.assertRegex(h["Content-Disposition"], r'^attachment; filename="bitcoin-core-atomic_market-\d{8}-\d{6}\.zip"$')
        self.assertIn("no-store", h["Cache-Control"])
        self.assertEqual(h["Pragma"], "no-cache")
        self.assertEqual(int(h["Content-Length"]), len(body))
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertIn("atomic_market/wallet.dat", z.namelist())
        log = self.log()
        entry = json.loads(log.strip().splitlines()[-1])
        self.assertEqual(entry["exportar_wallets"], "btc")
        self.assertTrue(entry["cifrado"])
        self.assertEqual(entry["ip"], "127.0.0.1")
        for s in self.env.secrets() + ["contraseña-larga", "clave-del-panel"]:
            self.assertNotIn(s, log)
            self.assertNotIn(s, " ".join(self.notes))
        self.assertEqual(len(self.notes), 1)
        self.assertNoWork()

    def test_btc_passphrase_rules(self):
        for body in ({"kind": "btc"}, {"kind": "btc", "passphrase": "corta"}, {"kind": "btc", "passphrase": 5}):
            st, _h, d = self.req("POST", dict(body, password="clave-del-panel"))
            self.assertEqual(st, 400, body)
        st, _h, body = self.req("POST", {"kind": "btc", "unencrypted": True, "password": "clave-del-panel"})
        self.assertEqual(st, 200)
        self.assertIn('"cifrado": false', self.log())

    def test_xmr_download_and_bad_id(self):
        st, h, body = self.req("POST", {"kind": "xmr", "id": "20261129-025903-AXMR", "password": "clave-del-panel"})
        self.assertEqual(st, 200)
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertIn("xmr-AXMR-4AXMRexa/xmr-AXMR.keys", z.namelist())
        self.assertIn('"exportar_wallets": "xmr"', self.log())
        for bad in ("../x", "", "nada"):
            st, _h, d = self.req("POST", {"kind": "xmr", "id": bad, "password": "clave-del-panel"})
            self.assertEqual(st, 400, bad)
        self.assertEqual(self.req("POST", {"kind": "otro", "password": "clave-del-panel"})[0], 400)
        self.assertNoWork()


if __name__ == "__main__":
    unittest.main()
