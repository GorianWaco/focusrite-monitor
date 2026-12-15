/* Efekty głosu jak bloki Helixa. Każdy ma port On i swoje suwaki.
   Zakresy suwaków są takie same jak FxParam w eq_chain.py.
   Kolejność: auto-tune, wysokość, Twin Harmony, Crisp, bramka, kompresor,
   de-esser, saturacja, echo, pogłos, limiter. */
#include <ladspa.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#ifdef HAVE_RNNOISE
#include <rnnoise.h>
#endif

#define RADIO_ID 48421017
#define COMBS 4
#define ALLPASSES 2
#define RN_MAX 1024

enum {
    PORT_IN = 0,
    PORT_OUT,
    PORT_GATE_ON,
    PORT_GATE_THR,
    PORT_GATE_DECAY,
    PORT_GATE_HOLD,
    PORT_CRISP_ON,
    PORT_CRISP_AMT,
    PORT_COMP_ON,
    PORT_COMP_THR,
    PORT_COMP_RATIO,
    PORT_COMP_ATK,
    PORT_COMP_REL,
    PORT_COMP_MIX,
    PORT_COMP_LEVEL,
    PORT_LIM_ON,
    PORT_LIM_THR,
    PORT_LIM_REL,
    PORT_LIM_LEVEL,
    PORT_SAT_ON,
    PORT_SAT_DRIVE,
    PORT_SAT_BASS,
    PORT_SAT_MID,
    PORT_SAT_TREBLE,
    PORT_SAT_LEVEL,
    PORT_REV_ON,
    PORT_REV_DECAY,
    PORT_REV_PRE,
    PORT_REV_LO,
    PORT_REV_HI,
    PORT_REV_MIX,
    PORT_REV_LEVEL,
    PORT_PITCH_ON,
    PORT_PITCH_INT,
    PORT_PITCH_MIX,
    PORT_PITCH_LEVEL,
    PORT_DEESS_ON,
    PORT_DEESS_THR,
    PORT_DEESS_RANGE,
    PORT_DEESS_FREQ,
    PORT_TUNE_ON,
    PORT_TUNE_SPEED,
    PORT_TUNE_AMT,
    PORT_TUNE_KEY,
    PORT_TUNE_SCALE,
    PORT_ECHO_ON,
    PORT_ECHO_TIME,
    PORT_ECHO_FB,
    PORT_ECHO_MIX,
    PORT_ECHO_TONE,
    PORT_ECHO_LEVEL,
    PORT_HARM_ON,
    PORT_HARM_KEY,
    PORT_HARM_SCALE,
    PORT_HARM_V1,
    PORT_HARM_V2,
    PORT_HARM_MIX,
    PORT_HARM_LEVEL,
    PORT_COUNT
};

#define CTRL_COUNT (PORT_COUNT - 2)

typedef struct {
    float *buf;
    int len;
    int pos;
    float filter;
    float feedback;
    float damp;
} Comb;

typedef struct {
    float *buf;
    int len;
    int pos;
    float feedback;
} Allpass;

typedef struct {
    LADSPA_Data *p[PORT_COUNT];
    unsigned long rate;
    float now[CTRL_COUNT];
    float smooth;
    float gate_env;
    float gate_gain;
    int gate_hold;
    float gate_was;
    float gate_open_coef;
    float gate_env_att;
    float gate_env_rel;
    float gate_det_hp;
    float gate_det_lp;
    float gate_det_hp_coef;
    float gate_det_lp_coef;
    float *gate_delay;
    int gate_delay_len;
    int gate_pos;
    float crisp_vad;
    float crisp_split[3];
    float crisp_env[4];
    float crisp_noise[4];
    float crisp_c0;
    float crisp_c1;
    float crisp_c2;
    float crisp_env_att;
    float crisp_env_rel;
    float crisp_noise_up;
    float crisp_noise_down;
#ifdef HAVE_RNNOISE
    DenoiseState *denoise;
    float *rn_in;
    float *rn_out;
    int rn_frame;
    int rn_fill;
    int rn_primed;
#endif
    float comp_env;
    float deess_lp1;
    float deess_lp2;
    float deess_coef;
    float deess_env;
    float deess_att;
    float deess_rel;
    float limit_env;
    float limit_att;
    float bass_lp;
    float bass_coef;
    float mid_slow;
    float mid_fast;
    float mid_slow_coef;
    float mid_fast_coef;
    float treb_lp;
    float treb_coef;
    float rev_lp;
    float rev_hp;
    float *pre_buf;
    int pre_len;
    int pre_pos;
    float *pitch_buf;
    unsigned long pitch_mask;
    unsigned long pitch_write;
    float pitch_phase;
    float pitch_window;
    float tune_phase;
    float harm1_phase;
    float harm2_phase;
    int detect_hop;
    int detect_count;
    float detect_f0;
    float detect_midi;
    float detect_voiced;
    float tune_shift;
    float *echo_buf;
    int echo_len;
    int echo_pos;
    float echo_lp;
    Comb comb[COMBS];
    Allpass allpass[ALLPASSES];
} Radio;

static float db_to_lin(float db) {
    return powf(10.0f, db / 20.0f);
}

static float follow(float env, float sample, float att, float rel) {
    float peak = fabsf(sample);
    float coef = peak > env ? att : rel;
    return env + coef * (peak - env);
}

static float port_value(const LADSPA_Data *port) {
    float value = port != NULL ? *port : 0.0f;
    if (value < 0.0f) {
        return 0.0f;
    }
    if (value > 1.0f) {
        return 1.0f;
    }
    return value;
}

static float knob(const Radio *r, int port) {
    return r->now[port - 2];
}

static float span(const Radio *r, int port, float lo, float hi) {
    return lo + knob(r, port) * (hi - lo);
}

static float lp_coef(float freq, unsigned long rate) {
    return 1.0f - expf(-2.0f * (float)M_PI * freq / (float)rate);
}

static float coef_ms(float ms, unsigned long rate) {
    float sec = ms * 0.001f;
    if (sec < 1.0e-4f) {
        sec = 1.0e-4f;
    }
    return 1.0f - expf(-1.0f / (sec * (float)rate));
}

static int make_comb(Comb *comb, unsigned long rate, int base) {
    int len = (int)((float)base * (float)rate / 48000.0f);
    if (len < 8) {
        len = 8;
    }
    comb->buf = calloc((size_t)len, sizeof(float));
    comb->len = len;
    comb->pos = 0;
    comb->filter = 0.0f;
    comb->feedback = 0.7f;
    comb->damp = 0.25f;
    return comb->buf != NULL;
}

static int make_allpass(Allpass *allpass, unsigned long rate, int base) {
    int len = (int)((float)base * (float)rate / 48000.0f);
    if (len < 8) {
        len = 8;
    }
    allpass->buf = calloc((size_t)len, sizeof(float));
    allpass->len = len;
    allpass->pos = 0;
    allpass->feedback = 0.5f;
    return allpass->buf != NULL;
}

static void radio_free(Radio *r) {
    int i;
    if (r == NULL) {
        return;
    }
    for (i = 0; i < COMBS; i++) {
        free(r->comb[i].buf);
    }
    for (i = 0; i < ALLPASSES; i++) {
        free(r->allpass[i].buf);
    }
    free(r->pitch_buf);
    free(r->pre_buf);
    free(r->gate_delay);
    free(r->echo_buf);
#ifdef HAVE_RNNOISE
    if (r->denoise != NULL) {
        rnnoise_destroy(r->denoise);
    }
    free(r->rn_in);
    free(r->rn_out);
#endif
    free(r);
}

