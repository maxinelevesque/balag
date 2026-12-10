/* Compiled scalar kernels for balag's per-sample recursions.
 *
 * Each function is a line-for-line transliteration of the Python reference
 * loop it replaces, preserving IEEE double operation order and calling the
 * same libm functions CPython calls (pow, log10, tanh). kernels.py compiles
 * this file without fast-math, FP contraction or builtin substitution, so the
 * results are bit-identical to the reference on the same platform; the tests
 * compare them byte for byte. Change both together or not at all.
 */
#include <math.h>

/* spatial_master.reduction_db */
static double reduction_db(double envelope, double threshold, double ratio, double knee) {
    double floor_value = (1e-8 > envelope) ? 1e-8 : envelope;   /* max(envelope, 1e-8) */
    double over = 20 * log10(floor_value) - threshold;
    double slope = 1 / ratio - 1;
    if (knee > 0 && -knee / 2 < over && over < knee / 2)
        return slope * pow(over + knee / 2, 2.0) / (2 * knee);    /* (...)**2 is pow() */
    return slope * ((0.0 > over) ? 0.0 : over);                   /* max(over, 0) */
}

/* spatial_master.SpatialMaster.process_block inner loop.
 * in/out: interleaved float32 frames. z: 2 filter states per channel.
 * stats: [maximum_input_sample_peak, maximum_output_sample_peak, maximum_reduction_db].
 * Returns 0, or 1 for invalid input, or 2 for a headroom violation (state then discarded). */
int balag_master_block(const float *in, float *out, long frames, int channels,
                       const int *mains, int mains_count, const double *b, const double *a,
                       double pre, double drive, double output_gain, double attack, double release,
                       double threshold, double ratio, double knee, double limit,
                       double *z, double *envelope, double *stats) {
    double filtered[64];
    double env = *envelope;
    if (channels > 64) return 1;
    for (long f = 0; f < frames; f++) {
        const float *frame = in + f * channels;
        float *result = out + f * channels;
        for (int c = 0; c < channels; c++) {
            double x = (double)frame[c];
            if (!isfinite(x) || fabs(x) > 1e6) return 1;
        }
        if ((double)frame[3] != 0) return 1;
        double frame_peak = fabs((double)frame[0]);
        for (int c = 1; c < channels; c++)
            if (fabs((double)frame[c]) > frame_peak) frame_peak = fabs((double)frame[c]);
        if (frame_peak > stats[0]) stats[0] = frame_peak;
        for (int c = 0; c < channels; c++) filtered[c] = 0.0;
        for (int k = 0; k < mains_count; k++) {
            int c = mains[k];
            double sample = (double)frame[c] * pre;
            double z1 = z[2 * c], z2 = z[2 * c + 1];
            double y = b[0] * sample + z1;
            z[2 * c] = b[1] * sample - a[1] * y + z2;
            z[2 * c + 1] = b[2] * sample - a[2] * y;
            filtered[c] = y;
        }
        double peak = fabs(filtered[mains[0]]);
        for (int k = 1; k < mains_count; k++)
            if (fabs(filtered[mains[k]]) > peak) peak = fabs(filtered[mains[k]]);
        double coefficient = (peak > env) ? attack : release;
        env = peak + coefficient * (env - peak);
        double reduction = reduction_db(env, threshold, ratio, knee);
        double gain = pow(10.0, reduction / 20);
        double actual_peak = 0.0;
        for (int c = 0; c < channels; c++) {
            result[c] = (c != 3) ? (float)(tanh(filtered[c] * gain * drive) * output_gain) : (float)0.0;
            double value = fabs((double)result[c]);
            if (c == 0 || value > actual_peak) actual_peak = value;
        }
        if (!(actual_peak < limit)) return 2;
        if (-reduction > stats[2]) stats[2] = -reduction;
        if (actual_peak > stats[1]) stats[1] = actual_peak;
    }
    *envelope = env;
    return 0;
}

/* depth14._reverb per-sample loop. block/response: interleaved stereo doubles.
 * s: damped states (in/out). predelay: interleaved stereo ring, may be empty. */
void balag_reverb(const double *block, double *response, long count, long start,
                  double *l0, long n0, double *l1, long n1, double *l2, long n2, double *l3, long n3,
                  const double *g, double *s, double a, double *predelay, long predelay_count) {
    double s0 = s[0], s1 = s[1], s2 = s[2], s3 = s[3];
    for (long offset = 0; offset < count; offset++) {
        long frame = start + offset;
        double left = block[2 * offset], right = block[2 * offset + 1];
        if (predelay_count) {
            long index = frame % predelay_count;
            double delayed_left = predelay[2 * index], delayed_right = predelay[2 * index + 1];
            predelay[2 * index] = left;
            predelay[2 * index + 1] = right;
            left = delayed_left;
            right = delayed_right;
        }
        long i0 = frame % n0, i1 = frame % n1, i2 = frame % n2, i3 = frame % n3;
        double d0 = l0[i0], d1 = l1[i1], d2 = l2[i2], d3 = l3[i3];
        response[2 * offset] = 0.5 * (d0 + d1 + d2 + d3);
        response[2 * offset + 1] = 0.5 * (d0 - d1 + d2 - d3);
        s0 = (1 - a) * d0 + a * s0;
        s1 = (1 - a) * d1 + a * s1;
        s2 = (1 - a) * d2 + a * s2;
        s3 = (1 - a) * d3 + a * s3;
        double positive = 0.5 * (left + right);
        double negative = 0.5 * (left - right);
        l0[i0] = positive + g[0] * 0.5 * (s0 + s1 + s2 + s3);
        l1[i1] = negative + g[1] * 0.5 * (s0 - s1 + s2 - s3);
        l2[i2] = positive + g[2] * 0.5 * (s0 + s1 - s2 - s3);
        l3[i3] = negative + g[3] * 0.5 * (s0 - s1 - s2 + s3);
    }
    s[0] = s0; s[1] = s1; s[2] = s2; s[3] = s3;
}

/* depth14._diffuse inner loop for one channel of one all-pass stage. */
void balag_diffuse(const double *in, double *out, long count, int channel, long start,
                   double *line, long length, double g) {
    for (long offset = 0; offset < count; offset++) {
        double value = in[2 * offset + channel];
        long index = (start + offset) % length;
        double output = -g * value + line[index];
        line[index] = value + g * output;
        out[2 * offset + channel] = output;
    }
}
