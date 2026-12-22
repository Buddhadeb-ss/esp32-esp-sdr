"""Host driver for ESP-SDR firmware (ESPARGOS/esp-sdr, GPL-3.0) on the original
ESP32 over its CP2102 UART bridge.

Protocol reference: https://github.com/ESPARGOS/esp-sdr/blob/main/docs/protocol.md
and docs/spectrum.md.  Receive only: this file only sends the ASCII commands
INFO / CAPS / LIMITS? / SPECINFO? / RANGE? / FREQ / GAIN / BANDWIDTH / CAP16 /
CAP20 / SPEC / SYNC / RELEASE.

Wire formats
------------
CAP16: n x (int8 I, int8 -Q)          -- 8-bit, upper bits of the 10-bit fields
CAP20: n x 20-bit packed (I, -Q) LSB first, I in bits 0-9, -Q in bits 10-19
SPEC : binary frames "SPC1" + 28-byte header + n power codes + CRC32
       code = 20*log10(power) quantized in 0.5 dB steps; viewer scale is
       dBFS = code / step - 84.3 (full scale 512, Hann power normalisation).
"""
import json
import struct
import time
import zlib

import numpy as np
import serial

RATE_CODES = {
    80000000: 0, 40000000: 1, 20000000: 2, 10000000: 3, 8000000: 4, 4000000: 5,
    16000000: 6, 32000000: 7, 10666667: 8, 6400000: 9,
}
CODE_RATES = {v: k for k, v in RATE_CODES.items()}

# Viewer constant from esp-web-sdr/app.js specToDbfs(): maps the firmware's
# 20*log10(power) code (in units of 0.5 dB) onto the dBFS scale of spectrum().
SPEC_DB_OFFSET = 84.3

DEFAULT_BAUD = 1000000       # CP2102 on this NodeMCU cannot sustain 2 Mbaud
DEFAULT_PORT = "COM3"


class EspSdrError(RuntimeError):
    pass