static void radio_reset(Radio *r) {
    int i;
    r->gate_env = 0.0f;
    r->gate_gain = 1.0f;
    r->gate_hold = 0;
    r->gate_was = 0.0f;
    r->gate_det_hp = 0.0f;
    r->gate_det_lp = 0.0f;
    r->gate_pos = 0;
    r->crisp_vad = 0.0f;
    memset(r->crisp_split, 0, sizeof(r->crisp_split));
    memset(r->crisp_env, 0, sizeof(r->crisp_env));
    memset(r->crisp_noise, 0, sizeof(r->crisp_noise));
#ifdef HAVE_RNNOISE
    r->rn_fill = 0;
    r->rn_primed = 0;
    if (r->rn_in != NULL && r->rn_frame > 0) {
        memset(r->rn_in, 0, (size_t)r->rn_frame * sizeof(float));
    }
    if (r->rn_out != NULL && r->rn_frame > 0) {
        memset(r->rn_out, 0, (size_t)r->rn_frame * sizeof(float));
    }
#endif
    r->comp_env = 0.0f;
    r->deess_lp1 = 0.0f;
    r->deess_lp2 = 0.0f;
    r->deess_env = 0.0f;
    r->limit_env = 0.0f;
    r->bass_lp = 0.0f;
    r->mid_slow = 0.0f;
    r->mid_fast = 0.0f;
    r->treb_lp = 0.0f;
    r->rev_lp = 0.0f;
    r->rev_hp = 0.0f;
    r->pre_pos = 0;
    r->pitch_phase = 0.0f;
    r->tune_phase = 0.0f;
    r->harm1_phase = 0.0f;
    r->harm2_phase = 0.0f;
    r->pitch_write = 0;
    r->detect_count = 0;
    r->detect_f0 = 0.0f;
    r->detect_midi = 0.0f;
    r->detect_voiced = 0.0f;
    r->tune_shift = 0.0f;
    r->echo_pos = 0;
    r->echo_lp = 0.0f;
    for (i = 0; i < CTRL_COUNT; i++) {
        r->now[i] = 0.0f;
    }
    if (r->pitch_buf != NULL) {
        memset(r->pitch_buf, 0, ((size_t)r->pitch_mask + 1) * sizeof(float));
    }
    if (r->pre_buf != NULL) {
        memset(r->pre_buf, 0, (size_t)r->pre_len * sizeof(float));
    }
    if (r->gate_delay != NULL) {
        memset(r->gate_delay, 0, (size_t)r->gate_delay_len * sizeof(float));
    }
    if (r->echo_buf != NULL) {
        memset(r->echo_buf, 0, (size_t)r->echo_len * sizeof(float));
    }
    for (i = 0; i < COMBS; i++) {
        r->comb[i].pos = 0;
        r->comb[i].filter = 0.0f;
        if (r->comb[i].buf != NULL) {
            memset(r->comb[i].buf, 0, (size_t)r->comb[i].len * sizeof(float));
        }
    }
    for (i = 0; i < ALLPASSES; i++) {
        r->allpass[i].pos = 0;
        if (r->allpass[i].buf != NULL) {
            memset(r->allpass[i].buf, 0, (size_t)r->allpass[i].len * sizeof(float));
        }
    }
}

static LADSPA_Handle instantiate(const LADSPA_Descriptor *desc, unsigned long rate) {
    Radio *r = calloc(1, sizeof(Radio));
    unsigned long window;
    unsigned long size;
    int i;
    static const int comb_base[COMBS] = {1789, 1993, 2111, 2251};
    static const int allpass_base[ALLPASSES] = {225, 556};
    if (r == NULL || rate < 1000) {
        free(r);
        return NULL;
    }
    (void)desc;
    r->rate = rate;
    r->smooth = 1.0f - expf(-1.0f / (0.030f * (float)rate));
    r->deess_coef = lp_coef(3000.0f, rate);
    r->deess_att = coef_ms(3.0f, rate);
    r->deess_rel = coef_ms(50.0f, rate);
    r->gate_open_coef = coef_ms(3.0f, rate);
    r->gate_env_att = coef_ms(2.0f, rate);
    r->gate_env_rel = coef_ms(45.0f, rate);
    r->gate_det_hp_coef = lp_coef(80.0f, rate);
    r->gate_det_lp_coef = lp_coef(4000.0f, rate);
    r->gate_delay_len = (int)(0.006f * (float)rate);
    if (r->gate_delay_len < 8) {
        r->gate_delay_len = 8;
    }
    r->crisp_c0 = lp_coef(300.0f, rate);
    r->crisp_c1 = lp_coef(1000.0f, rate);
    r->crisp_c2 = lp_coef(3500.0f, rate);
    r->crisp_env_att = coef_ms(4.0f, rate);
    r->crisp_env_rel = coef_ms(40.0f, rate);
    r->crisp_noise_up = coef_ms(1200.0f, rate);
    r->crisp_noise_down = coef_ms(180.0f, rate);
    r->limit_att = coef_ms(1.0f, rate);
    r->bass_coef = lp_coef(150.0f, rate);
    r->mid_slow_coef = lp_coef(450.0f, rate);
    r->mid_fast_coef = lp_coef(2200.0f, rate);
    r->treb_coef = lp_coef(3800.0f, rate);
    window = (unsigned long)(0.042f * (float)rate);
    if (window < 256) {
        window = 256;
    }
    size = 1;
    while (size < window * 2) {
        size <<= 1;
    }
    r->pitch_window = (float)(size / 2);
    r->pitch_mask = size - 1;
    r->pitch_buf = calloc(size, sizeof(float));
    r->pre_len = (int)(0.100f * (float)rate) + 2;
    if (r->pre_len < 8) {
        r->pre_len = 8;
    }
    r->pre_buf = calloc((size_t)r->pre_len, sizeof(float));
    r->gate_delay = calloc((size_t)r->gate_delay_len, sizeof(float));
    r->echo_len = (int)(1.00f * (float)rate) + 2;
    if (r->echo_len < 64) {
        r->echo_len = 64;
    }
    r->echo_buf = calloc((size_t)r->echo_len, sizeof(float));
    r->detect_hop = (int)(0.006f * (float)rate);
    if (r->detect_hop < 64) {
        r->detect_hop = 64;
    }
    if (r->pitch_buf == NULL || r->pre_buf == NULL || r->gate_delay == NULL ||
        r->echo_buf == NULL) {
        radio_free(r);
        return NULL;
    }
#ifdef HAVE_RNNOISE
    r->rn_frame = rnnoise_get_frame_size();
    if (r->rn_frame < 80 || r->rn_frame > RN_MAX) {
        r->rn_frame = 480;
    }
    r->denoise = rnnoise_create(NULL);
    r->rn_in = calloc((size_t)r->rn_frame, sizeof(float));
    r->rn_out = calloc((size_t)r->rn_frame, sizeof(float));
    if (r->denoise == NULL || r->rn_in == NULL || r->rn_out == NULL) {
        if (r->denoise != NULL) {
            rnnoise_destroy(r->denoise);
            r->denoise = NULL;
        }
        free(r->rn_in);
        free(r->rn_out);
        r->rn_in = NULL;
        r->rn_out = NULL;
        r->rn_frame = 0;
    }
#endif
    for (i = 0; i < COMBS; i++) {
        if (!make_comb(&r->comb[i], rate, comb_base[i])) {
            radio_free(r);
            return NULL;
        }
    }
    for (i = 0; i < ALLPASSES; i++) {
        if (!make_allpass(&r->allpass[i], rate, allpass_base[i])) {
            radio_free(r);
            return NULL;
        }
    }
    radio_reset(r);
    return r;
}

