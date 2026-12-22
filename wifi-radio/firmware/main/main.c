/*
 * Wi-Fi Activity Radio (2.4 GHz listen-only sonifier) for original ESP32.
 *
 * Listens to 802.11 frames in promiscuous mode and sonifies ONLY:
 *   - packet timing   (event rhythm -> triggered voices)
 *   - packet length   (rx_ctrl.sig_len -> pitch + decay length)
 *   - signal strength (rx_ctrl.rssi    -> loudness)
 *   - channel         (tuning)
 *
 * It never reads, stores, prints, decodes or forwards MAC addresses or frame
 * payload bytes.  It never transmits: no esp_wifi_connect(), no scan, no
 * beacons, no raw TX.
 *
 * Output: 16 kHz / 16-bit mono PCM over UART0 @ 921600 baud, framed:
 *
 *   byte 0     0xA5
 *   byte 1     0x5A
 *   byte 2     type   (1 = audio block, 2 = stats)
 *   byte 3-4   payload length (little endian)
 *   byte 5-6   sequence number (little endian)
 *   byte 7..   payload
 *   last 2     CRC16-CCITT (poly 0x1021, init 0xFFFF) over type..payload
 *   (header = 7 bytes: magic, type, len, seq)
 *
 * Audio payload (type 1): 320 int16 samples = 20 ms @ 16 kHz.
 * Stats payload (type 2): struct stats_payload_t (14 bytes).
 *
 * Host -> ESP32 commands (ASCII lines on the same UART, '\n' terminated):
 *   CH <1..13>          tune channel
 *   VOL <0..100>        output volume
 *   MODE RADIO|TONE|VOICE
 *                       RADIO = sine clicks, TONE = 440 Hz test tone,
 *                       VOICE = formant-synth vowel babble (synthetic, not
 *                       received speech) whose syllables are triggered and
 *                       shaped by the real packets described above.
 */

#include <math.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <string.h>
#include <stdio.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/uart.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "nvs_flash.h"
#include "esp_log.h"
#include "esp_timer.h"

/* ----------------------------- configuration ---------------------------- */

#define UART_PORT         UART_NUM_0
#define UART_BAUD         921600

#define AUDIO_FS          16000
#define BLOCK_SAMPLES     320               /* 20 ms */
#define BLOCK_BYTES       (BLOCK_SAMPLES * 2)

#define FRAME_HDR         7               /* magic(2) + type(1) + len(2) + seq(2) */
#define MAGIC0            0xA5
#define MAGIC1            0x5A
#define TYPE_AUDIO        1
#define TYPE_STATS        2

#define VOICES            48
#define SINE_BITS         10
#define SINE_SIZE         (1 << SINE_BITS)

#define VOWEL_COUNT       7
#define FORMANT_COUNT     3
#define VOICE_AMP_OFF     0.0005f

#define EVQ_SIZE          256               /* power of two */
#define EVQ_MASK          (EVQ_SIZE - 1)

#define DEFAULT_CHANNEL   6
#define DEFAULT_VOLUME    70

/* ------------------------------------------------------------------ state */

static float s_sine[SINE_SIZE];

typedef struct {
    uint16_t len;
    int8_t   rssi;
    uint8_t  pad;
} event_t;

static event_t s_evq[EVQ_SIZE];
static _Atomic uint32_t s_ev_head;          /* written by sniffer callback */
static _Atomic uint32_t s_ev_tail;          /* written by audio task */
static volatile uint32_t s_drop_count;      /* single writer: callback */

static volatile uint8_t s_channel = DEFAULT_CHANNEL;
static volatile uint8_t s_volume = DEFAULT_VOLUME;
static volatile uint8_t s_mode = 0;         /* 0 radio, 1 tone, 2 voice */

typedef struct {
    uint32_t phase;         /* sine phase (RADIO) / glottal phase (VOICE) */
    uint32_t inc;           /* current phase increment */
    uint32_t inc_end;       /* pitch-glide target increment (VOICE) */
    float    amp;           /* envelope / amplitude */
    float    decay;         /* per-sample envelope decay (RADIO) */
    float    z1[FORMANT_COUNT];   /* formant resonator states (VOICE) */
    float    z2[FORMANT_COUNT];
    float    b0[FORMANT_COUNT];
    float    b2[FORMANT_COUNT];
    float    a1[FORMANT_COUNT];
    float    a2[FORMANT_COUNT];
    float    fric;          /* unvoiced consonant-noise envelope (VOICE) */
    float    fric_decay;
    uint32_t seed;          /* per-voice noise LFSR (VOICE) */
} voice_t;

