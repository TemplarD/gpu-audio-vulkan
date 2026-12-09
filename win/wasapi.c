// wasapi.c — WASAPI capture (loopback or endpoint) + render (Windows).
// Shared mode, float32 interleaved. Compile-checked with mingw-w64.
#define COBJMACROS
#include <windows.h>
#include <initguid.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <mmreg.h>
#include <ksmedia.h>
#include <functiondiscoverykeys_devpkey.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include "wasapi.h"

struct WaCtx {
    IAudioClient *client;
    IAudioCaptureClient *capture;
    IAudioRenderClient *render;
    WAVEFORMATEX *fmt;
    int rate, channels, block;
    int is_capture;
    UINT32 buf_frames;
};

static int com_ready = 0;

static int ensure_com(void) {
    if (!com_ready) {
        HRESULT hr = CoInitializeEx(NULL, COINIT_MULTITHREADED);
        if (FAILED(hr) && hr != RPC_E_CHANGED_MODE) return -1;
        com_ready = 1;
    }
    return 0;
}

// case-insensitive substring search (ASCII)
static const char *ci_strstr(const char *hay, const char *needle) {
    if (!needle || !*needle) return hay;
    size_t n = strlen(needle);
    for (const char *p = hay; *p; p++) {
        size_t i = 0;
        while (i < n && p[i] && tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i])) i++;
        if (i == n) return p;
    }
    return NULL;
}

static char *wide_to_utf8(const wchar_t *w) {
    if (!w) return NULL;
    int need = WideCharToMultiByte(CP_UTF8, 0, w, -1, NULL, 0, NULL, NULL);
    char *out = malloc(need);
    if (out) WideCharToMultiByte(CP_UTF8, 0, w, -1, out, need, NULL, NULL);
    return out;
}

static IMMDevice *find_device(IMMDeviceEnumerator *en, EDataFlow flow, const char *name) {
    IMMDevice *dev = NULL;
    if (!name || !*name) {
        if (FAILED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(en, flow, eConsole, &dev))) return NULL;
        return dev;
    }
    IEnumMoniker *col = NULL; (void)col;
    IMMDeviceCollection *coll = NULL;
    if (FAILED(IMMDeviceEnumerator_EnumAudioEndpoints(en, flow, DEVICE_STATE_ACTIVE, &coll))) return NULL;
    UINT count = 0;
    IMMDeviceCollection_GetCount(coll, &count);
    for (UINT i = 0; i < count && !dev; i++) {
        IMMDevice *d = NULL;
        if (FAILED(IMMDeviceCollection_Item(coll, i, &d))) continue;
        IPropertyStore *ps = NULL;
        char *friendly = NULL;
        if (SUCCEEDED(IMMDevice_OpenPropertyStore(d, STGM_READ, &ps))) {
            PROPVARIANT pv;
            PropVariantInit(&pv);
            if (SUCCEEDED(IPropertyStore_GetValue(ps, &PKEY_Device_FriendlyName, &pv)) && pv.vt == VT_LPWSTR) {
                friendly = wide_to_utf8(pv.pwszVal);
            }
            PropVariantClear(&pv);
            IPropertyStore_Release(ps);
        }
        if (friendly) {
            if (ci_strstr(friendly, name)) dev = d; // keep reference
            else IMMDevice_Release(d);
            free(friendly);
        } else {
            IMMDevice_Release(d);
        }
    }
    IMMDeviceCollection_Release(coll);
    (void)col;
    if (!dev) fprintf(stderr, "wasapi: device not found: '%s'\n", name);
    return dev;
}

