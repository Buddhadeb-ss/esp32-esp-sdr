"""Search 1.85-2.75 GHz for non-Wi-Fi / continuous carriers that could carry
analog voice, using the original ESP32 + ESP-SDR on-chip FFT (SPEC).

Two passes, both at 16 MS/s, 2048 bins (7.8125 kHz resolution), BANDWIDTH 16:
  coarse: 1850..2750 MHz in 10 MHz steps, 250 ms mean and max-hold
  fine  : 2388..2496 MHz in 2 MHz steps,  250 ms mean and max-hold
For every LO we keep: frame-median spectrum (rejects bursts), frame-mean
spectrum, max-hold, and per-bin duty (fraction of frames > baseline + 8 dB).
Nothing is demodulated or stored as audio here; this is a receive-only survey.
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from espsdr import EspSdr, spec_freqs, DEFAULT_PORT, DEFAULT_BAUD

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "captures")
RATE, NFFT, MS, BW = 16000000, 2048, 250, 16
COARSE = list(range(1850, 2751, 10))
FINE = list(range(2388, 2497, 2))
TOL_DC = 3.0e5


def combine(frames):
    stack = np.stack([f["db"] for f in frames]).astype(np.float64)
    lin = 10.0 ** (stack / 10.0)
    w = np.array([max(1, f["ffts"]) for f in frames], dtype=np.float64)
    mean = 10 * np.log10((lin * w[:, None]).sum(0) / w.sum())
    med = np.median(stack, axis=0)
    mx = stack.max(axis=0)
    return stack, mean, med, mx


def run_scan(sdr, los, tag):
    n = len(los)
    out = {k: np.zeros((n, NFFT), np.float32) for k in ("mean", "median", "max", "duty")}
    stats = []
    f0 = None
    for i, f in enumerate(los):
        for attempt in range(2):
            try:
                sdr.tune(f)
                r = sdr.spec(MS, rate=RATE, n=NFFT, det="mean", upf=8)
                break
            except Exception as e:
                print("  retry %d MHz: %s" % (f, e), flush=True)
                sdr.synchronize()
                r = None
        if r is None:
            stats.append({"lo": f, "ok": False})
            for k in ("mean", "median", "max", "duty"):
                out[k][i] = np.nan
            continue
        stack, mean, med, mx = combine(r["frames"])
        fr = spec_freqs(NFFT, RATE, f)
        if f0 is None:
            f0 = fr
        dc = np.abs(fr - f * 1e6) <= TOL_DC
        valid = ~dc
        # baseline: quietest half of the bins of this LO; duty counts frames
        # that rise >= 8 dB above that baseline.
        base = float(np.percentile(med[valid], 25))
        duty = (stack[:, valid] > base + 8.0).mean(axis=0)
        out["mean"][i], out["median"][i], out["max"][i] = mean, med, mx
        out["duty"][i, valid] = duty
        out["duty"][i, dc] = np.nan
        st = {"lo": f, "ok": True, "base": base,
              "med_p25": float(np.percentile(med[valid], 25)),
              "med_p50": float(np.median(med[valid])),
              "med_p90": float(np.percentile(med[valid], 90)),
              "med_p99": float(np.percentile(med[valid], 99)),
              "med_max": float(med[valid].max()),
              "mx_p90": float(np.percentile(mx[valid], 90)),
              "mx_max": float(mx[valid].max()),
              "med_peak_mhz": float(fr[valid][int(np.argmax(med[valid]))] / 1e6),
              "mx_peak_mhz": float(fr[valid][int(np.argmax(mx[valid]))] / 1e6),
              "ffts": int(r["report"]["ffts"]), "frames": len(r["frames"]),
              "crc_errors": int(r["crc_errors"]), "drops": int(r["report"]["drops"])}
        stats.append(st)
        if i % 10 == 0 or i == n - 1:
            print("%s %3d/%d  LO %5d  med p50 %5.1f p90 %5.1f p99 %5.1f  mxmax %5.1f  ffts %d"
                  % (tag, i + 1, n, f, st["med_p50"], st["med_p90"], st["med_p99"],
                     st["mx_max"], st["ffts"]), flush=True)
    return out, np.array(stats, dtype=object), f0


def main():
    os.makedirs(OUT, exist_ok=True)
    sdr = EspSdr(DEFAULT_PORT, DEFAULT_BAUD).connect()
    print("INFO:", sdr.identity, "|", sdr.command("TRANSPORT?"), "|", sdr.command("LPF?"))
    sdr.set_bandwidth(BW)
    t0 = time.time()
    coarse, cstats, _ = run_scan(sdr, COARSE, "coarse")
    fine, fstats, fine_f = run_scan(sdr, FINE, "fine  ")
    sdr.release()
    sdr.close()
    np.savez_compressed(os.path.join(OUT, "voice_search.npz"),
                        rate=RATE, nfft=NFFT, ms=MS, bw=BW,
                        coarse_lo=np.array(COARSE), coarse_mean=coarse["mean"],
                        coarse_median=coarse["median"], coarse_max=coarse["max"],
                        coarse_duty=coarse["duty"], fine_lo=np.array(FINE),
                        fine_mean=fine["mean"], fine_median=fine["median"],
                        fine_max=fine["max"], fine_duty=fine["duty"], fine_freqs=fine_f)
    with open(os.path.join(OUT, "voice_search.json"), "w") as fh:
        json.dump({"info": sdr.identity, "rate": RATE, "nfft": NFFT, "ms": MS, "bw": BW,
                   "coarse": [dict(s, med_p25=float(s.get("med_p25", "nan")))
                              if s.get("ok") else s for s in cstats],
                   "fine": fstats.tolist(), "elapsed_s": round(time.time() - t0, 1)}, fh,
                  indent=1, default=float)
    print("saved in %.1f s" % (time.time() - t0))


if __name__ == "__main__":
    main()
