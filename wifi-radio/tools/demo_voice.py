"""Live VOICE-mode demo: real 802.11 packets -> synthetic vowel babble.

1. Scans channels with the ESP32 to find the busiest and quietest 2.4 GHz
   channel right now (packet timing/length/RSSI only).
2. Tunes between quiet and busy every 4 s for 20 s in VOICE mode, playing the
   formant-synth babble live on the speakers and recording it to WAV.
3. Logs packet-rate stats (CSV), prints a table and saves a visual proof PNG
   (spectrogram, packet rate, loudness, syllable spectrum vs formant bands).

IMPORTANT: the sound is a synthetic vowel-like instrument driven by real
packets. It is NOT received, decoded or replayed human speech -- the ESP32 has
no FM receiver and no raw I/Q output.

Run:  python tools\\demo_voice.py
"""
import csv
import os
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "host"))
import numpy as np
import serial
import player as p

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "..", "captures")
WAV = os.path.join(OUT_DIR, "voice_babble_air.wav")
CSV = os.path.join(OUT_DIR, "voice_babble_stats.csv")
PNG = os.path.join(OUT_DIR, "voice_babble_proof.png")
PORT = "COM3"
BAUD = 921600
FS = p.AUDIO_SR
# Reference vowel formant ranges the synth uses (F1/F2/F3, first three formants).
FORMANT_BANDS = [(250, 800, "F1"), (800, 2400, "F2"), (2400, 3100, "F3")]


# --------------------------------------------------------------------- scan
def scan_channels(port, baud):
    ser = serial.Serial(port, baud, timeout=0.02)
    parser = p.FrameParser()

    def read_for(seconds):
        stats = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            data = ser.read(ser.in_waiting or 1)
            if data:
                for typ, _seq, pl in parser.feed(data):
                    if typ == p.TYPE_STATS:
                        st = p.parse_stats(pl)
                        if st:
                            stats.append(st)
        return stats

    alive = False
    t0 = time.monotonic()
    while not alive and time.monotonic() - t0 < 6:
        for typ, _seq, _pl in parser.feed(ser.read(ser.in_waiting or 1)):
            if typ == p.TYPE_AUDIO:
                alive = True
    if not alive:
        ser.close()
        raise SystemExit("ESP32 is not streaming on %s" % port)
    ser.write(b"VOL 80\nMODE RADIO\n")
    read_for(0.3)

    print("scanning all 13 channels on the real air ...", flush=True)
    res = {}
    for ch in range(1, 14):
        ser.write(("CH %d\n" % ch).encode())
        read_for(0.28)
        stats = read_for(0.45)
        if stats:
            res[ch] = sum(s["pps"] for s in stats) / len(stats)
    ser.write(b"CH 6\n")
    time.sleep(0.2)
    ser.close()
    return res


# ------------------------------------------------------------- analysis tools
def smooth_env_db(x, fs=FS, win_sec=0.05):
    win = int(win_sec * fs)
    n = len(x) // win
    if n == 0:
        return np.array([]), np.array([])
    r = np.sqrt(np.mean(x[: n * win].reshape(n, win) ** 2, axis=1) + 1e-12)
    return (np.arange(n) + 0.5) * win_sec, 20 * np.log10(r + 1e-6)


def syllable_slice(seg, a, b, fs=FS, win_sec=0.080, hop_sec=0.010):
    """Loudest win_sec window inside [a, b]: returns (rms, start_sec, samples)."""
    i0, i1 = int(a * fs), min(len(seg), int(b * fs))
    n = int(win_sec * fs)
    hop = int(hop_sec * fs)
    if i1 - i0 < n:
        return 0.0, None, None
    best, best_i = -1.0, None
    for i in range(i0, i1 - n + 1, hop):
        r = float(np.mean(seg[i:i + n] ** 2))
        if r > best:
            best, best_i = r, i
    return best ** 0.5, best_i / fs, seg[best_i:best_i + n]


