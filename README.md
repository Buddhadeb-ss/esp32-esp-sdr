# ESP-SDR on the original ESP32 (NodeMCU ESP32-D0WD-V3, COM3)

**Short version:** the earlier claim that this chip has "no SDR/I-Q receiver" was
wrong. With the open-source **ESP-SDR** firmware (`ESPARGOS/esp-sdr`) the
ESP32-D0WD-V3 is a real, receive-only I/Q radio in **≈1.85–2.75 GHz**. We built
it for this board, flashed it, captured real 2.4 GHz Wi-Fi I/Q with CRC-checked
bursts, and drew spectra, waterfalls and time–frequency plots from it.

It still does **not** deliver a real human voice here: the chip cannot tune
88–108 MHz FM, only ~1 ms snapshots fit through the CP2102 UART, and a fine
search of 2388–2496 MHz found only Wi-Fi-shaped burst traffic (plus internal
clock spurs) — no continuous analog/voice carrier. A real FM/analog voice
receiver needs different hardware (an RTL-SDR is ~$25–35) or an ESP32-C5 board.

> Board state: COM3 currently holds the **ESP-SDR** firmware. To go back to the
> Wi-Fi Activity Radio sonifier:
> `powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\wifi-radio\tools\flash.ps1`
> (no erase needed; see `C:\Projects\wifi-radio\README.md`).

---

## 1. What was done

| Step | Result |
|---|---|
| Source | `C:\Projects\esp-sdr\src` = `ESPARGOS/esp-sdr` rev `3ab3b65bb62f2d9427ee33c2c3b627427e729294` (GPL-3.0), with esp-dsp |
| Official 2 Mbaud ESP32 image | Booted but never answered through this board's CP2102 at 2 Mbaud; a runtime `BAUD 2000000` switch also left COM3 silent. Not usable on this NodeMCU. |
| Workaround | Rebuilt from source with `CONFIG_ESP_SDR_UART_BAUD=1000000` (`tools_build.ps1`, build dir `src\build-1m`). Flashed bootloader, partition table and app at 1 Mbaud **without erasing flash**. |
| Device identity | `INFO → ESP32SDR 6 burst 16380`, `TRANSPORT UART 1000000`, `VERSION` revision `3ab3b65…-dirty`, build `2026-12-22`, profile `esp32`. |
| Host driver | `espsdr.py`: pyserial open with DTR/RTS deasserted (no auto-reset), nonce `SYNC` handshake, binary-safe `CAP16`/`CAP20` with CRC32 check, `SPEC` frame parser/CRC check, `burst_spectrum()` and tuner controls. |
| Survey | `survey.py`: 135 LO points 100–6000 MHz, 300 ms each, on-chip `SPEC` FFT stream, 16 MS/s, 1024 bins (15.625 kHz), BW 16 MHz. 45 s. |
| Raw I/Q proofs | `capture_ism.py` (6 LOs × 12 CAP20 bursts for a stitched 2.4 GHz band + 48-burst waterfall at 2462 MHz) and `capture_wide80.py` (48 bursts at 80 MS/s, LO 2442 MHz, BW 0, whole-band snapshots). |
| Voice search | `search_voice.py`: 91 LOs 1850–2750 MHz (10 MHz steps) + 55 LOs 2388–2496 MHz (2 MHz steps), 250 ms mean-power SPEC at 2048 bins (7.8 kHz), frame-median/mean/max and duty. |
| Plots | `make_plots.py` → `captures\survey_proof.png`, `captures\ism_proof.png`, `captures\voice_search_proof.png`. |

Nothing was erased; no system-wide tools were installed. Python packages used
were already in the user's Python 3.11: `esptool`, `pyserial`, `numpy`,
`matplotlib`.

### Firmware details