static voice_t s_voices[VOICES];
static uint32_t s_voice_next;
static uint32_t s_syllable_count;
static uint32_t s_lfsr = 0x12345678u;
static int64_t  s_next_syllable_us;         /* VOICE mode syllable gate */

typedef struct __attribute__((packed)) {
    uint8_t  channel;
    uint8_t  mode;         /* 0 = radio, 1 = test tone, 2 = voice babble */
    uint16_t pps;          /* packets per second in the last window */
    int16_t  rssi_avg;     /* average RSSI in the last window (dBm) */
    int16_t  rssi_max;     /* maximum RSSI in the last window (dBm) */
    uint16_t voices;       /* currently sounding voices */
    uint16_t drops;        /* events dropped by the ring buffer in window */
    uint8_t  volume;       /* current volume 0..100 */
    uint8_t  reserved;
} stats_payload_t;

/* ------------------------------------------------------------- CRC helper */

static uint16_t crc16_update(uint16_t crc, const uint8_t *d, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        crc ^= (uint16_t)d[i] << 8;
        for (int b = 0; b < 8; b++) {
            crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021)
                                 : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

static void send_frame(uint8_t *frame, uint8_t type, uint16_t seq,
                       const uint8_t *payload, uint16_t len)
{
    frame[0] = MAGIC0;
    frame[1] = MAGIC1;
    frame[2] = type;
    frame[3] = (uint8_t)(len & 0xFF);
    frame[4] = (uint8_t)(len >> 8);
    frame[5] = (uint8_t)(seq & 0xFF);
    frame[6] = (uint8_t)(seq >> 8);
    if (payload != NULL && payload != frame + FRAME_HDR) {
        memcpy(frame + FRAME_HDR, payload, len);
    }
    uint16_t crc = crc16_update(0xFFFF, frame + 2, 5);
    crc = crc16_update(crc, frame + FRAME_HDR, len);
    frame[FRAME_HDR + len] = (uint8_t)(crc & 0xFF);
    frame[FRAME_HDR + len + 1] = (uint8_t)(crc >> 8);
    uart_write_bytes(UART_PORT, (const char *)frame, FRAME_HDR + len + 2);
}

/* ------------------------------------------------------- promiscuous sniffer */

/*
 * Runs in the Wi-Fi task.  Reads ONLY rx_ctrl.sig_len and rx_ctrl.rssi.
 * The payload pointer is never dereferenced.
 */
static void wifi_sniffer_cb(void *buf, wifi_promiscuous_pkt_type_t type)
{
    (void)type;
    const wifi_promiscuous_pkt_t *pkt = (const wifi_promiscuous_pkt_t *)buf;

    uint32_t head = atomic_load_explicit(&s_ev_head, memory_order_relaxed);
    uint32_t tail = atomic_load_explicit(&s_ev_tail, memory_order_acquire);
    if ((head - tail) >= EVQ_SIZE) {
        s_drop_count++;
        return;
    }

    event_t *e = &s_evq[head & EVQ_MASK];
    e->len = pkt->rx_ctrl.sig_len;
    e->rssi = pkt->rx_ctrl.rssi;
    e->pad = 0;

    atomic_store_explicit(&s_ev_head, head + 1, memory_order_release);
}

/* --------------------------------------------------------------- synthesis */

/*
 * VOICE mode: each real packet starts one synthetic "syllable" (a formant
 * babble voice).  This is NOT received or decoded speech -- it is a
 * vocoder-like instrument driven by packet metadata:
 *   packet length -> vowel, glottal pitch (95..215 Hz) and syllable length
 *   RSSI          -> loudness
 *   packet timing -> rhythm: an activity-adaptive syllable gate (about
 *                    70-110 ms on busy air, up to ~210-240 ms when sparse,
 *                    plus occasional word-like pauses) keeps the rate at a
 *                    speech-like few syllables/s instead of buzzing.
 * The vowel sequence is a deterministic hash of length/RSSI/counter; no
 * frame contents are touched.
 */
static const float kVowels[VOWEL_COUNT][FORMANT_COUNT] = {
    {730.0f, 1090.0f, 2440.0f},   /* "ah" */
    {270.0f, 2290.0f, 3010.0f},   /* "ee" */
    {570.0f,  840.0f, 2410.0f},   /* "oh" */
    {530.0f, 1840.0f, 2480.0f},   /* "eh" */
    {300.0f,  870.0f, 2240.0f},   /* "oo" */
    {390.0f, 1990.0f, 2550.0f},   /* "ih" */
    {660.0f, 1720.0f, 2410.0f},   /* "ae" */
};
static const float kBandwidth[FORMANT_COUNT] = {80.0f, 100.0f, 140.0f};
static const float kFormantGain[FORMANT_COUNT] = {1.00f, 0.55f, 0.32f};

static inline uint32_t lfsr_step(void)
{
    s_lfsr ^= s_lfsr << 13;
    s_lfsr ^= s_lfsr >> 17;
    s_lfsr ^= s_lfsr << 5;
    return s_lfsr;
}

static int voice_alloc(void)
{
    for (int i = 0; i < VOICES; i++) {
        int j = (int)((s_voice_next + (uint32_t)i) % VOICES);
        voice_t *v = &s_voices[j];
        if (v->amp <= VOICE_AMP_OFF && v->fric <= VOICE_AMP_OFF) {
            s_voice_next = (uint32_t)((j + 1) % VOICES);
            return j;
        }
    }
    int idx = (int)(s_voice_next % VOICES);     /* steal round-robin */
    s_voice_next = (uint32_t)((idx + 1) % VOICES);
    return idx;
}

/* RADIO mode: one decaying sine blip per packet. */
static void voice_trigger(uint16_t len, int8_t rssi)
{
    int idx = voice_alloc();

    /* length -> pitch: 20..1500 bytes maps logarithmically to 250..2828 Hz */
    float l = (float)len;
    if (l < 20.0f)   l = 20.0f;
    if (l > 1500.0f) l = 1500.0f;
    float x = log2f(l / 20.0f) / log2f(1500.0f / 20.0f);   /* 0..1 */
    float freq = 250.0f * exp2f(x * 3.5f);

    /* rssi -> loudness: -95 dBm .. -40 dBm */
    float t = ((float)rssi + 95.0f) / 55.0f;
    if (t < 0.0f) t = 0.0f;
    if (t > 1.0f) t = 1.0f;
    float amp = 0.06f + 0.94f * t * t;

    /* longer packets ring longer: 8..30 ms exponential decay */
    float tau = 0.008f + (l / 1500.0f) * 0.022f;

    s_voices[idx].phase = 0;
    s_voices[idx].inc = (uint32_t)(freq * 4294967296.0 / (double)AUDIO_FS);
    s_voices[idx].amp = amp;
    s_voices[idx].decay = expf(-1.0f / (tau * (float)AUDIO_FS));
    s_voices[idx].fric = 0.0f;
}

/* VOICE mode: one formant-synth vowel syllable per packet. */
static void syllable_trigger(uint16_t len, int8_t rssi)
{
    int idx = voice_alloc();
    voice_t *v = &s_voices[idx];

    float l = (float)len;
    if (l < 20.0f)   l = 20.0f;
    if (l > 1500.0f) l = 1500.0f;
    float x = log2f(l / 20.0f) / 6.228819f;        /* log2(1500/20) -> 0..1 */
    if (x < 0.0f) x = 0.0f;
    if (x > 1.0f) x = 1.0f;

    uint32_t rnd = lfsr_step();
    uint32_t rnd2 = lfsr_step();

    /* length -> fundamental pitch 215..95 Hz, +-3% detune */
    float f0 = (215.0f - 120.0f * x) * (0.97f + 0.06f * (float)(rnd & 0xFF) / 255.0f);

    /* rssi -> loudness: -95 dBm .. -40 dBm */
    float t = ((float)rssi + 95.0f) / 55.0f;
    if (t < 0.0f) t = 0.0f;
    if (t > 1.0f) t = 1.0f;
    /* steep RSSI loudness: weak distant packets mutter, near packets speak up */
    float amp = 0.18f + 0.82f * t * sqrtf(t);

    /* longer packets hold the vowel longer: 80..180 ms */
    float tau = 0.080f + (l / 1500.0f) * 0.100f;

    /* vowel selection from length, RSSI and a running counter */
    uint32_t sel = (uint32_t)len * 7u + (uint32_t)(uint8_t)rssi + s_syllable_count * 5u;
    s_syllable_count++;
    const float *vf = kVowels[sel % VOWEL_COUNT];

    /* 3 parallel 2nd-order band-pass formant resonators (RBJ) */
    for (int k = 0; k < FORMANT_COUNT; k++) {
        float fc = vf[k];
        float q = fc / kBandwidth[k];
        float w0 = 6.283185307f * fc / (float)AUDIO_FS;
        float alpha = sinf(w0) / (2.0f * q);
        float a0 = 1.0f + alpha;
        v->b0[k] = alpha / a0;
        v->b2[k] = -alpha / a0;
        v->a1[k] = -2.0f * cosf(w0) / a0;
        v->a2[k] = (1.0f - alpha) / a0;
        v->z1[k] = 0.0f;
        v->z2[k] = 0.0f;
    }

    v->phase = 0;
    v->inc = (uint32_t)(f0 * 4294967296.0 / (double)AUDIO_FS);
    v->inc_end = (uint32_t)(f0 * 0.92f * 4294967296.0 / (double)AUDIO_FS);
    v->amp = amp;
    v->decay = expf(-1.0f / (tau * (float)AUDIO_FS));

    /* ~25% of syllables open with a brief unvoiced hiss (s/sh/t-like) */
    if ((rnd2 % 100u) < 25u) {
        v->fric = amp * (0.25f + 0.35f * (float)((rnd2 >> 8) & 0xFF) / 255.0f);
    } else {
        v->fric = 0.0f;
    }
    v->fric_decay = expf(-1.0f / (0.022f * (float)AUDIO_FS));
    v->seed = lfsr_step() | 1u;
}

/* Render one 16 kHz sample of the currently active VOICE-mode syllables. */
static float voice_render_sample(void)
{
    float mix = 0.0f;
    for (int i = 0; i < VOICES; i++) {
        voice_t *v = &s_voices[i];
        if (v->amp <= VOICE_AMP_OFF && v->fric <= VOICE_AMP_OFF) {
            continue;
        }

        uint32_t p = v->phase;
        /* slight falling intonation: glide pitch increment toward inc_end */
        v->inc = (uint32_t)((float)v->inc +
                            ((float)v->inc_end - (float)v->inc) * 0.00025f);
        uint32_t now = p + v->inc;
        v->phase = now;

        /* glottal source: one unit pulse per pitch period */
        float x = (now < p) ? v->amp : 0.0f;

        for (int k = 0; k < FORMANT_COUNT; k++) {
            float y = v->b0[k] * x + v->z1[k];
            v->z1[k] = -v->a1[k] * y + v->z2[k];
            v->z2[k] = v->b2[k] * x - v->a2[k] * y;
            mix += y * kFormantGain[k];
        }

        if (v->fric > VOICE_AMP_OFF) {
            uint32_t s = v->seed;
            s ^= s << 13;
            s ^= s >> 17;
            s ^= s << 5;
            v->seed = s;
            float ns = (float)(s & 0xFFFF) * (2.0f / 65535.0f) - 1.0f;
            mix += ns * v->fric;
            v->fric *= v->fric_decay;
        } else {
            v->fric = 0.0f;
        }

        v->amp *= v->decay;
        if (v->amp < VOICE_AMP_OFF && v->fric < VOICE_AMP_OFF) {
            v->amp = 0.0f;
            v->fric = 0.0f;
        }
    }
    return mix;
}

/* ----------------------------------------------------------------- command */

static void handle_cmd(const char *cmd)
{
    int v;
    if (sscanf(cmd, "CH %d", &v) == 1) {
        if (v >= 1 && v <= 13) {
            if (esp_wifi_set_channel((uint8_t)v, WIFI_SECOND_CHAN_NONE) == ESP_OK) {
                s_channel = (uint8_t)v;
            }
        }
    } else if (sscanf(cmd, "VOL %d", &v) == 1) {
        if (v < 0) v = 0;
        if (v > 100) v = 100;
        s_volume = (uint8_t)v;
    } else if (strncmp(cmd, "MODE", 4) == 0) {
        if (strstr(cmd, "TONE")) {
            s_mode = 1;
        } else if (strstr(cmd, "VOICE")) {
            s_mode = 2;
        } else if (strstr(cmd, "RADIO")) {
            s_mode = 0;
        }
    }
}

static void cmd_task(void *arg)
{
    (void)arg;
    char line[64];
    int pos = 0;

    while (1) {
        uint8_t c;
        int n = uart_read_bytes(UART_PORT, &c, 1, pdMS_TO_TICKS(50));
        if (n <= 0) {
            continue;
        }
        if (c == '\r' || c == '\n') {
            if (pos > 0) {
                line[pos] = '\0';
                handle_cmd(line);
                pos = 0;
            }
        } else if (pos < (int)sizeof(line) - 1) {
            line[pos++] = (char)c;
        }
    }
}

/* -------------------------------------------------------------- audio task */

static void audio_task(void *arg)
{
    (void)arg;

    static uint8_t frame[FRAME_HDR + BLOCK_BYTES + 2];
    static int16_t pcm[BLOCK_SAMPLES];      /* aligned sample buffer */

    uint32_t seq_audio = 0;
    uint32_t seq_stats = 0;
    float vol_smooth = (float)s_volume / 100.0f;
    float noise_env = 0.0f;
    float activity_env = 0.0f;      /* smoothed packet activity, 1.0 = 80 pkt/s */
    uint32_t tone_phase = 0;
    uint8_t prev_mode = 0;

    int64_t win_start_us = esp_timer_get_time();
    uint32_t win_pkts = 0;
    uint32_t win_drops = 0;
    int64_t win_rssi_sum = 0;
    int win_rssi_max = -128;
    uint32_t drops_seen = 0;

    TickType_t last_wake = xTaskGetTickCount();

    while (1) {
        /* ---- drain packet events ------------------------------------- */
        int ev_in_block = 0;
        uint32_t tail = atomic_load_explicit(&s_ev_tail, memory_order_relaxed);
        uint32_t head = atomic_load_explicit(&s_ev_head, memory_order_acquire);
        uint8_t mode = s_mode;
        int64_t now_us = esp_timer_get_time();
        while (tail != head) {
            const event_t *e = &s_evq[tail & EVQ_MASK];
            if (mode == 0) {
                voice_trigger(e->len, e->rssi);
            } else if (mode == 2 && now_us >= s_next_syllable_us) {
                /* one syllable per gate interval -> speech-like syllable rate.
                 * Busy air = short gaps (rapid chatter), sparse air = muttering. */
                syllable_trigger(e->len, e->rssi);
                uint32_t r = lfsr_step();
                int64_t gap = 70000 + (int64_t)((1.0f - activity_env) * 140000.0f)
                              + (int64_t)(r % 30000u);
                if (((r >> 16) % 100u) < 12u) {
                    gap += 200000;                      /* occasional word pause */
                }
                s_next_syllable_us = now_us + gap;
            }
            win_pkts++;
            ev_in_block++;
            win_rssi_sum += e->rssi;
            if (e->rssi > win_rssi_max) {
                win_rssi_max = e->rssi;
            }
            tail++;
        }
        atomic_store_explicit(&s_ev_tail, tail, memory_order_release);

        uint32_t drops_now = s_drop_count;
        win_drops += drops_now - drops_seen;
        drops_seen = drops_now;

        /* ---- mode change housekeeping -------------------------------- */
        if (mode != prev_mode) {
            for (int i = 0; i < VOICES; i++) {
                s_voices[i].amp = 0.0f;
                s_voices[i].fric = 0.0f;
            }
            s_next_syllable_us = 0;
        }
        prev_mode = mode;

        /* ---- control smoothing --------------------------------------- */
        float vt = (float)s_volume / 100.0f;
        vol_smooth += (vt - vol_smooth) * 0.25f;

        float target = (float)ev_in_block / 8.0f;
        if (target > 1.0f) target = 1.0f;
        noise_env += (target - noise_env) * 0.20f;

        float act = (float)ev_in_block / 1.6f;      /* 80 pkt/s -> 1.0 */
        if (act > 1.0f) act = 1.0f;
        activity_env += (act - activity_env) * 0.10f;

        /* ---- synthesise 320 samples ---------------------------------- */
        if (mode == 1) {
            /* Stage-1 style test tone: 440 Hz */
            const uint32_t inc = (uint32_t)(440.0 * 4294967296.0 / (double)AUDIO_FS);
            for (int n = 0; n < BLOCK_SAMPLES; n++) {
                float s = s_sine[tone_phase >> (32 - SINE_BITS)] * 0.35f * vol_smooth;
                tone_phase += inc;
                pcm[n] = (int16_t)(s * 32767.0f);
            }
        } else if (mode == 2) {
            /* VOICE mode: formant-synth vowel babble driven by packets */
            for (int n = 0; n < BLOCK_SAMPLES; n++) {
                float mix = voice_render_sample();
                s_lfsr ^= s_lfsr << 13;
                s_lfsr ^= s_lfsr >> 17;
                s_lfsr ^= s_lfsr << 5;
                float ns = (float)(s_lfsr & 0xFFFF) * (2.0f / 65535.0f) - 1.0f;
                mix += ns * (0.0004f + 0.0015f * noise_env);   /* ~-56 dBFS idle hiss */

                /* 8x makeup gain calibrated on real air; tanh is the safety limiter */
                mix = tanhf(mix * 8.0f * vol_smooth);
                pcm[n] = (int16_t)(mix * 32767.0f);
            }
        } else {
            for (int n = 0; n < BLOCK_SAMPLES; n++) {
                float mix = 0.0f;
                for (int i = 0; i < VOICES; i++) {
                    voice_t *v = &s_voices[i];
                    if (v->amp > 0.0005f) {
                        mix += s_sine[v->phase >> (32 - SINE_BITS)] * v->amp;
                        v->phase += v->inc;
                        v->amp *= v->decay;
                    }
                }
                /* gentle band-limited-ish "static" that swells with activity */
                s_lfsr ^= s_lfsr << 13;
                s_lfsr ^= s_lfsr >> 17;
                s_lfsr ^= s_lfsr << 5;
                float ns = (float)(s_lfsr & 0xFFFF) * (2.0f / 65535.0f) - 1.0f;
                mix += ns * (0.010f + 0.09f * noise_env);

                mix *= vol_smooth * 0.38f;
                if (mix > 0.99f)       mix = 0.99f;
                else if (mix < -0.99f) mix = -0.99f;
                pcm[n] = (int16_t)(mix * 32767.0f);
            }
        }

        /* ---- send audio frame ---------------------------------------- */
        send_frame(frame, TYPE_AUDIO, (uint16_t)seq_audio,
                   (const uint8_t *)pcm, BLOCK_BYTES);
        seq_audio++;

        /* ---- stats frame every 250 ms -------------------------------- */
        int64_t now = esp_timer_get_time();
        if (now - win_start_us >= 250000) {
            int64_t dt = now - win_start_us;
            stats_payload_t st;
            memset(&st, 0, sizeof(st));
            st.channel = s_channel;
            st.mode = mode;
            st.pps = (uint16_t)((win_pkts * 1000000LL) / dt);
            st.rssi_avg = win_pkts ? (int16_t)(win_rssi_sum / (int64_t)win_pkts) : 0;
            st.rssi_max = (win_rssi_max == -128) ? 0 : (int16_t)win_rssi_max;
            uint16_t active = 0;
            for (int i = 0; i < VOICES; i++) {
                if (s_voices[i].amp > VOICE_AMP_OFF || s_voices[i].fric > VOICE_AMP_OFF) {
                    active++;
                }
            }
            st.voices = active;
            st.drops = (uint16_t)(win_drops > 65535 ? 65535 : win_drops);
            st.volume = s_volume;
            st.reserved = 0;

            static uint8_t sframe[FRAME_HDR + sizeof(stats_payload_t) + 2];
            send_frame(sframe, TYPE_STATS, (uint16_t)seq_stats,
                       (const uint8_t *)&st, (uint16_t)sizeof(st));
            seq_stats++;

            win_start_us = now;
            win_pkts = 0;
            win_drops = 0;
            win_rssi_sum = 0;
            win_rssi_max = -128;
        }

        vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(20));
    }
}