static void connect_port(LADSPA_Handle handle, unsigned long port, LADSPA_Data *data) {
    Radio *r = handle;
    if (port < PORT_COUNT) {
        r->p[port] = data;
    }
}

static void activate(LADSPA_Handle handle) {
    radio_reset(handle);
}

static float pitch_read(const Radio *r, float delay) {
    float pos = (float)r->pitch_write - delay;
    unsigned long i;
    unsigned long j;
    float frac;
    while (pos < 0.0f) {
        pos += (float)(r->pitch_mask + 1);
    }
    i = (unsigned long)pos;
    frac = pos - (float)i;
    i &= r->pitch_mask;
    j = (i + 1) & r->pitch_mask;
    return r->pitch_buf[i] * (1.0f - frac) + r->pitch_buf[j] * frac;
}

static void pitch_put(Radio *r, float x) {
    r->pitch_buf[r->pitch_write] = x;
}

static void pitch_advance(Radio *r) {
    r->pitch_write = (r->pitch_write + 1) & r->pitch_mask;
}

static float pitch_voice(Radio *r, float *phase, float semis) {
    float ratio = exp2f(semis / 12.0f);
    float window = r->pitch_window;
    float phase2;
    float fade;
    *phase += 1.0f - ratio;
    while (*phase >= window) {
        *phase -= window;
    }
    while (*phase < 0.0f) {
        *phase += window;
    }
    phase2 = *phase + window * 0.5f;
    if (phase2 >= window) {
        phase2 -= window;
    }
    fade = (float)M_PI * (*phase) / window;
    return pitch_read(r, *phase) * sinf(fade) +
           pitch_read(r, phase2) * fabsf(cosf(fade));
}

static float pitch_voice_or_dry(Radio *r, float *phase, float semis, float dry) {
    if (fabsf(semis) < 0.04f) {
        *phase = 0.0f;
        return dry;
    }
    return pitch_voice(r, phase, semis);
}

static float midi_of_hz(float hz) {
    if (hz < 20.0f) {
        return 0.0f;
    }
    return 69.0f + 12.0f * log2f(hz / 440.0f);
}

static int round_int(float x) {
    return (int)floorf(x + 0.5f);
}

static const int SCALE_MAJOR[7] = {0, 2, 4, 5, 7, 9, 11};
static const int SCALE_MINOR[7] = {0, 2, 3, 5, 7, 8, 10};
static const int HARM_CHROM[15] = {
    -12, -10, -8, -7, -5, -4, -3, 0, 3, 4, 5, 7, 8, 10, 12
};

static const int *scale_table(int mode) {
    return mode == 2 ? SCALE_MINOR : SCALE_MAJOR;
}

static float nearest_scale_midi(float midi, int key, int mode) {
    const int *scale = scale_table(mode);
    int base_oct;
    int oct;
    int i;
    float best = midi;
    float best_d = 99.0f;
    if (mode <= 0) {
        return floorf(midi + 0.5f);
    }
    base_oct = (int)floorf((midi - (float)key) / 12.0f);
    for (oct = base_oct - 1; oct <= base_oct + 1; oct++) {
        for (i = 0; i < 7; i++) {
            float note = (float)(key + oct * 12 + scale[i]);
            float d = fabsf(note - midi);
            if (d < best_d) {
                best_d = d;
                best = note;
            }
        }
    }
    return best;
}

static float harmony_semis(float midi, int key, int mode, int steps) {
    const int *scale;
    int base_oct;
    int oct;
    int i;
    int best_i = 0;
    int best_oct = 0;
    float best_d = 99.0f;
    int target_i;
    int target_oct;
    float target;
    if (steps < -7) {
        steps = -7;
    }
    if (steps > 7) {
        steps = 7;
    }
    if (mode <= 0) {
        return (float)HARM_CHROM[steps + 7];
    }
    if (midi < 10.0f) {
        return (float)HARM_CHROM[steps + 7];
    }
    scale = scale_table(mode);
    base_oct = (int)floorf((midi - (float)key) / 12.0f);
    for (oct = base_oct - 1; oct <= base_oct + 1; oct++) {
        for (i = 0; i < 7; i++) {
            float note = (float)(key + oct * 12 + scale[i]);
            float d = fabsf(note - midi);
            if (d < best_d) {
                best_d = d;
                best_i = i;
                best_oct = oct;
            }
        }
    }
    target_i = best_i + steps;
    target_oct = best_oct;
    while (target_i < 0) {
        target_i += 7;
        target_oct--;
    }
    while (target_i > 6) {
        target_i -= 7;
        target_oct++;
    }
    target = (float)(key + target_oct * 12 + scale[target_i]);
    return target - midi;
}

static float buf_at(const Radio *r, unsigned long write, int back) {
    return r->pitch_buf[(write - (unsigned long)back) & r->pitch_mask];
}

static float corr_tau(const Radio *r, unsigned long write, int win, int tau, int step) {
    float sum = 0.0f;
    int j;
    for (j = 0; j < win - tau; j += step) {
        sum += buf_at(r, write, j) * buf_at(r, write, j + tau);
    }
    return sum;
}

static void pitch_detect(Radio *r) {
    unsigned long write = r->pitch_write;
    int win = (int)r->pitch_window;
    int tau_min;
    int tau_max;
    int tau;
    int best_tau;
    int step = 2;
    float energy = 0.0f;
    float best = -1.0e12f;
    float c0;
    float c1;
    float c2;
    float denom;
    float delta;
    float tau_f;
    float corr_norm;
    int j;
    if (win > 1200) {
        win = 1200;
    }
    tau_min = (int)((float)r->rate / 900.0f);
    tau_max = (int)((float)r->rate / 80.0f);
    if (tau_min < 8) {
        tau_min = 8;
    }
    if (tau_max > win / 2) {
        tau_max = win / 2;
    }
    for (j = 0; j < win; j += step) {
        float a = buf_at(r, write, j);
        energy += a * a;
    }
    if (energy < 1.0e-6f * (float)(win / step)) {
        r->detect_voiced *= 0.75f;
        return;
    }
    best_tau = tau_min;
    for (tau = tau_min; tau <= tau_max; tau++) {
        float sum = corr_tau(r, write, win, tau, step);
        if (sum > best) {
            best = sum;
            best_tau = tau;
        }
    }
    corr_norm = best / (energy + 1.0e-12f);
    if (corr_norm < 0.22f) {
        r->detect_voiced *= 0.65f;
        return;
    }
    c0 = best_tau > tau_min ? corr_tau(r, write, win, best_tau - 1, step) : best;
    c1 = best;
    c2 = best_tau < tau_max ? corr_tau(r, write, win, best_tau + 1, step) : best;
    denom = c0 - 2.0f * c1 + c2;
    delta = 0.0f;
    if (fabsf(denom) > 1.0e-12f) {
        delta = 0.5f * (c0 - c2) / denom;
        if (delta > 1.0f) {
            delta = 1.0f;
        }
        if (delta < -1.0f) {
            delta = -1.0f;
        }
    }
    tau_f = (float)best_tau + delta;
    if (tau_f < 1.0f) {
        tau_f = 1.0f;
    }
    r->detect_f0 = (float)r->rate / tau_f;
    r->detect_midi = midi_of_hz(r->detect_f0);
    r->detect_voiced = r->detect_voiced * 0.45f + 0.55f;
}

