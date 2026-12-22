# ESP32 as a Wi-Fi activity radio — and as a real SDR (NodeMCU ESP32-D0WD-V3 · COM3)

Receive-only experiments on an original ESP32 board (ESP32-D0WD-V3, CP2102 USB
serial on **COM3**): first a listen-only Wi-Fi “sonifier” that turns packet
energy into sound, then — after checking the ESP-SDR / ESPsoup claims — a real
I/Q software-defined-radio receiver built from ESP-SDR firmware, with raw
captures and proof plots.

> **Honest headline:** the ESP32-D0WD-V3 *can* be an SDR (I/Q receive in
> ≈1.85–2.75 GHz, proven below with plots). It still cannot play FM broadcast
> or a real human voice from the air: it cannot tune 88–108 MHz, ESP-SDR on
> this chip gives ~1 ms snapshots rather than a continuous stream, and the
> 2.4 GHz air in this room showed only Wi-Fi-shaped burst traffic — no analog
> voice carrier. The “VOICE” mode of the sonifier is a synth driven by real
> packets, not received speech.

---

## 1. What we wanted to do

1. **A receive-only 2.4 GHz Wi-Fi activity radio** on the NodeMCU ESP32:
   listen to nearby Wi-Fi, stream activity as audio over USB serial to the
   laptop, and play it — without ever transmitting, connecting, scanning, or
   reading packet contents/MAC addresses.
2. **A “voice” mode** that *sounds* like vocal babble following the traffic.
3. After the ESP-SDR / ESPsoup overview challenged the idea that “an ESP32
   cannot do SDR”: **turn the same board into a real SDR receiver** (I/Q
   samples, spectra, waterfalls) — and, ideally, **receive a real human
   voice** from the air.

## 2. What we could do (and did)

### 2.1 Wi-Fi Activity Radio sonifier — `wifi-radio/` in this repo

- Firmware: `wifi-radio/firmware/main/main.c` (ESP-IDF, promiscuous listen
  only). It reads only packet **timing, length (`sig_len`) and RSSI** — never
  payload bytes or MAC addresses — and streams framed 16 kHz/16-bit audio
  (CRC-checked) over UART.
- Modes: `RADIO` (packet blips: length→pitch/decay, RSSI→loudness),
  `TONE` (440 Hz test), `VOICE` (formant-synth vowel syllables: packet
  length→vowel/pitch/length, RSSI→loudness, packet rate→talkativeness).
- Host player `wifi-radio/host/player.py` plays it on the laptop; demo scripts
  in `wifi-radio/tools/` record proof WAV/CSV/PNG.
- This works and was demonstrated live (busy channel ≈78 pkt/s vs quiet
  channel ≈0 pkt/s; VOICE envelope peaks at the synth’s F1/F2/F3 targets).

### 2.2 Real SDR mode — ESP-SDR firmware + host driver

- **Firmware source is vendored in this repo** at `firmware/esp-sdr/`
  (upstream `ESPARGOS/esp-sdr` rev `3ab3b65bb62f2d9427ee33c2c3b627427e729294`,
  GPL-3.0 — see `firmware/esp-sdr/LICENSE`; `esp-dsp` is a git submodule pinned
  to `a53a075…`, v1.8.2). There is no file literally called `main.c` in ESP-SDR:
  the entry point for the original ESP32 is `app_main()` in
  `firmware/esp-sdr/main/targets/esp32/receiver.c` (shared code in `main/common/`).
- **Our only change vs upstream is one line**: `CONFIG_ESP_SDR_UART_BAUD=1000000`
  in `firmware/esp-sdr/sdkconfig.defaults.esp32` (upstream default 2000000).
  This board’s CP2102 cannot sustain 2 Mbaud — the official image booted but
  never answered, and a runtime baud switch also left COM3 silent. At
  **1 Mbaud** (`TRANSPORT UART 1000000`) the board answers reliably.
- Host driver `host/esp-sdr/espsdr.py`: DTR/RTS-safe open (no auto-reset), nonce `SYNC`
  handshake, CRC-checked `CAP16`/`CAP20` bursts (8/10-bit I/Q,
  16,380 samples), on-chip `SPEC` FFT stream parser with CRC checks, and
  spectrum helpers (`burst_spectrum()`, `spec_freqs()`, `combine_frames()`).