/* ----------------------------------------------------------------- app_main */

void app_main(void)
{
    /* silence ESP-IDF logging completely: UART0 is our binary audio link */
    esp_log_level_set("*", ESP_LOG_NONE);

    for (int i = 0; i < SINE_SIZE; i++) {
        s_sine[i] = sinf(6.283185307179586f * (float)i / (float)SINE_SIZE);
    }

    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    /* UART0: 921600 8N1, default console pins (GPIO1 TX / GPIO3 RX) */
    uart_config_t ucfg = {
        .baud_rate = UART_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install(UART_PORT, 4096, 4096, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(UART_PORT, &ucfg));

    /* Wi-Fi: station mode, never connect, promiscuous listen only */
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t wcfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&wcfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));

    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(wifi_sniffer_cb));
    wifi_promiscuous_filter_t filt = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT |
                       WIFI_PROMIS_FILTER_MASK_DATA |
                       WIFI_PROMIS_FILTER_MASK_CTRL,
    };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filt));
    ESP_ERROR_CHECK(esp_wifi_set_channel(s_channel, WIFI_SECOND_CHAN_NONE));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));

    xTaskCreatePinnedToCore(audio_task, "audio", 6144, NULL, 6, NULL, 1);
    xTaskCreatePinnedToCore(cmd_task, "cmd", 3072, NULL, 4, NULL, 0);
}