static float comb_process(Comb *comb, float x) {
    float y = comb->buf[comb->pos];
    float stored;
    comb->filter = y * (1.0f - comb->damp) + comb->filter * comb->damp;
    if (fabsf(comb->filter) < 1.0e-20f) {
        comb->filter = 0.0f;
    }
    stored = x + comb->filter * comb->feedback;
    comb->buf[comb->pos] = stored;
    if (++comb->pos >= comb->len) {
        comb->pos = 0;
    }
    return y;
}

static float allpass_process(Allpass *allpass, float x) {
    float buf = allpass->buf[allpass->pos];
    float y = buf - allpass->feedback * x;
    allpass->buf[allpass->pos] = x + buf * allpass->feedback;
    if (++allpass->pos >= allpass->len) {
        allpass->pos = 0;
    }
    return y;
}

static float decay_fb(int len, unsigned long rate, float decay_sec) {
    float delay = (float)len / (float)rate;
    float fb = powf(10.0f, -3.0f * delay / decay_sec);
    if (fb < 0.2f) {
        fb = 0.2f;
    }
    if (fb > 0.93f) {
        fb = 0.93f;
    }
    return fb;
}

static float reverb_process(Radio *r, float x, float decay_sec, float damp) {
    float wet = 0.0f;
    int i;
    for (i = 0; i < COMBS; i++) {
        r->comb[i].feedback = decay_fb(r->comb[i].len, r->rate, decay_sec);
        r->comb[i].damp = damp;
        wet += comb_process(&r->comb[i], x);
    }
    wet *= 0.25f;
    for (i = 0; i < ALLPASSES; i++) {
        wet = allpass_process(&r->allpass[i], wet);
    }
    return wet;
}

static float predelay(Radio *r, float x, float ms) {
    int delay = (int)(ms * 0.001f * (float)r->rate);
    int read;
    if (delay < 0) {
        delay = 0;
    }
    if (delay >= r->pre_len) {
        delay = r->pre_len - 1;
    }
    r->pre_buf[r->pre_pos] = x;
    read = r->pre_pos - delay;
    if (read < 0) {
        read += r->pre_len;
    }
    if (++r->pre_pos >= r->pre_len) {
        r->pre_pos = 0;
    }
    return r->pre_buf[read];
}

static float tone_db(float knob_value) {
    return (knob_value - 5.0f) * 2.4f;
}

static float saturate(float x, float drive) {
    float amount;
    if (drive < 0.05f) {
        return x;
    }
    amount = 1.0f + drive * 0.14f;
    return tanhf(x * amount) / tanhf(amount);
}

static float tone_process(Radio *r, float x, float bass, float mid, float treb) {
    float y;
    float band;
    float bass_g = db_to_lin(tone_db(bass));
    float mid_g = db_to_lin(tone_db(mid));
    float treb_g = db_to_lin(tone_db(treb));
    r->bass_lp += r->bass_coef * (x - r->bass_lp);
    y = x + r->bass_lp * (bass_g - 1.0f);
    r->mid_slow += r->mid_slow_coef * (y - r->mid_slow);
    r->mid_fast += r->mid_fast_coef * (y - r->mid_fast);
    band = r->mid_fast - r->mid_slow;
    y += band * (mid_g - 1.0f);
    r->treb_lp += r->treb_coef * (y - r->treb_lp);
    y += (y - r->treb_lp) * (treb_g - 1.0f);
    return y;
}

static float lp_tick(float *state, float coef, float x) {
    float y = *state + coef * (x - *state);
    if (fabsf(y) < 1.0e-20f) {
        y = 0.0f;
    }
    *state = y;
    return y;
}

static float delay_tick(float *buf, int *pos, int len, float x) {
    float y = buf[*pos];
    buf[*pos] = x;
    if (++(*pos) >= len) {
        *pos = 0;
    }
    return y;
}

static float gate_detect(Radio *r, float x) {
    float hp;
    float band;
    r->gate_det_hp += r->gate_det_hp_coef * (x - r->gate_det_hp);
    hp = x - r->gate_det_hp;
    band = lp_tick(&r->gate_det_lp, r->gate_det_lp_coef, hp);
    r->gate_env = follow(r->gate_env, band, r->gate_env_att, r->gate_env_rel);
    return r->gate_env;
}

static float gate_gain_of(
    Radio *r,
    float env,
    float thr_db,
    float decay_ms,
    float hold_ms,
    float vad
) {
    float env_db = 20.0f * log10f(env + 1.0e-8f);
    float open_db = thr_db;
    float close_db = thr_db - 8.0f;
    float floor_db = -72.0f;
    float ratio = 12.0f;
    float close_coef = coef_ms(decay_ms, r->rate);
    float want;
    float target;
    int hold_max = (int)(hold_ms * 0.001f * (float)r->rate);
    if (hold_max < 1) {
        hold_max = 1;
    }
    if (vad > 0.55f || env_db > open_db) {
        r->gate_hold = hold_max;
        want = 1.0f;
    } else if (r->gate_hold > 0) {
        r->gate_hold--;
        want = 1.0f;
    } else if (env_db < close_db) {
        want = 0.0f;
    } else {
        want = r->gate_gain > 0.5f ? 1.0f : 0.0f;
    }
    if (want > 0.5f) {
        target = 1.0f;
        r->gate_gain += r->gate_open_coef * (target - r->gate_gain);
    } else {
        float over = env_db - open_db;
        float gain_db = over * (1.0f - 1.0f / ratio);
        if (gain_db < floor_db) {
            gain_db = floor_db;
        }
        target = db_to_lin(gain_db);
        r->gate_gain += close_coef * (target - r->gate_gain);
    }
    return r->gate_gain;
}

static float crisp_bands(Radio *r, float x, float amount) {
    float a;
    float b;
    float c;
    float band[4];
    float y = 0.0f;
    float k = 0.18f + (1.0f - amount) * 3.5f;
    int i;
    a = lp_tick(&r->crisp_split[0], r->crisp_c0, x);
    b = lp_tick(&r->crisp_split[1], r->crisp_c1, x);
    c = lp_tick(&r->crisp_split[2], r->crisp_c2, x);
    band[0] = a;
    band[1] = b - a;
    band[2] = c - b;
    band[3] = x - c;
    for (i = 0; i < 4; i++) {
        float env;
        float noise;
        float snr;
        float gain;
        r->crisp_env[i] = follow(
            r->crisp_env[i], band[i], r->crisp_env_att, r->crisp_env_rel);
        env = r->crisp_env[i];
        if (env < r->crisp_noise[i]) {
            r->crisp_noise[i] += r->crisp_noise_down * (env - r->crisp_noise[i]);
        } else {
            r->crisp_noise[i] += r->crisp_noise_up * (env - r->crisp_noise[i]);
        }
        noise = r->crisp_noise[i];
        snr = env / (noise * k + 1.0e-8f);
        gain = snr / (snr + 1.0f);
        gain = 1.0f - amount * (1.0f - gain);
        y += band[i] * gain;
    }
    return y;
}