- Device identity: `INFO → ESP32SDR 6 burst 16380`; rates 80/40/16 MS/s;
  gain 0–81 (AGC default); bandwidth 12–67 MHz (0 = widest); tuner accepts
  100–6000 MHz (`RANGE?`) — acceptance is not a lock guarantee (see §3).
- **Proofs** (rebuild with `python host/esp-sdr/make_plots.py` from local captures):

  ![LO survey](proofs/survey_proof.png)

  *135 LO points, 100–6000 MHz, 300 ms each (16 MS/s, 1024 bins = 15.6 kHz,
  BW 16 MHz). Real receive response only in ≈1.84–2.75 GHz; outside that the
  medians sit at the internal noise floor (≈−53…−50 dBFS). At LOs
  2410/2440/2460 MHz medians are −31.3/−27.8/−31.3 dBFS.*

  ![ISM proof](proofs/ism_proof.png)

  *Raw I/Q at 2.4 GHz: (A) stitched 2398–2495 MHz from 6 LOs × 12 CAP20 bursts;
  (B) 48-burst waterfall at 2462 MHz (ch11), one 1.025 ms snapshot every
  ~0.42 s for 20 s; (C) STFT of burst #20 — packets inside a single 1.025 ms
  window, e.g. a ~0.5 MHz-wide packet at ≈2459.9 MHz from 0.39–0.81 ms;
  (D) whole-band 80 MS/s snapshot (LO 2442 MHz, BW 0, 204.75 µs/burst, 47
  bursts; one 25%-clipped AGC burst dropped). Fixed 2480/2400 MHz tones are
  internal clock harmonics, not stations.*

  ![Voice-carrier search](proofs/voice_search_proof.png)

  *Fine search 2388–2496 MHz (2 MHz steps, 250 ms/LO, 2048 bins = 7.8 kHz)
  plus a coarse 1850–2750 MHz pass. Frame-median/mean/max-hold and occupancy
  (duty) per 0.25 MHz slice. Activity fills the 20 MHz Wi-Fi channels; gaps
  fall to the noise floor. Max smoothed duty = 0.54 (band edge); a continuous
  carrier would sit near 1.0.*

### 2.3 ESPsoup research

- **ESPsoup** (`pit711/ESPsoup`, mirror in `ref/` locally — not committed as
  third-party bulk) is a receive-only scanner app for **ESP32-C5** boards, a
  fork of ESP-SDR: gap-free reception, 5.9 GHz extension, and on-chip analog
  **video** demodulation (~25 fps) for 5.8 GHz FPV / 2.4 GHz AV channels,
  plus Bluetooth/Wi-Fi/Zigbee/Thread/cell-uplink metadata decoders.
- Its range is ≈2.13–2.73 GHz and 4.79–5.99 GHz, and its feature table says:
  **“Calls, audio, message contents — not possible, by design.”** So ESPsoup
  does not provide voice/audio either, and it needs an ESP32-C5, not this board.

## 3. What didn’t happen — and why

| Wanted | Result | Why |
|---|---|---|
| Real human voice / FM from the air | **Not achieved** | The ESP32-D0WD-V3 front end only responds in ≈1.85–2.75 GHz (§2.2 survey). FM broadcast is 88–108 MHz — far outside. Analog voice at 2.4 GHz would need an analog AV sender/camera (FM video + FM audio subcarrier), cordless phone/mic, or amateur TV nearby; the fine search found none (only Wi-Fi bursts + clock spurs). |
| Continuous SDR streaming / listening | **Not possible on this board** | ESP-SDR on the original ESP32 is snapshot-only (`SPECINFO continuous:false`). A CAP20 burst is 16,380 samples (1.025 ms @16 MS/s, 205 µs @80 MS/s) and takes ~0.41 s to transfer at 1 Mbaud; the on-chip FFT loop covers only ~1.7% of wall-clock time (262 FFTs/s × 64 µs). You can characterize a signal, not record/listen to seconds of IQ. |
| Official 2 Mbaud ESP-SDR image | **Unusable here** | Booted but never answered through this board’s CP2102 at 2 Mbaud; runtime `BAUD 2000000` also went silent. Hence the rebuilt 1 Mbaud firmware (one-line config change). |
| Wide tuning (FM, DAB, 433/868 MHz, ADS-B, GPS, 5 GHz Wi-Fi…) | **Does not respond** | `FREQ` accepts 100–6000 MHz, but the survey shows flat internal noise outside ≈1.85–2.75 GHz. Tuner acceptance ≠ PLL lock/response. |
| VOICE mode = real speech | **Synthetic** | Promiscuous mode exposes only length/RSSI/timing, and payloads are never read. Formants are produced by the synth in response to real packets — they are not measured from a voice in the air. |
| ESPsoup on this board | **Wrong chip** | ESPsoup needs the ESP32-C5 (5 GHz radio, gap-free + video demod). A C5 still cannot tune 88–108 MHz FM and still does not decode audio/calls by design. |
| Perfect/clean captures | **AGC clipping occurs** | Hardware AGC settles on packet preambles; strong bursts clip (up to 3.4% in the stitched set, 25% in one dropped 80 MS/s burst). `GAIN MANUAL <0..81>` is available. |

