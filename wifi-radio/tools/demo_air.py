"""Live air demo: tune between an empty channel (8) and a busy channel (5).

Plays the sonified real 802.11 traffic through the laptop speakers while
recording to captures/air_demo_ch8_vs_ch5.wav, then prints per-second RMS.

Run:  python tools\\demo_air.py
"""
import os, sys, time, threading, wave, struct, math
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "host"))
import player as p

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "captures")
os.makedirs(OUT_DIR, exist_ok=True)
WAV = os.path.join(OUT_DIR, "air_demo_ch8_vs_ch5.wav")

args = p.parse_args([
    "--port", "COM3",
    "--channel", "8",
    "--volume", "80",
    "--duration", "23.0",
    "--record", WAV,
])
pl = p.RadioPlayer(args)

TIMELINE = [(8, 4.0), (5, 4.0), (8, 4.0), (5, 4.0), (8, 4.0)]  # 20 s of audio

def scenario():
    # wait until audio frames are actually flowing (board may reset on open)
    while pl.audio_blocks < 2 and not pl.stop.is_set():
        time.sleep(0.05)
    time.sleep(0.25)
    for ch, dur in TIMELINE:
        pl.set_channel(ch)
        print(f"  >>> tuned to CH {ch:02d} for {dur:.0f}s", flush=True)
        time.sleep(dur)
    pl.stop.set()

threading.Thread(target=scenario, daemon=True).start()
pl.run()

# ---- analyze the captured WAV ----
with wave.open(WAV, "rb") as w:
    sr = w.getframerate()
    nch = w.getnchannels()
    sw = w.getsampwidth()
    raw = w.readframes(w.getnframes())
samples = struct.unpack(f"<{len(raw)//2}h", raw)
print(f"\nWAV: {os.path.abspath(WAV)}")
print(f"     {len(samples)} samples, {sr} Hz, {nch} ch, {sw*8}-bit, {len(samples)/sr:.2f} s")
print("\nper-second loudness of the audio you just heard:")
print(" sec |  RMS (FS) | peak")
for s in range(int(len(samples) / sr) + 1):
    seg = samples[s * sr:(s + 1) * sr]
    if not seg:
        break
    rms = math.sqrt(sum(x * x for x in seg) / len(seg))
    peak = max(abs(x) for x in seg)
    print(f"{s:4d} | {rms:9.1f} | {peak:5d}")