static float crisp_process(Radio *r, float x, float amount) {
#ifdef HAVE_RNNOISE
    if (r->denoise != NULL && r->rn_in != NULL && r->rn_out != NULL &&
        r->rn_frame > 0 && r->rate >= 40000 && r->rate <= 52000) {
        float y = r->rn_primed ? r->rn_out[r->rn_fill] : x;
        r->rn_in[r->rn_fill] = x * 32768.0f;
        r->rn_fill++;
        if (r->rn_fill >= r->rn_frame) {
            int i;
            memcpy(r->rn_out, r->rn_in, (size_t)r->rn_frame * sizeof(float));
            r->crisp_vad = rnnoise_process_frame(r->denoise, r->rn_out, r->rn_out);
            for (i = 0; i < r->rn_frame; i++) {
                float wet = r->rn_out[i] / 32768.0f;
                float dry = r->rn_in[i] / 32768.0f;
                r->rn_out[i] = dry * (1.0f - amount) + wet * amount;
            }
            r->rn_fill = 0;
            r->rn_primed = 1;
        }
        return y;
    }
#endif
    r->crisp_vad = 0.0f;
    return crisp_bands(r, x, amount);
}

static float deess_process(Radio *r, float x, float thr_db, float range_db, float freq) {
    float coef = lp_coef(freq, r->rate);
    float lp;
    float highs;
    float env_db;
    float gain = 1.0f;
    lp = lp_tick(&r->deess_lp1, coef, x);
    lp = lp_tick(&r->deess_lp2, coef, lp);
    highs = x - lp;
    r->deess_env = follow(r->deess_env, highs, r->deess_att, r->deess_rel);
    env_db = 20.0f * log10f(r->deess_env + 1.0e-8f);
    if (env_db > thr_db && range_db > 0.05f) {
        float over = env_db - thr_db;
        if (over > range_db) {
            over = range_db;
        }
        gain = db_to_lin(-over);
    }
    return lp + highs * gain;
}

static float echo_process(
    Radio *r,
    float x,
    float time_ms,
    float feedback,
    float tone_hz
) {
    int delay = (int)(time_ms * 0.001f * (float)r->rate);
    int read;
    float wet;
    float stored;
    if (delay < 1) {
        delay = 1;
    }
    if (delay >= r->echo_len) {
        delay = r->echo_len - 1;
    }
    read = r->echo_pos - delay;
    if (read < 0) {
        read += r->echo_len;
    }
    wet = r->echo_buf[read];
    wet = lp_tick(&r->echo_lp, lp_coef(tone_hz, r->rate), wet);
    stored = x + wet * feedback;
    if (stored > 0.98f) {
        stored = 0.98f;
    } else if (stored < -0.98f) {
        stored = -0.98f;
    }
    r->echo_buf[r->echo_pos] = stored;
    if (++r->echo_pos >= r->echo_len) {
        r->echo_pos = 0;
    }
    return wet;
}

