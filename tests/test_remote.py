import os
import queue
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# No Linux-only modules here: this file also runs on Windows in CI.
import magicmouse_receiver as rx
import magicmouse_remote as net

LOCALHOST = "127.0.0.1"


def wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


class Device:
    def __init__(self, test):
        d = tempfile.TemporaryDirectory()
        test.addCleanup(d.cleanup)
        self.dir = d.name
        self.identity = net.Identity(d.name)
        self.store = net.PeerStore(d.name)


class FakeInjector:
    def __init__(self):
        self.log = []

    def __getattr__(self, name):
        return lambda *args: self.log.append((name, *args))


class ProtocolTest(unittest.TestCase):
    def test_round_trip_in_single_bytes(self):
        frames = [(net.MOTION, -5, 70000), (net.BUTTON, 0x110, 1), (net.WHEEL, 7, -13),
                  (net.KEY, 30, 2), (net.RELEASE,), (net.PING,), (net.PONG,)]
        parser, got = net.Parser(), []
        for byte in b"".join(net.encode(*f) for f in frames):
            got += parser.feed(bytes([byte]))
        self.assertEqual(got, frames)

    def test_hello(self):
        (kind, info), = net.Parser().feed(net.encode(net.HELLO))
        self.assertEqual(kind, net.HELLO)
        self.assertEqual(info["platform"], net.PLATFORM)

    def test_bad_frames(self):
        for data in (b"\xff\xff\x02", b"\x00\x00\x63", b"\x00\x01\x02x", b"\x00\x02\x01{}",
                     b"\x00\x01\x01[", b"\x00\x03\x05\x00\x1e\x09"):
            with self.subTest(data), self.assertRaises(net.ProtocolError):
                net.Parser().feed(data)

    def test_huge_values_are_clamped(self):
        (_, dx, dy), = net.Parser().feed(net.encode(net.MOTION, 10 ** 12, -10 ** 12))
        self.assertEqual((dx, dy), (2 ** 31 - 1, 1 - 2 ** 31))

    def test_names_are_cleaned(self):
        self.assertEqual(net.clean_name("a\x1b[31m\nb"), "a[31mb")
        self.assertEqual(net.clean_name("\n"), "?")


class IdentityTest(unittest.TestCase):
    def test_private_and_stable(self):
        a = Device(self)
        if os.name == "posix":
            self.assertEqual(os.stat(a.identity.path).st_mode & 0o777, 0o600)
        self.assertEqual(net.Identity(a.dir).fingerprint, a.identity.fingerprint)
        self.assertNotIn("PRIVATE", a.identity.cert_pem)

    def test_roles_are_separate(self):
        a, b = Device(self), Device(self)
        a.store.add("target", b.identity.der, "b", "linux", "h")
        fp = b.identity.fingerprint
        self.assertIsNone(a.store.find("controller", fp))
        a.store.update("target", fp, invert_scroll=True)
        self.assertTrue(a.store.find("target", fp)["invert_scroll"])
        a.store.remove("target", fp)
        self.assertEqual(a.store.all(), [])


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.main, self.target = Device(self), Device(self)

    def accept(self, confirm, **kw):
        ports, result = queue.Queue(), queue.Queue()

        def work():
            try:
                result.put(net.accept_pairing(self.target.identity, self.target.store, confirm,
                                              port=0, bind=LOCALHOST, ready=ports.put, **kw))
            except Exception as e:
                result.put(e)

        threading.Thread(target=work, daemon=True).start()
        return ports.get(timeout=5), result

    def pair(self, main_ok=True, target_ok=True):
        codes = []
        port, result = self.accept(lambda code, name: codes.append(code) or target_ok)
        try:
            peer = net.pair_with(LOCALHOST, self.main.identity, self.main.store,
                                 lambda code, name: codes.append(code) or main_ok, port=port)
        except net.PairingError as e:
            peer = e
        return codes, peer, result.get(timeout=5)

    def test_both_confirm(self):
        codes, peer, accepted = self.pair()
        self.assertEqual(len(codes), 2)
        self.assertEqual(codes[0], codes[1])
        self.assertRegex(codes[0], r"^\d{6}$")
        self.assertEqual(peer["fingerprint"], self.target.identity.fingerprint)
        self.assertEqual(accepted["fingerprint"], self.main.identity.fingerprint)
        self.assertEqual(len(self.main.store.role("target")), 1)
        self.assertEqual(len(self.target.store.role("controller")), 1)

    def test_either_side_can_refuse(self):
        for answers in ((False, True), (True, False)):
            with self.subTest(answers):
                _, peer, accepted = self.pair(*answers)
                self.assertIsInstance(peer, net.PairingError)
                self.assertIsInstance(accepted, net.PairingError)
                self.assertEqual(self.main.store.all() + self.target.store.all(), [])

    def test_man_in_the_middle_gives_different_codes(self):
        # The attacker runs its own receiver towards the main device and its
        # own controller towards the target.
        evil = Device(self)
        seen = {}
        port, result = self.accept(lambda code, name: seen.setdefault("target", code) and False)
        with self.assertRaises(net.PairingError):
            net.pair_with(LOCALHOST, evil.identity, evil.store, lambda *a: True, port=port)
        result.get(timeout=5)
        real, self.target = self.target, evil
        port, result = self.accept(lambda *a: True)
        with self.assertRaises(net.PairingError):
            net.pair_with(LOCALHOST, self.main.identity, self.main.store,
                          lambda code, name: seen.setdefault("main", code) and False, port=port)
        self.assertNotEqual(seen["main"], seen["target"])
        self.assertEqual(self.main.store.all() + real.store.all(), [])

    def test_changed_nonce_breaks_the_commitment(self):
        original = net.pair_commitment
        self.addCleanup(setattr, net, "pair_commitment", original)
        port, _ = self.accept(lambda *a: True)
        calls = []

        def cheat(nonce, *ders):   # the receiver commits to one nonce, then sends another
            calls.append(1)
            return original(b"\0" * 32 if len(calls) == 1 else nonce, *ders)

        net.pair_commitment = cheat
        with self.assertRaisesRegex(net.PairingError, "commitment"):
            net.pair_with(LOCALHOST, self.main.identity, self.main.store, lambda *a: True, port=port)
        self.assertEqual(self.main.store.all(), [])

    def test_discovery_only_while_pairing(self):
        stop = threading.Event()
        port, result = self.accept(lambda *a: False, cancelled=stop.is_set)
        found = net.discover(0.5, port=port, address=LOCALHOST)
        self.assertEqual([(f[0], f[2]) for f in found], [(LOCALHOST, net.PLATFORM)])
        stop.set()
        self.assertIsNone(result.get(timeout=5))
        self.assertEqual(net.discover(0.3, port=port, address=LOCALHOST), [])


