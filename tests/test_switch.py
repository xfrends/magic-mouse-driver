import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import magicmouse_driver as mm
import magicmouse_edge as edge
import magicmouse_receiver as rx
import magicmouse_remote as net
import magicmouse_switch as sw


class FakeLink:
    def __init__(self, peer, on_event):
        self.peer, self.on_event = peer, on_event
        self.sent, self.closed = [], False

    def start(self): pass
    def send(self, *frame): self.sent.append(frame)
    def close(self): self.closed = True


class FakeKeyboards:
    held = False
    can_grab = True

    def __init__(self):
        self.fds, self.grabbed, self.closed, self.input = [], False, False, []

    def any_pressed(self): return self.held

    def grab(self):
        self.grabbed = self.can_grab
        self.fds = [900] if self.can_grab else []
        return self.can_grab

    def read(self, fd):
        events, self.input = self.input, []
        return events

    def close(self):
        self.closed, self.fds = True, []


class FakeStore:
    def __init__(self, *names):
        self.peers = [{"fingerprint": n, "name": n, "platform": "linux"} for n in names]

    def role(self, role):
        return self.peers

    def update(self, role, fp, **changes):
        next(p for p in self.peers if p["fingerprint"] == fp).update(changes)


class FakeWatcher:
    def __init__(self, sides):
        self.sides, self.at, self.fd, self.alive, self.closed = sides, None, 901, True, False

    def read(self): return self.alive
    def close(self): self.closed = True