static void run(LADSPA_Handle handle, unsigned long samples) {
    Radio *r = handle;
    LADSPA_Data *in = r->p[PORT_IN];
    LADSPA_Data *out = r->p[PORT_OUT];
    float target[CTRL_COUNT];
    unsigned long n;
    int i;
    if (in == NULL || out == NULL) {
        return;
    }
    for (i = 0; i < CTRL_COUNT; i++) {
        target[i] = port_value(r->p[i + 2]);
    }
    for (n = 0; n < samples; n++) {
        float x = in[n];
        float voiced = x;
        float gate_en;
        float crisp_en;
        float comp_en;
        float lim_en;
        float sat_en;
        float rev_en;
        float pitch_en;
        float tune_en;
        float deess_en;
        float echo_en;
        float harm_en;
        for (i = 0; i < CTRL_COUNT; i++) {
            r->now[i] += r->smooth * (target[i] - r->now[i]);
        }
        gate_en = knob(r, PORT_GATE_ON);
        comp_en = knob(r, PORT_COMP_ON);
        lim_en = knob(r, PORT_LIM_ON);
        sat_en = knob(r, PORT_SAT_ON);
        rev_en = knob(r, PORT_REV_ON);
        pitch_en = knob(r, PORT_PITCH_ON);
        crisp_en = knob(r, PORT_CRISP_ON);
        tune_en = knob(r, PORT_TUNE_ON);
        deess_en = knob(r, PORT_DEESS_ON);
        echo_en = knob(r, PORT_ECHO_ON);
        harm_en = knob(r, PORT_HARM_ON);

        pitch_put(r, voiced);
        if (tune_en > 0.001f || harm_en > 0.001f) {
            if (++r->detect_count >= r->detect_hop) {
                r->detect_count = 0;
                pitch_detect(r);
            }
        } else {
            r->detect_count = 0;
            r->detect_voiced *= 0.9f;
        }
        if (tune_en > 0.001f) {
            float amount = knob(r, PORT_TUNE_AMT);
            float speed_ms = 110.0f - knob(r, PORT_TUNE_SPEED) * 108.0f;
            float want = 0.0f;
            int key = round_int(span(r, PORT_TUNE_KEY, 0.0f, 11.0f));
            int mode = round_int(span(r, PORT_TUNE_SCALE, 0.0f, 2.0f));
            if (key < 0) {
                key = 0;
            }
            if (key > 11) {
                key = 11;
            }
            if (r->detect_voiced > 0.35f && r->detect_midi > 10.0f) {
                float target = nearest_scale_midi(r->detect_midi, key, mode);
                want = (target - r->detect_midi) * amount;
            }
            r->tune_shift += coef_ms(speed_ms, r->rate) * (want - r->tune_shift);
            voiced = voiced * (1.0f - tune_en) +
                     pitch_voice_or_dry(r, &r->tune_phase, r->tune_shift, voiced) *
                         tune_en;
        } else {
            r->tune_shift += 0.05f * (0.0f - r->tune_shift);
            r->tune_phase = 0.0f;
        }
        {
            float semis = span(r, PORT_PITCH_INT, -12.0f, 12.0f);
            float mix = knob(r, PORT_PITCH_MIX) * pitch_en;
            if (mix > 0.0001f) {
                float level = db_to_lin(span(r, PORT_PITCH_LEVEL, -12.0f, 12.0f));
                float shifted = pitch_voice_or_dry(r, &r->pitch_phase, semis, voiced);
                voiced = voiced * (1.0f - mix) + shifted * level * mix;
            } else {
                r->pitch_phase = 0.0f;
            }
        }
        if (harm_en > 0.001f) {
            float mix = knob(r, PORT_HARM_MIX) * harm_en;
            float level = db_to_lin(span(r, PORT_HARM_LEVEL, -12.0f, 12.0f));
            int key = round_int(span(r, PORT_HARM_KEY, 0.0f, 11.0f));
            int mode = round_int(span(r, PORT_HARM_SCALE, 0.0f, 2.0f));
            int v1 = round_int(span(r, PORT_HARM_V1, -7.0f, 7.0f));
            int v2 = round_int(span(r, PORT_HARM_V2, -7.0f, 7.0f));
            float s1 = harmony_semis(r->detect_midi, key, mode, v1);
            float s2 = harmony_semis(r->detect_midi, key, mode, v2);
            float voice1 = pitch_voice_or_dry(r, &r->harm1_phase, s1, voiced);
            float voice2 = pitch_voice_or_dry(r, &r->harm2_phase, s2, voiced);
            float wet = 0.5f * (voice1 + voice2) * level;
            if (mode > 0 && r->detect_voiced < 0.35f) {
                mix *= r->detect_voiced / 0.35f;
            }
            voiced = voiced + wet * mix;
        } else {
            r->harm1_phase = 0.0f;
            r->harm2_phase = 0.0f;
        }
        pitch_advance(r);

        if (crisp_en > 0.001f) {
            float amount = knob(r, PORT_CRISP_AMT);
            float dry = voiced;
            float wet = crisp_process(r, dry, amount);
            voiced = dry * (1.0f - crisp_en) + wet * crisp_en;
        } else {
            r->crisp_vad = 0.0f;
#ifdef HAVE_RNNOISE
            r->rn_fill = 0;
            r->rn_primed = 0;
#endif
        }

        if (gate_en > 0.001f) {
            float thr = span(r, PORT_GATE_THR, -90.0f, 0.0f);
            float decay = span(r, PORT_GATE_DECAY, 10.0f, 1000.0f);
            float hold = span(r, PORT_GATE_HOLD, 10.0f, 400.0f);
            float dry = voiced;
            float delayed;
            float gain;
            float env;
            int i;
            if (r->gate_was <= 0.001f) {
                for (i = 0; i < r->gate_delay_len; i++) {
                    r->gate_delay[i] = dry;
                }
                r->gate_pos = 0;
            }
            env = gate_detect(r, dry);
            gain = gate_gain_of(r, env, thr, decay, hold, r->crisp_vad);
            delayed = delay_tick(r->gate_delay, &r->gate_pos, r->gate_delay_len, dry);
            voiced = delayed * (1.0f - gate_en) + delayed * gain * gate_en;
        } else {
            r->gate_gain = 1.0f;
            r->gate_hold = 0;
        }
        r->gate_was = gate_en;

        if (comp_en > 0.001f) {
            float ratio = span(r, PORT_COMP_RATIO, 1.0f, 20.0f);
            float thr = span(r, PORT_COMP_THR, -60.0f, 0.0f);
            float mix = knob(r, PORT_COMP_MIX);
            float level = db_to_lin(span(r, PORT_COMP_LEVEL, -12.0f, 12.0f));
            float knee = 6.0f;
            float env_db;
            float over_db;
            float gain_db;
            float dry = voiced;
            float mixed;
            if (ratio < 1.0f) {
                ratio = 1.0f;
            }
            r->comp_env = follow(
                r->comp_env,
                voiced,
                coef_ms(span(r, PORT_COMP_ATK, 1.0f, 100.0f), r->rate),
                coef_ms(span(r, PORT_COMP_REL, 10.0f, 1000.0f), r->rate));
            env_db = 20.0f * log10f(r->comp_env + 1.0e-8f);
            over_db = env_db - thr;
            if (over_db <= -0.5f * knee) {
                gain_db = 0.0f;
            } else if (over_db >= 0.5f * knee) {
                gain_db = over_db * (1.0f / ratio - 1.0f);
            } else {
                float side = over_db + 0.5f * knee;
                gain_db = (side * side) / (2.0f * knee) * (1.0f / ratio - 1.0f);
            }
            mixed = dry * (1.0f - mix) + dry * db_to_lin(gain_db) * mix;
            mixed *= level;
            voiced = dry * (1.0f - comp_en) + mixed * comp_en;
        }

        if (deess_en > 0.001f) {
            float dry = voiced;
            float wet = deess_process(
                r,
                dry,
                span(r, PORT_DEESS_THR, -60.0f, 0.0f),
                span(r, PORT_DEESS_RANGE, 0.0f, 24.0f),
                span(r, PORT_DEESS_FREQ, 2000.0f, 12000.0f));
            voiced = dry * (1.0f - deess_en) + wet * deess_en;
        }

        if (sat_en > 0.001f) {
            float drive = span(r, PORT_SAT_DRIVE, 0.0f, 10.0f);
            float level = db_to_lin(tone_db(span(r, PORT_SAT_LEVEL, 0.0f, 10.0f)));
            float dry = voiced;
            float wet = saturate(dry, drive);
            wet = tone_process(
                r,
                wet,
                span(r, PORT_SAT_BASS, 0.0f, 10.0f),
                span(r, PORT_SAT_MID, 0.0f, 10.0f),
                span(r, PORT_SAT_TREBLE, 0.0f, 10.0f));
            wet *= level;
            voiced = dry * (1.0f - sat_en) + wet * sat_en;
        }

        if (echo_en > 0.001f) {
            float mix = knob(r, PORT_ECHO_MIX) * echo_en;
            float level = db_to_lin(span(r, PORT_ECHO_LEVEL, -12.0f, 6.0f));
            float dry = voiced;
            float wet = echo_process(
                r,
                dry,
                span(r, PORT_ECHO_TIME, 20.0f, 800.0f),
                knob(r, PORT_ECHO_FB) * 0.92f,
                span(r, PORT_ECHO_TONE, 1000.0f, 12000.0f));
            voiced = dry * (1.0f - mix) + wet * level * mix;
        }

        if (rev_en > 0.001f) {
            float decay = span(r, PORT_REV_DECAY, 0.2f, 6.0f);
            float pre_ms = span(r, PORT_REV_PRE, 0.0f, 100.0f);
            float lo = span(r, PORT_REV_LO, 20.0f, 800.0f);
            float hi = span(r, PORT_REV_HI, 1000.0f, 12000.0f);
            float mix = knob(r, PORT_REV_MIX) * rev_en;
            float level = db_to_lin(span(r, PORT_REV_LEVEL, -12.0f, 6.0f));
            float damp = 0.52f - knob(r, PORT_REV_HI) * 0.36f;
            float dry = voiced;
            float delayed = predelay(r, dry, pre_ms);
            float wet = reverb_process(r, delayed, decay, damp);
            wet = lp_tick(&r->rev_lp, lp_coef(hi, r->rate), wet);
            wet = wet - lp_tick(&r->rev_hp, lp_coef(lo, r->rate), wet);
            voiced = (dry * (1.0f - mix) + wet * mix) * level * rev_en + dry * (1.0f - rev_en);
        }

        if (lim_en > 0.001f) {
            float ceiling = db_to_lin(span(r, PORT_LIM_THR, -20.0f, -1.0f));
            float level = db_to_lin(span(r, PORT_LIM_LEVEL, -12.0f, 12.0f));
            float release = coef_ms(span(r, PORT_LIM_REL, 5.0f, 300.0f), r->rate);
            float dry = voiced;
            float y = dry;
            float gain = 1.0f;
            r->limit_env = follow(r->limit_env, y, r->limit_att, release);
            if (r->limit_env > ceiling) {
                gain = ceiling / r->limit_env;
            }
            y *= gain;
            y *= level;
            if (y > 0.98f) {
                y = 0.98f;
            } else if (y < -0.98f) {
                y = -0.98f;
            }
            voiced = dry * (1.0f - lim_en) + y * lim_en;
        }

        out[n] = voiced;
    }
}

