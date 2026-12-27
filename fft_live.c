// fft_live.c — GPU convolution reverb with native ALSA capture/playback.
// ALSA is used via dlopen, so no libasound-dev headers are required.
//
// Examples:
//   ./fft_live --ir room.wav                          # mic/line -> default sink
//   ./fft_live --ir room.wav --tone 440               # test tone -> default sink
//   ./fft_live --ir room.wav --input in.f32 --output out.f32   # offline test
//   ./fft_live --ir room.wav --capture gpu_reverb_src --playback default
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#include <time.h>
#include <unistd.h>
#include <dlfcn.h>
#include <vulkan/vulkan.h>

#define FFT_N 1024
#define BLK   512

#define VK_CHECK(x) do { VkResult _r = (x); if (_r != VK_SUCCESS) { \
    fprintf(stderr, "Vulkan error %d at %s:%d\n", _r, __FILE__, __LINE__); exit(1); } } while (0)

static double now_ms(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

// ---------------- ALSA via dlopen ----------------
typedef struct _snd_pcm snd_pcm_t;
typedef enum { SND_PCM_STREAM_PLAYBACK = 0, SND_PCM_STREAM_CAPTURE = 1 } snd_pcm_stream_t;
typedef enum { SND_PCM_ACCESS_RW_INTERLEAVED = 3 } snd_pcm_access_t;
typedef enum { SND_PCM_FORMAT_FLOAT_LE = 14 } snd_pcm_format_t;
typedef long snd_pcm_sframes_t;
typedef unsigned long snd_pcm_uframes_t;

static struct {
    void *h;
    int (*pcm_open)(snd_pcm_t **, const char *, snd_pcm_stream_t, int);
    int (*set_params)(snd_pcm_t *, snd_pcm_format_t, snd_pcm_access_t, unsigned, unsigned, int, unsigned);
    snd_pcm_sframes_t (*readi)(snd_pcm_t *, void *, snd_pcm_uframes_t);
    snd_pcm_sframes_t (*writei)(snd_pcm_t *, const void *, snd_pcm_uframes_t);
    int (*recover)(snd_pcm_t *, int, int);
    int (*drain)(snd_pcm_t *);
    int (*pcm_close)(snd_pcm_t *);
    const char *(*strerror)(int);
} alsa;

static int alsa_load(void) {
    alsa.h = dlopen("libasound.so.2", RTLD_LAZY);
    if (!alsa.h) { fprintf(stderr, "libasound.so.2: %s\n", dlerror()); return -1; }
    #define SYM(field, name) do { *(void **)(&alsa.field) = dlsym(alsa.h, name); \
        if (!alsa.field) { fprintf(stderr, "dlsym %s failed\n", name); return -1; } } while (0)
    SYM(pcm_open, "snd_pcm_open");
    SYM(set_params, "snd_pcm_set_params");
    SYM(readi, "snd_pcm_readi");
    SYM(writei, "snd_pcm_writei");
    SYM(recover, "snd_pcm_recover");
    SYM(drain, "snd_pcm_drain");
    SYM(pcm_close, "snd_pcm_close");
    SYM(strerror, "snd_strerror");
    #undef SYM
    return 0;
}

static snd_pcm_t *alsa_open(const char *dev, int capture, unsigned rate) {
    snd_pcm_t *p = NULL;
    snd_pcm_stream_t st = capture ? SND_PCM_STREAM_CAPTURE : SND_PCM_STREAM_PLAYBACK;
    int err = alsa.pcm_open(&p, dev, st, 0);
    if (err < 0) { fprintf(stderr, "ALSA open '%s': %s\n", dev, alsa.strerror(err)); return NULL; }
    err = alsa.set_params(p, SND_PCM_FORMAT_FLOAT_LE, SND_PCM_ACCESS_RW_INTERLEAVED,
                          1, rate, 1, 150000);
    if (err < 0) { fprintf(stderr, "ALSA params '%s': %s\n", dev, alsa.strerror(err)); alsa.pcm_close(p); return NULL; }
    return p;
}

