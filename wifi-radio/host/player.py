#!/usr/bin/env python3
"""Wi-Fi Activity Radio -- host player (pyserial + sounddevice).

Reads framed 16 kHz / 16-bit mono PCM audio and activity statistics from an
ESP32 over a serial port and plays the audio on the default output device.

Firmware frame format (little endian):
    0xA5 0x5A | type u8 | len u16 | seq u16 | payload[len] | crc16 u16
    type 1 = audio: 320 int16 samples (20 ms @ 16 kHz)
    type 2 = stats: <BBHhhHHBB
Modes (stats mode byte): 0 = RADIO clicks, 1 = TONE, 2 = VOICE babble.
Any bytes that are not part of a valid frame (boot log text, garbage after
reset, etc.) are skipped by the resynchronising parser and never reach the
audio device.

Controls (interactive run):
    + / -    volume up / down (5 % steps)
    . / ,    next / previous Wi-Fi channel (1..13)
    a        toggle auto-hop (scan channels every 3 s)
    t        toggle 440 Hz test tone
    v        toggle VOICE mode (formant-synth vowel babble, synthetic)
    q        quit

Examples:
    python player.py --port COM3                 # radio with audio + keys
    python player.py --port COM3 --no-audio      # print numbers only
    python player.py --port COM3 --tone          # start in test-tone mode
    python player.py --port COM3 --voice         # voice-babble mode
    python player.py --port COM3 --channel 1 --volume 80 --hop
"""

import argparse
import os
import queue
import struct
import sys
import threading
import time
import wave

import serial

try:
    import sounddevice as sd
except Exception as _exc:  # allow --no-audio use without sounddevice
    sd = None
    _SD_IMPORT_ERROR = _exc
else:
    _SD_IMPORT_ERROR = None

MAGIC = b"\xA5\x5A"
TYPE_AUDIO = 1
TYPE_STATS = 2
AUDIO_SR = 16000
AUDIO_BLOCK = 320
AUDIO_BYTES = AUDIO_BLOCK * 2
HEADER_LEN = 7  # magic(2) + type(1) + len(2) + seq(2)
CRC_LEN = 2
MAX_PAYLOAD = 2048
STATS_FMT = "<BBHhhHHBB"
STATS_LEN = struct.calcsize(STATS_FMT)
MAX_CHANNEL = 13