- `CAPS`: `VERSION GPIO SPEC SPECN SPECCAPS SPECSTAT DCT UARTBAUD RXLIMITS SERIALLEASE TUNEEXT RX40 RX16 LPFANA GAIN HWAGC IQ8`
- `LIMITS`: gain 0–81 step 1, bandwidth 12–67 MHz (0 = widest), rates 80/40/16 MS/s, bits 8/10.
- `RANGE?`: 100–6000 MHz **accepted** by the tuner command, not a lock guarantee.
- `SPECINFO`: `continuous:false`; snapshot FFT profiles 80/40/16 MS/s × 256/512/1024/2048 bins.
- `GAIN?` default `GAIN HARDWARE -1 0 81 0` (AGC). `LPF?` for BW 0: `LPF 0 212 212`; for BW 16: `LPF 88 212 212`.
- CAP20 burst: 16,380 samples, 40,950 bytes, `DATA <n> <crc32hex> <capture_us>` then payload. At 16 MS/s `capture_us=1025`, at 80 MS/s `206` (≈0.41 s per burst at 1 Mbaud).

### Rebuild / flash / restore

```powershell
# build (about a few minutes; edits sdkconfig.defaults.esp32 to 1 Mbaud)
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\esp-sdr\tools_build.ps1
```

```powershell
# flash the 1 Mbaud build, no erase (board must be in download mode or auto-reset via esptool)
$py = 'C:\Users\buddh\AppData\Local\Programs\Python\Python311\python.exe'
& $py -m esptool --chip esp32 --port COM3 --baud 460800 write_flash `
  0x1000  C:\Projects\esp-sdr\src\build-1m\bootloader\bootloader.bin `
  0x8000  C:\Projects\esp-sdr\src\build-1m\partition_table\partition-table.bin `
  0x10000 C:\Projects\esp-sdr\src\build-1m\esp_sdr.bin
```

(If the port is busy, close players/serial monitors. If auto-reset fails, hold
BOOT, tap EN/RST, release BOOT, re-run esptool.)

---

## 2. Host scripts

```powershell
$py = 'C:\Users\buddh\AppData\Local\Programs\Python\Python311\python.exe'

