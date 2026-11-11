"""src/engine.py の単体テスト。実際のフック・キー送信・スレッドは使わない。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import engine as engine_mod  # noqa: E402,F401
from engine import PREFIX_HOLD, PREFIX_STALE, PREFIX_STALE_COMBO, Engine  # noqa: E402
from keytables import WIN_VK  # noqa: E402

VK = WIN_VK
COMMA = 0xBC


class FakeCtrl:
    """press/release/tap/type を記録するだけ。"""

    def __init__(self):
        self.calls = []

    def press(self, k):
        self.calls.append(("press", getattr(k, "vk", k)))

    def release(self, k):
        self.calls.append(("release", getattr(k, "vk", k)))

    def tap(self, k):
        self.calls.append(("tap", getattr(k, "vk", k)))

    def type(self, s):
        self.calls.append(("type", s))


class DummyListener:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        p = mock.patch("engine.IS_WIN", False)
        p.start()
        self.addCleanup(p.stop)
        self.t = 0.0
        self.logs = []

    def make(self, config):
        e = Engine(config, log=self.logs.append)
        e.ctrl = FakeCtrl()
        e.now = lambda: self.t
        e.fired = []

        def fake_fire(macro):
            # 本物の _fire と同じく前置キーを使用済みにするが、スレッドは起こさない
            for st in e.held_prefix.values():
                st["used"] = True
            e.fired.append(macro["hotkey"])

        e._fire = fake_fire
        return e

    def advance(self, dt):
        self.t += dt

    def key(self, e, vk, down):
        return e._handle(vk, down)


class TestRemapAndModifiers(EngineTestBase):
    def test_single_key_remap_and_macro_with_remapped_ctrl(self):
        e = self.make({"remaps": {"caps_lock": "ctrl_l"},
                       "macros": [{"hotkey": "ctrl+alt+m", "actions": []}]})
        self.assertEqual(self.key(e, VK["caps_lock"], True), ("remap", VK["ctrl_l"]))
        self.assertIn("ctrl", e.held)
        self.assertEqual(self.key(e, VK["alt_l"], True), "pass")
        self.assertEqual(self.key(e, VK["m"], True), "suppress")
        self.assertEqual(e.fired, ["ctrl+alt+m"])
        self.assertEqual(self.key(e, VK["m"], False), "suppress")
        self.assertEqual(self.key(e, VK["caps_lock"], False), ("remap", VK["ctrl_l"]))
        self.assertNotIn("ctrl", e.held)


class TestPrefix(EngineTestBase):
    def make_space_j(self):
        return self.make({"remaps": {"space+j": "func:copy"}})

    def test_prefix_hold_fires_and_suppresses_all(self):
        e = self.make_space_j()
        self.assertEqual(self.key(e, VK["space"], True), "suppress")
        self.advance(PREFIX_HOLD + 0.05)
        self.assertEqual(self.key(e, VK["j"], True), "suppress")
        self.assertEqual(e.fired, ["space+j"])
        self.assertEqual(self.key(e, VK["j"], False), "suppress")
        self.assertEqual(self.key(e, VK["space"], False), "suppress")
        self.assertEqual(e.ctrl.calls, [])

    def test_solo_space_taps_on_release(self):
        e = self.make_space_j()
        self.assertEqual(self.key(e, VK["space"], True), "suppress")
        self.advance(0.05)
        self.assertEqual(e.ctrl.calls, [])
        self.assertEqual(self.key(e, VK["space"], False), "suppress")
        self.assertEqual(e.ctrl.calls, [("tap", VK["space"])])

    def test_fast_typing_overlap_types_space_then_j(self):
        e = self.make_space_j()
        self.assertEqual(self.key(e, VK["space"], True), "suppress")
        self.advance(0.05)
        self.assertEqual(self.key(e, VK["j"], True), "suppress")  # 判定待ち
        self.advance(0.05)
        self.key(e, VK["space"], False)
        self.advance(0.05)
        self.assertEqual(self.key(e, VK["j"], False), "pass")
        self.assertEqual(e.fired, [])
        self.assertEqual(e.ctrl.calls, [("tap", VK["space"]), ("press", VK["j"])])

    def test_fast_hold_fires_when_j_released_first(self):
        e = self.make_space_j()
        self.key(e, VK["space"], True)
        self.advance(0.05)
        self.key(e, VK["j"], True)
        self.advance(0.05)
        self.assertEqual(self.key(e, VK["j"], False), "suppress")
        self.assertEqual(e.fired, ["space+j"])
        self.assertEqual(self.key(e, VK["space"], False), "suppress")
        self.assertEqual(e.ctrl.calls, [])

    def test_key_not_in_macro_types_prefix_then_passes_and_prefix_is_dead(self):
        e = self.make_space_j()
        self.key(e, VK["space"], True)
        self.advance(PREFIX_HOLD + 0.1)
        self.assertEqual(self.key(e, VK["x"], True), "pass")
        self.assertEqual(e.ctrl.calls, [("tap", VK["space"])])
        self.advance(0.05)
        self.assertEqual(self.key(e, VK["j"], True), "pass")
        self.assertEqual(e.fired, [])

    def test_still_fires_within_stale_combo(self):
        e = self.make_space_j()
        self.key(e, VK["space"], True)
        self.advance(PREFIX_HOLD + 0.1)
        self.key(e, VK["j"], True)
        self.key(e, VK["j"], False)
        self.advance(5.0)
        self.assertLess(5.0, PREFIX_STALE_COMBO)
        self.assertEqual(self.key(e, VK["j"], True), "suppress")
        self.assertEqual(e.fired, ["space+j", "space+j"])

    def test_solo_prefix_goes_stale(self):
        e = self.make_space_j()
        self.key(e, VK["space"], True)
        self.advance(PREFIX_STALE + 0.1)
        self.assertEqual(self.key(e, VK["j"], True), "pass")
        self.assertEqual(e.fired, [])

    def test_unnamed_key_after_space_keeps_order(self):
        e = self.make_space_j()
        self.key(e, VK["space"], True)
        self.advance(0.05)
        self.assertEqual(self.key(e, COMMA, True), "pass")
        self.assertEqual(e.ctrl.calls, [("tap", VK["space"])])


class TestNameFallback(unittest.TestCase):
    def test_name_fallback_with_is_win(self):
        e = Engine({}, log=lambda s: None)
        fake_windll = mock.MagicMock()
        fake_windll.user32.MapVirtualKeyW.return_value = ord(",")
        with mock.patch("engine.IS_WIN", True), mock.patch("ctypes.windll", fake_windll, create=True):
            self.assertEqual(e._name(COMMA), ",")
            self.assertEqual(e.char_names[COMMA], ",")
            self.assertEqual(e._name(COMMA), ",")  # キャッシュ
            self.assertEqual(fake_windll.user32.MapVirtualKeyW.call_count, 1)
            self.assertEqual(e._name(VK["a"]), "a")  # 表にあるキーは問い合わせない

    def test_name_none_when_not_win(self):
        e = Engine({}, log=lambda s: None)
        with mock.patch("engine.IS_WIN", False):
            self.assertIsNone(e._name(COMMA))


class TestLoad(EngineTestBase):
    def test_broken_macro_without_hotkey_is_skipped(self):
        e = self.make({"macros": [{"actions": []}, {"hotkey": "ctrl+alt+m", "actions": []}]})
        self.assertTrue(any("警告" in s for s in self.logs))
        self.assertEqual(list(e.macros), [(frozenset({"ctrl", "alt"}), "m")])

    def test_remap_with_invalid_destination_warns(self):
        e = self.make({"remaps": {"caps_lock": "ctrl_l", "a": "zzz_not_a_key"}})
        self.assertEqual(e.remaps, {VK["caps_lock"]: VK["ctrl_l"]})
        self.assertTrue(any("警告" in s for s in self.logs), "警告が出ていない")
        self.assertEqual(e.macros, {}, "不正な置き換え先のマクロが登録されている")

    def test_remap_with_invalid_source_warns_and_valid_ones_survive(self):
        e = self.make({"remaps": {"zzz_not_a_key": "ctrl_l", "caps_lock": "ctrl_l"},
                       "macros": [{"actions": []}]})
        self.assertTrue(any("警告" in s for s in self.logs))
        self.assertEqual(e.remaps, {VK["caps_lock"]: VK["ctrl_l"]})


class TestStop(EngineTestBase):
    def test_stop_releases_remapped_keys(self):
        e = self.make({})
        lst = DummyListener()
        e.listener = lst
        e.remap_down = {VK["caps_lock"]: VK["ctrl_l"]}
        e.held_raw.add("ctrl_l")
        e.stop()
        self.assertTrue(lst.stopped)
        self.assertIsNone(e.listener)
        self.assertEqual(e.ctrl.calls, [("release", VK["ctrl_l"])])
        self.assertEqual(e.remap_down, {})
        self.assertEqual(e.held_raw, set())


class TestOpenTerminal(EngineTestBase):
    def _run(self, paths, command):
        e = self.make({})
        with mock.patch("engine.sys.platform", "win32"), \
                mock.patch("engine.shutil.which", side_effect=lambda n: paths.get(n)), \
                mock.patch("engine.subprocess.Popen") as popen:
            e.open_terminal(command)
        return popen

    def test_wt_escapes_semicolon(self):
        popen = self._run({"wt.exe": r"C:\wt.exe", "pwsh.exe": r"C:\pwsh.exe"}, "cd a; git status")
        popen.assert_called_once_with(
            [r"C:\wt.exe", r"C:\pwsh.exe", "-NoExit", "-Command", "cd a\\; git status"])

    def test_without_wt_semicolon_unchanged(self):
        popen = self._run({"pwsh.exe": r"C:\pwsh.exe"}, "cd a; git status")
        popen.assert_called_once_with([r"C:\pwsh.exe", "-NoExit", "-Command", "cd a; git status"])


class TestWinFilter(EngineTestBase):
    """フックの入口。pynput の suppress_event は例外を投げて戻らない点を再現する。"""

    class Suppressed(Exception):
        pass

    class Listener(DummyListener):
        def suppress_event(self):
            raise TestWinFilter.Suppressed()

    class Data:
        def __init__(self, vk, flags=0):
            self.vkCode, self.flags = vk, flags

    def test_remap_sends_new_key_before_suppressing(self):
        e = self.make({"remaps": {"caps_lock": "ctrl_l"}})
        e.listener = self.Listener()
        with self.assertRaises(self.Suppressed):
            e._win_filter(0x0100, self.Data(VK["caps_lock"]))
        self.assertEqual(e.ctrl.calls, [("press", VK["ctrl_l"])])
        with self.assertRaises(self.Suppressed):
            e._win_filter(0x0101, self.Data(VK["caps_lock"]))
        self.assertEqual(e.ctrl.calls[-1], ("release", VK["ctrl_l"]))
        self.assertEqual(e.remap_down, {})

    def test_injected_keys_pass_through(self):
        e = self.make({"remaps": {"caps_lock": "ctrl_l"}})
        e.listener = self.Listener()
        self.assertIsNone(e._win_filter(0x0100, self.Data(VK["caps_lock"], flags=0x10)))
        self.assertEqual(e.ctrl.calls, [])

    def test_error_in_handler_does_not_kill_hook(self):
        e = self.make({"remaps": {}})
        e.listener = self.Listener()
        e._handle = mock.Mock(side_effect=RuntimeError("boom"))
        self.assertIsNone(e._win_filter(0x0100, self.Data(VK["a"])))  # 例外を漏らさず素通し
        self.assertTrue(any("boom" in m for m in self.logs))


if __name__ == "__main__":
    unittest.main()