def slice_envelope(x, fs=FS, smooth_hz=250.0):
    """Band-limited amplitude envelope of a short slice, in absolute FS units.

    Sums spectral energy over +-smooth_hz/2, so tonal partials and noise are
    both reported as band RMS -> directly comparable to dBFS.
    """
    if x is None or len(x) < 256:
        return None, None
    n = 1 << 15
    w = np.hanning(len(x))
    S = np.abs(np.fft.rfft(x * w, n)) / (w.sum() / 2.0)
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    k = max(1, int(round(smooth_hz / (fs / n))))
    k |= 1
    env = np.sqrt(np.convolve(S ** 2, np.ones(k), "same"))
    return freqs, 20 * np.log10(env + 1e-9)


def envelope_peaks(freqs, env_db, top=3, lo=200.0, hi=3300.0, min_sep=300.0):
    if freqs is None:
        return []
    mask = (freqs >= lo) & (freqs <= hi)
    idx = np.where(mask)[0]
    if len(idx) < 3:
        return []
    seg = env_db[idx]
    mx = float(seg.max())
    cand = []
    for j in range(1, len(idx) - 1):
        if seg[j] > seg[j - 1] and seg[j] > seg[j + 1] and seg[j] > mx - 30.0:
            cand.append((seg[j], float(freqs[idx[j]])))
    cand.sort(reverse=True)
    picked = []
    for _v, f in cand:
        if all(abs(f - g) > min_sep for g in picked):
            picked.append(f)
        if len(picked) >= top:
            break
    return sorted(picked)