**What would actually get real voice:** an RTL-SDR (~$25–35) on a local FM
station (88–108 MHz) is the cheapest guaranteed route. An ESP32-C5 board
(~$7–15) buys gap-free 2.4/5 GHz SDR and ESPsoup TV, but not FM/voice.

## 4. Repo layout

```
.
├── README.md                        this file
├── firmware/
│   └── esp-sdr/                     vendored ESP-SDR firmware (GPL-3.0, ESPARGOS)
│       ├── main/targets/esp32/receiver.c   app_main() for the original ESP32
│       ├── main/common/                    burst capture, SPEC FFT, serial protocol
│       ├── components/esp-dsp/             git submodule (espressif/esp-dsp @ a53a075)
│       └── sdkconfig.defaults.esp32        ← our only change: UART_BAUD=1000000
├── host/
│   └── esp-sdr/                     laptop-side ESP-SDR tools
│       ├── espsdr.py                host driver + probe CLI
│       ├── survey.py                100-6000 MHz LO survey (on-chip SPEC)
│       ├── capture_ism.py           2.4 GHz CAP20 stitching + 48-burst waterfall
│       ├── capture_wide80.py        80 MS/s whole-band CAP20 bursts (BW 0)
│       ├── search_voice.py          1850-2750 / 2388-2496 MHz carrier search
│       └── make_plots.py            builds proofs/*.png from captures/
├── wifi-radio/                      earlier Wi-Fi Activity Radio sonifier (source)
│   ├── firmware/main/main.c         promiscuous-mode firmware (RADIO/TONE/VOICE)
│   ├── host/player.py               laptop player
│   └── tools/                       build/flash scripts + demos
├── proofs/                          the three proof PNGs shown above
├── captures/                        generated capture data (JSON stats committed;
│                                    raw *.npz gitignored — regenerate with host/esp-sdr/)
├── scripts/
│   └── build-esp-sdr.ps1            ESP-IDF build helper (builds firmware/esp-sdr at 1 Mbaud)
└── src/                             local upstream working clone (gitignored; use firmware/esp-sdr)
```

## 5. Build & flash

Prereqs used here: Windows, ESP-IDF `release/v5.4` at `C:\Projects\esp-idf`
(tools at `C:\Projects\esp-tools`), Python 3.11 with `esptool`, `pyserial`,
`numpy`, `matplotlib`. Fetch the submodule once:

```powershell
git -C C:\Projects\esp-sdr submodule update --init --recursive
```

### 5.1 ESP-SDR firmware (1 Mbaud) → `firmware\esp-sdr\build-1m\`

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\esp-sdr\scripts\build-esp-sdr.ps1

$py = 'C:\Users\buddh\AppData\Local\Programs\Python\Python311\python.exe'
& $py -m esptool --chip esp32 --port COM3 --baud 460800 write_flash `
  0x1000  C:\Projects\esp-sdr\firmware\esp-sdr\build-1m\bootloader\bootloader.bin `
  0x8000  C:\Projects\esp-sdr\firmware\esp-sdr\build-1m\partition_table\partition-table.bin `
  0x10000 C:\Projects\esp-sdr\firmware\esp-sdr\build-1m\esp_sdr.bin
```

No erase needed for switching between the two firmwares. COM3 currently holds
ESP-SDR. (Upstream note: ESP-SDR docs warn Wi-Fi PHY init/calibration “can
still transmit” — it is a receive-capture path, not certified RF-silent.)

