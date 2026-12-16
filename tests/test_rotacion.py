"""Identidad → Rotación: rotación automática del Peer ID (decisión, swaps sin terminar, ajustes y aplicar)."""
import calendar
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel as app  # noqa: E402
import rotacion as RO  # noqa: E402
import vanity_core as VC  # noqa: E402
import avisos as AV  # noqa: E402
import backup as BK  # noqa: E402

SEEDS = [bytes([i]) * 32 for i in (1, 2, 3, 4)]
P = [VC.peer_id_from_seed(s) for s in SEEDS]
NOW = 1_800_000_000
N = 30


def cfg(**kw):
    return {"enabled": True, "minutes": N, "pool": P[:3], "fail": None, **kw}


def quiet():
    return {"unfinished": 0, "last_start": NOW - 3 * 3600, "error": None}


class Decide(unittest.TestCase):
    def test_no_swaps_and_old_enough_rotates_to_the_next_checked(self):
        d = RO.decide(cfg(), NOW, P, P[0], NOW - N * 60, quiet())
        self.assertTrue(d["rotate"])
        self.assertEqual(d["to"], P[1])
        self.assertEqual(d["reasons"], [])

    def test_round_robin_skips_unchecked_and_wraps(self):
        c = cfg(pool=[P[0], P[2], P[3]])
        self.assertEqual(RO.decide(c, NOW, P, P[0], 1, quiet())["to"], P[2])   # P[1] no está marcado
        self.assertEqual(RO.decide(c, NOW, P, P[2], 1, quiet())["to"], P[3])
        self.assertEqual(RO.decide(c, NOW, P, P[3], 1, quiet())["to"], P[0])   # vuelve al principio
        # el actual no marcado: el siguiente marcado después de él en la lista
        self.assertEqual(RO.decide(c, NOW, P, P[1], 1, quiet())["to"], P[2])
        # una vuelta entera pasa por todos los marcados una vez
        cur, seen = P[0], []
        for _ in range(3):
            cur = RO.decide(c, NOW, P, cur, 1, quiet())["to"]
            seen.append(cur)
        self.assertEqual(seen, [P[2], P[3], P[0]])

    def test_fewer_than_two_checked_never_rotates(self):
        for pool in ([], [P[0]], [P[1]]):
            d = RO.decide(cfg(pool=pool), NOW, P, P[0], 1, quiet())
            self.assertFalse(d["rotate"], pool)
            self.assertIn("pool", [r["code"] for r in d["reasons"]])
        # dos marcados que ya no tienen clave guardada (resultado borrado) tampoco cuentan
        d = RO.decide(cfg(pool=[P[0], P[3]]), NOW, P[:3], P[0], 1, quiet())
        self.assertFalse(d["rotate"])

    def test_disabled(self):
        d = RO.decide(cfg(enabled=False), NOW, P, P[0], 1, quiet())
        self.assertFalse(d["rotate"])
        self.assertEqual(d["reasons"][0]["code"], "off")

    def test_recent_swap_waits_until_n_minutes_after_it_started(self):
        sw = dict(quiet(), last_start=NOW - 10 * 60)
        d = RO.decide(cfg(), NOW, P, P[0], 1, sw)
        self.assertFalse(d["rotate"])
        self.assertEqual([r["code"] for r in d["reasons"]], ["recent"])
        self.assertEqual(d["next_at"], NOW - 10 * 60 + N * 60)
        self.assertTrue(RO.decide(cfg(), NOW + 20 * 60, P, P[0], 1, sw)["rotate"])

    def test_timer_counts_from_when_the_last_swap_finished(self):
        t0 = NOW   # 10:00 empieza, 10:50 termina; N = 30
        sw = dict(quiet(), last_start=t0, last_end=t0 + 50 * 60)
        d = RO.decide(cfg(), t0 + 51 * 60, P, P[0], 1, sw)
        self.assertFalse(d["rotate"])
        self.assertEqual(d["reasons"], [{"code": "recent", "text": "swap reciente (terminó hace 1 min)"}])
        self.assertEqual(d["next_at"], t0 + 80 * 60)
        self.assertFalse(RO.decide(cfg(), t0 + 79 * 60, P, P[0], 1, sw)["rotate"])
        self.assertTrue(RO.decide(cfg(), t0 + 80 * 60, P, P[0], 1, sw)["rotate"])   # 11:20
        # uno que empezó después de que terminara el último (aún en el inicio) también cuenta
        sw = dict(quiet(), last_start=t0 + 70 * 60, last_end=t0 + 50 * 60)
        d = RO.decide(cfg(), t0 + 81 * 60, P, P[0], 1, sw)
        self.assertEqual(d["reasons"], [{"code": "recent", "text": "swap reciente (empezó hace 11 min)"}])
        self.assertEqual(d["next_at"], t0 + 100 * 60)

    def test_unfinished_swap_blocks_whatever_the_time(self):
        d = RO.decide(cfg(), NOW, P, P[0], 1, dict(quiet(), unfinished=1))
        self.assertFalse(d["rotate"])
        self.assertIn({"code": "swap", "text": "1 swap en curso"}, d["reasons"])
        d = RO.decide(cfg(), NOW, P, P[0], 1, dict(quiet(), error="sin RPC"))
        self.assertFalse(d["rotate"])
        self.assertEqual(d["reasons"][0]["code"], "swap_err")

    def test_stopped_by_hand_or_busy_or_no_rpc(self):
        self.assertEqual([r["code"] for r in RO.decide(cfg(), NOW, P, None, 1, {}, held=True)["reasons"]], ["held"])
        self.assertEqual([r["code"] for r in RO.decide(cfg(), NOW, P, P[0], 1, quiet(), busy=True)["reasons"]], ["busy"])
        self.assertIn("rpc", [r["code"] for r in RO.decide(cfg(), NOW, P, None, 1, quiet())["reasons"]])

    def test_timer_since_the_last_change(self):
        d = RO.decide(cfg(), NOW, P, P[0], NOW - 29 * 60, quiet())
        self.assertFalse(d["rotate"])
        self.assertEqual(d["reasons"][0]["code"], "timer")
        self.assertEqual(d["next_at"], NOW + 60)
        self.assertTrue(RO.decide(cfg(), NOW, P, P[0], NOW - 30 * 60, quiet())["rotate"])

    def test_after_a_failure_it_waits_before_retrying(self):
        d = RO.decide(cfg(fail={"t": NOW - 60, "error": "x"}), NOW, P, P[0], 1, quiet())
        self.assertFalse(d["rotate"])
        self.assertTrue(RO.decide(cfg(fail={"t": NOW - RO.FAIL_RETRY, "error": "x"}), NOW, P, P[0], 1, quiet())["rotate"])


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rotacion.json"
        self.s = RO.Store(self.path)

    def test_defaults_off_30_min(self):
        d = self.s.load()
        self.assertFalse(d["enabled"])
        self.assertEqual(d["minutes"], 30)
        self.assertEqual(d["pool"], [])

    def test_validation_and_only_public_data(self):
        for bad in ("9", "1441", "x", None, "12.5"):
            with self.assertRaises(ValueError, msg=bad):
                self.s.save_settings(True, bad, P[:2])
        with self.assertRaises(ValueError):
            self.s.save_settings(True, 30, [P[0]])          # activar con uno solo
        with self.assertRaises(ValueError):
            self.s.save_settings(False, 30, ["no es un peer id"])
        self.s.save_settings(False, 30, [P[0]])               # desactivada sí se puede guardar con uno
        d = self.s.save_settings(True, "45", [P[1], P[0], P[1]])
        self.assertEqual((d["enabled"], d["minutes"], d["pool"]), (True, 45, [P[1], P[0]]))
        raw = json.loads(self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(raw), set(RO.DEFAULTS))
        self.assertNotIn(SEEDS[0].hex(), self.path.read_text())

    def test_since_follows_the_current_peer(self):
        self.assertEqual(self.s.since(P[0], None, NOW), NOW)
        self.assertEqual(self.s.since(P[0], None, NOW + 100), NOW)
        self.assertEqual(self.s.since(P[1], NOW + 50, NOW + 200), NOW + 50)   # aplicado a mano: la hora de su copia
        self.assertEqual(self.s.since(P[1], None, NOW + 300), NOW + 50)

    def test_in_backups_and_notice_type(self):
        self.assertIn("rotacion.json", BK.PANEL_FILES)
        self.assertEqual(AV.EVENTS["peer_rotation"][1], True)
        self.assertTrue(app.needs_panel_password("/api/identity", {"action": "rotation_save"}))
        self.assertIn("apply", app.IDENTITY_EXCLUSIVE)