static WaCtx *open_common(int capture, EDataFlow flow, const char *devname, int loopback,
                          int rate, int channels, int block) {
    if (ensure_com()) return NULL;
    IMMDeviceEnumerator *en = NULL;
    IMMDevice *dev = NULL;
    WaCtx *c = calloc(1, sizeof(*c));
    if (!c) return NULL;
    c->is_capture = capture;
    c->rate = rate;
    c->channels = channels;
    c->block = block;

    HRESULT hr = CoCreateInstance(&CLSID_MMDeviceEnumerator, NULL, CLSCTX_ALL,
                                  &IID_IMMDeviceEnumerator, (void **)&en);
    if (FAILED(hr)) goto fail;
    dev = find_device(en, flow, devname);
    if (!dev) { hr = E_FAIL; goto fail; }
    hr = IMMDevice_Activate(dev, &IID_IAudioClient, CLSCTX_ALL, NULL, (void **)&c->client);
    if (FAILED(hr)) goto fail;

    hr = IAudioClient_GetMixFormat(c->client, &c->fmt);
    if (FAILED(hr)) goto fail;
    if (c->fmt->wFormatTag == WAVE_FORMAT_IEEE_FLOAT) {
        /* ok */
    } else if (c->fmt->wFormatTag == WAVE_FORMAT_EXTENSIBLE) {
        static const GUID float_guid = { 0x00000003, 0x0000, 0x0010,
            { 0x80, 0x00, 0x00, 0xaa, 0x00, 0x38, 0x9b, 0x71 } };
        if (memcmp(&((WAVEFORMATEXTENSIBLE *)c->fmt)->SubFormat, &float_guid, sizeof(GUID)) != 0) {
            fprintf(stderr, "wasapi: device format is not float32; unsupported\n");
            goto fail;
        }
    } else {
        fprintf(stderr, "wasapi: device format is not float32; unsupported\n");
        goto fail;
    }
    if ((int)c->fmt->nSamplesPerSec != rate || c->fmt->nChannels != channels) {
        fprintf(stderr, "wasapi: device format %lu Hz / %u ch; expected %d/%d\n",
                (unsigned long)c->fmt->nSamplesPerSec, (unsigned)c->fmt->nChannels, rate, channels);
        goto fail;
    }

    DWORD flags = 0;
    if (loopback) flags |= AUDCLNT_STREAMFLAGS_LOOPBACK;
    REFERENCE_TIME dur = 2000000; // 200 ms
    hr = IAudioClient_Initialize(c->client, AUDCLNT_SHAREMODE_SHARED, flags, dur, 0, c->fmt, NULL);
    if (FAILED(hr)) goto fail;
    hr = IAudioClient_GetBufferSize(c->client, &c->buf_frames);
    if (FAILED(hr)) goto fail;

    if (capture) {
        hr = IAudioClient_GetService(c->client, &IID_IAudioCaptureClient, (void **)&c->capture);
        if (FAILED(hr)) goto fail;
    } else {
        hr = IAudioClient_GetService(c->client, &IID_IAudioRenderClient, (void **)&c->render);
        if (FAILED(hr)) goto fail;
    }
    hr = IAudioClient_Start(c->client);
    if (FAILED(hr)) goto fail;

    IMMDevice_Release(dev);
    IMMDeviceEnumerator_Release(en);
    return c;

fail:
    fprintf(stderr, "wasapi: open failed hr=0x%08lx\n", (unsigned long)hr);
    if (dev) IMMDevice_Release(dev);
    if (en) IMMDeviceEnumerator_Release(en);
    if (c->fmt) CoTaskMemFree(c->fmt);
    if (c->client) IAudioClient_Release(c->client);
    free(c);
    return NULL;
}

WaCtx *wa_open_capture_loopback(const char *render_name, int rate, int channels, int block) {
    return open_common(1, eRender, render_name, 1, rate, channels, block);
}
WaCtx *wa_open_capture_endpoint(const char *capture_name, int rate, int channels, int block) {
    return open_common(1, eCapture, capture_name, 0, rate, channels, block);
}
WaCtx *wa_open_render(const char *render_name, int rate, int channels, int block) {
    return open_common(0, eRender, render_name, 0, rate, channels, block);
}

int wa_read(WaCtx *c, float *buf, int frames) {
    int got = 0;
    while (got < frames) {
        UINT32 packet = 0;
        HRESULT hr = IAudioCaptureClient_GetNextPacketSize(c->capture, &packet);
        if (FAILED(hr)) return -1;
        if (packet == 0) { Sleep(1); continue; }
        BYTE *data = NULL;
        UINT32 n = 0;
        DWORD flags = 0;
        hr = IAudioCaptureClient_GetBuffer(c->capture, &data, &n, &flags, NULL, NULL);
        if (FAILED(hr)) return -1;
        int take = (int)n;
        if (take > frames - got) take = frames - got;
        int ch = c->channels;
        if (flags & AUDCLNT_BUFFERFLAGS_SILENT) {
            memset(buf + got * ch, 0, (size_t)take * ch * sizeof(float));
        } else {
            memcpy(buf + got * ch, data, (size_t)take * ch * sizeof(float));
        }
        IAudioCaptureClient_ReleaseBuffer(c->capture, n);
        got += take;
    }
    return got;
}

int wa_write(WaCtx *c, const float *buf, int frames) {
    int done = 0;
    while (done < frames) {
        UINT32 padding = 0;
        HRESULT hr = IAudioClient_GetCurrentPadding(c->client, &padding);
        if (FAILED(hr)) return -1;
        if (padding > c->buf_frames - (UINT32)frames) { Sleep(1); continue; }
        BYTE *data = NULL;
        hr = IAudioRenderClient_GetBuffer(c->render, frames - done, &data);
        if (hr == AUDCLNT_E_OUT_OF_ORDER) { Sleep(1); continue; }
        if (FAILED(hr)) { Sleep(1); continue; }
        memcpy(data, buf + done * c->channels, (size_t)(frames - done) * c->channels * sizeof(float));
        IAudioRenderClient_ReleaseBuffer(c->render, frames - done, 0);
        done = frames;
    }
    return done;
}

void wa_close(WaCtx *c) {
    if (!c) return;
    if (c->client) {
        IAudioClient_Stop(c->client);
        IAudioClient_Release(c->client);
    }
    if (c->capture) IAudioCaptureClient_Release(c->capture);
    if (c->render) IAudioRenderClient_Release(c->render);
    if (c->fmt) CoTaskMemFree(c->fmt);
    free(c);
}
