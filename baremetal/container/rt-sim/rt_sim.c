#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <math.h>
#include <getopt.h>

/*
 * RT Control-Loop Simulator
 *
 * Simulates a fixed-period control loop (default 50 ms) using
 * clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME). Measures the
 * delta between the target wake time and actual wake time each
 * iteration, then outputs JSON statistics.
 */

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da > db) - (da < db);
}

static double percentile(double *sorted, int n, double pct) {
    double idx = (pct / 100.0) * (n - 1);
    int lo = (int)idx;
    int hi = lo + 1;
    if (hi >= n) return sorted[n - 1];
    double frac = idx - lo;
    return sorted[lo] * (1.0 - frac) + sorted[hi] * frac;
}

int main(int argc, char **argv) {
    int iterations = 600;
    int period_ms = 50;

    static struct option long_opts[] = {
        {"iterations", required_argument, 0, 'n'},
        {"period-ms",  required_argument, 0, 'p'},
        {"help",       no_argument,       0, 'h'},
        {0, 0, 0, 0}
    };

    int opt;
    while ((opt = getopt_long(argc, argv, "n:p:h", long_opts, NULL)) != -1) {
        switch (opt) {
        case 'n': iterations = atoi(optarg); break;
        case 'p': period_ms  = atoi(optarg); break;
        case 'h':
            fprintf(stderr, "Usage: rt_sim [--iterations N] [--period-ms P]\n");
            return 0;
        default:
            return 1;
        }
    }

    if (iterations < 1 || period_ms < 1) {
        fprintf(stderr, "error: iterations and period-ms must be >= 1\n");
        return 1;
    }

    double *deltas = malloc(sizeof(double) * iterations);
    double *raw    = malloc(sizeof(double) * iterations);
    if (!deltas || !raw) { perror("malloc"); return 1; }

    long period_ns = (long)period_ms * 1000000L;

    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);

    for (int i = 0; i < iterations; i++) {
        /* advance target by one period */
        ts.tv_nsec += period_ns;
        while (ts.tv_nsec >= 1000000000L) {
            ts.tv_sec++;
            ts.tv_nsec -= 1000000000L;
        }

        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);

        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);

        double delta_us = ((now.tv_sec - ts.tv_sec) * 1e6)
                        + ((now.tv_nsec - ts.tv_nsec) / 1e3);
        deltas[i] = delta_us;
    }

    /* statistics */
    double sum = 0, sum_sq = 0;
    double mn = deltas[0], mx = deltas[0];
    for (int i = 0; i < iterations; i++) {
        sum += deltas[i];
        sum_sq += deltas[i] * deltas[i];
        if (deltas[i] < mn) mn = deltas[i];
        if (deltas[i] > mx) mx = deltas[i];
    }
    double avg = sum / iterations;
    double stddev = sqrt((sum_sq / iterations) - (avg * avg));

    memcpy(raw, deltas, sizeof(double) * iterations);
    qsort(deltas, iterations, sizeof(double), cmp_double);

    double p50   = percentile(deltas, iterations, 50.0);
    double p99   = percentile(deltas, iterations, 99.0);
    double p999  = percentile(deltas, iterations, 99.9);

    /* JSON output — "samples" is sorted, "timeseries" is original order */
    printf("{");
    printf("\"iterations\":%d,", iterations);
    printf("\"period_ms\":%d,", period_ms);
    printf("\"avg_us\":%.3f,", avg);
    printf("\"stddev_us\":%.3f,", stddev);
    printf("\"min_us\":%.3f,", mn);
    printf("\"max_us\":%.3f,", mx);
    printf("\"p50_us\":%.3f,", p50);
    printf("\"p99_us\":%.3f,", p99);
    printf("\"p999_us\":%.3f,", p999);
    printf("\"timeseries\":[");
    for (int i = 0; i < iterations; i++) {
        if (i > 0) printf(",");
        printf("%.3f", raw[i]);
    }
    printf("],\"samples\":[");
    for (int i = 0; i < iterations; i++) {
        if (i > 0) printf(",");
        printf("%.3f", deltas[i]);
    }
    printf("]}\n");

    free(raw);
    free(deltas);
    return 0;
}
