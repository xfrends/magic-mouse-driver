import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import magicmouse_driver as mm
from magicmouse_driver import Config, ScrollEngine

DT = 0.011  # Bluetooth report interval


class Sim:
    """Feeds synthetic touch frames into an engine."""

    def __init__(self, cfg=None):
        self.engine = ScrollEngine(cfg or Config())
        self.t = 100.0
        self.v = self.h = 0.0

    def frame(self):
        self.t += DT
        v, h = self.engine.frame(self.t)
        self.v += v
        self.h += h
        return v, h

    def down(self, slot, x, y):
        e = self.engine
        e.abs_event(mm.ABS_MT_SLOT, slot)
        e.abs_event(mm.ABS_MT_TRACKING_ID, slot + 1)
        e.abs_event(mm.ABS_MT_POSITION_X, x)
        e.abs_event(mm.ABS_MT_POSITION_Y, y)
        return self.frame()

    def move(self, slot, x, y):
        e = self.engine
        e.abs_event(mm.ABS_MT_SLOT, slot)
        e.abs_event(mm.ABS_MT_POSITION_X, x)
        e.abs_event(mm.ABS_MT_POSITION_Y, y)
        return self.frame()

    def up(self, slot):
        e = self.engine
        e.abs_event(mm.ABS_MT_SLOT, slot)
        e.abs_event(mm.ABS_MT_TRACKING_ID, -1)
        return self.frame()

    def swipe(self, slot, x, y, dx, dy, frames):
        self.down(slot, x, y)
        for _ in range(5):  # finger lands, then starts moving
            self.move(slot, x, y)
        for _ in range(frames):
            x += dx
            y += dy
            self.move(slot, x, y)
        return x, y

    def glide(self):
        total_v = total_h = 0.0
        ticks = 0
        while self.engine.inertia is not None:
            self.t += 1 / 120
            v, h = self.engine.tick(self.t)
            total_v += v
            total_h += h
            ticks += 1
            assert ticks < 5000, "inertia never stopped"
        return total_v, total_h


