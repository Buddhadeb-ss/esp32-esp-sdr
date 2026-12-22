"""Whole-ISM-band snapshots with the original ESP32 + ESP-SDR.

LO 2442 MHz, 80 MS/s, 10-bit I/Q, 16,380 samples = 204.75 us per burst.
BANDWIDTH 0 selects the widest analog filter so the full 80 MHz first zone is
visible in one snapshot.  Only power spectra are stored downstream.
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from espsdr import EspSdr, burst_spectrum, DEFAULT_PORT, DEFAULT_BAUD

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "captures")
LO, FS, NCAP = 2442, 80000000, 48


def main():
    os.makedirs(OUT, exist_ok=True)
    sdr = EspSdr(DEFAULT_PORT, DEFAULT_BAUD).connect()
    print("INFO:", sdr.identity, "|", sdr.command("GAIN?"), "|", sdr.command("LPF?"))
    sdr.tune(LO)
    sdr.set_bandwidth(0)
    print("after BW 0:", sdr.command("LPF?"))
    iq = np.zeros((NCAP, 16380), dtype=np.complex64)
    rms = np.zeros(NCAP, dtype=np.float32)
    clip = np.zeros(NCAP, dtype=np.float32)
    us = np.zeros(NCAP, dtype=np.int32)
    t0 = time.time()
    for k in range(NCAP):
        x, u = sdr.capture(rate=FS, bits=20)
        iq[k], us[k] = x, u
        rms[k] = float(np.sqrt(np.mean(np.abs(x) ** 2)))
        clip[k] = float(np.mean((np.abs(x.real) >= 511 / 512) | (np.abs(x.imag) >= 511 / 512)))
        if k % 12 == 11:
            print("capture %d/%d  rms %.3f..%.3f  clip max %.2f%%  (%.1f s)"
                  % (k + 1, NCAP, rms[:k + 1].min(), rms[:k + 1].max(), 100 * clip[:k + 1].max(),
                     time.time() - t0), flush=True)
    sdr.release()
    sdr.close()
    np.savez_compressed(os.path.join(OUT, "wide80.npz"), lo=np.int32(LO), fs=np.int32(FS),
                        iq=iq, rms=rms, clip=clip, us=us)
    with open(os.path.join(OUT, "wide80_meta.json"), "w") as fh:
        json.dump({"lo": LO, "fs": FS, "ncap": NCAP, "rms": rms.round(4).tolist(),
                   "clip": clip.round(5).tolist(), "us": us.tolist(),
                   "lpf": sdr.command("LPF?") if sdr.ser else "n/a",
                   "identity": sdr.identity, "elapsed_s": round(time.time() - t0, 1)}, fh, indent=1)
    print("saved wide80.npz in %.1f s" % (time.time() - t0))


if __name__ == "__main__":
    main()