class ConnectionTest(unittest.TestCase):
    def setUp(self):
        self.main, self.target = Device(self), Device(self)
        self.injector = FakeInjector()
        self.events = queue.Queue()
        self.receiver = net.Receiver(self.target.identity, self.target.store, self.injector,
                                     port=0, bind=LOCALHOST)
        self.thread = threading.Thread(target=self.receiver.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.receiver.stop)
        self.peer = self.main.store.add("target", self.target.identity.der, "t", "linux", LOCALHOST)

    def allow(self, device):
        self.target.store.add("controller", device.identity.der, "m", "linux")

    def link(self, device=None, peer=None):
        link = net.Link((device or self.main).identity, peer or self.peer,
                        lambda link, kind, detail: self.events.put((kind, detail)), self.receiver.port)
        link.start()
        self.addCleanup(link.close)
        return link

    def test_input_arrives_in_order(self):
        self.allow(self.main)
        link = self.link()
        self.assertEqual(self.events.get(timeout=5)[0], "connected")
        link.send(net.MOTION, 3, 4)
        link.send(net.BUTTON, 0x110, 1)
        link.send(net.BUTTON, 0x110, 0)
        link.send(net.WHEEL, 7, 0)
        link.send(net.KEY, 30, 1)
        link.close()
        self.assertEqual(self.events.get(timeout=5)[0], "lost")
        self.assertTrue(wait_for(lambda: self.injector.log[-1:] == [("release_all",)] and len(self.injector.log) > 2))
        self.assertEqual(self.injector.log, [
            ("release_all",), ("motion", 3, 4), ("button", 0x110, 1), ("button", 0x110, 0),
            ("wheel", 7, 0), ("key", 30, 1), ("release_all",)])

    def test_unpaired_controller_is_refused(self):
        for others_paired in (False, True):
            if others_paired:
                self.allow(Device(self))
            with self.subTest(others_paired):
                self.link().send(net.KEY, 30, 1)
                self.assertEqual(self.events.get(timeout=5)[0], "lost")
        self.assertEqual(self.injector.log, [])

    def test_impostor_receiver_is_refused(self):
        self.allow(self.main)
        other = self.main.store.add("target", Device(self).identity.der, "x", "linux", LOCALHOST)
        self.link(peer=other)
        self.assertEqual(self.events.get(timeout=5)[0], "lost")
        self.assertEqual(self.injector.log, [])

    def test_unpairing_ends_a_live_connection(self):
        self.allow(self.main)
        self.link()
        self.assertEqual(self.events.get(timeout=5)[0], "connected")
        self.target.store.remove("controller", self.main.identity.fingerprint)
        self.assertEqual(self.events.get(timeout=5)[0], "lost")

    def test_newest_controller_wins(self):
        second = Device(self)
        self.allow(self.main)
        self.allow(second)
        self.link()
        self.assertEqual(self.events.get(timeout=5)[0], "connected")
        self.link(second)
        self.assertEqual({self.events.get(timeout=5)[0] for _ in range(2)}, {"connected", "lost"})

    def test_unreachable(self):
        self.receiver.stop()
        self.thread.join(5)
        self.link()
        self.assertEqual(self.events.get(timeout=6)[0], "lost")

    def test_queued_motion_is_merged(self):
        link = net.Link(self.main.identity, self.peer, lambda *a: None)
        self.addCleanup(link.wake_r.close)
        self.addCleanup(link.wake_w.close)
        for _ in range(100):
            link.send(net.MOTION, 1, 2)
        link.send(net.BUTTON, 0x110, 1)
        link.send(net.MOTION, 1, 2)
        self.assertEqual(list(link.queue), [(net.MOTION, 100, 200), (net.BUTTON, 0x110, 1), (net.MOTION, 1, 2)])


class WindowsKeysTest(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(rx.windows_key(30, 1), (0, 30, 8))              # A
        self.assertEqual(rx.windows_key(105, 0), (0, 0x4B, 8 | 1 | 2))   # Left, released
        self.assertEqual(rx.windows_key(69, 1), (0x90, 0, 1))            # Num Lock
        self.assertIsNone(rx.windows_key(240, 1))

    @unittest.skipUnless(sys.platform == "win32", "needs Windows")
    def test_send_input(self):
        injector = rx.WindowsInjector()
        injector.motion(1, 0)
        injector.wheel(1, 1)
        injector.key(42, 1)      # Shift, harmless
        injector.close()
        self.assertEqual(injector.keys, set())


if __name__ == "__main__":
    unittest.main()
