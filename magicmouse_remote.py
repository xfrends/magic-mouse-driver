"""Networking for controlling other devices: wire protocol, identity, pairing,
the controlling side (Link) and the controlled side (Receiver).

Platform neutral (also used by the Windows receiver), so it must not import
magicmouse_driver. Pure stdlib, except that creating this device's certificate
the first time needs the "cryptography" package.

Security model
  * Every device has one self-signed certificate. Connections are mutual TLS 1.3
    and both sides only accept a certificate that was pinned while pairing.
  * Pairing is a numeric comparison: both screens show six digits and the user
    confirms they match. The receiver commits to its nonce before it sees the
    other one, so a man in the middle can't search for a certificate or nonce
    that gives matching digits; it gets one blind 1-in-a-million guess.
"""

import collections
import hashlib
import hmac
import json
import logging
import os
import secrets
import select
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time

log = logging.getLogger("magic-mouse-driver")

PROTOCOL = 2
PORT = 24810           # control connections, pinned certificates only
PAIR_PORT = 24811      # TCP pairing and UDP discovery, open while control is allowed
PING_INTERVAL = 1.0
DEAD_AFTER = 3.0       # s without traffic before a connection counts as lost
PAIR_WINDOW = 120.0    # s to answer the pairing question
PAIR_COOLDOWN = 5.0    # s between pairing questions, so nobody can flood the screen
DISCOVER = b"magic-mouse-discover 2"
LEFT, RIGHT, NOWHERE, TOP, BOTTOM = range(5)   # sides of a desktop
PLATFORM = "windows" if sys.platform == "win32" else "linux"


def outward(side, dx, dy):
    """How far a movement goes out through that side; None for NOWHERE."""
    return {LEFT: -dx, RIGHT: dx, TOP: -dy, BOTTOM: dy}.get(side)


def config_dir():
    if sys.platform == "win32":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
    else:
        base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(base, "magic-mouse-driver", "remote")


def clean_name(name):
    """A peer-supplied name, made safe to show and log."""
    name = "".join(c for c in str(name) if c.isprintable())[:64].strip()
    return name or "?"


def device_name():
    return clean_name(socket.gethostname())


class Push:
    """Tells a deliberate push against a screen edge from a fast movement that
    merely ends there: the pushing has to go on for a few reports."""

    NEEDED = 100   # mouse counts
    AT_ONCE = 25   # the most a single report adds

    def __init__(self):
        self.total = 0

    def add(self, outward):
        """outward: movement against the edge, or None when not at it."""
        if outward is None or outward < 0:
            self.total = 0
            return False
        self.total += min(outward, self.AT_ONCE)
        if self.total < self.NEEDED:
            return False
        self.total = 0
        return True


# --- wire protocol -----------------------------------------------------------
class ProtocolError(Exception):
    pass


HELLO, MOTION, BUTTON, WHEEL, KEY, RELEASE, PING, PONG, ENTER, LEAVE = range(1, 11)
_HEAD = struct.Struct("!HB")      # payload length, type
_PAYLOAD = {
    MOTION: struct.Struct("!ii"),   # dx, dy
    BUTTON: struct.Struct("!HB"),   # evdev code, 0/1
    WHEEL: struct.Struct("!ii"),    # vertical, horizontal; 120 = one notch
    KEY: struct.Struct("!HB"),      # evdev code, 0/1/2 (2 = repeat)
    RELEASE: struct.Struct("!"),
    PING: struct.Struct("!"),
    PONG: struct.Struct("!"),
    # The pointer comes in: side that leads back to the controller, whether it
    # comes in through that side (else: start in the middle), and how far along
    # that side, from the top or left, 0..65535.
    ENTER: struct.Struct("!BBH"),
    LEAVE: struct.Struct("!"),      # it was pushed out through that side again
}
MAX_PAYLOAD = 512
_I32 = 2 ** 31 - 1


def _clamp(v):
    return max(-_I32, min(_I32, int(v)))


