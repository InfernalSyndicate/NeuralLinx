"""Tests that need neither a GPU nor Proton nor GTK:  python3 -m unittest discover -s tests"""
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from neurallinx import config, helper_client, paths, profiles, proton, wire  # noqa: E402


class WireTest(unittest.TestCase):
    def test_roundtrip(self):
        raw = wire.pack(wire.FRAME, 7, 1920, 1080, wire.FMT_BGRX8, wire.FLAG_RESET, 0, [0.7, 0.25])
        self.assertEqual(len(raw), 64)
        m = wire.unpack(raw)
        self.assertEqual((m["type"], m["seq"], m["w"], m["h"]), (wire.FRAME, 7, 1920, 1080))
        self.assertAlmostEqual(m["f"][0], 0.7, places=5)

    def test_passes_in_flags(self):
        flags = wire.FLAG_RESET | (3 << wire.PASSES_SHIFT)
        m = wire.unpack(wire.pack(wire.FRAME, 1, 8, 8, 0, flags))
        self.assertEqual((m["flags"] >> wire.PASSES_SHIFT) & 0xF, 3)
        self.assertTrue(m["flags"] & wire.FLAG_RESET)

    def test_bad_magic(self):
        with self.assertRaises(ValueError):
            wire.unpack(b"\0" * 64)

    def test_shm_header_matches_c_layout(self):
        s = wire.SharedFrames(64, 32, name=os.path.join(tempfile.gettempdir(), "nlx-test-%d" % os.getpid()))
        try:
            v = wire.SHM_HDR.unpack(s.mm[:wire.SHM_HDR.size])
            self.assertEqual(wire.SHM_HDR.size, 64)          # sizeof(NlxShmHeader), packed
            self.assertEqual(v[0], wire.SHM_MAGIC)
            self.assertEqual(v[4], wire.SHM_HEADER_BYTES)
            self.assertEqual(v[5] - v[4], 64 * 32 * 4)
            self.assertEqual(os.path.getsize(s.path), v[7])
            self.assertEqual(v[9], 2)                          # two slots
            self.assertEqual(v[7], wire.SHM_HEADER_BYTES + 2 * v[8])
        finally:
            s.close()

    def test_ngx_codes(self):
        self.assertTrue(wire.ngx_ok(1))
        self.assertFalse(wire.ngx_ok(0xBAD0000B))
        self.assertIn("UnableToInitializeFeature", wire.ngx_name(0xBAD0000B))


class NoisyLauncherTest(unittest.TestCase):
    """A launcher that prints to stdout before the helper must not break the protocol."""

    def test_sync_skips_noise(self):
        d = tempfile.mkdtemp()
        wrapper = os.path.join(d, "noisy.sh")
        fake = os.path.join(paths.ROOT, "tests", "fake_helper.py")
        with open(wrapper, "w") as f:
            f.write('#!/bin/sh\necho "ProtonFixes[123] INFO: some launcher chatter"\nprintf "NLXSY"\n'
                    'exec "%s" "%s" "$@"\n' % (sys.executable, fake))
        os.chmod(wrapper, os.stat(wrapper).st_mode | stat.S_IEXEC)
        cfg = config.load()
        shm = wire.SharedFrames(320, 240, name=os.path.join(d, "shm"))
        with mock.patch.object(proton, "helper_command",
                               lambda args, lc, build=None: ([wrapper] + args, dict(os.environ), "fake", None)), \
                mock.patch.object(paths, "LOGS", d):
            h = helper_client.Helper(cfg, "fake", shm)
            try:
                hello = h.handshake(10)
                self.assertEqual(hello["w"], 320)
                shm.in_region(16, 8)[:] = bytes([10, 20, 30, 255]) * (16 * 8)
                m = h.process(16, 8, wire.FMT_RGBA8, 0, cfg["nr"])
                self.assertEqual(m["type"], wire.DONE)
                self.assertTrue(wire.ngx_ok(m["result"]))
            finally:
                h.close()
                shm.close()


