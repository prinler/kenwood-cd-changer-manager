"""
kenwood.py - Kenwood PC-Link (RS-232C) driver for the 200-disc Mega-Changers
(CD-425M / CD-4700M / CD-4260M / DPF-J6030).

A faithful port of the protocol validated against a real CD-425M. Talks to the
changer over a USB-serial adapter and exposes high-level methods plus a live
event stream (now-playing / door / disc changes).

Protocol credit: the JuKen project (sourceforge.net/projects/juken, GPLv2).
"""

import threading
import time
import unicodedata

import serial  # pyserial

STX, EOT, ENQ, ACK, NAK = 0x02, 0x04, 0x05, 0x06, 0x15

GENRES = [
    "Unassigned", "Unknown", "Adult Contemporary", "Alternative Rock", "Childrens",
    "Classical", "Christian", "Country", "Dance", "Easy Listening", "Erotic", "Folk",
    "Gospel", "Hip Hop", "Jazz", "Latin", "Musical", "New Age", "Opera", "Operetta",
    "Pop", "Rap", "Reggae", "Rock", "Rhythm & Blues", "Sound Effects", "Soundtrack",
    "Spoken Word", "World Music",
]
STATES = {0x40: "stopped", 0x50: "stopping", 0x60: "changing", 0x70: "playing",
          0x80: "paused", 0x90: "fast-forward", 0xA0: "rewind"}

# DoAction codes (param, command)
ACTIONS = {
    "play": (0xA0, 0xCB), "pause": (0xA0, 0xCB), "stop": (0xA0, 0xC9),
    "next": (0xA0, 0xCF), "prev": (0xA0, 0xCE), "repeat": (0xA0, 0xCC),
    "random": (0xA1, 0xD4),
}


def checksum(cmd, data):
    s = cmd + (len(data) & 0xFF) + ((len(data) >> 8) & 0xFF) + sum(data)
    return (~(s - 1)) & 0xFF


def build_frame(cmd, data=b""):
    data = bytes(data)
    body = bytes([STX, cmd, len(data) & 0xFF, (len(data) >> 8) & 0xFF]) + data
    return body + bytes([checksum(cmd, data)])


def slot2(s):
    return bytes([s & 0xFF, (s >> 8) & 0xFF])


def bcd(b):
    return ((b >> 4) * 10) + (b & 0x0F)


def to_ascii(s, maxlen=25):
    if not s:
        return b""
    out = []
    for ch in unicodedata.normalize("NFD", s):
        if unicodedata.category(ch) == "Mn":
            continue
        o = ord(ch)
        if o in (0x2018, 0x2019):
            out.append("'")
        elif o in (0x201C, 0x201D):
            out.append('"')
        elif 0x2010 <= o <= 0x2014:
            out.append("-")
        elif 32 <= o < 127:
            out.append(ch)
    t = "".join(out).strip()[:maxlen].strip()
    return t.encode("ascii", "ignore")


class Frame:
    __slots__ = ("cmd", "data")

    def __init__(self, cmd, data):
        self.cmd = cmd
        self.data = data