// ---------------- WAV reader (IR) ----------------
typedef struct { int channels, rate, bits, is_float; long frames; float *data; } Wav;
static uint32_t rd32(const uint8_t *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24); }
static uint16_t rd16(const uint8_t *p) { return p[0] | (p[1] << 8); }

static int read_wav(const char *path, Wav *w) {
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); return -1; }
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc(sz);
    if (!buf || fread(buf, 1, sz, f) != (size_t)sz) { fclose(f); free(buf); return -1; }
    fclose(f);
    if (sz < 44 || memcmp(buf, "RIFF", 4) || memcmp(buf + 8, "WAVE", 4)) { free(buf); return -1; }
    int fmt = 0, ch = 0, rate = 0, bits = 0;
    const uint8_t *data = NULL; long data_sz = 0; long pos = 12;
    while (pos + 8 <= sz) {
        uint32_t csz = rd32(buf + pos + 4);
        const uint8_t *c = buf + pos + 8;
        if (!memcmp(buf + pos, "fmt ", 4) && csz >= 16) { fmt = rd16(c); ch = rd16(c + 2); rate = (int)rd32(c + 4); bits = rd16(c + 14); }
        else if (!memcmp(buf + pos, "data", 4)) { data = c; data_sz = csz; if (pos + 8 + csz > sz) data_sz = sz - (pos + 8); }
        pos += 8 + csz + (csz & 1);
    }
    if (!data || ch < 1 || rate < 8000 || bits < 8) { free(buf); return -1; }
    int bytes = bits / 8;
    long frames = data_sz / (bytes * ch);
    float *out = malloc(sizeof(float) * (size_t)frames * ch);
    for (long i = 0; i < frames * ch; i++) {
        const uint8_t *p = data + i * bytes;
        float v = 0;
        if (fmt == 3 && bits == 32) { float t; memcpy(&t, p, 4); v = t; }
        else if (fmt == 1 && bits == 16) v = (int16_t)rd16(p) / 32768.0f;
        else if (fmt == 1 && bits == 24) { int32_t t = (p[0] | (p[1] << 8) | (p[2] << 16)); if (t & 0x800000) t |= ~0xFFFFFF; v = t / 8388608.0f; }
        else if (fmt == 1 && bits == 32) v = (int32_t)rd32(p) / 2147483648.0f;
        out[i] = v;
    }
    free(buf);
    w->channels = ch; w->rate = rate; w->bits = bits; w->is_float = (fmt == 3); w->frames = frames; w->data = out;
    return 0;
}

// ---------------- Vulkan helpers ----------------
static uint32_t find_mem(VkPhysicalDevice pd, uint32_t bits, VkMemoryPropertyFlags props) {
    VkPhysicalDeviceMemoryProperties mp; vkGetPhysicalDeviceMemoryProperties(pd, &mp);
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & props) == props) return i;
    return UINT32_MAX;
}
typedef struct { VkBuffer buf; VkDeviceMemory mem; void *ptr; } GpuBuf;
static GpuBuf make_buf(VkPhysicalDevice pd, VkDevice dev, VkDeviceSize size) {
    GpuBuf b = {0};
    VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
    VK_CHECK(vkCreateBuffer(dev, &bi, NULL, &b.buf));
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(dev, b.buf, &req);
    uint32_t mt = find_mem(pd, req.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    VkMemoryAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = req.size, .memoryTypeIndex = mt };
    VK_CHECK(vkAllocateMemory(dev, &ai, NULL, &b.mem));
    VK_CHECK(vkBindBufferMemory(dev, b.buf, b.mem, 0));
    VK_CHECK(vkMapMemory(dev, b.mem, 0, VK_WHOLE_SIZE, 0, &b.ptr));
    return b;
}
static VkShaderModule load_shader(VkDevice dev, const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); exit(1); }
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    uint32_t *code = malloc(sz);
    if (fread(code, 1, sz, f) != (size_t)sz) { fprintf(stderr, "short read\n"); exit(1); }
    fclose(f);
    VkShaderModuleCreateInfo ci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = (size_t)sz, .pCode = code };
    VkShaderModule m; VK_CHECK(vkCreateShaderModule(dev, &ci, NULL, &m));
    free(code);
    return m;
}
static void write_set(VkDevice dev, VkDescriptorSet set, VkBuffer b0, VkDeviceSize off0, VkDeviceSize rng0,
                      VkBuffer b1, VkDeviceSize off1, VkDeviceSize rng1, VkBuffer b2) {
    VkDescriptorBufferInfo dbi[3] = {
        { .buffer = b0, .offset = off0, .range = rng0 },
        { .buffer = b1, .offset = off1, .range = rng1 },
        { .buffer = b2, .offset = 0, .range = VK_WHOLE_SIZE } };
    VkWriteDescriptorSet wr[3];
    for (int i = 0; i < 3; i++) wr[i] = (VkWriteDescriptorSet){
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = (uint32_t)i,
        .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &dbi[i] };
    vkUpdateDescriptorSets(dev, 3, wr, 0, NULL);
}