def asb_db(path, swaps):
    """swaps: {swap_id: [(entered_at, state_json), …]}"""
    c = sqlite3.connect(path)
    c.execute("create table swap_states (id integer primary key, swap_id text, entered_at text, state text)")
    c.execute("create table peers (swap_id text, peer_id text)")
    for sid, states in swaps.items():
        c.execute("insert into peers values (?, ?)", (sid, "12D3KooWcliente"))
        for at, st in states:
            c.execute("insert into swap_states (swap_id, entered_at, state) values (?, ?, ?)", (sid, at, json.dumps(st)))
    c.commit()
    c.close()


SEEN = {"Alice": {"BtcLockTransactionSeen": {"state3": {"btc": 1000, "xmr": 5}}}}


class Swaps(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sqlite"
        self.enterContext(patch.object(app, "swap_db", return_value=self.db))

    def run_with(self, swaps, rpc=None):
        asb_db(self.db, swaps)
        with patch.object(app, "active_swaps", return_value=rpc or []):
            return app.rotation_swaps()

    def test_refund_and_deposit_states_count_as_unfinished(self):
        r = self.run_with({
            "done": [("2026-12-03 9:05:03.123 +00:00:00", SEEN), ("2026-12-03 9:40:00 +00:00:00", {"Alice": {"Done": "BtcRedeemed"}})],
            "refund": [("2026-12-03 10:00:00 +00:00:00", SEEN), ("2026-12-03 13:00:00 +00:00:00", {"Alice": {"XmrRefundable": {}}})],
            "withhold": [("2026-12-02 10:00:00 +00:00:00", SEEN),
                         ("2026-12-02 15:00:00 +00:00:00", {"Alice": {"Done": {"XmrRefunded": {"state3": {"should_publish_tx_withhold": True}}}}})],
            "mercy": [("2026-12-01 10:00:00 +00:00:00", SEEN), ("2026-12-01 18:00:00 +00:00:00", {"Alice": {"BtcMercyGranted": {}}})],
        })
        self.assertEqual(r["unfinished"], 3)
        self.assertIsNone(r["error"])
        self.assertEqual(r["last_start"], calendar.timegm((2026, 12, 3, 10, 0, 0)))   # el que empezó más tarde
        # el que terminó más tarde, sin contar los que siguen sin terminar (refund 13:00)
        self.assertEqual(r["last_end"], calendar.timegm((2026, 12, 3, 9, 40, 0)))

    def test_rpc_and_db_are_merged_and_errors_stop_it(self):
        r = self.run_with({"done": [("2026-12-03 9:05:03 +00:00:00", SEEN), ("2026-12-03 9:40:00 +00:00:00", {"Alice": {"Done": "BtcRedeemed"}})]},
                          rpc=[{"swap_id": "x", "completed": False}])
        self.assertEqual(r["unfinished"], 1)
        with patch.object(app, "active_swaps", side_effect=app.EditError("No se pudo comprobar si hay swaps en curso: sin RPC")):
            self.assertEqual(app.rotation_swaps()["error"], "sin RPC")
        with patch.object(app, "swap_db", return_value=self.db.parent / "no-existe" / "sqlite"), \
                patch.object(app, "active_swaps", return_value=[]):
            self.assertIn("base de datos", app.rotation_swaps()["error"])

    def test_attempts_that_never_locked_btc_still_count_as_recent(self):
        r = self.run_with({"try": [("2026-12-04 08:00:00 +00:00:00", {"Alice": {"Started": {}}})]})
        self.assertEqual(r["unfinished"], 0)
        self.assertEqual(r["last_start"], calendar.timegm((2026, 12, 4, 8, 0, 0)))

    def test_last_end_of_an_attempt_is_its_last_state(self):
        r = self.run_with({"try2": [("2026-12-05 08:00:00 +00:00:00", {"Alice": {"Started": {}}}),
                                    ("2026-12-05 08:03:00 +00:00:00", {"Alice": {"SafelyAborted": None}})]})
        self.assertEqual(r["last_end"], calendar.timegm((2026, 12, 5, 8, 3, 0)))   # su último estado


class Tick(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "backups").mkdir()
        (tmp / "vanity" / "keys").mkdir(parents=True)
        res = []
        for i, (s, p) in enumerate(zip(SEEDS[:3], P[:3])):
            (tmp / "vanity" / "keys" / f"r{i}.secret").write_text(s.hex())
            res.insert(0, {"id": f"r{i}", "kind": "peer", "value": p, "text": f"T{i}", "found": NOW - 1000 + i})
        (tmp / "vanity" / "results.json").write_text(json.dumps(res))
        self.tmp = tmp
        for k, v in (("HERE", tmp), ("VANITY_DIR", tmp / "vanity"), ("ASB_HELD_FILE", tmp / "asb-detenido.json"),
                     ("ROTATION", RO.Store(tmp / "rotacion.json"))):
            self.enterContext(patch.object(app, k, v))
        self.cur = P[0]
        self.enterContext(patch.object(app, "current_identity", side_effect=lambda: {"peer_id": self.cur, "onion": None}))
        self.swaps = quiet()
        self.enterContext(patch.object(app, "rotation_swaps", side_effect=lambda: self.swaps))
        self.blockers = []
        self.enterContext(patch.object(app, "peer_preconditions", side_effect=lambda: self.blockers))
        self.applied = []

        def apply(rid):
            self.applied.append(rid)
            self.cur = P[int(rid[1:])]
            return {"ok": True}
        self.enterContext(patch.object(app, "apply_identity", side_effect=apply))
        self.notices = []
        self.enterContext(patch.object(app.AVISOS, "notify", side_effect=lambda ev, t: self.notices.append((ev, t))))
        self.enterContext(patch.object(app.STATUS, "invalidate"))
        app.ROTATION.save_settings(True, N, [P[0], P[1], P[2]])
        app.ROTATION.update(seen_peer=P[0], seen_at=NOW - 3600)

    def test_rotates_once_logs_and_notifies_once(self):
        st = app.rotation_tick(NOW)
        self.assertTrue(st["done"])
        self.assertEqual(self.applied, ["r1"])                    # el mismo camino que «Aplicar»
        self.assertEqual(len(self.notices), 1)
        ev, text = self.notices[0]
        self.assertEqual(ev, "peer_rotation")
        self.assertEqual(text, f"🔄 Peer ID rotado: …{P[0][-6:]} (T0) → …{P[1][-6:]} (T1)")
        log = [json.loads(x) for x in (self.tmp / "backups" / "cambios.log").read_text().splitlines()]
        self.assertEqual(log[-1]["rotacion_peer_id"], {"de": P[0], "a": P[1]})
        d = app.ROTATION.load()
        self.assertEqual(d["last"], {"t": NOW, "from": P[0], "to": P[1]})
        # el minuto siguiente no vuelve a rotar: el Peer ID nuevo acaba de empezar
        st = app.rotation_tick(NOW + 60)
        self.assertFalse(st["rotate"])
        self.assertEqual(self.applied, ["r1"])
        self.assertEqual(len(self.notices), 1)
        # pasado el tiempo, el siguiente de la lista
        app.rotation_tick(NOW + N * 60)
        self.assertEqual(self.applied, ["r1", "r2"])
        app.rotation_tick(NOW + 2 * N * 60)
        self.assertEqual(self.applied, ["r1", "r2", "r0"])

    def test_nothing_happens_with_an_unfinished_swap_held_or_blocked(self):
        self.swaps = dict(quiet(), unfinished=1)
        self.assertFalse(app.rotation_tick(NOW)["rotate"])
        self.swaps = quiet()
        (self.tmp / "asb-detenido.json").write_text(json.dumps({"t": NOW}))
        st = app.rotation_tick(NOW)
        self.assertEqual([r["code"] for r in st["reasons"]], ["held"])
        (self.tmp / "asb-detenido.json").unlink()
        self.blockers = ["La wallet BTC interna tiene saldo (5 sats). Sácalo antes de cambiar el Peer ID."]
        st = app.rotation_tick(NOW)
        self.assertEqual(st["reasons"][0]["code"], "blocked")
        self.assertEqual(self.applied, [])
        self.assertEqual(self.notices, [])

    def test_a_manual_identity_change_in_progress_blocks_it(self):
        with app.identity_change():
            st = app.rotation_tick(NOW)
        self.assertEqual([r["code"] for r in st["reasons"]], ["busy"])
        self.assertEqual(self.applied, [])

    def test_failure_is_recorded_and_not_retried_every_minute(self):
        app.apply_identity.side_effect = app.EditError("No se cambia: Hay swaps en curso")
        st = app.rotation_tick(NOW)
        self.assertFalse(st["done"])
        self.assertIn("Hay swaps en curso", app.ROTATION.load()["fail"]["error"])
        self.assertEqual(self.notices, [])
        self.assertEqual(app.rotation_tick(NOW + 60)["reasons"][0]["code"], "fail")
        self.assertEqual(app.apply_identity.call_count, 1)

    def test_save_imports_the_current_unsaved_peer_so_it_can_come_back(self):
        self.cur = P[3]
        seed = self.tmp / "seed.pem"
        seed.write_text(VC.seed_to_pem(SEEDS[3]))
        with patch.object(app, "id_paths", return_value={"seed": seed}):
            r = app.rotation_save({"enabled": True, "minutes": "20", "pool": [P[3], P[0]]})
        self.assertIn("guardado con los demás", r["message"])
        self.assertIn(P[3], [v for v, _r in app.peer_order()])
        self.assertEqual(app.ROTATION.load()["minutes"], 20)
        data = app.rotation_data(P[3])
        cur = next(i for i in data["items"] if i["current"])
        self.assertEqual((cur["peer"], cur["key"], cur["checked"]), (P[3], True, True))
        with self.assertRaises(app.EditError):
            app.rotation_save({"enabled": True, "minutes": "5", "pool": [P[3], P[0]]})


if __name__ == "__main__":
    unittest.main()
