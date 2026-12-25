#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <signal.h>
#include <math.h>
#include <sys/select.h>
#include <time.h>
#include "hpi.h"

#define MAXT 8

static hpi_hsubsys_t *g_sub = NULL;
static hpi_handle_t g_mixer = 0;
static hpi_handle_t g_tuner[MAXT];
static int g_nt = 0;
static volatile int g_run = 1;

static void on_sig(int s) { (void)s; g_run = 0; }

int main(int argc, char **argv)
{
    int i;
    int nt = (argc > 1) ? atoi(argv[1]) : 4;
    if (nt < 1) nt = 1;
    if (nt > MAXT) nt = MAXT;

    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    signal(SIGPIPE, SIG_IGN);

    g_sub = HPI_SubSysCreate();
    if (g_sub == NULL) {
        fprintf(stderr, "HPI_SubSysCreate failed\n");
        return 2;
    }
    int nAdap = 0;
    if (HPI_SubSysGetNumAdapters(g_sub, &nAdap) || nAdap < 1) {
        fprintf(stderr, "no AudioScience adapter found\n");
        return 3;
    }
    if (HPI_AdapterOpen(g_sub, 0)) {
        fprintf(stderr, "HPI_AdapterOpen failed\n");
        return 4;
    }
    if (HPI_MixerOpen(g_sub, 0, &g_mixer)) {
        fprintf(stderr, "HPI_MixerOpen failed\n");
        return 5;
    }
    g_nt = nt;
    for (i = 0; i < g_nt; i++) {
        int err = HPI_MixerGetControl(g_sub, g_mixer, HPI_SOURCENODE_TUNER, (uint16_t)i,
                                      0, 0, HPI_CONTROL_TUNER, &g_tuner[i]);
        if (err) {
            fprintf(stderr, "tuner %d control not found\n", i);
            g_tuner[i] = 0;
        }
    }
    printf("{\"ok\":1,\"tuners\":%d}\n", g_nt);
    fflush(stdout);

    struct timespec ts;
    double last = 0.0;
    while (g_run) {
        fd_set rf;
        struct timeval tv;
        FD_ZERO(&rf);
        FD_SET(0, &rf);
        tv.tv_sec = 0;
        tv.tv_usec = 0;
        if (select(1, &rf, NULL, NULL, &tv) > 0) {
            char line[256];
            if (fgets(line, sizeof(line), stdin) == NULL) break;
            if (line[0] == 'Q') break;
            int idx = -1;
            double fkhz = 0;
            if (sscanf(line, "T %d %lf", &idx, &fkhz) == 2 && idx >= 0 && idx < g_nt && g_tuner[idx]) {
                if (HPI_Tuner_SetBand(g_sub, g_tuner[idx], HPI_TUNER_BAND_FM)) {
                    printf("{\"ack\":\"tune\",\"i\":%d,\"f\":%d,\"err\":-1}\n", idx, (int)(fkhz + 0.5));
                    fflush(stdout);
                    continue;
                }
                int e = HPI_Tuner_SetFrequency(g_sub, g_tuner[idx], (uint32_t)(fkhz + 0.5));
                printf("{\"ack\":\"tune\",\"i\":%d,\"f\":%d,\"err\":%d}\n",
                       idx, (int)(fkhz + 0.5), e);
                fflush(stdout);
            }
        }
        clock_gettime(CLOCK_MONOTONIC, &ts);
        double now = ts.tv_sec + ts.tv_nsec / 1e9;
        if (now - last >= 0.5) {
            last = now;
            printf("{\"ts\":%.3f,\"t\":[", now);
            for (i = 0; i < g_nt; i++) {
                uint32_t f = 0;
                short slvl = 0;
                uint16_t sm = 0, sv = 0;
                if (g_tuner[i]) {
                    if (HPI_Tuner_GetFrequency(g_sub, g_tuner[i], &f)) f = 0;
                    if (HPI_Tuner_GetRFLevel(g_sub, g_tuner[i], &slvl)) slvl = 0;
                    if (HPI_Tuner_GetStatus(g_sub, g_tuner[i], &sm, &sv)) { sm = 0; sv = 0; }
                }
                printf("%s{\"i\":%d,\"f\":%u,\"l\":%.2f,\"sm\":%u,\"sv\":%u}",
                       i ? "," : "", i, f, slvl / 100.0, sm, sv);
            }
            printf("]}\n");
            fflush(stdout);
        }
        usleep(50000);
    }
    HPI_MixerClose(g_sub, g_mixer);
    HPI_AdapterClose(g_sub, 0);
    HPI_SubSysFree(g_sub);
    return 0;
}