static void cleanup(LADSPA_Handle handle) {
    radio_free(handle);
}

static const char *port_names[PORT_COUNT] = {
    "Input", "Output",
    "GateOn", "GateThr", "GateDecay", "GateHold",
    "CrispOn", "CrispAmt",
    "CompOn", "CompThr", "CompRatio", "CompAtk", "CompRel", "CompMix", "CompLevel",
    "LimOn", "LimThr", "LimRel", "LimLevel",
    "SatOn", "SatDrive", "SatBass", "SatMid", "SatTreble", "SatLevel",
    "RevOn", "RevDecay", "RevPre", "RevLo", "RevHi", "RevMix", "RevLevel",
    "PitchOn", "PitchInt", "PitchMix", "PitchLevel",
    "DeessOn", "DeessThr", "DeessRange", "DeessFreq",
    "TuneOn", "TuneSpeed", "TuneAmt", "TuneKey", "TuneScale",
    "EchoOn", "EchoTime", "EchoFb", "EchoMix", "EchoTone", "EchoLevel",
    "HarmOn", "HarmKey", "HarmScale", "HarmV1", "HarmV2", "HarmMix", "HarmLevel",
};

static LADSPA_PortDescriptor port_descriptors[PORT_COUNT];
static LADSPA_PortRangeHint port_hints[PORT_COUNT];
static int descriptor_ready = 0;

static void prepare_descriptor(void) {
    int i;
    if (descriptor_ready) {
        return;
    }
    port_descriptors[PORT_IN] = LADSPA_PORT_INPUT | LADSPA_PORT_AUDIO;
    port_descriptors[PORT_OUT] = LADSPA_PORT_OUTPUT | LADSPA_PORT_AUDIO;
    for (i = 2; i < PORT_COUNT; i++) {
        port_descriptors[i] = LADSPA_PORT_INPUT | LADSPA_PORT_CONTROL;
        port_hints[i].HintDescriptor =
            LADSPA_HINT_BOUNDED_BELOW | LADSPA_HINT_BOUNDED_ABOVE | LADSPA_HINT_DEFAULT_0;
        port_hints[i].LowerBound = 0.0f;
        port_hints[i].UpperBound = 1.0f;
    }
    descriptor_ready = 1;
}

static LADSPA_Descriptor descriptor = {
    RADIO_ID,
    "radio_voice",
    LADSPA_PROPERTY_HARD_RT_CAPABLE,
    "Focusrite Radio Voice",
    "gorian",
    "GPL-2.0-or-later",
    PORT_COUNT,
    port_descriptors,
    port_names,
    port_hints,
    NULL,
    instantiate,
    connect_port,
    activate,
    run,
    NULL,
    NULL,
    NULL,
    cleanup,
};

const LADSPA_Descriptor *ladspa_descriptor(unsigned long index) {
    if (index != 0) {
        return NULL;
    }
    prepare_descriptor();
    return &descriptor;
}

#ifdef RADIO_TEST
#include <stdio.h>

static float rms_of(const float *buf, unsigned long n) {
    double sum = 0.0;
    unsigned long i;
    for (i = 0; i < n; i++) {
        sum += (double)buf[i] * (double)buf[i];
    }
    return (float)sqrt(sum / (double)n);
}

static float peak_of(const float *buf, unsigned long n) {
    float peak = 0.0f;
    unsigned long i;
    for (i = 0; i < n; i++) {
        float a = fabsf(buf[i]);
        if (a > peak) {
            peak = a;
        }
    }
    return peak;
}

static float corr_at(const float *buf, unsigned long n, unsigned long lag) {
    double sum = 0.0;
    unsigned long i;
    for (i = 0; i + lag < n; i++) {
        sum += (double)buf[i] * (double)buf[i + lag];
    }
    return (float)(sum / (double)(n - lag));
}

static float norm_of(float value, float lo, float hi) {
    return (value - lo) / (hi - lo);
}

static void prime(Radio *r, const float *ctl) {
    int i;
    for (i = 0; i < CTRL_COUNT; i++) {
        r->now[i] = ctl[i + 2];
    }
}

static void bind(Radio *r, float *in, float *out, float *ctl) {
    int i;
    r->p[PORT_IN] = in;
    r->p[PORT_OUT] = out;
    for (i = 2; i < PORT_COUNT; i++) {
        r->p[i] = &ctl[i];
    }
}

static void render(Radio *r, float freq, float amp, float *ctl, float *out, unsigned long n) {
    float *in = calloc(n, sizeof(float));
    unsigned long i;
    bind(r, in, out, ctl);
    prime(r, ctl);
    for (i = 0; i < n; i++) {
        in[i] = amp * sinf(2.0f * (float)M_PI * freq * (float)i / (float)r->rate);
    }
    run(r, n);
    free(in);
}

static void zero_ctl(float *ctl) {
    int i;
    for (i = 0; i < PORT_COUNT; i++) {
        ctl[i] = 0.0f;
    }
}