class EngineTest(unittest.TestCase):
    def test_finger_up_scrolls_wheel_up_only(self):
        s = Sim()
        s.swipe(0, 0, 500, 0, -15, 20)  # y decreases = finger moves away from user
        self.assertGreater(s.v, 100)
        self.assertEqual(s.h, 0)

    def test_horizontal(self):
        s = Sim()
        s.swipe(0, 0, 0, 15, 0, 20)
        self.assertGreater(s.h, 100)
        self.assertEqual(s.v, 0)

    def test_axis_lock_drops_small_cross_motion(self):
        s = Sim()
        s.swipe(0, 0, 500, 2, -15, 30)
        self.assertEqual(s.h, 0)
        self.assertGreater(s.v, 0)

    def test_diagonal_is_free(self):
        s = Sim()
        s.swipe(0, 0, 500, 12, -12, 30)
        self.assertGreater(s.v, 0)
        self.assertGreater(s.h, 0)

    def test_resting_finger_does_not_scroll(self):
        s = Sim()
        s.down(0, 0, 0)
        for i in range(300):  # slow drift, 1 unit per frame, never 20 units in 250 ms
            s.move(0, 0, -(i // 3))
        self.assertEqual((s.v, s.h), (0, 0))

    def test_button_held_blocks_scroll_and_inertia(self):
        s = Sim()
        s.engine.set_buttons_down(True)
        s.swipe(0, 0, 500, 0, -30, 20)
        s.up(0)
        self.assertEqual((s.v, s.h), (0, 0))
        self.assertIsNone(s.engine.inertia)

    def test_flick_glides_and_stops(self):
        s = Sim()
        s.swipe(0, 0, 500, 0, -40, 10)
        s.up(0)
        self.assertIsNotNone(s.engine.inertia)
        v, h = s.glide()
        self.assertGreater(v, 200)
        self.assertEqual(h, 0)

    def test_pause_before_lift_means_no_glide(self):
        s = Sim()
        x, y = s.swipe(0, 0, 500, 0, -40, 10)
        for _ in range(20):
            s.move(0, x, y)
        s.up(0)
        self.assertIsNone(s.engine.inertia)

    def test_touch_stops_glide(self):
        s = Sim()
        s.swipe(0, 0, 500, 0, -40, 10)
        s.up(0)
        self.assertIsNotNone(s.engine.inertia)
        s.down(1, 100, 100)
        self.assertIsNone(s.engine.inertia)

    def test_acceleration(self):
        slow, fast = Sim(), Sim()
        slow.swipe(0, 0, 2000, 0, -3, 100)   # 300 units of travel, slowly
        fast.swipe(0, 0, 2000, 0, -60, 5)    # 300 units of travel, fast
        self.assertGreater(fast.v, slow.v * 1.5)

    def test_side_grip_never_scrolls(self):
        for x in (-700, 1050):
            s = Sim()
            s.swipe(0, x, 500, 0, -30, 20)
            s.up(0)
            self.assertEqual((s.v, s.h), (0, 0))
            self.assertIsNone(s.engine.inertia)

    def test_moving_mouse_blocks_scroll_start(self):
        s = Sim()
        for _ in range(10):  # mouse is already travelling when the finger lands
            s.engine.pointer_motion(6)
            s.frame()
        s.down(0, 0, 500)
        y = 500
        for _ in range(30):
            s.engine.pointer_motion(6)
            y -= 15
            s.move(0, 0, y)
        self.assertEqual((s.v, s.h), (0, 0))

    def test_touch_that_slides_on_landing_is_ignored_at_first(self):
        s = Sim()
        s.down(0, 0, 500)
        s.move(0, 0, 440)
        s.move(0, 0, 380)
        self.assertEqual((s.v, s.h), (0, 0))

    def two_finger(self, dx, dy, frames, xs=(-100, 300)):
        s = Sim()
        s.down(0, xs[0], 0)
        s.down(1, xs[1], 0)
        for _ in range(5):
            s.frame()
        fired = []
        for i in range(1, frames + 1):
            e = s.engine
            for slot, x0 in enumerate(xs):
                e.abs_event(mm.ABS_MT_SLOT, slot)
                e.abs_event(mm.ABS_MT_POSITION_X, x0 + dx * i)
                e.abs_event(mm.ABS_MT_POSITION_Y, dy * i)
            s.frame()
            if e.swipe:
                fired.append(e.swipe)
                e.swipe = None
        return s, fired

    def test_two_finger_swipe_fires_once_without_scrolling(self):
        s, fired = self.two_finger(-30, 2, 30)
        self.assertEqual(fired, ["left"])
        self.assertEqual((s.v, s.h), (0, 0))
        s.up(0)
        s.up(1)
        self.assertIsNone(s.engine.inertia)
        _, fired = self.two_finger(30, 0, 30)
        self.assertEqual(fired, ["right"])

    def test_swipe_with_one_finger_starting_on_the_edge(self):
        s, fired = self.two_finger(-35, 3, 25, xs=(100, 1150))
        self.assertEqual(fired, ["left"])
        self.assertLess(abs(s.h), 30)

    def test_two_finger_vertical_still_scrolls(self):
        s, fired = self.two_finger(0, -15, 20)
        self.assertEqual(fired, [])
        self.assertGreater(s.v, 100)

    def test_one_finger_horizontal_with_resting_finger_scrolls(self):
        s = Sim()
        s.down(1, 300, 0)
        s.swipe(0, -100, 0, 15, 0, 30)
        self.assertIsNone(s.engine.swipe)
        self.assertGreater(s.h, 100)

    # --- double tap ---
    def tap(self, s, *xs, frames=5, dx=0):
        for slot, x in enumerate(xs):
            s.down(slot, x, 200)
        for i in range(frames):
            for slot, x in enumerate(xs):
                s.move(slot, x + dx * i, 200)
        for slot in range(len(xs)):
            s.up(slot)

    def wait(self, s, seconds):
        for _ in range(int(seconds / DT)):
            s.frame()

    def double(self, s, *xs, pause=0.12, **kw):
        self.tap(s, *xs, **kw)
        self.wait(s, pause)
        self.tap(s, *xs, **kw)
        fired, s.engine.taps.fired = s.engine.taps.fired, 0
        return fired

    def test_double_tap_counts_fingers_without_scrolling(self):
        s = Sim()
        self.assertEqual(self.double(s, 0), 1)
        self.wait(s, 1)
        self.assertEqual(self.double(s, -150, 250), 2)
        self.assertEqual((s.v, s.h), (0, 0))

    def test_what_is_not_a_double_tap(self):
        self.assertEqual(self.double(Sim(), 0, pause=0.6), 0)          # too far apart in time
        self.assertEqual(self.double(Sim(), 0, frames=30), 0)          # held down
        self.assertEqual(self.double(Sim(), 0, dx=30), 0)              # short flicks
        self.assertEqual(self.double(Sim(), -900), 0)                  # gripping the side
        self.assertEqual(self.double(Sim(), -300, 0, 300), 0)          # three fingers
        s = Sim()
        self.tap(s, 0)
        self.assertEqual(s.engine.taps.fired, 0)
        self.wait(s, 0.1)
        self.tap(s, -150, 250)                                         # one finger, then two
        self.assertEqual(s.engine.taps.fired, 0)

    def test_third_tap_starts_over(self):
        s = Sim()
        self.assertEqual(self.double(s, 0), 1)
        self.wait(s, 0.1)
        self.tap(s, 0)
        self.assertEqual(s.engine.taps.fired, 0)

    def test_double_click_is_not_a_double_tap(self):
        s = Sim()
        for _ in range(2):
            s.down(0, 0, 200)
            s.engine.set_buttons_down(True)
            s.move(0, 0, 200)
            s.engine.set_buttons_down(False)
            s.move(0, 0, 200)
            s.up(0)
            self.wait(s, 0.1)
        self.tap(s, 0)
        self.wait(s, 0.1)
        self.assertEqual(s.engine.taps.fired, 0)

    def test_moving_mouse_and_stopping_a_glide_are_not_taps(self):
        s = Sim()
        self.tap(s, 0)
        for _ in range(8):
            s.engine.pointer_motion(20)
            s.frame()
        self.tap(s, 0)
        self.assertEqual(s.engine.taps.fired, 0)
        s = Sim()
        s.swipe(0, 0, 500, 0, -40, 10)
        s.up(0)
        self.assertIsNotNone(s.engine.inertia)
        self.assertEqual(self.double(s, 0), 0)

    def test_double_tap_beside_a_resting_finger(self):
        s = Sim()
        s.down(3, 400, 300)
        self.wait(s, 0.5)
        self.assertEqual(self.double(s, 0), 1)

    def test_actions(self):
        class Keys:
            sent = []
            def tap(self, combo): self.sent.append(combo)

        class Remote:
            sent = []
            def action(self, name): self.sent.append(name)

        driver = mm.Driver.__new__(mm.Driver)
        driver.keys, driver.remote = Keys(), Remote()
        driver.local = (None, driver.keys)
        for action in ("super", "", "remote:next"):
            driver._act("test", action)
        self.assertEqual((Keys.sent, Remote.sent), (["super"], ["next"]))

    def test_invert(self):
        s = Sim(Config(invert_y=True, invert_x=True))
        s.swipe(0, 0, 500, 0, -15, 20)
        self.assertLess(s.v, 0)


class FakeZoom(mm.Zoom):
    state = "false"

    def _gsettings(self, command, *value):
        if command == "set":
            self.state = value[0]
        return self.state


class ZoomTest(unittest.TestCase):
    def test_ends_by_itself_after_the_mouse_was_idle(self):
        z = FakeZoom()
        self.assertTrue(z.toggle(10.0))
        self.assertEqual(z.state, "true")
        z.used = 12.0
        self.assertEqual(z.remaining(14.0, 5.0), 3.0)
        self.assertEqual(z.remaining(17.0, 5.0), 0.0)
        self.assertIsNone(z.remaining(99.0, 0.0))   # 0 = never
        z.end()
        self.assertEqual(z.state, "false")
        self.assertIsNone(z.remaining(99.0, 5.0))

    def test_second_double_tap_ends_it(self):
        z = FakeZoom()
        z.toggle(1.0)
        z.toggle(2.0)
        self.assertEqual((z.state, z.on), ("false", False))

    def test_leaves_a_magnifier_it_did_not_start_alone(self):
        z = FakeZoom()
        z.state = "true"
        z.end()
        self.assertEqual(z.state, "true")

    def test_shortcut_is_sent_only_where_the_setting_is_out_of_reach(self):
        class Keys:
            def __init__(self): self.sent = []
            def tap(self, combo): self.sent.append(combo)

        driver = mm.Driver.__new__(mm.Driver)
        local, other = Keys(), Keys()
        driver.keys, driver.local, driver.zoom = local, (None, local), FakeZoom()
        driver._act("test", "super+alt+8")
        self.assertEqual((local.sent, driver.zoom.on), ([], True))
        driver.zoom._gsettings = lambda *a: None    # not GNOME
        driver._act("test", "super+alt+8")
        self.assertEqual(local.sent, ["super+alt+8"])
        driver.keys, driver.zoom = other, FakeZoom()   # controlling another device
        driver._act("test", "super+alt+8")
        self.assertEqual((other.sent, driver.zoom.on), (["super+alt+8"], False))


class OutputTest(unittest.TestCase):
    def test_hi_res_accumulates_into_notches(self):
        out = mm.VirtualMouse.__new__(mm.VirtualMouse)
        out._buf = bytearray()
        out._rem = [0.0, 0.0]
        out._notch = [0, 0]
        events = []
        out.emit = lambda typ, code, value: events.append((code, value))
        for _ in range(100):
            out.scroll(2.5, -2.5)
        hi_v = sum(v for c, v in events if c == mm.REL_WHEEL_HI_RES)
        lo_v = sum(v for c, v in events if c == mm.REL_WHEEL)
        hi_h = sum(v for c, v in events if c == mm.REL_HWHEEL_HI_RES)
        lo_h = sum(v for c, v in events if c == mm.REL_HWHEEL)
        self.assertEqual((hi_v, lo_v, hi_h, lo_h), (250, 2, -250, -2))


if __name__ == "__main__":
    unittest.main()