CTRL, SHIFT, ALT, ESC, SUPER, M, A = 29, 42, 56, 1, 125, 50, 30


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.links, self.outputs, self.boards, self.watchers, self.notes = [], [], [], [], []
        FakeKeyboards.held, FakeKeyboards.can_grab = False, True
        self.make("a", "b")

    def make(self, *names):
        def link(peer, cb):
            self.links.append(FakeLink(peer, cb))
            return self.links[-1]

        def boards():
            self.boards.append(FakeKeyboards())
            return self.boards[-1]

        self.sw = sw.RemoteSwitch(lambda *o: self.outputs.append(o), mm.Config, FakeStore(*names),
                                  link, boards, lambda: self.now, listen=False,
                                  watcher_factory=self.watch, notify=self.notes.append)
        self.addCleanup(self.sw.close)

    def watch(self, sides):
        self.watchers.append(FakeWatcher(sides))
        return self.watchers[-1]

    def place(self, **sides):
        for name, side in sides.items():
            self.sw.store.update("target", name, side=side)
        self.sw.reload()
        self.sw.service(set())

    def shove(self, direction):
        return any(self.sw.push(30 * direction) for _ in range(4))

    def connect(self, platform="linux"):
        self.links[-1].on_event(self.links[-1], "connected", {"name": "x", "platform": platform})
        self.sw.service(set())

    def go(self, platform="linux"):
        self.sw.action("next")
        self.connect(platform)
        self.assertEqual(self.sw.state, "remote")
        self.assertEqual(self.links[-1].sent.pop(0)[0], net.ENTER)

    def press(self, *events):
        self.boards[-1].input = list(events)
        self.sw.service({900})

    def assertLocal(self):
        self.assertEqual(self.sw.state, "local")
        self.assertEqual(self.outputs[-1], (None, None))
        self.assertTrue(self.boards[-1].closed)
        self.assertTrue(self.links[-1].closed)
        self.assertEqual(self.links[-1].sent[-1], (net.RELEASE,))

    def test_input_stays_local_until_connected(self):
        self.sw.action("next")
        self.assertEqual((self.sw.state, self.outputs, self.boards), ("connecting", [], []))

    def test_waits_for_held_keys_before_grabbing(self):
        FakeKeyboards.held = True
        self.sw.action("next")
        self.connect()
        self.assertEqual(self.sw.state, "arming")
        self.assertFalse(self.boards[0].grabbed)
        FakeKeyboards.held = False
        self.sw.service(set())
        self.assertEqual(self.sw.state, "remote")
        self.assertTrue(self.boards[0].grabbed)

    def test_gives_up_when_a_key_stays_down(self):
        FakeKeyboards.held = True
        self.sw.action("next")
        self.connect()
        self.now = 10.0
        self.sw.service(set())
        self.assertEqual((self.sw.state, self.outputs), ("local", []))
        self.assertTrue(self.sw.error)

    def test_next_cycles_through_devices_and_back(self):
        self.go()
        self.assertEqual(self.sw.peer["name"], "a")
        self.go()
        self.assertEqual(self.sw.peer["name"], "b")
        self.sw.action("next")
        self.assertLocal()
        self.assertEqual(self.sw.error, "")

    def test_keys_are_forwarded(self):
        self.go()
        self.press((A, 1), (A, 2), (A, 0))
        self.assertEqual(self.links[0].sent, [(net.KEY, A, 1), (net.KEY, A, 2), (net.KEY, A, 0)])

    def test_release_without_press_is_not_forwarded(self):
        self.go()
        self.press((A, 0), (A, 2))
        self.assertEqual(self.links[0].sent, [])

    def test_emergency_with_right_hand_modifiers(self):
        self.go()
        self.press((97, 1), (100, 1), (54, 1), (ESC, 1), (A, 1))
        self.assertLocal()
        self.assertNotIn((net.KEY, ESC, 1), self.links[0].sent)
        self.assertNotIn((net.KEY, A, 1), self.links[0].sent)

    def test_emergency_even_with_extra_keys_down(self):
        self.go()
        self.press((A, 1), (CTRL, 1), (ALT, 1), (SHIFT, 1), (ESC, 1))
        self.assertLocal()

    def test_shortcut_goes_to_the_next_device(self):
        self.go()
        self.press((SUPER, 1), (CTRL, 1), (M, 1))
        self.assertEqual(self.sw.state, "connecting")
        self.assertEqual(self.sw.peer["name"], "b")
        self.assertEqual(self.outputs[-1], (None, None))
        self.assertNotIn((net.KEY, M, 1), self.links[0].sent)

    def test_lost_connection_returns_here(self):
        self.go()
        self.press((A, 1))
        link = self.links[0]
        link.on_event(link, "lost", "no answer")
        self.sw.service(set())
        self.assertEqual(self.sw.state, "local")
        self.assertEqual(self.outputs[-1], (None, None))
        self.assertTrue(self.boards[-1].closed)
        self.assertIn("no answer", self.sw.error)

    def test_events_from_an_old_link_are_ignored(self):
        self.go()
        old = self.links[0]
        self.go()
        old.on_event(old, "lost", "closed")
        self.sw.service(set())
        self.assertEqual((self.sw.state, self.sw.peer["name"]), ("remote", "b"))

    def test_no_keyboard_access_still_moves_the_mouse(self):
        FakeKeyboards.can_grab = False
        self.go()
        self.assertFalse(self.sw.status()["keyboard"])

    def test_edge_needs_a_push(self):
        self.place(a="right")
        self.assertEqual(self.watchers[0].sides, ["right"])
        self.assertFalse(any(self.sw.push(50) for _ in range(9)))   # not at the edge
        self.watchers[0].at = ("right", 0.25)
        self.assertFalse(self.sw.push(5000))             # one fast movement isn't a push
        self.assertFalse(self.sw.push(-1))               # moved away: starts over
        self.assertFalse(self.sw.push(5000))
        self.assertTrue(self.shove(1))
        self.connect()
        self.assertEqual(self.links[0].sent, [(net.ENTER, net.LEFT, 1, round(0.25 * 65535))])

    def test_pushed_back_out_returns_here(self):
        self.place(b="left")
        self.watchers[0].at = ("left", 0.5)
        self.assertTrue(self.shove(-1))
        self.assertEqual(self.sw.peer["name"], "b")
        self.connect()
        self.assertEqual(self.links[0].sent[0][1], net.RIGHT)
        self.links[0].on_event(self.links[0], "leave", None)
        self.sw.service(set())
        self.assertLocal()
        self.assertEqual(self.sw.error, "")
        self.assertFalse(self.shove(1))              # moving inward doesn't cross

    def test_edge_rests_after_a_failure(self):
        self.place(a="right")
        self.watchers[0].at = ("right", 0.5)
        self.assertTrue(self.shove(1))
        self.links[0].on_event(self.links[0], "lost", "gone")
        self.sw.service(set())
        self.assertEqual(self.notes, ["a: gone"])
        self.assertFalse(self.shove(1))
        self.now += 10
        self.assertTrue(self.shove(1))

    def test_watcher_follows_the_placement_and_restarts(self):
        self.place(a="right")
        self.watchers[0].alive = False
        self.sw.service({901})
        self.assertEqual((self.sw.watcher, self.sw.timeout()), (None, sw.EDGE_RETRY))
        self.now += 10
        self.sw.service(set())
        self.assertEqual(len(self.watchers), 2)
        self.place(a=None)
        self.assertTrue(self.watchers[1].closed)
        self.assertIsNone(self.sw.watcher)
        self.assertIsNone(self.sw.timeout())             # nothing placed: no timers

    def test_new_address_is_remembered(self):
        self.sw.action("next")
        self.links[0].on_event(self.links[0], "moved", "10.0.0.9")
        self.sw.service(set())
        self.assertEqual(self.sw.store.peers[0]["host"], "10.0.0.9")

    def test_nothing_paired(self):
        self.make()
        self.sw.action("next")
        self.assertEqual(self.sw.state, "local")
        self.assertTrue(self.sw.error)

    def test_windows_gets_its_own_desktop_shortcut(self):
        self.go("windows")
        self.outputs[-1][1].tap("super+pagedown")
        self.assertEqual([f[1] for f in self.links[0].sent], [29, 125, 106, 106, 125, 29])