# --------------------------------------------------------------------- main
def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    scan = scan_channels(PORT, BAUD)
    busy = max(scan, key=lambda c: scan[c])
    quiet = min(scan, key=lambda c: scan[c])
    scan_lines = [
        "channel : " + " ".join("%6d" % c for c in sorted(scan)),
        "pkt/s   : " + " ".join("%6.1f" % scan[c] for c in sorted(scan)),
        "busiest channel %d (%.1f pkt/s), quietest channel %d (%.1f pkt/s)"
        % (busy, scan[busy], quiet, scan[quiet]),
    ]
    print("\n".join(scan_lines) + "\n", flush=True)

    timeline = [(quiet, 4.0, "quiet"), (busy, 4.0, "busy"),
                (quiet, 4.0, "quiet"), (busy, 4.0, "busy"),
                (quiet, 4.0, "quiet")]
    total = sum(d for _, d, _ in timeline)

    args = p.parse_args([
        "--port", PORT, "--channel", str(quiet), "--volume", "80",
        "--voice", "--duration", str(total + 8.0), "--record", WAV,
    ])
    pl = p.RadioPlayer(args)
    pl.print_status = lambda st: None       # keep the demo output readable
    lock = threading.Lock()
    events = []          # (t_start, t_end, channel, kind) relative to scenario start
    stats_log = []       # (t, stats dict) relative to scenario start
    start_block = [0]

    def stats_poller():
        last = None
        while not pl.stop.is_set():
            st = pl.stats
            if st is not None and st is not last:
                last = st
                with lock:
                    stats_log.append((time.monotonic(), dict(st)))
            time.sleep(0.03)

    def scenario():
        while pl.audio_blocks < 2 and not pl.stop.is_set():
            time.sleep(0.05)
        time.sleep(0.35)
        with lock:
            start_block[0] = pl.audio_blocks
            t0 = time.monotonic()
        for ch, dur, kind in timeline:
            pl.set_channel(ch)
            with lock:
                events.append([time.monotonic(), None, ch, kind])
            print("  >>> CH %02d (%s) for %.0fs" % (ch, kind, dur), flush=True)
            time.sleep(dur)
            with lock:
                events[-1][1] = time.monotonic()
        pl.stop.set()
        return t0

    threading.Thread(target=stats_poller, daemon=True).start()
    holder = {}

    def run_scenario():
        holder["t0"] = scenario()

    threading.Thread(target=run_scenario, daemon=True).start()
    pl.run()

    t0 = holder.get("t0", time.monotonic())
    offset = start_block[0] * p.AUDIO_BLOCK
    with lock:
        ev = [(max(0.0, a - t0), (b if b else time.monotonic()) - t0, ch, kind)
              for a, b, ch, kind in events]
        slog = [(ts - t0, st) for ts, st in stats_log]

    # ------------------------------------------------------------ WAV load
    with wave.open(WAV, "rb") as w:
        sr = w.getframerate()
        raw = w.readframes(w.getnframes())
    allsamp = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    span = int(round(total * FS))
    seg = allsamp[offset:offset + span]
    print("\nWAV: %s  (%.2f s total, scenario span %.2f s from %.2f s)"
          % (os.path.abspath(WAV), len(allsamp) / sr, len(seg) / sr, offset / FS))

    # ------------------------------------------------------- stats CSV
    with open(CSV, "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["t_sec", "channel", "mode", "pps", "rssi_avg", "rssi_max", "voices"])
        for ts, st in slog:
            wr.writerow(["%.3f" % ts, st["channel"], st["mode"], st["pps"],
                         st["rssi_avg"], st["rssi_max"], st["voices"]])

    # --------------------------------------------------- segment analysis
    print("\nscenario analysis (real air packets -> VOICE mode):")
    print("kind   ch  seconds    pkt/s   RSSI  RMS dBFS   peak   formant peaks of loudest syllable (Hz)")
    for a, b, ch, kind in ev:
        i0, i1 = int(a * FS), min(len(seg), int(b * FS))
        s = seg[i0:i1]
        if len(s) == 0:
            continue
        rms = float(np.sqrt(np.mean(s ** 2) + 1e-12))
        peak = float(np.max(np.abs(s)))
        ps = [st["pps"] for ts, st in slog if a <= ts <= b]
        rs = [st["rssi_avg"] for ts, st in slog if a <= ts <= b and st["pps"] > 0]
        pps = sum(ps) / len(ps) if ps else 0.0
        rssi = sum(rs) / len(rs) if rs else 0
        srms, _st, slc = syllable_slice(seg, a, b)
        pk = []
        if slc is not None and srms >= 0.012:      # above the noise floor
            fr, env = slice_envelope(slc)
            pk = envelope_peaks(fr, env)
        pk_txt = " ".join("%.0f" % f for f in pk) if (pk and srms >= 0.012) else "(noise floor / silence)"
        print("%-5s %3d  %4.1f-%-4.1f %6.1f  %4.0f  %7.1f  %6.4f   %s"
              % (kind, ch, a, b, pps, rssi, 20 * np.log10(rms + 1e-6), peak, pk_txt))

    # ------------------------------------------- pick loudest busy syllable
    best = (-1.0, None, None)
    for a, b, ch, kind in ev:
        if kind != "busy":
            continue
        r, st, slc = syllable_slice(seg, a, b)
        if slc is not None and r > best[0]:
            best = (r, st, slc)
    busy_rms, busy_t, busy_slice = best
    if busy_slice is None:
        busy_rms, busy_t, busy_slice = syllable_slice(seg, 0.0, len(seg) / FS)
    if busy_slice is not None and busy_rms < 0.012:
        busy_slice = None
        busy_rms = 0.0
    busy_freqs, busy_env = slice_envelope(busy_slice)
    busy_peaks = envelope_peaks(busy_freqs, busy_env)

    # Idle quiet-channel baseline: only 80 ms slices with no audible babble
    # (RMS < -42 dBFS), i.e. real noise floor without stray packets.
    qn = 0
    qw = np.hanning(int(0.080 * FS))
    nfft = 1 << 15
    qacc = None
    qfreqs = None
    for a, b, ch, kind in ev:
        if kind != "quiet":
            continue
        s = seg[int(a * FS):min(len(seg), int(b * FS))]
        for i in range(0, len(s) - len(qw) + 1, len(qw) // 2):
            sl = s[i:i + len(qw)]
            if float(np.sqrt(np.mean(sl ** 2))) >= 0.008:
                continue
            X = np.abs(np.fft.rfft(sl * qw, nfft)) / (qw.sum() / 2.0)
            qacc = X ** 2 if qacc is None else qacc + X ** 2
            qfreqs = np.fft.rfftfreq(nfft, 1.0 / FS)
            qn += 1
    quiet_env = None
    if qacc is not None and qn:
        k = max(1, int(round(250.0 / (FS / nfft)))) | 1
        quiet_env = 10 * np.log10(np.convolve(qacc / qn, np.ones(k), "same") + 1e-18)

    # ------------------------------------------------------------- plot
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    times = np.arange(len(seg)) / FS
    nfft_s, hop = 1024, 128
    if len(seg) >= nfft_s:
        nfr = 1 + (len(seg) - nfft_s) // hop
        idx = np.arange(nfft_s)[None, :] + hop * np.arange(nfr)[:, None]
        S = np.abs(np.fft.rfft(seg[idx] * np.hanning(nfft_s), axis=1)) / (nfft_s / 4.0)
        db = 20 * np.log10(S + 1e-6)
        tfr = (np.arange(nfr) * hop + nfft_s / 2) / FS
        ffr = np.fft.rfftfreq(nfft_s, 1.0 / FS)
        fmask = ffr <= 4000
        vmax = float(np.percentile(db[:, fmask], 99.7))
        vmin = vmax - 52.0
    else:
        db = np.zeros((1, 2)); tfr = np.zeros(1); ffr = np.zeros(2)
        fmask = np.array([True, False]); vmax, vmin = 0.0, -1.0

    fig, axes = plt.subplots(2, 2, figsize=(14.5, 9.0), facecolor="#0f1117")
    for ax in axes.flat:
        ax.set_facecolor("#151823")
        ax.tick_params(colors="#cfd3dc", labelsize=9)
        for sp in ax.spines.values():
            sp.set_color("#3a3f4f")
        ax.grid(color="#2a2f3d", alpha=0.6, linewidth=0.6)
    fig.suptitle("ESP32 VOICE mode on real 2.4 GHz Wi-Fi traffic  -  synthetic vowel babble driven by packets, NOT received speech",
                 color="#f2f4f8", fontsize=12, y=0.985)

    def shade(ax, labels=False):
        for a, b, ch, kind in ev:
            col = "#f97316" if kind == "busy" else "#3b82f6"
            ax.axvspan(a, b, color=col, alpha=0.075)
            ax.axvline(b, color="#4b5265", lw=0.7, ls=":")
            if labels:
                ax.text((a + b) / 2, 0.955, "CH %d %s" % (ch, kind), ha="center", va="top",
                        transform=ax.get_xaxis_transform(), color="#ffffff", fontsize=8.5,
                        bbox=dict(facecolor="#000000", alpha=0.35, edgecolor="none", pad=1.5))

    # (a) spectrogram
    ax = axes[0, 0]
    im = ax.pcolormesh(tfr, ffr[fmask] / 1000.0, db[:, fmask].T, shading="auto",
                       cmap="magma", vmin=vmin, vmax=vmax, zorder=1)
    shade(ax, labels=True)
    ax.set_title("(a) Spectrogram of the recorded audio (64 ms window)",
                 color="#f2f4f8", fontsize=10, loc="left")
    ax.set_ylabel("frequency (kHz)", color="#cfd3dc")
    ax.set_xlim(0, times[-1] if len(times) else 1)
    ax.set_ylim(0, 4)
    cb = fig.colorbar(im, ax=ax, pad=0.01, fraction=0.035)
    cb.set_label("dB (relative to max)", color="#cfd3dc")
    cb.ax.tick_params(colors="#cfd3dc", labelsize=8)

    # (b) packet rate
    ax = axes[0, 1]
    shade(ax, labels=True)
    st_t = [max(0.0, ts) for ts, st in slog]
    st_p = [st["pps"] for ts, st in slog]
    if st_t:
        ax.step(st_t, st_p, where="post", color="#22d3ee", lw=1.8)
        ax.fill_between(st_t, st_p, step="post", color="#22d3ee", alpha=0.15)
    ax.set_title("(b) Real 802.11 packet rate measured by the ESP32 (packets/s)",
                 color="#f2f4f8", fontsize=10, loc="left")
    ax.set_ylabel("packets / second", color="#cfd3dc")
    ax.set_xlim(0, total)
    ax.set_ylim(0, (max(st_p) if st_p else 10) * 1.22 + 2)

    # (c) loudness
    ax = axes[1, 0]
    shade(ax)
    et, edb = smooth_env_db(seg)
    if len(et):
        ax.plot(et, edb, color="#fb7185", lw=1.8, label="loudness (RMS, 50 ms windows)")
        ax.fill_between(et, edb, -90, color="#fb7185", alpha=0.10)
    ax.axhline(-40, color="#9ca3af", lw=0.8, ls="--")
    ax.text(0.3, -39.2, "babble level threshold", ha="left", va="bottom", color="#9ca3af", fontsize=8)
    ax.set_title("(c) Loudness of the audio played to the speakers",
                 color="#f2f4f8", fontsize=10, loc="left")
    ax.set_xlabel("seconds (start of quiet/busy test pattern)", color="#cfd3dc")
    ax.set_ylabel("dBFS", color="#cfd3dc")
    ax.set_xlim(0, total)
    ax.set_ylim(-72, -6)
    ax.legend(facecolor="#151823", edgecolor="#3a3f4f", labelcolor="#cfd3dc", fontsize=8.5, loc="lower right")

    # (d) spectral envelope of the loudest busy syllable
    ax = axes[1, 1]
    if busy_env is not None:
        fm = busy_freqs <= 3500
        ax.plot(busy_freqs[fm], busy_env[fm], color="#fb923c", lw=1.9,
                label="busy channel: loudest syllable (80 ms, at t=%.2fs)" % busy_t)
    top_db = -6.0
    if quiet_env is not None:
        fmq = qfreqs <= 3500
        ax.plot(qfreqs[fmq], quiet_env[fmq], color="#60a5fa", lw=1.5, ls="--",
                label="quiet channel: idle slices only (%d x 80 ms, no packets)" % qn)
    if busy_env is not None:
        top_db = max(top_db, float(np.max(busy_env[busy_freqs <= 3500])) + 5.0)
    for lo_f, hi_f, name in FORMANT_BANDS:
        ax.axvspan(lo_f, hi_f, color="#34d399", alpha=0.06)
        ax.text((lo_f + hi_f) / 2, 0.955, name, ha="center", va="top",
                transform=ax.get_xaxis_transform(), color="#6ee7b7", fontsize=9, fontweight="bold")
    if busy_peaks and busy_env is not None:
        ypk = [float(np.interp(f, busy_freqs, busy_env)) for f in busy_peaks]
        ax.plot(busy_peaks, ypk, "o", ms=5, color="#fde047", mec="#000000", mew=0.6, zorder=5)
        for f, y in zip(busy_peaks, ypk):
            ax.annotate("%.0f Hz" % f, (f, y), textcoords="offset points", xytext=(0, 6),
                        ha="center", color="#fde047", fontsize=8.5)
    ax.set_title("(d) Busy syllable spectrum vs. idle noise floor; yellow = measured formant peaks",
                 color="#f2f4f8", fontsize=10, loc="left")
    ax.set_xlabel("frequency (Hz)", color="#cfd3dc")
    ax.set_ylabel("band level (dBFS, 250 Hz bands)", color="#cfd3dc")
    ax.set_xlim(0, 3500)
    ax.set_ylim(-82, top_db)
    ax.legend(facecolor="#151823", edgecolor="#3a3f4f", labelcolor="#cfd3dc", fontsize=8, loc="lower right")

    fig.tight_layout(rect=(0, 0.01, 1, 0.95))
    fig.savefig(PNG, dpi=130)

    print("\n--- scan at start of demo ---")
    print("\n".join(scan_lines))
    print("\nloudest busy syllable at t=%.2fs, measured formant peaks: %s Hz"
          % (busy_t if busy_t is not None else -1, " ".join("%.0f" % f for f in busy_peaks) or "none"))
    print("visual proof saved: %s" % os.path.abspath(PNG))
    print("stats CSV saved   : %s" % os.path.abspath(CSV))
    print("WAV saved         : %s" % os.path.abspath(WAV))
    print("reminder: the babble is synthetic formant synthesis driven by packet "
          "timing/length/RSSI; it is NOT captured human speech.")


if __name__ == "__main__":
    main()
