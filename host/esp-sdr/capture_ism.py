"""Raw-I/Q proofs with the original ESP32 + ESP-SDR at 2.4 GHz.

1. Stitched 2.4 GHz ISM spectrum from CAP20 bursts (10-bit I/Q, 16 MS/s,
   1.025 ms each) at six LO frequencies, 12 bursts each.
2. Burst waterfall at 2462 MHz (Wi-Fi channel 11): 48 CAP20 bursts over ~20 s.

The separate wideband 80 MS/s capture lives in capture_wide80.py / wide80.npz.
Everything is receive-only; only I/Q power spectra are analysed and stored.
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
NFFT = 1024
BW = 16


def capture_one(sdr, fs):
    iq, cap_us = sdr.capture(rate=fs, bits=20)
    off, db = burst_spectrum(iq, NFFT, fs)
    rms = float(np.sqrt(np.mean(np.abs(iq) ** 2)))
    clip = float(np.mean((np.abs(iq.real) >= 511 / 512) | (np.abs(iq.imag) >= 511 / 512)))
    return iq, off, db, cap_us, rms, clip


def main():
    os.makedirs(OUT, exist_ok=True)
    sdr = EspSdr(DEFAULT_PORT, DEFAULT_BAUD).connect()
    sdr.set_bandwidth(BW)
    print("INFO:", sdr.identity, "|", sdr.command("GAIN?"), "|", sdr.command("LPF?"))
    t0 = time.time()
    data = {}

    # ------------------------------------------------------------ 1. stitched ISM
    los = [2409, 2424, 2439, 2454, 2469, 2484]
    ncap = 12
    P = np.zeros((len(los), ncap, NFFT), dtype=np.float32)
    rms = np.zeros((len(los), ncap), dtype=np.float32)
    cap_us = np.zeros((len(los), ncap), dtype=np.int32)
    clip = np.zeros((len(los), ncap), dtype=np.float32)
    iq_store = np.zeros((len(los), ncap, 16380), dtype=np.complex64)
    for i, f in enumerate(los):
        sdr.tune(f)
        for k in range(ncap):
            iq, off, db, us, r, cl = capture_one(sdr, 16000000)
            P[i, k] = db
            rms[i, k], cap_us[i, k], clip[i, k] = r, us, cl
            iq_store[i, k] = iq
        print("stitch LO %d MHz: rms %.3f..%.3f  clip max %.1f%%  (%.0f s)"
              % (f, rms[i].min(), rms[i].max(), 100 * clip[i].max(), time.time() - t0), flush=True)
    data.update(los=np.array(los), P=P, rms=rms, cap_us=cap_us, clip=clip, iq=iq_store)

    # ------------------------------------------------------------ 2. burst waterfall, ch 11
    wf_lo, wf_n = 2462, 48
    sdr.tune(wf_lo)
    wf_iq = np.zeros((wf_n, 16380), dtype=np.complex64)
    wf_P = np.zeros((wf_n, NFFT), dtype=np.float32)
    wf_rms = np.zeros(wf_n, dtype=np.float32)
    wf_us = np.zeros(wf_n, dtype=np.int32)
    wf_t = np.zeros(wf_n, dtype=np.float64)
    t_wf = time.time()
    for k in range(wf_n):
        iq, off, db, us, r, cl = capture_one(sdr, 16000000)
        wf_iq[k], wf_P[k], wf_rms[k], wf_us[k] = iq, db, r, us
        wf_t[k] = time.time() - t_wf
        if k % 12 == 11:
            print("waterfall %d/%d (%.0f s)" % (k + 1, wf_n, time.time() - t0), flush=True)
    data.update(wf_lo=np.int32(wf_lo), wf_iq=wf_iq, wf_P=wf_P, wf_rms=wf_rms, wf_us=wf_us, wf_t=wf_t,
                bw_mhz=np.int32(BW), elapsed_s=np.float64(time.time() - t0), identity=sdr.identity)
    sdr.release()
    sdr.close()
    np.savez_compressed(os.path.join(OUT, "ism.npz"), **data)
    with open(os.path.join(OUT, "ism_meta.json"), "w") as fh:
        json.dump({"los": los, "ncap": ncap, "wf_lo": wf_lo, "wf_n": wf_n,
                   "nfft": NFFT, "bw_mhz": BW, "cap_us": cap_us.tolist(), "rms": rms.round(4).tolist(),
                   "clip": clip.round(4).tolist(), "wf_rms": wf_rms.round(4).tolist(),
                   "wf_us": wf_us.tolist(), "wf_t": wf_t.round(3).tolist(),
                   "identity": sdr.identity, "elapsed_s": round(time.time() - t0, 1)}, fh, indent=1)
    print("saved ism.npz in %.1f s" % (time.time() - t0))


if __name__ == "__main__":
    main()