def encode(kind, *values):
    if kind == HELLO:
        payload = json.dumps({"v": PROTOCOL, "name": device_name(), "platform": PLATFORM,
                              "vertical": True}).encode()   # knows TOP and BOTTOM (0.4 doesn't)
    else:
        if kind in (MOTION, WHEEL):
            values = map(_clamp, values)
        payload = _PAYLOAD[kind].pack(*values)
    return _HEAD.pack(len(payload), kind) + payload


class Parser:
    """Turns a byte stream into (kind, values...) tuples."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= _HEAD.size:
            length, kind = _HEAD.unpack_from(self.buf)
            if length > MAX_PAYLOAD:
                raise ProtocolError("frame too long")
            if len(self.buf) < _HEAD.size + length:
                break
            payload = bytes(self.buf[_HEAD.size:_HEAD.size + length])
            del self.buf[:_HEAD.size + length]
            out.append(self._decode(kind, payload))
        return out

    @staticmethod
    def _decode(kind, payload):
        if kind == HELLO:
            try:
                info = json.loads(payload)
                if info["v"] != PROTOCOL:
                    raise ProtocolError("versi Magic Mouse berbeda, perbarui di kedua perangkat")
                return HELLO, {"name": clean_name(info["name"]), "platform": str(info["platform"]),
                               "vertical": info.get("vertical") is True}
            except (ValueError, KeyError, TypeError) as e:
                raise ProtocolError("bad hello") from e
        spec = _PAYLOAD.get(kind)
        if spec is None or spec.size != len(payload):
            raise ProtocolError(f"bad frame type {kind}")
        values = spec.unpack(payload)
        if kind in (BUTTON, KEY) and values[1] > 2:
            raise ProtocolError("bad key value")
        if kind == ENTER and values[0] > BOTTOM:
            raise ProtocolError("bad side")
        return (kind, *values)


class Channel:
    """Frames over a connected, non-blocking TLS socket. Use from one thread."""

    def __init__(self, sock):
        self.sock = sock
        sock.setblocking(False)
        self.out = bytearray()
        self.parser = Parser()

    def send(self, frame):
        self.out += frame

    def flush(self):
        while self.out:
            try:
                n = self.sock.send(bytes(self.out[:16384]))
            except (ssl.SSLWantWriteError, ssl.SSLWantReadError, BlockingIOError):
                return
            del self.out[:n]

    def receive(self):
        frames = []
        while True:
            try:
                data = self.sock.recv(16384)
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                return frames
            except OSError:
                if frames:   # deliver what arrived; the next call fails again
                    return frames
                raise
            if not data:
                if frames:
                    return frames
                raise ConnectionError("closed by the other device")
            frames += self.parser.feed(data)

    def finish(self, timeout=0.5):
        """Close our direction and wait for the other side to do the same.
        Closing with unread data would reset the connection, and the other
        side could lose the last frames."""
        try:
            self.sock.settimeout(timeout)
            self.sock.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + timeout
            while self.sock.recv(4096) and time.monotonic() < deadline:
                pass
        except OSError:
            pass

    def wait(self, extra=(), timeout=None):
        """Sleep until there is something to do; returns the readable extras."""
        r, _w, _x = select.select([self.sock, *extra], [self.sock] if self.out else [], [], timeout)
        return [f for f in extra if f in r]


# --- identity and paired devices ---------------------------------------------
def fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def _write_private(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))   # created 0600
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


class Identity:
    """This device's private key and certificate."""

    def __init__(self, directory=None):
        self.path = os.path.join(directory or config_dir(), "identity.pem")
        if not os.path.exists(self.path):
            _write_private(self.path, self._generate())
        with open(self.path, encoding="ascii") as f:
            pem = f.read()
        self.cert_pem = pem[pem.index("-----BEGIN CERTIFICATE-----"):]
        self.der = ssl.PEM_cert_to_DER_cert(self.cert_pem.strip())
        self.fingerprint = fingerprint(self.der)

    @staticmethod
    def _generate():
        import datetime

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        key = ec.generate_private_key(ec.SECP256R1())
        # A random name: OpenSSL looks pinned certificates up by subject.
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "magic-mouse-" + secrets.token_hex(8))])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            # Fixed dates: trust comes from pinning, and clocks may be wrong.
            .not_valid_before(datetime.datetime(2020, 1, 1))
            .not_valid_after(datetime.datetime(2120, 1, 1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(key, hashes.SHA256())
        )
        return key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ) + cert.public_bytes(serialization.Encoding.PEM)

    def context(self, server, pins=None):
        """TLS context. pins: certificates to accept, or None while pairing."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.check_hostname = False
        ctx.load_cert_chain(self.path)
        if pins is None:
            ctx.verify_mode = ssl.CERT_NONE
        else:
            ctx.verify_mode = ssl.CERT_REQUIRED
            for pem in pins:
                ctx.load_verify_locations(cadata=pem)
        return ctx


class PeerStore:
    """Paired devices, in peers.json.

    role "target": a device we may control. role "controller": a device that
    may control us. Pairing grants one direction only.
    """

    def __init__(self, directory=None):
        self.path = os.path.join(directory or config_dir(), "peers.json")

    def all(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)["peers"]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.error("%s ignored: %s", self.path, e)
            return []

    def role(self, role):
        return [p for p in self.all() if p.get("role") == role]

    def find(self, role, fp):
        return next((p for p in self.role(role) if hmac.compare_digest(p["fingerprint"], fp)), None)

    def _save(self, peers):
        _write_private(self.path, json.dumps({"peers": peers}, indent=2).encode())

    def add(self, role, der, name, platform, host=""):
        peer = {
            "role": role, "fingerprint": fingerprint(der), "name": clean_name(name),
            "platform": platform, "host": host, "invert_scroll": False, "side": None, "speed": 1.0,
            "cert": ssl.DER_cert_to_PEM_cert(der),
        }
        keep = [p for p in self.all() if (p["role"], p["fingerprint"]) != (role, peer["fingerprint"])]
        self._save(keep + [peer])
        return peer

    def update(self, role, fp, **changes):
        peers = self.all()
        for p in peers:
            if p["role"] == role and p["fingerprint"] == fp:
                p.update(changes)
        self._save(peers)

    def remove(self, role, fp):
        self._save([p for p in self.all() if (p["role"], p["fingerprint"]) != (role, fp)])


# --- pairing -----------------------------------------------------------------
class PairingError(Exception):
    pass


def pair_commitment(receiver_nonce, controller_der, receiver_der):
    return hashlib.sha256(b"magic-mouse commit" + receiver_nonce
                          + hashlib.sha256(controller_der).digest()
                          + hashlib.sha256(receiver_der).digest()).hexdigest()


def pair_code(controller_der, receiver_der, controller_nonce, receiver_nonce):
    digest = hashlib.sha256(b"magic-mouse code" + hashlib.sha256(controller_der).digest()
                            + hashlib.sha256(receiver_der).digest()
                            + controller_nonce + receiver_nonce).digest()
    return f"{int.from_bytes(digest[:8], 'big') % 1_000_000:06d}"


def _send_msg(sock, **msg):
    data = json.dumps(msg).encode()
    sock.sendall(struct.pack("!H", len(data)) + data)


def _recv_msg(sock, *keys):
    def exactly(n):
        data = b""
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                raise PairingError("the other device closed the connection")
            data += chunk
        return data

    try:
        msg = json.loads(exactly(struct.unpack("!H", exactly(2))[0]))
        return [msg[k] for k in keys]
    except (ValueError, KeyError, TypeError) as e:
        raise PairingError("unexpected answer from the other device") from e


def _nonce(text):
    try:
        nonce = bytes.fromhex(text)
    except (ValueError, TypeError) as e:
        raise PairingError("bad nonce") from e
    if len(nonce) != 32:
        raise PairingError("bad nonce")
    return nonce


def _confirm(sock, code, peer_name, confirm):
    """Ask our user, tell the other side, and require both to agree."""
    sock.settimeout(PAIR_WINDOW)
    ok = bool(confirm(code, peer_name))
    _send_msg(sock, ok=ok)
    if not ok:
        raise PairingError("cancelled")
    if _recv_msg(sock, "ok") != [True]:
        raise PairingError("rejected on the other device")


def pair_with(host, identity, store, confirm, port=PAIR_PORT):
    """Controlling side. confirm(code, name) -> bool asks the user."""
    with socket.create_connection((host, port), timeout=10) as raw, \
            identity.context(server=False).wrap_socket(raw) as sock:
        receiver_der = sock.getpeercert(True)
        _send_msg(sock, v=PROTOCOL, name=device_name(), platform=PLATFORM, cert=identity.cert_pem)
        name, platform, commitment = _recv_msg(sock, "name", "platform", "commit")
        mine = secrets.token_bytes(32)
        _send_msg(sock, nonce=mine.hex())
        theirs = _nonce(_recv_msg(sock, "nonce")[0])
        if not hmac.compare_digest(pair_commitment(theirs, identity.der, receiver_der), str(commitment)):
            raise PairingError("commitment mismatch, someone may be tampering with the connection")
        _confirm(sock, pair_code(identity.der, receiver_der, mine, theirs), clean_name(name), confirm)
        return store.add("target", receiver_der, name, str(platform), host)


def _pair_accept(sock, identity, store, confirm):
    version, name, platform, cert = _recv_msg(sock, "v", "name", "platform", "cert")
    if version != PROTOCOL:
        raise PairingError("the other device runs a different version")
    try:
        controller_der = ssl.PEM_cert_to_DER_cert(cert.strip())
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=controller_der)
    except (ValueError, AttributeError, ssl.SSLError) as e:
        raise PairingError("bad certificate") from e
    mine = secrets.token_bytes(32)
    _send_msg(sock, name=device_name(), platform=PLATFORM,
              commit=pair_commitment(mine, controller_der, identity.der))
    theirs = _nonce(_recv_msg(sock, "nonce")[0])
    _send_msg(sock, nonce=mine.hex())
    _confirm(sock, pair_code(controller_der, identity.der, theirs, mine), clean_name(name), confirm)
    return store.add("controller", controller_der, name, str(platform))


def accept_pairing(identity, store, confirm, cancelled=lambda: False, port=PAIR_PORT, bind="", ready=None,
                   on_paired=None):
    """Controlled side: be discoverable and answer pairing requests.

    confirm(code, name) -> bool asks the user. Without on_paired this handles
    one request: it returns the new peer, None on timeout or cancel, and raises
    PairingError if the request was refused. With on_paired(peer) it keeps
    going until cancelled. Requests are handled one at a time, and each guess
    at the code needs the user to say yes.
    """
    deadline = None if on_paired else time.monotonic() + PAIR_WINDOW
    quiet_until = 0.0
    me = json.dumps({"name": device_name(), "platform": PLATFORM, "fingerprint": identity.fingerprint}).encode()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        if sys.platform != "win32":
            tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        tcp.bind((bind, port))
        port = tcp.getsockname()[1]
        udp.bind((bind, port))
        tcp.listen(4)
        if ready:
            ready(port)
        while not cancelled() and (deadline is None or time.monotonic() < deadline):
            readable, _, _ = select.select([tcp, udp], [], [], 0.3)
            if udp in readable:
                try:
                    data, addr = udp.recvfrom(64)
                    if data == DISCOVER:
                        udp.sendto(me, addr)
                except OSError:   # Windows reports ICMP errors here
                    pass
            if tcp not in readable:
                continue
            try:
                raw, addr = tcp.accept()
            except OSError:
                continue
            if time.monotonic() < quiet_until:
                raw.close()
                continue
            raw.settimeout(5)
            asked = []

            def ask(code, name):
                asked.append(code)
                return confirm(code, name)

            try:
                with identity.context(server=True).wrap_socket(raw, server_side=True) as sock:
                    peer = _pair_accept(sock, identity, store, ask)
                if not on_paired:
                    return peer
                on_paired(peer)
            except (OSError, PairingError) as e:
                raw.close()
                log.info("pairing attempt from %s failed: %s", addr[0], e)
                if asked and not on_paired:
                    raise PairingError(str(e)) from e
            if asked:
                quiet_until = time.monotonic() + PAIR_COOLDOWN
    return None


def discover(timeout=1.5, port=PAIR_PORT, address="255.255.255.255"):
    """Devices on this network that allow being controlled:
    [{"host", "name", "platform", "fingerprint"}]. Unauthenticated, so only a
    hint: connecting still checks the pinned certificate."""
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        deadline = time.monotonic() + timeout
        try:
            udp.sendto(DISCOVER, (address, port))
            while (left := deadline - time.monotonic()) > 0:
                udp.settimeout(left)
                data, addr = udp.recvfrom(1024)
                try:
                    info = json.loads(data)
                    found[str(info["fingerprint"])] = {
                        "host": addr[0], "name": clean_name(info["name"]),
                        "platform": str(info["platform"]), "fingerprint": str(info["fingerprint"])}
                except (ValueError, KeyError, TypeError):
                    continue
        except OSError:
            pass
    return list(found.values())


# --- controlling side ----------------------------------------------------------
class Link(threading.Thread):
    """Connection to one target. send() never blocks the input loop.

    on_event(link, kind, detail) is called from this thread: "connected" with
    the peer's hello, "leave" when the pointer was pushed back out, "moved"
    when the peer was found at another address, and at the end one "lost" with
    a reason.
    """

    def __init__(self, identity, peer, on_event, port=PORT):
        super().__init__(daemon=True, name="magic-mouse-link")
        self.identity, self.peer, self.on_event, self.port = identity, peer, on_event, port
        self.lock = threading.Lock()
        self.queue = collections.deque()
        self.closing = False
        self.wake_r, self.wake_w = socket.socketpair()
        self.wake_r.setblocking(False)
        self.wake_w.setblocking(False)

    def send(self, kind, *values):
        with self.lock:
            # Merge movement that hasn't gone out yet, so a slow network
            # doesn't build up a backlog.
            if kind in (MOTION, WHEEL) and self.queue and self.queue[-1][0] == kind:
                _, a, b = self.queue[-1]
                self.queue[-1] = (kind, a + values[0], b + values[1])
            else:
                self.queue.append((kind, *values))
        self._wake()

    def close(self):
        """Send what is queued, then disconnect (in the background)."""
        self.closing = True
        self._wake()

    def _wake(self):
        try:
            self.wake_w.send(b"x")
        except OSError:   # full (already awake) or finished
            pass

    def run(self):
        reason = "disconnected"
        try:
            ctx = self.identity.context(server=False, pins=[self.peer["cert"]])
            with self._connect() as raw:
                raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with ctx.wrap_socket(raw) as sock:
                    if fingerprint(sock.getpeercert(True)) != self.peer["fingerprint"]:
                        raise ConnectionError("wrong certificate")
                    self._session(Channel(sock))
        except ssl.SSLError:
            reason = "belum di-pair, atau pairing-nya sudah dihapus"
        except (OSError, ProtocolError) as e:
            reason = str(e) or type(e).__name__
        except Exception as e:   # never leave the user stuck in remote mode
            log.exception("link failed")
            reason = str(e)
        finally:
            self.on_event(self, "lost", reason)
            self.wake_r.close()
            self.wake_w.close()

    def _connect(self):
        try:
            return socket.create_connection((self.peer["host"], self.port), timeout=2)
        except OSError:
            # Routers hand out new addresses; look for the same device again.
            for device in discover(1.0):
                if device["fingerprint"] == self.peer["fingerprint"] and device["host"] != self.peer["host"]:
                    raw = socket.create_connection((device["host"], self.port), timeout=2)
                    self.on_event(self, "moved", device["host"])
                    return raw
            raise ConnectionError("tidak terjangkau. Pastikan menyala dan di jaringan yang sama.") from None

    def _session(self, chan):
        chan.send(encode(HELLO))
        last_heard = time.monotonic()
        next_ping = last_heard + PING_INTERVAL
        close_by = None
        greeted = False
        while True:
            # Read before the queue: whatever was sent before close() is then
            # certainly in this round.
            closing = self.closing
            with self.lock:
                while self.queue:
                    chan.send(encode(*self.queue.popleft()))
            chan.flush()
            now = time.monotonic()
            if closing:
                close_by = close_by or now + 0.5
                if not chan.out or now > close_by:
                    chan.finish()
                    return
            if now - last_heard > DEAD_AFTER:
                raise ConnectionError("no answer")
            if now >= next_ping:
                chan.send(encode(PING))
                next_ping = now + PING_INTERVAL
                continue
            if chan.wait([self.wake_r], 0.05 if closing else next_ping - now):
                try:
                    while self.wake_r.recv(4096):
                        pass
                except BlockingIOError:
                    pass
            for frame in chan.receive():
                last_heard = time.monotonic()
                if frame[0] == HELLO and not greeted:
                    greeted = True
                    self.on_event(self, "connected", frame[1])
                elif frame[0] == LEAVE:
                    self.on_event(self, "leave", None)


# --- controlled side -------------------------------------------------------------
class Receiver:
    """Accepts paired controllers and feeds their input to an injector.

    The injector has motion(dx, dy), button(code, value), wheel(v, h),
    key(code, value), release_all() and enter(side, at_edge, along). motion
    returns True when the pointer is pushed out through that side. Only the
    newest connection is active.
    """

    def __init__(self, identity, store, injector, port=PORT, bind="", on_status=None):
        self.identity, self.store, self.injector = identity, store, injector
        self.on_status = on_status or (lambda name: None)
        self.lock = threading.Lock()
        self.active = None
        self.stopping = False
        self.slots = threading.BoundedSemaphore(8)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((bind, port))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]

    def serve_forever(self):
        self.listener.settimeout(0.5)
        while not self.stopping:
            try:
                raw, addr = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                if self.stopping:
                    break
                time.sleep(0.2)
                continue
            if not self.slots.acquire(blocking=False):
                raw.close()
                continue
            threading.Thread(target=self._client, args=(raw, addr[0]), daemon=True).start()
        self.listener.close()
        with self.lock:
            self.active = None
            self.injector.release_all()

    def stop(self):
        self.stopping = True

    def _client(self, raw, host):
        try:
            raw.settimeout(5)
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            ctx = self.identity.context(server=True, pins=[p["cert"] for p in self.store.role("controller")])
            with ctx.wrap_socket(raw, server_side=True) as sock:
                fp = fingerprint(sock.getpeercert(True))
                peer = self.store.find("controller", fp)
                if peer is None:
                    raise ConnectionError("device is not paired")
                self._session(Channel(sock), peer, host)
        except (OSError, ProtocolError) as e:
            log.info("connection from %s ended: %s", host, e)
        except Exception:
            log.exception("connection from %s failed", host)
        finally:
            raw.close()
            self.slots.release()

    def _session(self, chan, peer, host):
        me = object()
        chan.send(encode(HELLO))
        with self.lock:
            self.injector.release_all()
            self.buttons = set()
            self.active = me
        log.info("%s (%s) connected", peer["name"], host)
        self.on_status(peer["name"])
        last_heard = time.monotonic()
        try:
            while self.active is me:
                chan.flush()
                chan.wait(timeout=0.5)
                for frame in chan.receive():
                    last_heard = time.monotonic()
                    if frame[0] == PING:
                        # Unpairing takes effect on live connections too.
                        if self.store.find("controller", peer["fingerprint"]) is None:
                            raise ConnectionError("device was unpaired")
                        chan.send(encode(PONG))
                    else:
                        with self.lock:
                            if self.active is not me:
                                return
                            if self._inject(frame):
                                chan.send(encode(LEAVE))
                if time.monotonic() - last_heard > DEAD_AFTER:
                    raise ConnectionError("no answer")
        finally:
            with self.lock:
                if self.active is me:
                    self.active = None
                    self.injector.release_all()
                    self.on_status(None)

    def _inject(self, frame):
        kind, *values = frame
        if kind == MOTION:
            # Not while something is being dragged.
            return self.injector.motion(*values) is True and not self.buttons
        if kind == ENTER:
            self.injector.enter(values[0], bool(values[1]), values[2] / 65535)
        elif kind == WHEEL:
            self.injector.wheel(*values)
        elif kind == BUTTON:
            (self.buttons.add if values[1] else self.buttons.discard)(values[0])
            self.injector.button(*values)
        elif kind == KEY:
            self.injector.key(*values)
        elif kind == RELEASE:
            self.buttons.clear()
            self.injector.release_all()