int main(int argc, char **argv) {
    const char *ir_path = NULL, *cap_dev = "default", *play_dev = "default";
    const char *in_raw = NULL, *out_raw = NULL;
    double tone = 0.0, mix = 1.0, gain = 1.0;
    double lowcut = 0.0, highcut = 0.0, delay_ms = 0.0, feedback = 0.0;
    double drive = 0.0, ring = 0.0, tremolo = 0.0;
    int guard = 0, limit = 0, viz = 0;
    double seconds = 0.0;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--ir") && i + 1 < argc) ir_path = argv[++i];
        else if (!strcmp(argv[i], "--capture") && i + 1 < argc) cap_dev = argv[++i];
        else if (!strcmp(argv[i], "--playback") && i + 1 < argc) play_dev = argv[++i];
        else if (!strcmp(argv[i], "--input") && i + 1 < argc) in_raw = argv[++i];
        else if (!strcmp(argv[i], "--output") && i + 1 < argc) out_raw = argv[++i];
        else if (!strcmp(argv[i], "--tone") && i + 1 < argc) tone = atof(argv[++i]);
        else if (!strcmp(argv[i], "--mix") && i + 1 < argc) mix = atof(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) gain = atof(argv[++i]);
        else if (!strcmp(argv[i], "--lowcut") && i + 1 < argc) lowcut = atof(argv[++i]);
        else if (!strcmp(argv[i], "--highcut") && i + 1 < argc) highcut = atof(argv[++i]);
        else if (!strcmp(argv[i], "--width") && i + 1 < argc) { ++i; /* mono: accepted for GUI */ }
        else if (!strcmp(argv[i], "--delay") && i + 1 < argc) delay_ms = atof(argv[++i]);
        else if (!strcmp(argv[i], "--feedback") && i + 1 < argc) feedback = atof(argv[++i]);
        else if (!strcmp(argv[i], "--drive") && i + 1 < argc) drive = atof(argv[++i]);
        else if (!strcmp(argv[i], "--ring") && i + 1 < argc) ring = atof(argv[++i]);
        else if (!strcmp(argv[i], "--tremolo") && i + 1 < argc) tremolo = atof(argv[++i]);
        else if (!strcmp(argv[i], "--limit")) limit = 1;
        else if (!strcmp(argv[i], "--viz")) viz = 1;
        else if (!strcmp(argv[i], "--pingpong")) { /* mono: accepted */ }
        else if (!strcmp(argv[i], "--pos-udp") && i + 1 < argc) { ++i; /* pipewire-only */ }
        else if (!strcmp(argv[i], "--guard")) guard = 1;
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) seconds = atof(argv[++i]);
        else { fprintf(stderr, "unknown arg %s\n", argv[i]); return 1; }
    }
    if (feedback > 0.95) feedback = 0.95;
    if (feedback < 0.0) feedback = 0.0;
    if (!ir_path) { fprintf(stderr, "usage: %s --ir impulse.wav [--capture dev] [--playback dev] [--tone Hz] [--input raw] [--output raw] [--mix 0..1] [--gain] [--seconds N]\n", argv[0]); return 1; }

    Wav ir;
    if (read_wav(ir_path, &ir)) { fprintf(stderr, "bad IR\n"); return 1; }
    const unsigned rate = (unsigned)ir.rate;
    const long parts = (ir.frames + BLK - 1) / BLK;
    fprintf(stderr, "IR: %ld frames @ %u Hz, %ld partitions, block %d (%.1f ms)\n",
            ir.frames, rate, parts, BLK, 1000.0 * BLK / rate);

    // sources/sinks
    FILE *fin = NULL, *fout = NULL;
    snd_pcm_t *cap = NULL, *play = NULL;
    if (in_raw) {
        fin = fopen(in_raw, "rb");
        if (!fin) { perror(in_raw); return 1; }
    } else if (tone <= 0.0) {
        if (alsa_load()) return 1;
        cap = alsa_open(cap_dev, 1, rate);
        if (!cap) { fprintf(stderr, "capture failed; try --tone or --input\n"); return 1; }
    }
    if (out_raw) {
        fout = fopen(out_raw, "wb");
        if (!fout) { perror(out_raw); return 1; }
    } else {
        if (!alsa.h && alsa_load()) return 1;
        play = alsa_open(play_dev, 0, rate);
        if (!play) { fprintf(stderr, "playback failed\n"); return 1; }
    }

    // ---- Vulkan ----
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "fft_live", .apiVersion = VK_API_VERSION_1_1 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    VkInstance inst; VK_CHECK(vkCreateInstance(&ici, NULL, &inst));
    uint32_t ndev = 0; VK_CHECK(vkEnumeratePhysicalDevices(inst, &ndev, NULL));
    VkPhysicalDevice *pds = calloc(ndev, sizeof(*pds));
    VK_CHECK(vkEnumeratePhysicalDevices(inst, &ndev, pds));
    VkPhysicalDevice pd = pds[0];
    for (uint32_t i = 0; i < ndev; i++) {
        VkPhysicalDeviceProperties p; vkGetPhysicalDeviceProperties(pds[i], &p);
        if (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU) { pd = pds[i]; break; }
    }
    uint32_t nqf = 0; vkGetPhysicalDeviceQueueFamilyProperties(pd, &nqf, NULL);
    VkQueueFamilyProperties *qfs = calloc(nqf, sizeof(*qfs));
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nqf, qfs);
    uint32_t qf = UINT32_MAX;
    for (uint32_t i = 0; i < nqf; i++) if (qfs[i].queueFlags & VK_QUEUE_COMPUTE_BIT) { qf = i; break; }
    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = qf, .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qci };
    VkDevice dev; VK_CHECK(vkCreateDevice(pd, &dci, NULL, &dev));
    VkQueue q; vkGetDeviceQueue(dev, qf, 0, &q);

    VkShaderModule sm_fwd = load_shader(dev, "fft_fwd.spv");
    VkShaderModule sm_inv = load_shader(dev, "fft_inv.spv");
    VkShaderModule sm_ring = load_shader(dev, "cmul_ring.spv");

    GpuBuf bx = make_buf(pd, dev, BLK * 4);
    GpuBuf bX = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
    GpuBuf bh = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
    GpuBuf bA = make_buf(pd, dev, FFT_N * 8);
    GpuBuf bY = make_buf(pd, dev, FFT_N * 8);
    GpuBuf bir = make_buf(pd, dev, (VkDeviceSize)parts * BLK * 4);

    {
        float *tmp = calloc((size_t)parts * BLK, sizeof(float));
        for (long i = 0; i < ir.frames; i++) tmp[i] = ir.data[i * ir.channels];
        memcpy(bir.ptr, tmp, (size_t)parts * BLK * 4);
        free(tmp);
    }

    VkDescriptorSetLayoutBinding binds[3];
    for (int i = 0; i < 3; i++) binds[i] = (VkDescriptorSetLayoutBinding){
        .binding = (uint32_t)i, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT };
    VkDescriptorSetLayoutCreateInfo dslci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 3, .pBindings = binds };
    VkDescriptorSetLayout dsl; VK_CHECK(vkCreateDescriptorSetLayout(dev, &dslci, NULL, &dsl));
    VkDescriptorPoolSize ps = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 9 };
    VkDescriptorPoolCreateInfo dpci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 3, .poolSizeCount = 1, .pPoolSizes = &ps };
    VkDescriptorPool dp; VK_CHECK(vkCreateDescriptorPool(dev, &dpci, NULL, &dp));
    VkDescriptorSetLayout layouts[3] = {dsl, dsl, dsl};
    VkDescriptorSet sets[3];
    VkDescriptorSetAllocateInfo dsai = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = dp, .descriptorSetCount = 3, .pSetLayouts = layouts };
    VK_CHECK(vkAllocateDescriptorSets(dev, &dsai, sets));

    VkPushConstantRange pcr = { .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .offset = 0, .size = 8 };
    VkPipelineLayoutCreateInfo plci = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr };
    VkPipelineLayout pl; VK_CHECK(vkCreatePipelineLayout(dev, &plci, NULL, &pl));

    VkShaderModule mods[3] = { sm_fwd, sm_inv, sm_ring };
    VkPipeline pipes[3];
    for (int i = 0; i < 3; i++) {
        VkComputePipelineCreateInfo cpci = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
            .stage = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = mods[i], .pName = "main" },
            .layout = pl };
        VK_CHECK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci, NULL, &pipes[i]));
    }

    VkCommandPoolCreateInfo cpi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = qf };
    VkCommandPool cp; VK_CHECK(vkCreateCommandPool(dev, &cpi, NULL, &cp));
    VkCommandBufferAllocateInfo cai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = cp, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkCommandBuffer cb; VK_CHECK(vkAllocateCommandBuffers(dev, &cai, &cb));
    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VkFence fence; VK_CHECK(vkCreateFence(dev, &fci, NULL, &fence));
    VkMemoryBarrier mb = { .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_SHADER_READ_BIT };
    VkCommandBufferBeginInfo cbbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };

    // IR FFT
    VK_CHECK(vkBeginCommandBuffer(cb, &cbbi));
    write_set(dev, sets[0], bir.buf, 0, VK_WHOLE_SIZE, bX.buf, 0, VK_WHOLE_SIZE, bX.buf);
    vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[0]);
    vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[0], 0, NULL);
    uint32_t pc[2] = { (uint32_t)parts, 0 };
    vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
    vkCmdDispatch(cb, (uint32_t)parts, 1, 1);
    VK_CHECK(vkEndCommandBuffer(cb));
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb };
    VK_CHECK(vkQueueSubmit(q, 1, &si, fence));
    VK_CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX));
    VK_CHECK(vkResetFences(dev, 1, &fence));
    memcpy(bh.ptr, bX.ptr, (size_t)parts * FFT_N * 8);
    memset(bX.ptr, 0, (size_t)parts * FFT_N * 8);
    fprintf(stderr, "IR FFT done\n");

    // ---- main loop ----
    float tail[BLK]; memset(tail, 0, sizeof(tail));
    long head = 0, blocks_done = 0;
    double phase = 0.0, t0 = now_ms();
    int flush = 0, flush_left = 0;
    float inbuf[BLK], dry[BLK];
    double stat_in = 0, stat_out = 0;
    double guard_gain = 1.0;
    int hot_blocks = 0, guard_muted = 0;
    const double PI = 3.14159265358979323846;
    double a_lp = lowcut > 0.0 ? 1.0 - exp(-2.0 * PI * lowcut / rate) : 0.0;
    double a_hp = highcut > 0.0 ? 1.0 - exp(-2.0 * PI * highcut / rate) : 0.0;
    float hpL = 0.0f, lpL = 0.0f;
    float ring_ph = 0.0f, trem_ph = 0.0f;
    int dlen = (int)(delay_ms * rate / 1000.0);
    float *dbuf = dlen > 0 ? calloc((size_t)dlen, sizeof(float)) : NULL;
    int didx = 0;

    for (;;) {
        if (flush) {
            if (flush_left-- <= 0) break;
            memset(inbuf, 0, sizeof(inbuf));
        } else if (tone > 0.0) {
            for (int i = 0; i < BLK; i++) {
                inbuf[i] = 0.3f * (float)sin(phase);
                phase += 2.0 * M_PI * tone / rate;
            }
        } else if (fin) {
            size_t got = fread(inbuf, 4, BLK, fin);
            if (got < BLK) {
                memset(inbuf + got, 0, (BLK - got) * 4);
                flush = 1; flush_left = (int)parts;
            }
        } else {
            snd_pcm_sframes_t n = alsa.readi(cap, inbuf, BLK);
            if (n < 0) {
                if (alsa.recover(cap, (int)n, 0) < 0) { fprintf(stderr, "capture recover failed\n"); break; }
                continue;
            }
            if (n < BLK) memset(inbuf + n, 0, (BLK - n) * 4);
        }
        memcpy(dry, inbuf, sizeof(dry));

        // reject uninitialized / non-finite ALSA buffers
        {
            int bad = 0;
            for (int i = 0; i < BLK; i++)
                if (inbuf[i] != inbuf[i] || fabsf(inbuf[i]) > 1e6f) { bad = 1; break; }
            if (bad) memset(inbuf, 0, sizeof(inbuf));
        }

        // input FFT -> ring[head]
        write_set(dev, sets[0], bx.buf, 0, BLK * 4, bX.buf, (VkDeviceSize)head * FFT_N * 8, FFT_N * 8, bX.buf);
        memcpy(bx.ptr, inbuf, BLK * 4);
        VK_CHECK(vkResetCommandBuffer(cb, 0));
        VK_CHECK(vkBeginCommandBuffer(cb, &cbbi));
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[0]);
        vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[0], 0, NULL);
        pc[0] = 1; pc[1] = 0;
        vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
        vkCmdDispatch(cb, 1, 1, 1);
        vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);

        write_set(dev, sets[1], bX.buf, 0, VK_WHOLE_SIZE, bh.buf, 0, VK_WHOLE_SIZE, bA.buf);
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[2]);
        vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[1], 0, NULL);
        pc[0] = (uint32_t)parts; pc[1] = (uint32_t)head;
        vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
        vkCmdDispatch(cb, (FFT_N + 255) / 256, 1, 1);
        vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);

        write_set(dev, sets[2], bA.buf, 0, FFT_N * 8, bY.buf, 0, FFT_N * 8, bY.buf);
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[1]);
        vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[2], 0, NULL);
        pc[0] = 1; pc[1] = 0;
        vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
        vkCmdDispatch(cb, 1, 1, 1);
        VK_CHECK(vkEndCommandBuffer(cb));
        VK_CHECK(vkQueueSubmit(q, 1, &si, fence));
        VK_CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX));
        VK_CHECK(vkResetFences(dev, 1, &fence));

        const float *y = (const float *)bY.ptr;
        float out[BLK];
        float block_peak = 0.0f;
        float viz_in[32] = {0}, viz_out[32] = {0};
        for (int i = 0; i < BLK; i++) {
            float wet = y[2 * i] + tail[i];
            tail[i] = y[2 * (BLK + i)];
            float l = (float)(mix * wet + (1.0 - mix) * dry[i]);
            if (lowcut > 0.0) {
                hpL += (float)a_lp * (l - hpL);
                l -= hpL;
            }
            if (highcut > 0.0) {
                lpL += (float)a_hp * (l - lpL);
                l = lpL;
            }
            if (dlen > 0) {
                float dl = dbuf[didx];
                float before = l;
                l += dl;
                dbuf[didx] = before + dl * (float)feedback;
            }
            if (drive > 0.0) {
                l = tanhf(l * (float)(1.0 + 8.0 * drive)) / (float)(1.0 + 3.0 * drive);
            }
            if (ring > 0.0) {
                l *= (float)cos(ring_ph);
                ring_ph += (float)(2.0 * PI * ring / rate);
                if (ring_ph > (float)(2.0 * PI)) ring_ph -= (float)(2.0 * PI);
            }
            if (tremolo > 0.0) {
                l *= (float)(1.0 - 0.45 * (1.0 + sin(trem_ph)));
                trem_ph += (float)(2.0 * PI * tremolo / rate);
                if (trem_ph > (float)(2.0 * PI)) trem_ph -= (float)(2.0 * PI);
            }
            l *= (float)gain;
            float ap = fabsf(l);
            if (ap > block_peak) block_peak = ap;
            if (limit) l = tanhf(l);
            out[i] = l * (float)guard_gain;
            int b = i * 32 / BLK;
            if (fabsf(dry[i]) > viz_in[b]) viz_in[b] = fabsf(dry[i]);
            if (fabsf(out[i]) > viz_out[b]) viz_out[b] = fabsf(out[i]);
            stat_in += dry[i] * dry[i];
            stat_out += out[i] * out[i];
        }
        if (dlen > 0) didx = (didx + 1) % dlen;
        if (viz) {
            fprintf(stderr, "VIZ");
            for (int b = 0; b < 32; b++)
                fprintf(stderr, " %.3f %.3f", viz_in[b], viz_out[b]);
            fprintf(stderr, "\n");
            fflush(stderr);
        }
        if (guard) {
            if (block_peak > 4.0f) hot_blocks++; else hot_blocks = 0;
            if (hot_blocks >= 2) {
                guard_gain *= 0.25;
                hot_blocks = 0;
                fprintf(stderr, "GUARD: peak %.2f -> gain %.2f\n", block_peak, guard_gain);
                if (guard_gain < 0.02) {
                    guard_gain = 0.0;
                    if (!guard_muted) { fprintf(stderr, "GUARD: muted (feedback?)\n"); guard_muted = 1; }
                }
            }
        }

        if (fout) fwrite(out, 4, BLK, fout);
        else {
            snd_pcm_sframes_t n = alsa.writei(play, out, BLK);
            if (n < 0) {
                if (alsa.recover(play, (int)n, 0) < 0) { fprintf(stderr, "playback recover failed\n"); break; }
            }
        }
        head = (head + 1) % parts;
        blocks_done++;

        if (blocks_done % 8 == 0) {
            double rms_in = sqrt(stat_in / (8.0 * BLK));
            double rms_out = sqrt(stat_out / (8.0 * BLK));
            fprintf(stderr, "STATUS %.5f %.5f\n", rms_in, rms_out);
            fflush(stderr);
            stat_in = stat_out = 0;
        }
        if (seconds > 0.0 && blocks_done * (double)BLK / rate >= seconds) break;
    }

    if (play) { alsa.drain(play); alsa.pcm_close(play); }
    if (cap) alsa.pcm_close(cap);
    if (fin) fclose(fin);
    if (fout) fclose(fout);
    double dt = (now_ms() - t0) / 1e3;
    fprintf(stderr, "done: %ld blocks (%.2f s audio) in %.2f s wall (%.1fx realtime)\n",
            blocks_done, blocks_done * (double)BLK / rate, dt, (blocks_done * (double)BLK / rate) / dt);
    return 0;
}