int main(void) {
    const unsigned long n = 48000;
    Radio *r = instantiate(NULL, 48000);
    float *out = calloc(n, sizeof(float));
    float ctl[PORT_COUNT];
    float dry_err = 0.0f;
    float sat_err = 0.0f;
    float gate_peak;
    float gate_open;
    float gate_hold;
    float crisp_in;
    float crisp_out;
    float lim_peak;
    float comp_peak;
    float mid;
    float hi;
    float low_lag;
    float same_lag;
    float up_lag;
    float up_half;
    float echo_peak;
    float harm_lag;
    float tail;
    int failed;
    unsigned long i;
    if (r == NULL || out == NULL) {
        return 1;
    }
    zero_ctl(ctl);
    render(r, 200.0f, 0.2f, ctl, out, n);
    for (i = n / 2; i < n; i++) {
        float want = 0.2f * sinf(2.0f * (float)M_PI * 200.0f * (float)i / 48000.0f);
        float err = fabsf(out[i] - want);
        if (err > dry_err) {
            dry_err = err;
        }
    }

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_SAT_ON] = 1.0f;
    ctl[PORT_SAT_BASS] = 0.5f;
    ctl[PORT_SAT_MID] = 0.5f;
    ctl[PORT_SAT_TREBLE] = 0.5f;
    ctl[PORT_SAT_LEVEL] = 0.5f;
    render(r, 200.0f, 0.2f, ctl, out, n);
    for (i = n / 2; i < n; i++) {
        float want = 0.2f * sinf(2.0f * (float)M_PI * 200.0f * (float)i / 48000.0f);
        float err = fabsf(out[i] - want);
        if (err > sat_err) {
            sat_err = err;
        }
    }

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_GATE_ON] = 1.0f;
    ctl[PORT_GATE_THR] = norm_of(-25.0f, -90.0f, 0.0f);
    ctl[PORT_GATE_DECAY] = 0.0f;
    render(r, 200.0f, 0.002f, ctl, out, n);
    gate_peak = peak_of(out + n / 2, n / 2);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_GATE_ON] = 1.0f;
    ctl[PORT_GATE_THR] = norm_of(-50.0f, -90.0f, 0.0f);
    ctl[PORT_GATE_DECAY] = 0.0f;
    render(r, 200.0f, 0.25f, ctl, out, n);
    gate_open = peak_of(out + n / 2, n / 2);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_GATE_ON] = 1.0f;
    ctl[PORT_GATE_THR] = norm_of(-25.0f, -90.0f, 0.0f);
    ctl[PORT_GATE_DECAY] = 0.0f;
    ctl[PORT_GATE_HOLD] = norm_of(90.0f, 10.0f, 400.0f);
    {
        float *in = calloc(n, sizeof(float));
        unsigned long gap0 = 15000;
        unsigned long gap1 = 17400;
        bind(r, in, out, ctl);
        prime(r, ctl);
        for (i = 0; i < n; i++) {
            float amp = (i >= gap0 && i < gap1) ? 0.02f : 0.25f;
            in[i] = amp * sinf(2.0f * (float)M_PI * 200.0f * (float)i / (float)r->rate);
        }
        run(r, n);
        gate_hold = peak_of(out + gap0 + 800, 800);
        free(in);
    }

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_CRISP_ON] = 1.0f;
    ctl[PORT_CRISP_AMT] = 1.0f;
    {
        float *in = calloc(n, sizeof(float));
        unsigned rng = 1;
        bind(r, in, out, ctl);
        prime(r, ctl);
        for (i = 0; i < n; i++) {
            rng = rng * 1664525u + 1013904223u;
            in[i] = 0.04f * (((rng >> 8) & 0xffff) / 32768.0f - 1.0f);
        }
        run(r, n);
        crisp_in = rms_of(in + n / 2, n / 2);
        crisp_out = rms_of(out + n / 2, n / 2);
        free(in);
    }

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_LIM_ON] = 1.0f;
    ctl[PORT_LIM_THR] = norm_of(-12.0f, -20.0f, -1.0f);
    ctl[PORT_LIM_REL] = 0.0f;
    ctl[PORT_LIM_LEVEL] = norm_of(0.0f, -12.0f, 12.0f);
    render(r, 200.0f, 0.8f, ctl, out, n);
    lim_peak = peak_of(out + n / 2, n / 2);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_COMP_ON] = 1.0f;
    ctl[PORT_COMP_THR] = norm_of(-24.0f, -60.0f, 0.0f);
    ctl[PORT_COMP_RATIO] = 1.0f;
    ctl[PORT_COMP_ATK] = 0.0f;
    ctl[PORT_COMP_REL] = norm_of(80.0f, 10.0f, 1000.0f);
    ctl[PORT_COMP_MIX] = 1.0f;
    ctl[PORT_COMP_LEVEL] = norm_of(0.0f, -12.0f, 12.0f);
    render(r, 200.0f, 0.8f, ctl, out, n);
    comp_peak = peak_of(out + n / 2, n / 2);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_DEESS_ON] = 1.0f;
    ctl[PORT_DEESS_THR] = norm_of(-30.0f, -60.0f, 0.0f);
    ctl[PORT_DEESS_RANGE] = norm_of(18.0f, 0.0f, 24.0f);
    ctl[PORT_DEESS_FREQ] = norm_of(6000.0f, 2000.0f, 12000.0f);
    render(r, 1000.0f, 0.25f, ctl, out, n);
    mid = rms_of(out + n / 2, n / 2);
    activate(r);
    render(r, 7000.0f, 0.25f, ctl, out, n);
    hi = rms_of(out + n / 2, n / 2);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_PITCH_ON] = 1.0f;
    ctl[PORT_PITCH_INT] = norm_of(-12.0f, -12.0f, 12.0f);
    ctl[PORT_PITCH_MIX] = 1.0f;
    ctl[PORT_PITCH_LEVEL] = norm_of(0.0f, -12.0f, 12.0f);
    render(r, 200.0f, 0.4f, ctl, out, n);
    low_lag = corr_at(out + n / 2, n / 2, 480);
    same_lag = corr_at(out + n / 2, n / 2, 240);

    activate(r);
    ctl[PORT_PITCH_INT] = norm_of(12.0f, -12.0f, 12.0f);
    render(r, 200.0f, 0.4f, ctl, out, n);
    up_lag = corr_at(out + n / 2, n / 2, 120);
    up_half = corr_at(out + n / 2, n / 2, 60);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_ECHO_ON] = 1.0f;
    ctl[PORT_ECHO_TIME] = norm_of(100.0f, 20.0f, 800.0f);
    ctl[PORT_ECHO_FB] = 0.0f;
    ctl[PORT_ECHO_MIX] = 1.0f;
    ctl[PORT_ECHO_TONE] = 1.0f;
    ctl[PORT_ECHO_LEVEL] = norm_of(0.0f, -12.0f, 6.0f);
    prime(r, ctl);
    {
        float *impulse = calloc(n, sizeof(float));
        impulse[0] = 1.0f;
        bind(r, impulse, out, ctl);
        prime(r, ctl);
        run(r, n);
        echo_peak = peak_of(out + 4700, 200);
        free(impulse);
    }

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_HARM_ON] = 1.0f;
    ctl[PORT_HARM_KEY] = 0.0f;
    ctl[PORT_HARM_SCALE] = 0.0f;
    ctl[PORT_HARM_V1] = 1.0f;
    ctl[PORT_HARM_V2] = 1.0f;
    ctl[PORT_HARM_MIX] = 1.0f;
    ctl[PORT_HARM_LEVEL] = norm_of(0.0f, -12.0f, 12.0f);
    render(r, 200.0f, 0.4f, ctl, out, n);
    harm_lag = rms_of(out + n / 2, n / 2);

    activate(r);
    zero_ctl(ctl);
    ctl[PORT_REV_ON] = 1.0f;
    ctl[PORT_REV_DECAY] = 1.0f;
    ctl[PORT_REV_PRE] = 0.0f;
    ctl[PORT_REV_LO] = 0.0f;
    ctl[PORT_REV_HI] = 1.0f;
    ctl[PORT_REV_MIX] = 1.0f;
    ctl[PORT_REV_LEVEL] = norm_of(0.0f, -12.0f, 6.0f);
    prime(r, ctl);
    {
        float *impulse = calloc(n, sizeof(float));
        impulse[0] = 1.0f;
        bind(r, impulse, out, ctl);
        prime(r, ctl);
        run(r, n);
        free(impulse);
    }
    tail = peak_of(out + 1800, 12000);
    printf(
        "dry %g sat %g gate %g open %g hold %g crisp %g/%g limit %g comp %g "
        "mid %g hi %g pitch %g/%g up %g/%g echo %g harm %g tail %g\n",
        dry_err, sat_err, gate_peak, gate_open, gate_hold, crisp_in, crisp_out,
        lim_peak, comp_peak, mid, hi, low_lag, same_lag, up_lag, up_half,
        echo_peak, harm_lag, tail);
    failed = dry_err > 0.0001f || sat_err > 0.0001f || gate_peak > 0.0008f ||
             gate_open < 0.12f || gate_hold < 0.015f ||
             crisp_out > crisp_in * 0.75f || lim_peak > 0.40f || lim_peak < 0.08f ||
             comp_peak > 0.25f || comp_peak < 0.02f || hi > mid * 0.75f ||
             low_lag <= same_lag || !(up_lag > up_half && up_lag > 0.02f) ||
             echo_peak < 0.2f || harm_lag < 0.32f || tail < 0.05f;
    free(out);
    cleanup(r);
    return failed ? 2 : 0;
}
#endif
