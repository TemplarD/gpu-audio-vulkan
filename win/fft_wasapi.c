// fft_wasapi.c — Windows front-end: WASAPI loopback -> fft_stream.exe -> render.
//
// The Vulkan engine stays in fft_stream.exe; this program only moves blocks:
//   default render endpoint (loopback) -> child stdin
//   child stdout -> default render endpoint
//
// Build (MSVC): cl /O2 fft_wasapi.c wasapi.c ole32.lib uuid.lib
// Build (mingw): x86_64-w64-mingw32-gcc -O2 fft_wasapi.c wasapi.c -lole32 -luuid
#define COBJMACROS
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "wasapi.h"

#define RATE 48000
#define CHANNELS 2
#define BLOCK 512

static volatile LONG running = 1;

static BOOL WINAPI on_ctrl(DWORD type) {
    (void)type;
    InterlockedExchange(&running, 0);
    return TRUE;
}

int main(int argc, char **argv) {
    const char *ir = NULL, *engine = "fft_stream.exe";
    const char *cap_dev = NULL, *render_dev = NULL;
    int capture_endpoint = 0;
    double mix = 1.0, gain = 1.0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--ir") && i + 1 < argc) ir = argv[++i];
        else if (!strcmp(argv[i], "--engine") && i + 1 < argc) engine = argv[++i];
        else if (!strcmp(argv[i], "--capture-device") && i + 1 < argc) cap_dev = argv[++i];
        else if (!strcmp(argv[i], "--render-device") && i + 1 < argc) render_dev = argv[++i];
        else if (!strcmp(argv[i], "--capture-endpoint")) capture_endpoint = 1;
        else if (!strcmp(argv[i], "--mix") && i + 1 < argc) mix = atof(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) gain = atof(argv[++i]);
    }
    if (!ir) {
        fprintf(stderr, "usage: %s --ir impulse.wav [--engine fft_stream.exe]\n", argv[0]);
        return 1;
    }

    // ---- pipes to the engine ----
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, TRUE };
    HANDLE in_r = NULL, in_w = NULL, out_r = NULL, out_w = NULL;
    if (!CreatePipe(&in_r, &in_w, &sa, 0) || !CreatePipe(&out_r, &out_w, &sa, 0)) {
        fprintf(stderr, "CreatePipe failed\n");
        return 1;
    }
    SetHandleInformation(in_w, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(out_r, HANDLE_FLAG_INHERIT, 0);

    char cmd[1024];
    snprintf(cmd, sizeof(cmd), "\"%s\" \"%s\" --channels %d --status --mix %.3f --gain %.3f",
             engine, ir, CHANNELS, mix, gain);
    STARTUPINFOA si = { .cb = sizeof(si), .dwFlags = STARTF_USESTDHANDLES,
                        .hStdInput = in_r, .hStdOutput = out_w, .hStdError = GetStdHandle(STD_ERROR_HANDLE) };
    PROCESS_INFORMATION pi = {0};
    if (!CreateProcessA(NULL, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) {
        fprintf(stderr, "CreateProcess failed: %lu\n", GetLastError());
        return 1;
    }
    CloseHandle(in_r);
    CloseHandle(out_w);
    SetConsoleCtrlHandler(on_ctrl, TRUE);

    // ---- audio ----
    WaCtx *cap;
    if (capture_endpoint)
        cap = wa_open_capture_endpoint(cap_dev, RATE, CHANNELS, BLOCK);
    else
        cap = wa_open_capture_loopback(cap_dev, RATE, CHANNELS, BLOCK);
    WaCtx *play = wa_open_render(render_dev, RATE, CHANNELS, BLOCK);
    if (!cap || !play) {
        fprintf(stderr, "WASAPI init failed (default device must be 48 kHz float32 stereo)\n");
        return 1;
    }

    float *in = malloc((size_t)BLOCK * CHANNELS * sizeof(float));
    float *out = malloc((size_t)BLOCK * CHANNELS * sizeof(float));
    int block_bytes = BLOCK * CHANNELS * (int)sizeof(float);
    int frames = 0;

    while (InterlockedCompareExchange(&running, 1, 1)) {
        if (wa_read(cap, in, BLOCK) != BLOCK) break;
        DWORD written = 0;
        if (!WriteFile(in_w, in, block_bytes, &written, NULL) || (int)written != block_bytes) break;
        FlushFileBuffers(in_w);
        DWORD got = 0;
        if (!ReadFile(out_r, out, block_bytes, &got, NULL) || (int)got != block_bytes) break;
        if (wa_write(play, out, BLOCK) != BLOCK) break;
        frames += BLOCK;
        if ((frames / BLOCK) % 32 == 0)
            fprintf(stderr, "fft_wasapi: %d blocks (%.1f s)\n", frames / BLOCK, (double)frames / RATE);
    }

    fprintf(stderr, "fft_wasapi: stopping after %.1f s\n", (double)frames / RATE);
    CloseHandle(in_w);
    CloseHandle(out_r);
    wa_close(cap);
    wa_close(play);
    free(in);
    free(out);
    TerminateProcess(pi.hProcess, 0);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return 0;
}