def crc16_ccitt(data):
    """CRC16-CCITT, poly 0x1021, init 0xFFFF (matches firmware)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def parse_stats(payload):
    if len(payload) != STATS_LEN:
        return None
    ch, mode, pps, rssi_avg, rssi_max, voices, drops, vol, _ = struct.unpack(
        STATS_FMT, payload
    )
    return {
        "channel": ch,
        "mode": mode,
        "pps": pps,
        "rssi_avg": rssi_avg,
        "rssi_max": rssi_max,
        "voices": voices,
        "drops": drops,
        "volume": vol,
    }


MODE_NAMES = {0: "RADIO", 1: "TONE ", 2: "VOICE"}


def format_stats(st):
    if st["pps"] == 0:
        rssi = "  -- /   --"
    else:
        rssi = f"{st['rssi_avg']:4d} / {st['rssi_max']:4d}"
    mode = MODE_NAMES.get(st["mode"], f"M{st['mode']}")
    return (
        f"CH {st['channel']:02d} | {st['pps']:5d} pkt/s | "
        f"RSSI avg/max {rssi} dBm | voices {st['voices']:2d} | "
        f"vol {st['volume']:3d} | drops {st['drops']:3d} | {mode}"
    )


class FrameParser:
    """Resynchronising frame parser; discards non-frame/debug bytes."""

    def __init__(self):
        self.buf = bytearray()
        self.bad_crc = 0
        self.skipped_bytes = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                # keep a trailing 0xA5, it may be the start of a header
                keep = 1 if self.buf.endswith(MAGIC[:1]) else 0
                drop = len(self.buf) - keep
                if drop > 0:
                    self.skipped_bytes += drop
                    del self.buf[:drop]
                break
            if i > 0:
                self.skipped_bytes += i
                del self.buf[:i]
            if len(self.buf) < HEADER_LEN:
                break
            typ = self.buf[2]
            ln = self.buf[3] | (self.buf[4] << 8)
            seq = self.buf[5] | (self.buf[6] << 8)
            if typ not in (TYPE_AUDIO, TYPE_STATS) or ln == 0 or ln > MAX_PAYLOAD:
                del self.buf[:1]
                self.skipped_bytes += 1
                continue
            total = HEADER_LEN + ln + CRC_LEN
            if len(self.buf) < total:
                break
            got = self.buf[HEADER_LEN + ln] | (self.buf[HEADER_LEN + ln + 1] << 8)
            want = crc16_ccitt(self.buf[2:HEADER_LEN + ln])
            if got != want:
                del self.buf[:1]
                self.bad_crc += 1
                continue
            payload = bytes(self.buf[HEADER_LEN:HEADER_LEN + ln])
            del self.buf[:total]
            out.append((typ, seq, payload))
        return out


class RadioPlayer:
    def __init__(self, args):
        self.args = args
        self.volume = max(0, min(100, args.volume))
        self.channel = max(1, min(MAX_CHANNEL, args.channel))
        self.tone = bool(args.tone)
        self.voice = bool(getattr(args, "voice", False)) and not self.tone
        self.hop = bool(args.hop)
        self.stop = threading.Event()
        self.audio_q = queue.Queue(maxsize=20)
        self.parser = FrameParser()
        self.stats = None
        self.stats_new = False
        self.audio_blocks = 0
        self.dropped_blocks = 0
        self.seq_errors = 0
        self.last_seq = None
        self.output_is_tty = sys.stdout.isatty()
        self.status_on_line = False
        self.last_hop = time.monotonic()
        self.ser = serial.Serial(args.port, args.baud, timeout=0.02)
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass
        # Opening the port can briefly glitch DTR/RTS and reset the board, so
        # the initial commands are sent only after the first audio frame has
        # been received (see _reader_worker).
        self._init_pending = True
        self.wav = None
        if args.record:
            self.wav = wave.open(args.record, "wb")
            self.wav.setnchannels(1)
            self.wav.setsampwidth(2)
            self.wav.setframerate(AUDIO_SR)
        self.reader = threading.Thread(target=self._reader_worker, daemon=True)
        self.audio = None
        if not args.no_audio:
            self.audio = threading.Thread(target=self._audio_worker, daemon=True)

    # ------------------------------------------------------------- serial out
    def send_cmd(self, text):
        try:
            self.ser.write((text + "\n").encode("ascii"))
        except Exception as exc:
            print(f"\n[serial write error] {exc}")

    def _mode_cmd(self):
        if self.tone:
            return "MODE TONE"
        if self.voice:
            return "MODE VOICE"
        return "MODE RADIO"

    def _mode_label(self):
        return self._mode_cmd().split()[1]

    def _send_initial(self):
        self.send_cmd(f"CH {self.channel}")
        self.send_cmd(f"VOL {self.volume}")
        self.send_cmd(self._mode_cmd())

    # ------------------------------------------------------------ serial in
    def _reader_worker(self):
        while not self.stop.is_set():
            try:
                n = self.ser.in_waiting
                data = self.ser.read(n if n else 1)
            except Exception as exc:
                if not self.stop.is_set():
                    print(f"\n[serial read error] {exc}")
                self.stop.set()
                return
            if not data:
                continue
            for typ, seq, payload in self.parser.feed(data):
                if typ == TYPE_AUDIO:
                    if len(payload) != AUDIO_BYTES:
                        continue
                    self.audio_blocks += 1
                    if self.last_seq is not None and seq != ((self.last_seq + 1) & 0xFFFF):
                        self.seq_errors += 1
                    self.last_seq = seq
                    if self.wav is not None:
                        self.wav.writeframes(payload)
                    if not self.args.no_audio:
                        self._push_audio(payload)
                elif typ == TYPE_STATS:
                    st = parse_stats(payload)
                    if st is not None:
                        self.stats = st
                        self.stats_new = True
            if self._init_pending and self.audio_blocks > 0:
                self._init_pending = False
                self._send_initial()

    def _push_audio(self, payload):
        try:
            self.audio_q.put_nowait(payload)
        except queue.Full:
            # keep latency low: drop the oldest queued block, not the newest
            try:
                self.audio_q.get_nowait()
                self.dropped_blocks += 1
            except queue.Empty:
                pass
            try:
                self.audio_q.put_nowait(payload)
            except queue.Full:
                pass

    # -------------------------------------------------------------- audio out
    def _audio_worker(self):
        if sd is None:
            print(f"\n[sounddevice unavailable] {_SD_IMPORT_ERROR}")
            self.stop.set()
            return
        try:
            stream = sd.RawOutputStream(
                samplerate=AUDIO_SR,
                channels=1,
                dtype="int16",
                blocksize=AUDIO_BLOCK,
                latency="low",
                device=self.args.device,
            )
            stream.start()
        except Exception as exc:
            print(f"\n[sounddevice open error] {exc}")
            print("Try: python player.py --list-devices   (then --device N)")
            self.stop.set()
            return
        silence = b"\x00\x00" * AUDIO_BLOCK
        try:
            while not self.stop.is_set():
                try:
                    data = self.audio_q.get(timeout=0.30)
                except queue.Empty:
                    data = silence
                stream.write(data)
        except Exception as exc:
            if not self.stop.is_set():
                print(f"\n[audio write error] {exc}")
            self.stop.set()
        finally:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    # ---------------------------------------------------------------- controls
    def set_volume(self, v):
        self.volume = max(0, min(100, v))
        self.send_cmd(f"VOL {self.volume}")
        self.info(f"volume {self.volume}%")

    def set_channel(self, ch):
        self.channel = ((ch - 1) % MAX_CHANNEL) + 1
        self.send_cmd(f"CH {self.channel}")
        self.info(f"channel {self.channel}")

    def handle_key(self, ch):
        if ch in ("+", "="):
            self.set_volume(self.volume + 5)
        elif ch in ("-", "_"):
            self.set_volume(self.volume - 5)
        elif ch in (".", "]"):
            self.set_channel(self.channel + 1)
        elif ch in (",", "["):
            self.set_channel(self.channel - 1)
        elif ch in ("a", "A"):
            self.hop = not self.hop
            self.last_hop = time.monotonic()
            self.info("auto-hop " + ("on" if self.hop else "off"))
        elif ch in ("t", "T"):
            self.tone = not self.tone
            if self.tone:
                self.voice = False
            self.send_cmd(self._mode_cmd())
            self.info("mode " + self._mode_label())
        elif ch in ("v", "V"):
            self.voice = not self.voice
            if self.voice:
                self.tone = False
            self.send_cmd(self._mode_cmd())
            self.info("mode " + self._mode_label())
        elif ch in ("q", "Q", "\x03", "\x1b"):
            self.stop.set()

    def _read_key(self):
        if not self.output_is_tty:
            return None
        if os.name == "nt":
            import msvcrt
            if not msvcrt.kbhit():
                return None
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                msvcrt.getwch()  # discard extended key code
                return None
            return ch
        import select
        if select.select([sys.stdin], [], [], 0)[0]:
            return sys.stdin.read(1)
        return None

    # ---------------------------------------------------------------- output
    def info(self, text):
        if self.status_on_line:
            sys.stdout.write("\n")
            self.status_on_line = False
        sys.stdout.write(f"[{text}]\n")
        sys.stdout.flush()

    def print_status(self, st):
        line = format_stats(st)
        if self.args.no_audio:
            sys.stdout.write(line + "\n")
        elif self.output_is_tty:
            sys.stdout.write("\r" + line + "   ")
            self.status_on_line = True
        else:
            sys.stdout.write(line + "\n")
        sys.stdout.flush()

    # ------------------------------------------------------------------ main
    def run(self):
        if self.audio is not None:
            self.audio.start()
        self.reader.start()

        self.info(
            f"listening on {self.args.port} @ {self.args.baud} baud | "
            f"ch {self.channel} | vol {self.volume}% | {self._mode_label().lower()} | "
            f"{'numbers only' if self.args.no_audio else 'audio on'}"
        )
        if not self.args.no_audio and self.output_is_tty:
            self.info("keys: +/- volume, ,/. channel, a auto-hop, t tone, v voice, q quit")

        start = time.monotonic()
        try:
            while not self.stop.is_set():
                if self.output_is_tty:
                    ch = self._read_key()
                    if ch is not None:
                        self.handle_key(ch)
                if self.hop and (time.monotonic() - self.last_hop) >= 3.0:
                    self.last_hop = time.monotonic()
                    self.set_channel(self.channel + 1)
                if self.stats_new:
                    self.stats_new = False
                    self.print_status(self.stats)
                if self.args.duration and (time.monotonic() - start) >= self.args.duration:
                    self.stop.set()
                time.sleep(0.03)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop.set()
            if self.status_on_line:
                sys.stdout.write("\n")
                self.status_on_line = False
            try:
                self.ser.close()
            except Exception:
                pass
            if self.reader.is_alive():
                self.reader.join(timeout=1.0)
            if self.wav is not None:
                try:
                    self.wav.close()
                except Exception:
                    pass
            if self.audio is not None:
                self.audio.join(timeout=1.0)
            if self.args.record:
                self.info(f"recorded WAV: {self.args.record}")
            self.info(
                f"done: audio blocks {self.audio_blocks}, block drops {self.dropped_blocks}, "
                f"seq errors {self.seq_errors}, bad crc {self.parser.bad_crc}, "
                f"skipped non-frame bytes {self.parser.skipped_bytes}"
            )


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Wi-Fi Activity Radio host player")
    p.add_argument("--port", default="COM3", help="serial port (default COM3)")
    p.add_argument("--baud", type=int, default=921600, help="baud rate (default 921600)")
    p.add_argument("--channel", type=int, default=6, help="Wi-Fi channel 1..13 (default 6)")
    p.add_argument("--volume", type=int, default=70, help="initial volume 0..100 (default 70)")
    p.add_argument("--tone", action="store_true", help="start in 440 Hz test-tone mode")
    p.add_argument("--voice", action="store_true",
                   help="start in VOICE mode (synthetic formant vowel babble driven by packets)")
    p.add_argument("--hop", action="store_true", help="start with auto-hop enabled")
    p.add_argument("--no-audio", action="store_true", help="print activity numbers only (Stage 2)")
    p.add_argument("--device", type=int, default=None, help="sounddevice output device index")
    p.add_argument("--duration", type=float, default=0.0, help="run for N seconds then exit (0 = forever)")
    p.add_argument("--record", default=None, help="save the received 16 kHz PCM stream to a WAV file")
    p.add_argument("--list-devices", action="store_true", help="list audio devices and exit")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.list_devices:
        if sd is None:
            print(f"sounddevice unavailable: {_SD_IMPORT_ERROR}")
            return 1
        print(sd.query_devices())
        return 0
    if sd is None and not args.no_audio:
        print(f"[error] sounddevice unavailable: {_SD_IMPORT_ERROR}")
        return 1
    try:
        player = RadioPlayer(args)
    except serial.SerialException as exc:
        print(f"[serial open error] {exc}")
        return 1
    except KeyboardInterrupt:
        return 0
    try:
        player.run()
    except KeyboardInterrupt:
        player.stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