& $py C:\Projects\esp-sdr\espsdr.py --port COM3      # probe device, limits, 3 CAP20 bursts
& $py C:\Projects\esp-sdr\survey.py                  # 135-point LO survey -> captures\survey.*
& $py C:\Projects\esp-sdr\capture_ism.py             # stitched ISM + 48-burst waterfall at 2462 MHz
& $py C:\Projects\esp-sdr\capture_wide80.py          # 48 whole-band bursts at 80 MS/s, BW 0
& $py C:\Projects\esp-sdr\search_voice.py            # fine/coarse carrier search -> captures\voice_search.*
& $py C:\Projects\esp-sdr\make_plots.py              # rebuild the three proof PNGs from the captures
```

Each capture script prints live progress and writes NPZ + JSON metadata to
`captures\`. `make_plots.py` only reads those local files, so plots can be
rebuilt without the board.

---

## 3. What the radio actually hears

### 3.1 Usable range: ≈1.85–2.75 GHz, nothing else

`captures\survey_proof.png` shows the median and percentiles of the on-chip
snapshot FFT for each LO.

![LO survey](captures/survey_proof.png)

- **100–1800 MHz and 3000–6000 MHz:** no receive response. Medians sit at the
  internal noise floor, about **−53 to −50 dBFS** out of band. Spikes outside the
  band are DC leakage / LO-relative clock spurs, not signals.
- **1842–2750 MHz:** the front end responds. Activity is strong across the
  2.4 GHz ISM band: medians at LOs 2410 / 2440 / 2460 MHz are **−31.3 / −27.8 /
  −31.3 dBFS**, versus ≈−52 dBFS at 3000+ MHz.
- The response is not flat/calibrated across the window: there are dips around
  1950–2050 and 2200–2250 MHz and the LO plan changes near 2209 MHz. 2.3–2.6 GHz
  is the reliable, obviously active part.
- So the original ESP32 cannot tune FM broadcast (88–108 MHz), DAB, 433/868 MHz
  ISM, ADS-B (1090 MHz), GPS (1575 MHz), cellular below ~1.85 GHz, or 5 GHz
  Wi-Fi. Those are outside the response, not just outside `RANGE?`.

Survey stats: 135 points × 300 ms in 45.1 s; each 300 ms SPEC run returned
79 FFTs (~263 FFTs/s). One FFT is 1024 samples = 64 µs, so the receiver is
duty-cycling on-chip FFTs for only **~1.7% of wall-clock time**: this is a
snapshot spectrum, not a continuous receiver.

### 3.2 Raw I/Q in the 2.4 GHz ISM band is real

`captures\ism_proof.png` (all from CAP20 10-bit I/Q; CRC32 checked on every
burst):

![ISM proof](captures/ism_proof.png)

- **A — stitched 2398–2495 MHz:** six LOs (2409, 2424, 2439, 2454, 2469, 2484)
  × 12 bursts, 16 MS/s, 1024-bin Hann FFT. Typical power peaks around 2410,
  2427, 2441–2445, 2460 and 2478–2480 MHz, exactly where the 20 MHz Wi-Fi
  channels 1 (2412), 6 (2437), 11 (2462) and 13 (2472) live; off-channel gaps
  fall to roughly −55…−62 dBFS.
- **B — 48-burst waterfall at 2462 MHz:** one 1.025 ms snapshot every ~0.42 s for
  20.15 s. Strong Wi-Fi packets appear as short bright patches in different
  places each burst; RMS varies 0.042–0.567 across the 48 bursts. Burst lengths
  vary from mostly noise to almost the entire 1 ms window being busy.
- **C — STFT of burst #20:** 512-sample windows, 31 kHz bins, 75% overlap. Inside
  1.025 ms you can see a narrow packet at ≈2459.9 MHz (about 0.5 MHz wide,
  present from ~0.39 to ~0.81 ms) and a wider ≈2458–2466 MHz emission after
  ~0.82 ms. This is genuine time–frequency structure from raw I/Q, not a
  synthetic drawing.
- **D — 80 MS/s whole-band snapshot:** LO 2442 MHz, BW 0, 204.75 µs per burst,
  47 of 48 bursts (one 25%-clipped AGC burst dropped). Median vs max-hold over
  2402–2482 MHz shows 20 MHz-wide channel envelopes and intermittent bursts.
  Only 205 µs per snapshot is captured; the gap between bursts is ~0.41 s.
- **Spurs:** a sharp fixed tone at **2480.0 MHz** (and a weaker one at 2400 MHz)
  is present in every 80 MS/s burst. It behaves like an internal clock harmonic
  (80 MHz × 31 / × 30), not an over-the-air station. In 16 MS/s SPEC data the
  same kind of spur appears at exact LO-relative integer-MHz offsets (±1, ±2,
  ±3, ±4, ±6, ±8 MHz). These are masked/ignored in the analysis, not counted as
  signals.
- AGC clipping is real on strong packets: in the stitched set max per-burst
  clipping was 3.4%, in the 80 MS/s set 25% in the dropped burst. `GAIN MANUAL
  <0..81>` exists for control.

### 3.3 Voice carrier search: nothing continuous or analog-like

`captures\voice_search_proof.png`:

![Voice search](captures/voice_search_proof.png)

- Fine pass: 2388–2496 MHz in 2 MHz steps, 250 ms per LO, 2048-bin FFT
  (7.8 kHz bins), 35 FFTs in 13 frames per run; 55 LOs. A coarse 1850–2750 MHz
  pass (10 MHz steps, 91 LOs) gives the same picture.
- Frame-median (bursts rejected), frame-mean and max-hold are shown after
  removing only the DC bin and the one-bin integer-MHz clock spurs, and
  averaging across overlapping LOs.
- Inside the 20 MHz Wi-Fi channels, median/mean levels sit at ≈−45…−52 dBFS
  (activity is effectively everywhere in 2400–2484 MHz because Wi-Fi channels
  overlap). In the gaps (≈2400–2401, 2454–2457, 2474–2480 MHz) both spectra
  and duty drop to the noise floor (≈−55…−60 dBFS).
- **Duty** = fraction of the 13 frames above local floor + 8 dB (each frame
  averages 2–3 FFTs, ~19 ms of wall time). The
  smoothed 0.25 MHz duty peaks at **0.54** at 2400.0 MHz (band/channel edge),
  and is typically **0.1–0.25** inside active Wi-Fi channels. A continuous
  analog carrier or TV sound subcarrier would sit near **1.0** across a
  multi-MHz block. No such slice exists.
- No narrowband continuous carrier and no 6–8 MHz flat/dome-shaped analog TV-like
  emission stood out in 2388–2496 MHz during this scan. (This is a snapshot
  survey, not an exhaustive 24/7 monitor; a transient or very weak analog sender
  could have been missed.)

---

## 4. Real human voice: honest verdict

1. **The SDR claim was wrong; the voice limitation stands.** ESP-SDR proves real
   I/Q reception on this ESP32. It does not create audio: it is a receiver, and
   there was no analog voice signal to receive in the band it can hear.
2. **Bandwidth is the wall.** The ESP32-D0WD-V3's Wi-Fi radio responds only in
   ≈1.85–2.75 GHz. FM radio is 88–108 MHz. Analog voice around 2.4 GHz would
   come from a 2.4 GHz wireless camera/AV sender (6–8 MHz FM video with an FM
   audio subcarrier), an analog cordless phone/mic, or amateur TV. None was
   present in the scan above.
3. **Snapshot, not streaming.** Through this board's CP2102 at 1 Mbaud a CAP20
   burst is 40,950 bytes and takes ~0.41 s; a 16 MS/s 8-bit stream would need
   ~128 Mbaud raw. You cannot record seconds of continuous I/Q and FM-demodulate
   speech on this board. Even if a carrier appeared, CAP20 gives 1.025 ms pieces
   every 0.41 s; that is enough to see/characterize a signal, not to listen.
4. **What would actually get real voice:** an **RTL-SDR** (~$25–35) tuned to a
   local FM broadcast station (88–108 MHz) is the cheapest guaranteed route to
   real human speech from the air. An **ESP32-C5** board (~$7–15, e.g. XIAO
   ESP32-C5 or Waveshare C5) can do gap-free 2.4/5 GHz I/Q and analog TV video,
   but still cannot hear 88–108 MHz FM and still needs an analog sender nearby.

---

## 5. ESP-SDR vs ESPsoup (the "ESP-SDR / ESPSoup" overview)

The overview refers to two related but different projects:

- **ESP-SDR** — `github.com/ESPARGOS/esp-sdr`, GPL-3.0. The I/Q receive firmware
  used here. It supports several ESP32 variants (ESP32, S2/S3, C3/C5/C6, H2,
  etc.) with snapshot capture/spectrum on the original ESP32 and streaming on
  newer chips. Its own docs warn that PHY init/calibration "can still transmit",
  so it is a receive-only capture path, not a certified RF-silent instrument.
- **ESPsoup** — `github.com/pit711/ESPsoup` (public beta 0.4, app 0.12.15;
  website `espsoup.com`, web app `app.espsoup.com`; README mirrored in
  `ref\espsoup_README.md`). A receive-only scanner app for **ESP32-C5** boards
  (Android/Windows/browser), a fork of ESP-SDR. It adds gap-free reception,
  a 5.9 GHz extension to 5990 MHz, on-chip **analog video** demodulation (PAL/
  NTSC, ~25 fps) for 5.8 GHz FPV and 2.4 GHz AV channels (2414–2468 MHz), plus
  decoders for Bluetooth/Wi-Fi/Zigbee/Thread/drone/RC/cell-uplink metadata.
  - Range: **≈2.13–2.73 GHz and 4.79–5.99 GHz**; explicitly cannot tune FM,
    DAB+, 433/868 MHz, LoRa, 1.2/1.3 GHz FPV, ADS-B, GPS, DECT or low LTE bands.
  - Its feature table lists **"Calls, audio, message contents — not possible —
    by design: ESPsoup only shows public broadcast information."** ESPsoup TV is
    analog **video**; it is not a voice/audio receiver. (An analog AV video
    carrier may physically carry an FM sound subcarrier, but ESPsoup does not
    decode audio.)
  - Desktop builds can also use an RTL-SDR or PlutoSDR over WebUSB for
    spectrum/waterfall, but the ESP-SDR/ESPsoup decoders still need the ESP32.
- So the overview is correct that ESP32 chips can be SDRs; it does not mean the
  original ESP32 can hear FM broadcast or a human voice. ESPsoup needs a C5 for
  5 GHz/gap-free/video, and even a C5 does not turn 2.4 GHz Wi-Fi into speech.

Earlier web research: `espargos.net/espsoup` returns 404 and the ESPARGOS GitHub
org has no separate esp-soup repo; `pit711/ESPsoup` is the actual project (with
derivatives such as `skickar/FPV_Intercept` for 5.8 GHz FPV).

---

## 6. Privacy, safety and limits

- The host scripts send only receive/setup commands: `SYNC`, `INFO`, `CAPS`,
  `LIMITS?`, `SPECINFO?`, `RANGE?`, `FREQ`, `BANDWIDTH`, `GAIN`, `CAP16/CAP20`,
  `SPEC`, `RELEASE`, plus status queries in the probe. No transmit command is
  used.
- No packet payloads or MAC addresses are decoded, printed, or stored. Analysis
  uses only I/Q power spectra, RSSI-like dBFS values and packet-length/energy
  shape from the RF envelope. Wi-Fi PHY calibration inside the vendor firmware
  is outside our control (see ESP-SDR docs note above).
- Snapshot formats: CAP16 = 8-bit I/Q (top 8 bits), CAP20 = 10-bit packed.
  Wire Q is negated; `decode_iq()` restores `(I, +Q)`.
- AGC is on by default and can clip strong Wi-Fi bursts; use `GAIN MANUAL` if
  needed. Bandwidth codes and DC/clock spurs are chip-specific; don't treat
  internal spurs as signals.
- The 1 Mbaud workaround halves the official UART rate. 2 Mbaud did not work on
  this CP2102 board, even though the firmware booted.

---

## 7. Files

```
C:\Projects\esp-sdr\
  README.md                  this file
  espsdr.py                  host driver + probe CLI
  survey.py                  100-6000 MHz LO survey (SPEC)
  capture_ism.py             2.4 GHz CAP20 stitching + waterfall
  capture_wide80.py          80 MS/s whole-band CAP20 bursts
  search_voice.py            1850-2750 / 2388-2496 MHz carrier search
  make_plots.py              builds the three proof PNGs
  tools_build.ps1            ESP-IDF build helper (1 Mbaud sdkconfig)
  captures\
    survey.npz / survey.json / survey_proof.png
    ism.npz / ism_meta.json / ism_proof.png
    wide80.npz / wide80_meta.json
    voice_search.npz / voice_search.json / voice_search_proof.png
  ref\                       vendor viewer JS references + ESPsoup README mirror
  firmware\esp32\            official 2 Mbaud ESP32 images (unused on this board)
  src\                       ESP-SDR source + build-1m\ (the flashed 1 Mbaud build)
```

Related: `C:\Projects\wifi-radio\` holds the earlier Wi-Fi Activity Radio
firmware, player and synthetic VOICE demo; its README now carries a correction
note pointing here. Restore it to COM3 with
`C:\Projects\wifi-radio\tools\flash.ps1` when you want the sonifier back.