class StdoutNoiseTest(unittest.TestCase):
    """NGX log lines on the helper's stdout between messages (the 'bad message magic 0x3230325B' bug)."""

    def test_noise_between_messages(self):
        d = tempfile.mkdtemp()
        cfg = config.load()
        cfg["launch"]["mode"] = "fake"
        shm = wire.SharedFrames(64, 64, name=os.path.join(d, "shm"))
        with mock.patch.dict(os.environ, {"NLX_FAKE_NOISE": "1"}), mock.patch.object(paths, "LOGS", d):
            h = helper_client.Helper(cfg, "fake", shm)
            try:
                self.assertEqual(h.handshake(10)["type"], wire.HELLO)
                for _ in range(3):
                    m = h.process(8, 8, wire.FMT_RGBA8, 0, cfg["nr"])
                    self.assertEqual(m["type"], wire.DONE)
                with open(h.log, "rb") as f:
                    self.assertIn(b"NGXReportStatusFeedback", f.read())
            finally:
                h.close()
                shm.close()


class PipelineTest(unittest.TestCase):
    """Two frames in flight in different slots; each answer belongs to its own slot."""

    def test_two_slots_in_flight(self):
        d = tempfile.mkdtemp()
        cfg = config.load()
        cfg["launch"]["mode"] = "fake"
        shm = wire.SharedFrames(32, 32, name=os.path.join(d, "shm"))
        with mock.patch.object(paths, "LOGS", d):
            h = helper_client.Helper(cfg, "fake", shm)
            try:
                h.handshake(10)
                shm.in_region(4, 4, 0)[:] = bytes([200, 0, 0, 255]) * 16     # slot 0: red  (RGBA)
                shm.in_region(4, 4, 1)[:] = bytes([0, 0, 200, 255]) * 16     # slot 1: blue
                s0 = h.submit(4, 4, wire.FMT_RGBA8, 0, cfg["nr"], slot=0)
                s1 = h.submit(4, 4, wire.FMT_RGBA8, 0, cfg["nr"], slot=1)
                self.assertEqual(h.collect(s0)["seq"], s0)
                self.assertEqual(h.collect(s1)["seq"], s1)
                o0, o1 = bytes(shm.out_region(4, 4, 0)), bytes(shm.out_region(4, 4, 1))
                self.assertGreater(o0[0], o0[2])     # red stayed in slot 0
                self.assertGreater(o1[2], o1[0])     # blue stayed in slot 1
            finally:
                h.close()
                shm.close()


class LooksTest(unittest.TestCase):
    def test_looks_load_and_apply(self):
        from neurallinx import looks
        all_looks = looks.load_all()
        self.assertIn("faithful", all_looks)
        for look in all_looks.values():
            self.assertTrue(1 <= len(look["passes"]) <= looks.MAX_PASSES)
            for p in look["passes"]:
                self.assertIn(p["style"], looks.STYLE_NAMES)
        nr = {}
        looks.apply(nr, all_looks["natural"])
        self.assertEqual(nr["passes"], len(all_looks["natural"]["passes"]))
        self.assertEqual(nr["intensity"], nr["pass_params"][0]["intensity"])

    def test_linked_by_default_and_five_passes(self):
        from neurallinx import looks
        all_looks = looks.load_all()
        self.assertEqual(len(all_looks["photoreal"]["passes"]), 5)
        nr = {}
        looks.apply(nr, all_looks["photoreal"])
        self.assertTrue(nr["link_passes"])
        nr["pass_params"][0]["intensity"] = 0.2
        looks.link(nr)
        self.assertTrue(all(p["intensity"] == 0.2 for p in nr["pass_params"]))
        flags = 5 << wire.PASSES_SHIFT
        self.assertEqual((flags >> wire.PASSES_SHIFT) & 0xF, wire.MAX_PASSES)

    def test_save_and_delete_user_look(self):
        from neurallinx import looks
        d = tempfile.mkdtemp()
        with mock.patch.object(looks, "USER_LOOKS_DIR", d):
            nr = {}
            looks.apply(nr, looks.load_all()["natural"])
            nr["pass_params"][0]["intensity"] = 0.42
            lid = looks.save_user("My Look!", nr)
            self.assertEqual(lid, "user-my-look")
            all_looks = looks.load_all()
            self.assertTrue(all_looks[lid]["user"])
            self.assertEqual(all_looks[lid]["passes"][0]["intensity"], 0.42)
            self.assertFalse(looks.delete_user("natural"))          # built-in looks stay
            self.assertTrue(looks.delete_user(lid))
            self.assertNotIn(lid, looks.load_all())

    def test_wipe_and_boost_on_the_wire(self):
        raw = wire.pack(wire.FRAME, 3, 64, 64, 0, wire.FLAG_SPLIT | wire.FLAG_BOOST, 300)
        m = wire.unpack(raw)
        self.assertEqual(m["result"], 300)
        self.assertTrue(m["flags"] & wire.FLAG_BOOST)

    def test_old_config_migrates(self):
        from neurallinx import looks
        nr = {"intensity": 0.4, "local_tone": 0.1, "local_structure": 0.3, "skin_structure": -1, "style": 1,
              "passes": 3}
        looks.ensure_pass_params(nr)
        self.assertEqual(len(nr["pass_params"]), 3)
        self.assertEqual(nr["pass_params"][2]["style"], 1)

    def test_pass_messages_do_not_disturb_frames(self):
        d = tempfile.mkdtemp()
        cfg = config.load()
        cfg["launch"]["mode"] = "fake"
        shm = wire.SharedFrames(16, 16, name=os.path.join(d, "shm"))
        with mock.patch.object(paths, "LOGS", d):
            h = helper_client.Helper(cfg, "fake", shm)
            try:
                h.handshake(10)
                h.set_passes(cfg["nr"]["pass_params"])
                m = h.process(4, 4, wire.FMT_RGBA8, 0, cfg["nr"])
                self.assertEqual(m["type"], wire.DONE)
            finally:
                h.close()
                shm.close()


