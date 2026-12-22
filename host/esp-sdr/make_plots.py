"""Build the three proof PNGs for the ESP-SDR work on the original ESP32.

Inputs are the captures made by survey.py, capture_ism.py, capture_wide80.py
and search_voice.py (repo-root captures/).  Outputs:
  proofs/survey_proof.png        wide LO survey 100-6000 MHz
  proofs/ism_proof.png           2.4 GHz ISM raw-I/Q spectra, waterfall, STFT
  proofs/voice_search_proof.png  fine 2.4 GHz search for continuous carriers
"""
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Rectangle

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from espsdr import burst_spectrum

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CAP = os.path.join(ROOT, "captures")
PROOFS = os.path.join(ROOT, "proofs")

WIFI = [(1, 2412), (6, 2437), (11, 2462), (13, 2472)]
WIFI_COLORS = {1: "#2ca02c", 6: "#ff7f0e", 11: "#d62728", 13: "#9467bd"}


def shade_wifi(ax, y0=0.0, y1=1.0, which=(1, 6, 11, 13), labels=True):
    """Shade 20 MHz Wi-Fi channels; call after the x limits are final."""
    tr = ax.get_xaxis_transform()
    x0, x1 = ax.get_xlim()
    for ch, fc in WIFI:
        if ch not in which or fc + 10 < x0 or fc - 10 > x1:
            continue
        ax.add_patch(Rectangle((fc - 10, y0), 20, y1 - y0, transform=tr,
                               facecolor=WIFI_COLORS[ch], alpha=0.10, edgecolor="none", zorder=0))
        ax.axvline(fc, color=WIFI_COLORS[ch], ls="--", lw=0.9, alpha=0.7, zorder=0)
        if labels and x0 + 3 <= fc <= x1 - 3:
            ax.text(fc, 0.975, "ch%d" % ch, transform=tr, ha="center", va="top",
                    fontsize=8, color=WIFI_COLORS[ch], fontweight="bold", zorder=5,
                    clip_on=True)