class NetworkMouseTest(unittest.TestCase):
    def test_smooth_scroll_keeps_fractions(self):
        link = FakeLink(None, None)
        mouse = sw.NetworkMouse(link)
        for _ in range(10):
            mouse.scroll(2.5, 0)
        self.assertEqual(sum(f[1] for f in link.sent), 25)
        self.assertGreater(len(link.sent), 5)   # small steps, not whole notches

    def test_speed_keeps_fractions(self):
        link = FakeLink(None, None)
        mouse = sw.NetworkMouse(link, speed=0.25)
        for _ in range(20):
            mouse.emit(mm.EV_REL, mm.REL_X, 1)
            mouse.syn()
        self.assertEqual(sum(f[1] for f in link.sent), 5)

    def test_inverted_scroll(self):
        link = FakeLink(None, None)
        sw.NetworkMouse(link, invert_scroll=True).scroll(5, -3)
        self.assertEqual(link.sent, [(net.WHEEL, -5, 3)])

    def test_movement_goes_before_the_click(self):
        link = FakeLink(None, None)
        mouse = sw.NetworkMouse(link)
        mouse.emit(mm.EV_REL, mm.REL_X, 4)
        mouse.key(mm.BTN_LEFT, 1)
        mouse.syn()
        self.assertEqual(link.sent, [(net.MOTION, 4, 0), (net.BUTTON, mm.BTN_LEFT, 1)])


class AcceleratorTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(sw.gnome_accelerator("super+ctrl+m"), "<Super><Control>m")
        self.assertEqual(sw.gnome_accelerator("f11 + Shift"), "<Shift>F11")
        self.assertEqual(sw.gnome_accelerator("alt+pageup"), "<Alt>Page_Up")


class EdgeTest(unittest.TestCase):
    def test_strips_only_on_outer_edges(self):
        one, two = (0, 0, 100, 50), (100, 20, 80, 50)
        self.assertEqual(edge.strips([one], "left"), [(0, 0, 1, 50)])
        self.assertEqual(edge.strips([one, two], "right"), [(99, 0, 1, 20), (179, 20, 1, 50)])
        self.assertEqual(edge.strips([one, two], "left"), [(0, 0, 1, 50), (100, 50, 1, 20)])
        self.assertEqual(edge.bounds([one, two]), (0, 0, 180, 70))


class WindowsKeysTest(unittest.TestCase):
    def test_every_named_key_exists(self):
        for name, code in mm.KEY_CODES.items():
            self.assertIsNotNone(rx.windows_key(code, 1), name)


if __name__ == "__main__":
    unittest.main()