class EspSdr:
    def __init__(self, port=DEFAULT_PORT, baud=DEFAULT_BAUD, timeout=5.0, verbose=False):
        self.port_name = port
        self.baud = baud
        self.timeout = timeout
        self.verbose = verbose
        self.ser = None
        self.identity = ""
        self.family = ""
        self.max_samples = 0
        self.caps = []
        self.limits = {}
        self.rates = []
        self.tune_range = (100, 6000)
        self.specinfo = None
        self.freq_mhz = None
        self._open()

    # ------------------------------------------------------------- transport
    def _open(self):
        # Open with DTR/RTS deasserted so the NodeMCU auto-reset stays idle.
        s = serial.Serial(port=None, baudrate=self.baud, timeout=self.timeout)
        s.dtr = False
        s.rts = False
        s.port = self.port_name
        s.open()
        self.ser = s

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _write(self, text):
        self.ser.write((text + "\n").encode("ascii"))
        self.ser.flush()

    def _readline(self, deadline):
        line = bytearray()
        while time.monotonic() < deadline:
            b = self.ser.read(1)
            if not b:
                continue
            if b == b"\n":
                return line.decode("ascii", "replace").strip()
            line += b
            if len(line) > 8192:
                raise EspSdrError("overlong line from firmware: %r" % bytes(line[:60]))
        raise EspSdrError("timeout waiting for line, got %r" % bytes(line[:80]))

    def _read_exact(self, count, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + self.timeout
        buf = bytearray()
        while len(buf) < count:
            if time.monotonic() > deadline:
                raise EspSdrError("short read: %d of %d bytes" % (len(buf), count))
            chunk = self.ser.read(min(count - len(buf), 4096))
            if chunk:
                buf += chunk
        return bytes(buf)

    def command(self, text, deadline=None, expect=None):
        self._write(text)
        limit = deadline if deadline is not None else time.monotonic() + self.timeout
        line = self._readline(limit)
        if line.startswith("ERR"):
            raise EspSdrError("%r -> %s" % (text, line))
        if expect is not None and not line.startswith(expect):
            raise EspSdrError("%r -> unexpected reply %r" % (text, line))
        return line

    # ------------------------------------------------------------- session
    def synchronize(self, timeout=12.0):
        """Echo a unique nonce; discards boot logs and any stale replies."""
        old_timeout = self.ser.timeout
        self.ser.timeout = 0.2
        try:
            end_all = time.monotonic() + timeout
            while time.monotonic() < end_all:
                marker = "SYNC %d" % (time.monotonic_ns() % (1 << 60))
                self._write("\nRELEASE\n" + marker)
                end = time.monotonic() + 1.0
                while time.monotonic() < end:
                    try:
                        line = self._readline(min(end, time.monotonic() + 0.3))
                    except EspSdrError:
                        continue
                    if line == marker:
                        self.ser.timeout = self.timeout
                        return
        finally:
            self.ser.timeout = old_timeout
        raise EspSdrError("could not synchronize with ESP-SDR firmware (wrong baud or firmware?)")

    def negotiate(self):
        self.identity = self.command("INFO")
        m = self.identity.split()
        if len(m) < 4 or not m[0].endswith("SDR"):
            raise EspSdrError("unexpected INFO: %r" % self.identity)
        self.family = m[0][:-3]
        self.max_samples = int(m[3])
        self.caps = self.command("CAPS").split()[1:]
        self.limits = {}
        if "RXLIMITS" in self.caps:
            line = self.command("LIMITS?", expect="LIMITS ")
            self.limits = json.loads(line[7:])
            self.rates = list(self.limits.get("rates", [])) or [80000000, 40000000, 16000000]
        if "TUNEEXT" in self.caps:
            r = self.command("RANGE?", expect="RANGE").split()
            self.tune_range = (int(r[1]), int(r[2]))
        if "SPECCAPS" in self.caps:
            line = self.command("SPECINFO?", expect="SPECINFO ")
            self.specinfo = json.loads(line[9:])
        return self

    def connect(self):
        self.synchronize()
        return self.negotiate()

    def release(self):
        try:
            return self.command("RELEASE", deadline=time.monotonic() + 1.0)
        except Exception:
            return None

    # ------------------------------------------------------------- receiver
    def set_bandwidth(self, mhz):
        """Analog bandwidth in MHz: 0 = widest, or 12..67."""
        return self.command("BANDWIDTH %d" % int(mhz), expect="OK")

    def tune(self, freq_mhz, bandwidth=None):
        t0 = time.monotonic()
        self.command("FREQ %d" % int(round(freq_mhz)), deadline=time.monotonic() + 10.0, expect="OK")
        if bandwidth is not None:
            self.set_bandwidth(bandwidth)
        self.freq_mhz = int(round(freq_mhz))
        if self.verbose:
            print("tuned %d MHz in %.2f s" % (self.freq_mhz, time.monotonic() - t0))

    def gain(self, mode="HARDWARE", index=None):
        if mode.upper() == "MANUAL":
            self.command("GAIN MANUAL %d" % int(index), expect="OK")
        else:
            self.command("GAIN HARDWARE", expect="OK")
        return self.command("GAIN?", expect="GAIN")

    # ------------------------------------------------------------- snapshots
    def capture(self, n=None, rate=16000000, bits=16, retries=4):
        """One burst -> (iq complex64 in +/-1 units, capture_us).

        Standard (I, Q) after undoing the wire's -Q; CAP20 keeps 10-bit
        resolution, CAP16 8-bit.  Retries resync on framing damage.
        """
        n = int(n or self.max_samples)
        if rate not in RATE_CODES:
            raise EspSdrError("unsupported rate %r" % (rate,))
        code = RATE_CODES[rate]
        nbytes = (n * bits + 7) // 8
        last = None
        for _ in range(retries):
            try:
                head = self.command("CAP%d %d %d" % (bits, n, code), deadline=time.monotonic() + 10.0)
                p = head.split()
                if len(p) != 4 or p[0] != "DATA" or int(p[1]) != n:
                    raise EspSdrError("bad DATA header %r" % head)
                crc, cap_us = int(p[2], 16), int(p[3])
                data = self._read_exact(nbytes, deadline=time.monotonic() + max(3.0, nbytes / self.baud * 8))
                if (zlib.crc32(data) & 0xFFFFFFFF) != crc:
                    raise EspSdrError("CRC mismatch")
                return decode_iq(data, n, bits), cap_us
            except (EspSdrError, serial.SerialException) as e:
                last = e
                if self.verbose:
                    print("capture retry: %s" % e)
                self.synchronize()
        raise EspSdrError("capture failed: %s" % last)

    # ------------------------------------------------------------- on-chip spectra
    def spec(self, ms, rate=16000000, n=1024, det="max", upf=8, timeout=None):
        """Run the firmware's burst FFT loop and collect SPC1 frames.

        ms   : run time in milliseconds (firmware stops by itself; 0 = until stop)
        rate : 80e6 / 40e6 / 16e6 (only rates in LIMITS?)
        n    : FFT bins (256..2048, power of two)
        det  : "max" (max-hold) or "mean"
        upf  : FFT units merged into each frame
        Returns dict(fs, lo_mhz, frames=[dict(frame, idx, pairs, ffts, flags,
        gain, drops, db (float array in display order, j=0 -> LO-fs/2,
        j=n/2 -> LO)]), report=dict(...), stats=[...]).
        """
        if rate not in self.rates:
            raise EspSdrError("rate %d not advertised in LIMITS?" % rate)
        if n < 256 or n > 2048 or (n & (n - 1)):
            raise EspSdrError("n must be a power of two in 256..2048")
        code = RATE_CODES[rate]
        det_code = 1 if det == "max" else 0
        self._write("SPEC %d 1 %d %d %d %d" % (int(ms), int(upf), det_code, code, n))
        head = self._readline(time.monotonic() + 10.0)
        if head.startswith("ERR"):
            raise EspSdrError(head)
        hp = head.split()
        if len(hp) != 5 or hp[0] != "SPEC":
            raise EspSdrError("unexpected SPEC header %r" % head)
        if int(hp[1]) != n or int(hp[2]) != rate:
            raise EspSdrError("SPEC header mismatch: %r" % head)
        res = {"n": n, "fs": rate, "lo_mhz": int(hp[4]), "frames": [], "stats": [], "crc_errors": 0}
        deadline = time.monotonic() + (timeout if timeout is not None else ms / 1000.0 + 20.0)
        # Read the whole burst into a buffer, then parse with resynchronisation:
        # UART has no flow control, and a rare byte slip must not lose the run.
        buf = bytearray()
        while True:
            if time.monotonic() > deadline:
                raise EspSdrError("timeout in SPEC stream (%d bytes buffered)" % len(buf))
            k = self.ser.in_waiting
            chunk = self.ser.read(k if k else 1)
            if chunk:
                buf += chunk
            end = buf.find(b"SPECEND ")
            if end >= 0:
                nl = buf.find(b"\n", end)
                if nl >= 0:
                    try:
                        txt = bytes(buf[end:nl]).decode("ascii")
                        parts = txt.split()
                        if len(parts) == 13 and all(p.isdigit() for p in parts[1:]):
                            break
                    except UnicodeDecodeError:
                        pass
        stream = bytes(buf)
        pos, frame_len, sps_len = 0, 32 + n, 40
        while pos < len(stream):
            nxt = [i for i in (stream.find(b"SPC1", pos), stream.find(b"SPS1", pos),
                               stream.find(b"SPECEND ", pos)) if i >= 0]
            if not nxt:
                break
            at = min(nxt)
            if stream.startswith(b"SPECEND ", at):
                txt = stream[at:stream.find(b"\n", at)].decode("ascii")
                vals = [int(v) for v in txt.split()[1:]]
                keys = ["status", "detail", "units", "pairs", "elapsed_us", "late_max",
                        "work_max_cycles", "frames", "drops", "abandoned", "ffts",
                        "stopped_by_host"]
                res["report"] = dict(zip(keys, vals))
                break
            tag = stream[at:at + 4]
            need = frame_len if tag == b"SPC1" else sps_len
            if at + need > len(stream):
                pos = at + 1
                continue
            frame = stream[at:at + need]
            if (zlib.crc32(frame[:-4]) & 0xFFFFFFFF) != int.from_bytes(frame[-4:], "little"):
                res["crc_errors"] += 1
                pos = at + 1
                continue
            pos = at + need
            if tag == b"SPS1":
                res["stats"].append(frame)
                continue
            step = frame[27]
            if (1 << frame[26]) != n or step == 0:
                continue
            codes = np.frombuffer(frame[28:28 + n], dtype=np.uint8)
            # Display order: j=0 is LO - fs/2 ... j=n/2 is LO ... j=n-1 LO+fs/2
            order = (n // 2 - np.arange(n)) % n
            db = codes[order].astype(np.float32) / step - SPEC_DB_OFFSET
            res["frames"].append({
                "seq": int.from_bytes(frame[4:8], "little"),
                "idx": int.from_bytes(frame[8:16], "little"),
                "pairs": int.from_bytes(frame[16:20], "little"),
                "ffts": int.from_bytes(frame[20:22], "little"),
                "flags": frame[22], "gain": frame[23],
                "drops": int.from_bytes(frame[24:26], "little"),
                "db": db,
            })
        if "report" not in res:
            raise EspSdrError("SPEC stream ended without SPECEND")
        if res["report"].get("status") != 0:
            raise EspSdrError("SPEC failed: %r" % res["report"])
        if not res["frames"]:
            raise EspSdrError("SPEC returned no frames")
        return res


def spec_freqs(n, fs, lo_mhz):
    """Frequency axis (Hz) for a display-order SPEC frame or raw spectrum()."""
    return lo_mhz * 1e6 + (np.arange(n, dtype=np.float64) - n / 2) * (fs / n)


def db_to_lin(db):
    return 10.0 ** (np.asarray(db, dtype=np.float64) / 10.0)


def combine_frames(frames, det="max"):
    """Combine per-frame dB arrays over time: max-hold, or mean power."""
    stack = np.stack([f["db"] for f in frames])
    if det == "max":
        return stack.max(axis=0)
    lin = 10.0 ** (stack.astype(np.float64) / 10.0)
    weights = np.array([max(1, f["ffts"]) for f in frames], dtype=np.float64)
    return (10.0 * np.log10((lin * weights[:, None]).sum(axis=0) / weights.sum())).astype(np.float32)


# --------------------------------------------------------------- raw I/Q maths
def decode_iq(data, n, bits):
    """Decode CAP16 (IQ8) or CAP20 (packed IQ10) into complex64 (I, Q) in +/-1.

    The wire carries (I, -Q); Q is negated here to restore standard I + jQ.
    """
    if bits == 16:
        raw = np.frombuffer(data, dtype=np.int8).astype(np.float32).reshape(n, 2)
        i = raw[:, 0] / 128.0
        q = -raw[:, 1] / 128.0
        return (i + 1j * q).astype(np.complex64)
    if bits == 20:
        b = np.frombuffer(data, dtype=np.uint8)
        pairs = n // 2
        g = b[: pairs * 5].reshape(-1, 5).astype(np.uint64)
        words = (g[:, 0] | (g[:, 1] << 8) | (g[:, 2] << 16)
                 | (g[:, 3] << 24) | (g[:, 4] << 32))
        w = np.empty(pairs * 2, dtype=np.uint32)
        w[0::2] = (words & 0xFFFFF).astype(np.uint32)
        w[1::2] = ((words >> 20) & 0xFFFFF).astype(np.uint32)
        if n & 1:
            w = w[: n - 1]
        si = (((w & 0x3FF).astype(np.int32) ^ 512) - 512).astype(np.float32) / 512.0
        sq = -((((w >> 10) & 0x3FF).astype(np.int32) ^ 512) - 512).astype(np.float32) / 512.0
        iq = np.empty(n, dtype=np.complex64)
        iq[: len(si)] = si + 1j * sq
        if n & 1:  # final odd sample: 3 bytes, 20 bits used
            tail = b[pairs * 5: pairs * 5 + 3]
            v = int(tail[0]) | (int(tail[1]) << 8) | (int(tail[2]) << 16)
            i10 = (v & 0x3FF)
            q10 = (v >> 10) & 0x3FF
            iq[-1] = (((i10 ^ 512) - 512) / 512.0) + 1j * (-((q10 ^ 512) - 512) / 512.0)
        return iq
    raise ValueError("bits must be 16 or 20")


def burst_spectrum(iq, nfft, fs):
    """Spectrum of a short capture; returns (offset_hz, db_dbfs).

    Only complete windows are averaged; each window has its complex mean
    removed (removes the zero-IF DC spike), matching the viewer's snapshot
    spectrum().  Positive offsets are above the LO.
    """
    x = np.asarray(iq, dtype=np.complex128)
    blocks = len(x) // nfft
    if blocks < 1:
        raise ValueError("capture shorter than one FFT window")
    w = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(nfft) / (nfft - 1))
    norm = w.sum() ** 2
    acc = np.zeros(nfft)
    for k in range(blocks):
        b = x[k * nfft:(k + 1) * nfft]
        b = (b - b.mean()) * w
        X = np.fft.fft(b)
        acc += np.abs(X) ** 2
    p = acc / norm / blocks
    p = np.fft.fftshift(p)
    db = 10.0 * np.log10(np.maximum(p, 1e-14))
    off = (np.arange(nfft) - nfft / 2) * (fs / nfft)
    return off, db


def probe(args):
    sdr = EspSdr(args.port, args.baud, verbose=True).connect()
    try:
        print("INFO      :", sdr.identity)
        print("CAPS      :", " ".join(sdr.caps))
        print("limits    :", json.dumps(sdr.limits, separators=(",", ":")))
        print("tune range:", sdr.tune_range, "MHz (accepted, not a lock guarantee)")
        print("version   :", sdr.command("VERSION?"))
        print("transport :", sdr.command("TRANSPORT?"))
        print("gain      :", sdr.gain())
        print("bandwidth :", sdr.command("LPF?"))
        if sdr.specinfo:
            print("specinfo  :", json.dumps(sdr.specinfo, separators=(",", ":")))
            print("SPECINFO? :", sdr.specinfo)
        for f in (2412, 2442, 2472):
            sdr.tune(f)
            iq, us = sdr.capture(rate=16000000, bits=20)
            off, db = burst_spectrum(iq, 1024, 16000000)
            print("CAP20 %d MHz: n=%d cap_us=%d rms=%.4f peak=%.3f clip=%.2f%% "
                  "peak_hz=%.0f (%.1f dBFS)"
                  % (f, len(iq), us, float(np.sqrt(np.mean(np.abs(iq) ** 2))),
                     float(np.abs(iq).max()),
                     100 * float(np.mean((np.abs(iq.real) >= 511 / 512) | (np.abs(iq.imag) >= 511 / 512))),
                     f * 1e6 + off[int(np.argmax(db))], float(db.max())))
        sdr.release()
    finally:
        sdr.close()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Probe ESP-SDR firmware")
    ap.add_argument("--port", default=DEFAULT_PORT)
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    probe(ap.parse_args())