class ProfileTest(unittest.TestCase):
    def test_all_profiles_load(self):
        profs = profiles.load_all()
        self.assertIn("kde-plasma", profs)
        for p in profs.values():
            self.assertIn(p["capture"]["backend"], ("portal", "pipewire-node"))
            self.assertIn(p["presenter"]["kind"],
                          ("layer-shell", "fullscreen-window", "window", "auto", "gamescope-overlay"))

    def test_detect(self):
        cases = {
            ("KDE", "wayland", ""): "kde-plasma",
            ("Hyprland", "wayland", ""): "hyprland",
            ("ubuntu:GNOME", "wayland", ""): "gnome",
            ("sway", "wayland", ""): "wlroots",
            ("KDE", "x11", ""): "x11",
            ("", "wayland", ":1"): "steamos-gamemode",
            ("Weird", "wayland", ""): "generic-wayland",
        }
        for (desk, st, gs), want in cases.items():
            env = {"XDG_CURRENT_DESKTOP": desk, "XDG_SESSION_TYPE": st}
            if gs:
                env["GAMESCOPE_WAYLAND_DISPLAY"] = gs
            self.assertEqual(profiles.detect(env)["id"], want, (desk, st, gs))


class ProtonTest(unittest.TestCase):
    def test_find_prefers_nvapi(self):
        home = tempfile.mkdtemp()
        base = os.path.join(home, ".steam", "root", "compatibilitytools.d")
        for name, nvapi in (("Proton-plain", False), ("GE-Proton11-5", True)):
            d = os.path.join(base, name)
            os.makedirs(os.path.join(d, "files", "bin"))
            open(os.path.join(d, "proton"), "w").close()
            open(os.path.join(d, "version"), "w").write(name)
            if nvapi:
                n = os.path.join(d, "files", "lib", "wine", "nvapi", "x86_64-windows")
                os.makedirs(n)
                open(os.path.join(n, "nvapi64.dll"), "w").close()
        with mock.patch.dict(os.environ, {"HOME": home}):
            builds = proton.find_builds()
        self.assertEqual(builds[0]["name"], "GE-Proton11-5")
        self.assertTrue(builds[0]["nvapi"])

    def test_windows_path(self):
        self.assertEqual(paths.to_windows("/dev/shm/x"), "Z:\\dev\\shm\\x")


class ConfigTest(unittest.TestCase):
    def test_merge(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(paths, "CONFIG_DIR", d), mock.patch.object(paths, "CONFIG_FILE",
                                                                          os.path.join(d, "c.json")):
            json.dump({"nr": {"intensity": 0.3}}, open(paths.CONFIG_FILE, "w"))
            c = config.load()
            self.assertEqual(c["nr"]["intensity"], 0.3)
            self.assertEqual(c["nr"]["preset"], 1)


if __name__ == "__main__":
    unittest.main()