# --------------------------------------------------------------------------- survey
def plot_survey():
    d = np.load(os.path.join(CAP, "survey.npz"))
    los, med, p90, p99 = d["los"], d["med"], d["p90"], d["p99"]
    fig, axes = plt.subplots(1, 2, figsize=(15, 5.8), gridspec_kw={"width_ratios": [1.1, 1.0]})
    fig.subplots_adjust(left=0.06, right=0.985, top=0.86, bottom=0.15, wspace=0.19)

    ax = axes[0]
    ax.axvspan(1842, 2750, color="#2ca02c", alpha=0.10, label="front-end response visible (≈1.84–2.75 GHz)")
    ax.axvspan(2400, 2483.5, color="#1f77b4", alpha=0.18, label="2.4 GHz ISM band")
    ax.plot(los, med, color="#1f77b4", lw=1.4, marker="o", ms=3, label="median over 79 FFTs (dBFS)")
    ax.plot(los, p90, color="#ff7f0e", lw=1.0, ls="--", alpha=0.8, label="90th percentile (max-hold frames)")
    ax.set_xlim(0, 6100)
    ax.set_ylim(-60, -13)
    ax.set_xlabel("ESP-SDR LO frequency (MHz)")
    ax.set_ylabel("on-chip SPEC power (dBFS)")
    ax.set_title("Original ESP32 + ESP-SDR: LO stepped 100 → 6000 MHz\n"
                 "300 ms max-hold per point · 16 MS/s · 1024 bins (15.6 kHz) · BW 16 MHz")
    ax.grid(alpha=0.25)
    ax.legend(loc="upper right", fontsize=7.8, ncol=1, framealpha=0.95)
    ax.text(4450, -37.5, "only 1.84–2.75 GHz\nshows a real receive response",
            ha="center", va="center", fontsize=9,
            bbox=dict(boxstyle="round,pad=0.35", fc="white", ec="#2ca02c", alpha=0.95))

    ax = axes[1]
    ax.axvspan(1842, 2750, color="#2ca02c", alpha=0.10)
    ax.plot(los, med, color="#1f77b4", lw=1.6, marker="o", ms=4, label="median")
    ax.plot(los, p90, color="#ff7f0e", lw=1.1, marker=".", ms=5, label="90th percentile")
    ax.plot(los, p99, color="#d62728", lw=0.9, ls=":", label="99th percentile")
    for ch, fc, ytxt in [(1, 2412, -14.6), (6, 2437, -17.6), (11, 2462, -14.6)]:
        ax.axvline(fc, color=WIFI_COLORS[ch], ls="--", lw=1.0, alpha=0.8)
        ax.text(fc, ytxt, "%d" % ch, color=WIFI_COLORS[ch], ha="center",
                va="top", fontsize=8, fontweight="bold")
    ax.set_xlim(1800, 3050)
    ax.set_ylim(-60, -13)
    ax.set_xlabel("LO frequency (MHz)")
    ax.set_ylabel("on-chip SPEC power (dBFS)")
    ax.set_title("Zoom 1800–3050 MHz: the only region with a real response;\n"
                 "strong activity sits in Wi-Fi channels 1, 6 and 11")
    ax.grid(alpha=0.25)
    ax.legend(loc="upper left", fontsize=8, framealpha=0.95)
    ax.text(2760, -55.3, "noise floor ≈ −50 … −53 dBFS", ha="right", va="center",
            fontsize=8, color="#444444")

    fig.suptitle("ESP32-D0WD-V3 · CP2102 COM3 · ESP-SDR firmware @ 1 Mbaud · ESP32SDR 6 burst 16380",
                 fontsize=11, y=0.965)
    fig.text(0.5, 0.025,
             "Each point is one 300 ms SPEC run: 79 snapshot FFTs, 16 MS/s, 15.6 kHz bins, median and percentiles over bins. "
             "Offsets of 0.5–1 MHz and clock spurs visible out of band are internal, not signals.",
             ha="center", va="bottom", fontsize=8, color="#333333")
    os.makedirs(PROOFS, exist_ok=True)
    out = os.path.join(PROOFS, "survey_proof.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("wrote", out)


# --------------------------------------------------------------------------- ISM proof
def composite_ism(los, P, f_grid, how="mean"):
    """P: [nlo, nbins] linear power sampled every 15.625 kHz around each LO.

    Every grid frequency takes the nearest LO that still covers it and
    interpolates its spectrum there.
    """
    n = P.shape[1]
    off_axis = (np.arange(n) - n / 2) * (16000000.0 / n)
    out = np.full(len(f_grid), np.nan)
    for i, g in enumerate(f_grid):
        cand = int(np.argmin(np.abs(los * 1e6 - g)))
        off = g - los[cand] * 1e6
        if abs(off) > 7.9e6:
            continue
        out[i] = np.interp(off, off_axis, P[cand])
    return out


def plot_ism():
    d = np.load(os.path.join(CAP, "ism.npz"))
    w = np.load(os.path.join(CAP, "wide80.npz"))
    los, P, rms = d["los"], d["P"], d["rms"]      # P: dB [nlo, ncap, nfft]
    f_grid = np.arange(2398.0, 2495.01, 0.05) * 1e6

    fig, axes = plt.subplots(2, 2, figsize=(16, 11.6))
    fig.subplots_adjust(left=0.065, right=0.965, top=0.89, bottom=0.07, hspace=0.34, wspace=0.20)

    # ---------------------------------------------------------------- A: stitched ISM
    ax = axes[0, 0]
    lin = 10 ** (P / 10.0)                        # [nlo, ncap, nfft]
    typ = composite_ism(los, lin.mean(axis=1), f_grid)
    mxh = composite_ism(los, lin.max(axis=1), f_grid)
    ax.plot(f_grid / 1e6, 10 * np.log10(np.maximum(typ, 1e-12)), color="#1f77b4", lw=1.3,
            label="typical: mean power of 12 CAP20 bursts per LO")
    ax.plot(f_grid / 1e6, 10 * np.log10(np.maximum(mxh, 1e-12)), color="#d62728", lw=0.9, alpha=0.75,
            label="max-hold over those 12 bursts")
    ax.set_xlim(2398, 2495)
    ax.set_ylim(-68, -14)
    shade_wifi(ax, which=(1, 6, 11, 13))
    ax.set_xlabel("RF frequency (MHz)")
    ax.set_ylabel("dBFS (1024-bin Hann FFT, 15.6 kHz bins)")
    ax.set_title("A · 2.4 GHz ISM band from raw I/Q snapshots\n"
                 "CAP20 · 10-bit I/Q · 16 MS/s · 6 LOs × 12 bursts · LO changed every 12 bursts")
    ax.grid(alpha=0.25)
    ax.legend(loc="lower right", fontsize=8, framealpha=0.95)

    # ---------------------------------------------------------------- B: waterfall
    ax = axes[0, 1]
    wf_P, wf_t, wf_lo, wf_rms = d["wf_P"], d["wf_t"], int(d["wf_lo"]), d["wf_rms"]
    wf_off = (np.arange(wf_P.shape[1]) - wf_P.shape[1] / 2) * (16000000.0 / wf_P.shape[1]) / 1e6
    im = ax.imshow(wf_P, aspect="auto", origin="lower", interpolation="nearest",
                   extent=[wf_lo + wf_off[0], wf_lo + wf_off[-1], 0, wf_t[-1]],
                   vmin=-58, vmax=-22, cmap="inferno")
    ax.axvline(wf_lo, color="white", ls=":", lw=0.9, alpha=0.8)
    ax.text(wf_lo, wf_t[-1] * 0.985, "LO = ch11 (2462 MHz)", color="white", ha="center", va="top", fontsize=8)
    ax.set_xlabel("RF frequency (MHz)")
    ax.set_ylabel("wall-clock time since start of waterfall loop (s)")
    ax.set_title("B · Burst waterfall at 2462 MHz: 48 CAP20 bursts, one every ~0.42 s\n"
                 "rows = 1.025 ms snapshots; bright horizontal patches are Wi-Fi packets")
    cb = fig.colorbar(im, ax=ax, pad=0.015)
    cb.set_label("dBFS")
    for k in np.argsort(wf_rms)[-4:][::-1]:
        ax.annotate("#%d  RMS %.2f" % (k, wf_rms[k]), xy=(wf_lo + 6.95, wf_t[k]),
                    xytext=(wf_lo + 6.8, wf_t[k] + 0.55), color="white", fontsize=7, ha="right",
                    bbox=dict(boxstyle="round,pad=0.15", fc="black", ec="none", alpha=0.6))

    # ---------------------------------------------------------------- C: STFT of one burst
    ax = axes[1, 0]
    iq = d["wf_iq"][20]
    fs = 16000000.0
    nw, hop = 512, 64
    win = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(nw) / (nw - 1))
    frames = []
    for a in range(0, len(iq) - nw + 1, hop):
        b = iq[a:a + nw]
        b = (b - b.mean()) * win
        frames.append(np.abs(np.fft.fftshift(np.fft.fft(b))) ** 2 / (win.sum() ** 2))
    S = 10 * np.log10(np.maximum(np.array(frames).T, 1e-14))   # [freq, time]
    fr = wf_lo + (np.arange(nw) - nw / 2) * (fs / nw) / 1e6
    dur_ms = len(iq) / fs * 1000
    # S is [frequency, time]; imshow rows are y, so draw S.T (time rows, frequency columns)
    im = ax.imshow(S.T, aspect="auto", origin="lower", interpolation="nearest",
                   extent=[fr[0], fr[-1], 0, dur_ms], vmin=-62, vmax=-26, cmap="magma")
    ax.set_xlim(2456, 2468)
    ax.set_ylim(0, dur_ms)
    shade_wifi(ax, which=(1, 6, 11, 13))
    ax.set_xlabel("RF frequency (MHz)")
    ax.set_ylabel("time inside the 1.025 ms burst (ms)")
    ax.set_title("C · Time–frequency detail of burst #20 at LO 2462 MHz\n"
                 "512-sample STFT (31 kHz bins, 75% overlap): several Wi-Fi packets inside 1.025 ms")
    cb = fig.colorbar(im, ax=ax, pad=0.015)
    cb.set_label("dBFS")
    ax.annotate("narrow packet at ≈2459.9 MHz\n(0.5 MHz wide, 0.39–0.81 ms)",
                xy=(2459.9, 0.62), xytext=(2456.15, 0.88), color="white", fontsize=7.8,
                arrowprops=dict(arrowstyle="->", color="white", lw=1.0),
                bbox=dict(boxstyle="round,pad=0.2", fc="black", ec="none", alpha=0.5))
    ax.annotate("wider emission ≈2458–2466 MHz\n(0.82–1.0 ms)",
                xy=(2464.2, 0.92), xytext=(2456.15, 0.12), color="white", fontsize=7.8,
                arrowprops=dict(arrowstyle="->", color="white", lw=1.0),
                bbox=dict(boxstyle="round,pad=0.2", fc="black", ec="none", alpha=0.5))

    # ---------------------------------------------------------------- D: 80 MS/s whole band
    ax = axes[1, 1]
    fs80 = float(w["fs"])
    iq80, clip80 = w["iq"], w["clip"]
    P80 = []
    for k in range(len(iq80)):
        if clip80[k] > 0.05:            # drop the one heavily AGC-clipped burst
            continue
        off80, db80 = burst_spectrum(iq80[k], 512, fs80)
        P80.append(10 ** (db80 / 10.0))
    P80 = np.array(P80)
    f80 = float(w["lo"]) + off80 / 1e6
    med80 = 10 * np.log10(np.median(P80, axis=0))
    max80 = 10 * np.log10(P80.max(axis=0))
    ax.plot(f80, med80, color="#1f77b4", lw=1.3, label="median of %d bursts (typical moment)" % len(P80))
    ax.plot(f80, max80, color="#d62728", lw=1.0, alpha=0.8, label="max-hold of %d bursts" % len(P80))
    ax.set_xlim(2402, 2482)
    ax.set_ylim(-64, -13)
    shade_wifi(ax, which=(1, 6, 11, 13))
    ax.axvline(2480.0, color="#555555", ls=":", lw=1.2)
    ax.annotate("fixed narrow spur at 2480 MHz\n(internal clock harmonic, in every burst)",
                xy=(2479.8, -18.5), xytext=(2451.5, -59.5), fontsize=7.8, color="#333333",
                arrowprops=dict(arrowstyle="->", color="#555555", lw=0.9),
                bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="#999999", alpha=0.9))
    ax.set_xlabel("RF frequency (MHz)")
    ax.set_ylabel("dBFS (512-bin Hann FFT, 156 kHz bins)")
    ax.set_title("D · Almost the whole ISM band in one snapshot: LO 2442 MHz, 80 MS/s\n"
                 "CAP20 · BANDWIDTH 0 · 204.75 µs per burst · %d bursts over 20 s" % len(P80))
    ax.grid(alpha=0.25)
    ax.legend(loc="lower left", fontsize=7.8, framealpha=0.95)

    fig.suptitle("Original ESP32 (ESP32-D0WD-V3) running ESP-SDR @ 1 Mbaud — raw I/Q proof of real 2.4 GHz reception\n"
                 "Receive-only · no payload or MAC address decoded or stored · power spectra shown only",
                 fontsize=12, y=0.972)
    out = os.path.join(PROOFS, "ism_proof.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("wrote", out)


# --------------------------------------------------------------------------- voice search
DC_GUARD = 0.10e6        # LO DC leakage is confined to a few bins
SPUR_GUARD = 0.05e6      # SPEC clock spurs are one bin wide at exact integer MHz offsets


def valid_offset(off):
    """True if an LO offset (Hz) is neither the DC bin nor an integer-MHz spur."""
    if abs(off) < DC_GUARD:
        return False
    if abs(off - round(off / 1e6) * 1e6) < SPUR_GUARD:
        return False
    return True


def composite_fine(arr, los, f_grid, edge=4.6e6, how="power"):
    """Average (or max) fine-scan spectra over every LO that covers f.

    arr: [nlo, nbins] dB per LO.  For each LO the DC bin and the one-bin
    LO-relative integer-MHz clock spurs are excluded.  Averaging over
    overlapping LOs removes the LO-to-LO noise ripple and makes weak
    persistent carriers stand out.
    """
    n = arr.shape[1]
    binsize = 16000000.0 / n
    out = np.full(len(f_grid), np.nan)
    for i, g in enumerate(f_grid):
        vals = []
        for j, lo in enumerate(los):
            off = g - lo * 1e6
            if abs(off) > edge or not valid_offset(off):
                continue
            k = int(round(off / binsize + n / 2))
            if 0 <= k < n:
                vals.append(arr[j, k])
        if not vals:
            continue
        if how == "max":
            out[i] = np.max(vals)
        else:
            out[i] = 10 * np.log10(np.mean(10 ** (np.array(vals) / 10.0)))
    return out


def plot_voice_search():
    d = np.load(os.path.join(CAP, "voice_search.npz"))
    fine_los = d["fine_lo"]
    med, mean, mx, duty = d["fine_median"], d["fine_mean"], d["fine_max"], d["fine_duty"]

    fig, axes = plt.subplots(2, 1, figsize=(15, 9.6), gridspec_kw={"height_ratios": [1.25, 1.0]})
    fig.subplots_adjust(left=0.065, right=0.985, top=0.86, bottom=0.075, hspace=0.34)

    # --- A: fine composite spectrum
    ax = axes[0]
    g = np.arange(2398.0, 2493.0, 0.05) * 1e6
    med_c = composite_fine(med, fine_los, g)
    mean_c = composite_fine(mean, fine_los, g)
    mx_c = composite_fine(mx, fine_los, g, how="max")
    ax.plot(g / 1e6, med_c, color="#1f77b4", lw=1.5, label="frame median (typical snapshot; bursts rejected)")
    ax.plot(g / 1e6, mean_c, color="#2ca02c", lw=1.0, label="frame mean power")
    ax.plot(g / 1e6, mx_c, color="#d62728", lw=0.7, alpha=0.55, label="max-hold")
    ax.set_xlim(2398, 2493)
    ax.set_ylim(-66, -12)
    shade_wifi(ax, which=(1, 6, 11, 13))
    ax.set_xlabel("RF frequency (MHz)")
    ax.set_ylabel("dBFS (2048-bin FFT, 7.8 kHz bins)")
    ax.set_title("Fine search for analog / narrowband carriers: 2388–2496 MHz in 2 MHz steps, 250 ms per LO\n"
                 "values averaged over overlapping LOs; LO DC and integer-MHz clock spurs removed · BW 16 MHz")
    ax.grid(alpha=0.25)
    ax.legend(loc="lower right", fontsize=8, framealpha=0.95)
    ax.text(2492.3, -14.0, "activity fills the 20 MHz Wi-Fi channels;\noff-channel gaps drop to the noise floor\n(≈ −55 … −60 dBFS)",
            ha="right", va="top", fontsize=8.2,
            bbox=dict(boxstyle="round,pad=0.35", fc="white", ec="#888888", alpha=0.95))
    ax.annotate("gap 2474–2480 MHz\n(no carrier)", xy=(2476.5, -57.5), xytext=(2476.5, -36),
                ha="center", fontsize=8, arrowprops=dict(arrowstyle="->", color="#444444", lw=0.9))

    # --- B: 0.25 MHz-smoothed duty
    ax = axes[1]
    centers = np.arange(2398.25, 2493.0, 0.25) * 1e6
    duty_c = np.full(len(centers), np.nan)
    binsize = 16000000.0 / med.shape[1]
    for i, c in enumerate(centers):
        vals = []
        for j, lo in enumerate(fine_los):
            if abs(c - lo * 1e6) > 4.6e6:
                continue
            # look at the individual 7.8 kHz bins in this 0.25 MHz slice
            k0 = int(round(((c - lo * 1e6) - 0.125e6) / binsize + med.shape[1] / 2))
            k1 = int(round(((c - lo * 1e6) + 0.125e6) / binsize + med.shape[1] / 2))
            k0, k1 = max(0, k0), min(med.shape[1], k1 + 1)
            offs = (np.arange(k0, k1) - med.shape[1] / 2) * binsize
            ok = np.array([valid_offset(float(o)) for o in offs]) & np.isfinite(duty[j, k0:k1])
            if ok.any():
                vals.append(np.nanmean(duty[j, k0:k1][ok]))
        if vals:
            duty_c[i] = np.mean(vals)
    good = np.isfinite(duty_c)
    ax.bar(centers[good] / 1e6, duty_c[good], width=0.24, color="#1f77b4", alpha=0.8)
    ax.axhline(1.0, color="#d62728", ls="--", lw=1.2)
    ax.text(2492.3, 1.045, "continuous carrier would sit here (duty ≈ 1.0)", color="#d62728",
            fontsize=8.4, va="top", ha="right")
    ax.set_xlim(2398, 2493)
    ax.set_ylim(0, 1.12)
    shade_wifi(ax, which=(1, 6, 11, 13))
    ax.text(2401.0, 1.075, "fraction of frames > local floor + 8 dB", color="#333333", fontsize=8, va="top")
    ax.set_xlabel("RF frequency (MHz)")
    ax.set_ylabel("fraction of frames")
    ax.set_title("Time occupancy of each 0.25 MHz slice across the 250 ms SPEC run (frame-level duty)\n"
                 "Wi-Fi bursts give intermittent duty; no slice is continuously occupied")
    ax.grid(alpha=0.25, axis="y")
    dmax = np.nanmax(duty_c)
    ax.text(0.995, 0.81, "max smoothed duty = %.2f" % dmax, transform=ax.transAxes, ha="right", va="top",
            fontsize=9, bbox=dict(boxstyle="round,pad=0.3", fc="white", ec="#1f77b4", alpha=0.95))
    print("voice search max smoothed duty: %.3f at %.2f MHz" % (dmax, centers[np.nanargmax(duty_c)] / 1e6))

    fig.suptitle("Search for a real analog voice carrier at 2.4 GHz with the original ESP32 + ESP-SDR (receive-only)\n"
                 "Result: only Wi-Fi-shaped burst traffic + internal clock spurs; no continuous narrowband/analog carrier found",
                 fontsize=12, y=0.972)
    out = os.path.join(PROOFS, "voice_search_proof.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("wrote", out)


if __name__ == "__main__":
    plot_survey()
    plot_ism()
    plot_voice_search()