class Kenwood:
    """Thread-safe PC-Link driver. One background thread owns the port; it
    catches changer-pushed events when idle and runs PC-initiated commands
    under a lock."""

    def __init__(self, port, baud=9600, on_event=None, on_log=None):
        self.port_name = port
        self.baud = baud
        self.on_event = on_event      # callable(dict)
        self.on_log = on_log          # callable(str)
        self.model = ""
        self.last_ok = True
        self.sp = None
        self._lock = threading.RLock()
        self._listen = None
        self._run = False
        # live state
        self.state = {"slot": None, "track": None, "state": None, "door": None}

    # ---- logging / events
    def _log(self, m):
        if self.on_log:
            try:
                self.on_log(m)
            except Exception:
                pass

    def _emit(self):
        if self.on_event:
            try:
                self.on_event(dict(self.state))
            except Exception:
                pass

    # ---- lifecycle
    def open(self):
        self.sp = serial.Serial(
            self.port_name, self.baud, bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_TWO, timeout=0.08,
        )
        self.sp.dtr = True
        self.sp.rts = True
        time.sleep(0.25)
        self._run = True
        self._listen = threading.Thread(target=self._listen_loop, daemon=True)
        self._listen.start()

    def close(self):
        self._run = False
        if self._listen:
            self._listen.join(0.5)
        with self._lock:
            if self.sp and self.sp.is_open:
                self.sp.close()

    # ---- byte io
    def _read(self, ms):
        self.sp.timeout = ms / 1000.0
        b = self.sp.read(1)
        return b[0] if b else -1

    def _write(self, b):
        self.sp.write(bytes(b))

    def _read_frame_body(self):
        hdr = []
        for _ in range(3):
            b = self._read(1500)
            if b < 0:
                return None
            hdr.append(b)
        cmd, length = hdr[0], hdr[1] + 256 * hdr[2]
        if length > 4096:
            return None
        data = bytearray()
        for _ in range(length):
            b = self._read(1500)
            if b < 0:
                return None
            data.append(b)
        ck = self._read(1500)
        if ck != checksum(cmd, bytes(data)):
            return None
        return Frame(cmd, bytes(data))

    # ---- event decoding
    def _handle_event(self, f):
        try:
            if f.cmd == 0x12:  # InfoEvent
                self.state["slot"] = f.data[0] + 256 * f.data[1]
                self.state["track"] = f.data[2]
                self._emit()
            elif f.cmd == 0x13:  # StateEvent
                self.state["state"] = STATES.get(f.data[0], "%02X" % f.data[0])
                self._emit()
            elif f.cmd == 0x14:  # DiscEvent
                self.state["slot"] = f.data[0] + 256 * f.data[1]
                self._emit()
            elif f.cmd == 0x15:  # DoorEvent
                self.state["door"] = bool(f.data[0])
                self._emit()
        except Exception:
            pass

    def _receive_session(self):
        self._write([ACK])
        while True:
            b = self._read(2500)
            if b < 0:
                break
            if b == STX:
                f = self._read_frame_body()
                if not f:
                    break
                self._write([ACK])
                self._handle_event(f)
            elif b == EOT:
                self._write([ACK])
                break

    def _listen_loop(self):
        while self._run:
            try:
                with self._lock:
                    b = self._read(60)
                    if b == ENQ:
                        self._receive_session()
            except Exception:
                pass
            time.sleep(0.015)

    def _drain(self, seconds=0.5):
        """Swallow whatever the changer is currently spewing, so the line goes quiet."""
        end = time.time() + seconds
        while time.time() < end:
            b = self._read(80)
            if b < 0:
                break
            if b == STX:
                f = self._read_frame_body()
                if f:
                    self._write([ACK]); self._handle_event(f)
            elif b == ENQ:
                self._write([ACK])

    # ---- sessions
    def _request(self, cmd, data=b"", reply_ms=4000):
        with self._lock:
            got = []
            try:
                self.sp.reset_input_buffer()
            except Exception:
                pass
            acked = False
            for _ in range(8):
                self._write([ENQ])
                b = self._read(1200)
                if b == ACK:
                    acked = True
                    break
                if b == ENQ:
                    self._receive_session(); continue
                if b == STX:
                    # the changer is mid-transmission - take the frame and retry
                    f = self._read_frame_body()
                    if f:
                        self._write([ACK]); self._handle_event(f)
                    continue
                if b >= 0:
                    self._drain(0.4)
            self.last_ok = acked
            if not acked:
                self._log("Changer is not answering - the line is busy. "
                          "It may be locked up; power-cycle the changer.")
                return got
            ok = False
            frame = build_frame(cmd, data)
            for _ in range(3):
                self._write(frame)
                b = self._read(1500)
                if b == ACK:
                    ok = True
                    break
                if b == NAK:
                    continue
            if not ok:
                self._log("Frame not accepted")
                return got
            if reply_ms <= 0:
                self._write([EOT])
                self._read(1200)
                return got
            while True:
                b = self._read(reply_ms)
                if b < 0:
                    break
                if b == STX:
                    f = self._read_frame_body()
                    if not f:
                        break
                    self._write([ACK])
                    got.append(f)
                    if 0x12 <= f.cmd <= 0x15:
                        self._handle_event(f)
                elif b == EOT:
                    self._write([ACK])
                    break
                elif b == ENQ:
                    self._write([ACK])
                reply_ms = min(reply_ms, 4000)
            return got

    def _upload(self, frames):
        with self._lock:
            try:
                self.sp.reset_input_buffer()
            except Exception:
                pass
            acked = False
            for _ in range(4):
                self._write([ENQ])
                b = self._read(1500)
                if b == ACK:
                    acked = True
                    break
                if b == ENQ:
                    self._receive_session()
            if not acked:
                raise IOError("Changer did not answer ENQ for upload")
            for fr in frames:
                ok = False
                for _ in range(3):
                    self._write(fr)
                    if self._read(2500) == ACK:
                        ok = True
                        break
                if not ok:
                    self._write([EOT])
                    raise IOError("Changer rejected a text frame")
            self._write([EOT])
            self._read(2000)

    # ---- high level
    def handshake(self):
        r = self._request(0x00, b"I'm PC", 2500)
        for f in r:
            if f.cmd == 0x00:
                self.model = f.data.decode("ascii", "ignore")
                return True
        return False

    def disc_info(self, slot):
        data = bytes([0x00, 0x02]) + slot2(slot) + bytes([0, 0, 0])
        r = self._request(0x03, data, 4000)
        for f in r:
            if f.cmd == 0x04 and len(f.data) >= 4:
                return f.data[3]   # track count; 0 empty, 0x63 present-unscanned
        return -1

    def load_disc(self, slot):
        self._request(0x0B, slot2(slot) + bytes([1, 1]), 0)

    def get_toc(self, slot):
        data = bytes([0x00, 0x04]) + slot2(slot) + bytes([0, 0, 0])
        r = self._request(0x03, data, 30000)
        for f in r:
            if f.cmd == 0x06:
                d = f.data
                entries = []
                i = 6
                while i + 2 < len(d):
                    entries.append((bcd(d[i]), bcd(d[i + 1]), bcd(d[i + 2])))
                    i += 3
                if len(entries) >= 2:
                    return {"slot": d[0] + 256 * d[1], "first": d[4], "last": d[5],
                            "entries": entries}
        return None

    def load_and_toc(self, slot, tries=14):
        self.load_disc(slot)
        for _ in range(tries):
            time.sleep(1.5)
            toc = self.get_toc(slot)
            if toc:
                return toc
        return None

    def read_all_titles(self):
        data = bytes([0x00, 0x01, 0, 0, 0, 0x00, 0])
        r = self._request(0x03, data, 8000)
        out = {}
        for f in r:
            if f.cmd == 0xFE and f.data[2] == 0:
                out[f.data[0] + 256 * f.data[1]] = self._text(f.data, 7)
        return out

    def read_track_names(self, slot):
        data = bytes([0x00, 0x01]) + slot2(slot) + bytes([0, 0x01, 0])
        r = self._request(0x03, data, 8000)
        names = {}
        for f in r:
            if f.cmd in (0xFE, 0xFD):
                off = 7 if f.cmd == 0xFE else 8
                names[f.data[2]] = self._text(f.data, off)
        return [names[k] for k in sorted(names)]

    @staticmethod
    def _text(d, at):
        if len(d) <= at:
            return ""
        chunk = d[at:]
        if len(chunk) == 1 and chunk[0] == 1:
            return ""
        return chunk.decode("latin-1").rstrip("\x00").rstrip()

    def write_names(self, slot, title, tracks=None, genre=0, maxlen=25):
        pre = bytes([0x80, 0x00]) + slot2(slot) + bytes([0, 0, genre])
        self._request(0x03, pre, 6000)
        time.sleep(0.2)
        frames = [build_frame(0xFE, slot2(slot) + bytes([0, 0, 0, genre, 0]) + to_ascii(title, maxlen))]
        if tracks:
            for i, t in enumerate(tracks):
                txt = to_ascii(t, maxlen) or ("Track %d" % (i + 1)).encode()
                frames.append(build_frame(0xFE, slot2(slot) + bytes([i + 1, 0, 1, genre, 0]) + txt))
        self._upload(frames)

    def do_action(self, name):
        if name not in ACTIONS:
            raise ValueError("unknown action " + name)
        p, c = ACTIONS[name]
        self._request(0x0A, bytes([p, c]), 0)
        return self.last_ok

    def change_disc(self, slot, track=1, play=1):
        self._request(0x0B, slot2(slot) + bytes([track, play]), 0)
        return self.last_ok


def list_ports():
    """List serial ports, USB-serial adapters first (the changer is on a USB adapter)."""
    from serial.tools import list_ports as lp
    ports = list(lp.comports())
    def rank(p):
        dev = (p.device or "")
        is_usb = (getattr(p, "vid", None) is not None) or ("USB" in dev) or ("USB" in (p.hwid or ""))
        return (0 if is_usb else 1, dev)
    ports.sort(key=rank)
    return [p.device for p in ports]