### 5.2 Wi-Fi Radio sonifier → restore with

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\esp-sdr\wifi-radio\tools\flash.ps1
```

(Original standalone project lives at `C:\Projects\wifi-radio\`; its README
now carries a correction note pointing here. The copy in `wifi-radio/` is the
same source.)

### 5.3 Host-side runs (ESP-SDR firmware must be on the board)

```powershell
$py = 'C:\Users\buddh\AppData\Local\Programs\Python\Python311\python.exe'
& $py C:\Projects\esp-sdr\host\esp-sdr\espsdr.py --port COM3     # probe + 3 CAP20 bursts
& $py C:\Projects\esp-sdr\host\esp-sdr\survey.py                 # 135-point LO survey
& $py C:\Projects\esp-sdr\host\esp-sdr\capture_ism.py            # ISM stitch + waterfall
& $py C:\Projects\esp-sdr\host\esp-sdr\capture_wide80.py         # 80 MS/s whole-band bursts
& $py C:\Projects\esp-sdr\host\esp-sdr\search_voice.py           # carrier / voice search
& $py C:\Projects\esp-sdr\host\esp-sdr\make_plots.py             # rebuild proof PNGs (offline)
```

## 6. Findings in numbers

- Survey: 135 points × 300 ms in 45.1 s; 79 FFTs/run (~263 FFTs/s). Out-of-band
  medians ≈ −53…−50 dBFS; ISM medians −34.8…−27.8 dBFS (per-LO median over
  bins of the combined spectrum). Response edges ≈1.84–2.75 GHz with slower
  roll-off/dips outside 2.3–2.6 GHz.
- CAP20: 16,380 samples, 40,950 bytes, CRC32-verified; `capture_us=1025` @
  16 MS/s, `206` @ 80 MS/s. Stitched set RMS 0.040–0.657 (quiet↔busy bursts),
  max clip 3.4%. Waterfall: 48 bursts, 20.15 s span, RMS 0.042–0.567.
- 80 MS/s set: 48 bursts, RMS 0.205–1.196, one burst 25% clipped (excluded
  from panel D; 47 used).
- Voice search: coarse 91 LOs (1850–2750 MHz, 10 MHz steps) + fine 55 LOs
  (2388–2496 MHz, 2 MHz steps), 250 ms / 35 FFTs / 13 frames per LO,
  2048-bin FFTs (7.8 kHz). DC-bin and one-bin integer-MHz clock spurs are
  masked (they are LO-relative, e.g. ±1/±2/±4/±6/±8 MHz — internal, not
  signals). No continuous carrier: duty ≈0.1–0.25 in Wi-Fi channels,
  ≈noise floor in gaps (e.g. 2474–2480 MHz), max smoothed 0.25 MHz duty 0.54.
- SPEC scaling mirrors the vendor viewer (`code/step − 84.3` dBFS);
  raw-spectrum scaling uses Hann `(Σw)²` normalisation with per-block
  complex-mean removal. Treating wire Q as negated (`(I, −Q)` → `(I, +Q)`)
  is essential — `decode_iq()` handles it.

## 7. Privacy, safety and licensing

- Host scripts send only receive/setup commands (`SYNC`, `INFO`, `CAPS`,
  `FREQ`, `BANDWIDTH`, `GAIN`, `CAP16/CAP20`, `SPEC`, `RELEASE`, queries).
  No transmit command is issued by our code; the sonifier firmware never
  transmits either (no connect/scan/raw TX).
- No packet payloads or MAC addresses are decoded, printed or stored. The
  sonifier uses only timing/`sig_len`/RSSI; SDR analysis uses only I/Q power
  spectra and envelope statistics.
- `firmware/esp-sdr/` is vendored upstream **ESP-SDR by ESPARGOS, GPL-3.0**
  (`firmware/esp-sdr/LICENSE`); `components/esp-dsp` retains its own license.
  Our host scripts in this repo are original work written for this project
  against the ESP-SDR protocol docs (`firmware/esp-sdr/docs/`).
- The 1 Mbaud change halves the official UART rate because this board’s
  CP2102 cannot sustain 2 Mbaud.

## 8. One-line summary per phase

- **Sonifier:** real packets → synthetic clicks/babble. Works; not speech.
- **ESP-SDR:** real I/Q radio on the original ESP32, ±13–18 MHz snapshots in
  1.85–2.75 GHz through a 1 Mbaud USB-serial link. Works; not a streaming
  receiver, not FM, not voice.
- **ESPsoup:** C5-only gap-free scanner + analog TV video; still no audio
  decoding, still no FM.
