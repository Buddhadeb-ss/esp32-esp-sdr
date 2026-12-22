"""Wide LO survey of the original ESP32 running ESP-SDR.

Steps the local oscillator from 100 MHz to 6000 MHz and, at every step, runs
the firmware's on-chip snapshot-FFT loop (SPEC) for 300 ms in max-hold mode
at 16 MS/s with 1024 bins (15.6 kHz resolution) and analog bandwidth 16 MHz.
Saves the combined spectrum per LO plus simple statistics so the usable
reception range can be drawn and compared with the vendor's measured table.
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from espsdr import EspSdr, combine_frames, spec_freqs, DEFAULT_PORT, DEFAULT_BAUD

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "captures")
RATE = 16000000
NFFT = 1024
MS = 300
BW = 16

LOW = [100, 200, 300, 433, 470, 600, 868, 915, 1090, 1200, 1300, 1400, 1500, 1575,
       1700, 1750, 1800, 1830]
MAIN = list(range(1850, 2761, 10))
HIGH = [2800, 2850, 2900, 2950, 3000, 3100, 3200, 3400, 3600, 3800, 4000, 4400, 4800,
        5000, 5150, 5225, 5300, 5400, 5500, 5600, 5700, 5775, 5825, 5900, 6000]


def main():
    os.makedirs(OUT, exist_ok=True)
    points = sorted(set(LOW + MAIN + HIGH))
    sdr = EspSdr(DEFAULT_PORT, DEFAULT_BAUD).connect()
    print("INFO:", sdr.identity, "| transport:", sdr.command("TRANSPORT?"))
    sdr.set_bandwidth(BW)
    rows, specs = [], []
    t_start = time.time()
    for i, f in enumerate(points):
        rec = {"lo": f}
        for attempt in range(2):
            try:
                sdr.tune(f)
                r = sdr.spec(MS, rate=RATE, n=NFFT, det="max", upf=8)
                break
            except Exception as e:  # retry once after resync
                rec["retry_%d" % attempt] = str(e)
                sdr.synchronize()
                r = None
        if r is None:
            rec["ok"] = False
            rows.append(rec)
            specs.append(np.full(NFFT, np.nan, dtype=np.float32))
            print("%5d MHz  FAILED %s" % (f, rec))
            continue
        c = combine_frames(r["frames"], "max")
        fr = spec_freqs(NFFT, RATE, f)
        m = np.abs(fr - f * 1e6) > 2.0e5          # mask zero-IF DC leak (+-10 bins)
        cc = c[m]
        pk = int(np.argmax(np.where(m, c, -1e9)))
        rec.update({
            "ok": True,
            "p25": float(np.percentile(cc, 25)), "med": float(np.median(cc)),
            "p90": float(np.percentile(cc, 90)), "p99": float(np.percentile(cc, 99)),
            "max": float(c[pk]), "peak_mhz": float(fr[pk] / 1e6),
            "ffts": int(r["report"]["ffts"]), "frames": len(r["frames"]),
            "seed_frames": int(r["report"]["frames"]), "crc_errors": int(r["crc_errors"]),
            "drops": int(r["report"]["drops"]),
        })
        rows.append(rec)
        specs.append(c)
        print("%5d MHz  p25 %5.1f  med %5.1f  p90 %5.1f  p99 %5.1f  max %5.1f @ %+7.3f MHz  "
              "ffts %3d  (%.0f s elapsed)"
              % (f, rec["p25"], rec["med"], rec["p90"], rec["p99"], rec["max"],
                 rec["peak_mhz"] - f, rec["ffts"], time.time() - t_start), flush=True)
    sdr.release()
    sdr.close()

    ok = [r for r in rows if r.get("ok")]
    np.savez_compressed(
        os.path.join(OUT, "survey.npz"),
        los=np.array([r["lo"] for r in ok], dtype=np.int32),
        specs=np.stack([s for s, r in zip(specs, rows) if r.get("ok")]).astype(np.float32),
        p25=np.array([r["p25"] for r in ok]), med=np.array([r["med"] for r in ok]),
        p90=np.array([r["p90"] for r in ok]), p99=np.array([r["p99"] for r in ok]),
        mx=np.array([r["max"] for r in ok]),
        peak_mhz=np.array([r["peak_mhz"] for r in ok]),
        ffts=np.array([r["ffts"] for r in ok]),
    )
    meta = {"rate": RATE, "nfft": NFFT, "ms": MS, "bw_mhz": BW,
            "identity": sdr.identity, "points": rows,
            "elapsed_s": round(time.time() - t_start, 1)}
    with open(os.path.join(OUT, "survey.json"), "w") as fh:
        json.dump(meta, fh, indent=1)
    print("saved %d points in %.1f s" % (len(ok), time.time() - t_start))


if __name__ == "__main__":
    main()
