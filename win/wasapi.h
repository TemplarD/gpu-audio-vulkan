// wasapi.h — minimal WASAPI capture/render for fft_wasapi.exe
#pragma once
#include <stdint.h>

typedef struct WaCtx WaCtx;

// Capture: loopback of a render endpoint (system audio). name=NULL -> default.
WaCtx *wa_open_capture_loopback(const char *render_name, int rate, int channels, int block_frames);
// Capture: a recording endpoint by friendly name (e.g. virtual cable output).
WaCtx *wa_open_capture_endpoint(const char *capture_name, int rate, int channels, int block_frames);
// Playback to a render endpoint. name=NULL -> default.
WaCtx *wa_open_render(const char *render_name, int rate, int channels, int block_frames);

int wa_read(WaCtx *c, float *buf, int frames);
int wa_write(WaCtx *c, const float *buf, int frames);
void wa_close(WaCtx *c);
