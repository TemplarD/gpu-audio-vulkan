// fft_stream.c — streaming FFT convolution (Vulkan compute), mono or stereo.
//
// Reads raw interleaved float32 (f32le) blocks from stdin, writes processed
// f32le to stdout. Latency: one block (512 samples ~= 10.7 ms @ 48 kHz).
//
// Usage:
//   ./fft_stream impulse.wav [--channels 1|2] [--status] [--mix 0..1] [--gain x] [--pos-udp PORT]
//   ffmpeg -i in.wav -f f32le -ac 2 -ar 48000 - | ./fft_stream ir.wav --channels 2 | ...
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#ifdef _WIN32
#include <windows.h>
#include <io.h>
#include <fcntl.h>
#else
#include <time.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <fcntl.h>
#endif
#include <vulkan/vulkan.h>

#define FFT_N 1024
#define BLK   512
#define MAXCH 2

#ifndef _WIN32
static int pos_fd = -1;
static float pos_x = 0.0f, pos_y = 1.0f, pos_z = 0.0f, pos_occl = 0.0f;
static void pos_open(int port) {
    if (port <= 0) return;
    pos_fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (pos_fd < 0) { perror("pos socket"); return; }
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET; a.sin_port = htons((uint16_t)port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(pos_fd, (struct sockaddr *)&a, sizeof(a)) < 0) {
        perror("pos bind"); close(pos_fd); pos_fd = -1; return;
    }
    int fl = fcntl(pos_fd, F_GETFL, 0);
    fcntl(pos_fd, F_SETFL, fl | O_NONBLOCK);
    fprintf(stderr, "live3d: UDP positions on 127.0.0.1:%d (x y z [occlusion])\n", port);
}
static void pos_poll(void) {
    if (pos_fd < 0) return;
    char buf[256];
    for (;;) {
        ssize_t n = recv(pos_fd, buf, sizeof(buf) - 1, 0);
        if (n <= 0) break;
        buf[n] = 0;
        float x, y, z, o = 0.0f;
        int got = sscanf(buf, "%f %f %f %f", &x, &y, &z, &o);
        if (got >= 3 && isfinite(x) && isfinite(y) && isfinite(z)) {
            pos_x = x; pos_y = y; pos_z = z;
            pos_occl = (got >= 4 && isfinite(o)) ? o : 0.0f;
            if (pos_occl < 0) pos_occl = 0;
            if (pos_occl > 1) pos_occl = 1;
        }
    }
}
#endif

#define VK_CHECK(x) do { VkResult _r = (x); if (_r != VK_SUCCESS) { \
    fprintf(stderr, "Vulkan error %d at %s:%d\n", _r, __FILE__, __LINE__); exit(1); } } while (0)

static double now_ms(void) {
#ifdef _WIN32
    LARGE_INTEGER f, t;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return 1000.0 * (double)t.QuadPart / (double)f.QuadPart;
#else
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
#endif
}

// ---------- WAV (IR) ----------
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

// ---------- Vulkan helpers ----------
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
    if (argc < 2) { fprintf(stderr, "usage: %s impulse.wav [--channels 1|2] [--status] [--mix 0..1] [--gain x]\n", argv[0]); return 1; }
    const char *ir_path = argv[1];
    int channels = 1, status = 0, limit = 0, pingpong = 0, guard = 0, warmup = 0, viz = 0;
    double mix = 1.0, gain = 1.0;
    double lowcut = 0.0, highcut = 0.0, width = 1.0, delay_ms = 0.0, feedback = 0.0;
    double drive = 0.0, ring = 0.0, tremolo = 0.0;
    int pos_port = 0;
    for (int i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "--channels") && i + 1 < argc) channels = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--status")) status = 1;
        else if (!strcmp(argv[i], "--viz")) viz = 1;
        else if (!strcmp(argv[i], "--mix") && i + 1 < argc) mix = atof(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) gain = atof(argv[++i]);
        else if (!strcmp(argv[i], "--lowcut") && i + 1 < argc) lowcut = atof(argv[++i]);
        else if (!strcmp(argv[i], "--highcut") && i + 1 < argc) highcut = atof(argv[++i]);
        else if (!strcmp(argv[i], "--width") && i + 1 < argc) width = atof(argv[++i]);
        else if (!strcmp(argv[i], "--delay") && i + 1 < argc) delay_ms = atof(argv[++i]);
        else if (!strcmp(argv[i], "--feedback") && i + 1 < argc) feedback = atof(argv[++i]);
        else if (!strcmp(argv[i], "--drive") && i + 1 < argc) drive = atof(argv[++i]);
        else if (!strcmp(argv[i], "--ring") && i + 1 < argc) ring = atof(argv[++i]);
        else if (!strcmp(argv[i], "--tremolo") && i + 1 < argc) tremolo = atof(argv[++i]);
        else if (!strcmp(argv[i], "--pos-udp") && i + 1 < argc) pos_port = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--limit")) limit = 1;
        else if (!strcmp(argv[i], "--pingpong")) pingpong = 1;
        else if (!strcmp(argv[i], "--guard")) guard = 1;
        else if (!strcmp(argv[i], "--warmup") && i + 1 < argc) warmup = atoi(argv[++i]);
    }
    if (channels < 1 || channels > MAXCH) { fprintf(stderr, "channels must be 1 or 2\n"); return 1; }
    if (feedback > 0.95) feedback = 0.95;
    if (feedback < 0.0) feedback = 0.0;
    if (gain < 0.0) gain = 0.0;
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif

    Wav ir;
    if (read_wav(ir_path, &ir)) { fprintf(stderr, "bad IR wav\n"); return 1; }
    const int rate = ir.rate;
    const long parts = (ir.frames + BLK - 1) / BLK;
#ifndef _WIN32
    pos_open(pos_port);
#endif
    fprintf(stderr, "IR: %ld frames @ %d Hz, %ld partitions; %d ch; block=%d (%.1f ms)\n",
            ir.frames, rate, parts, channels, BLK, 1000.0 * BLK / rate);

    // ---- Vulkan ----
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "fft_stream", .apiVersion = VK_API_VERSION_1_1 };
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

    GpuBuf bx[MAXCH], bX[MAXCH], bh[MAXCH], bA[MAXCH], bY[MAXCH], bir[MAXCH];
    for (int ch = 0; ch < channels; ch++) {
        bx[ch] = make_buf(pd, dev, BLK * 4);
        bX[ch] = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
        memset(bX[ch].ptr, 0, (size_t)parts * FFT_N * 8);
        bh[ch] = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
        bA[ch] = make_buf(pd, dev, FFT_N * 8);
        bY[ch] = make_buf(pd, dev, FFT_N * 8);
        bir[ch] = make_buf(pd, dev, (VkDeviceSize)parts * BLK * 4);
    }

    VkDescriptorSetLayoutBinding binds[3];
    for (int i = 0; i < 3; i++) binds[i] = (VkDescriptorSetLayoutBinding){
        .binding = (uint32_t)i, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT };
    VkDescriptorSetLayoutCreateInfo dslci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 3, .pBindings = binds };
    VkDescriptorSetLayout dsl; VK_CHECK(vkCreateDescriptorSetLayout(dev, &dslci, NULL, &dsl));
    VkDescriptorPoolSize ps = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 9 * MAXCH };
    VkDescriptorPoolCreateInfo dpci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 3 * MAXCH, .poolSizeCount = 1, .pPoolSizes = &ps };
    VkDescriptorPool dp; VK_CHECK(vkCreateDescriptorPool(dev, &dpci, NULL, &dp));
    VkDescriptorSet sets[3 * MAXCH];
    VkDescriptorSetLayout layouts[3 * MAXCH];
    for (int i = 0; i < 3 * MAXCH; i++) layouts[i] = dsl;
    VkDescriptorSetAllocateInfo dsai = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = dp, .descriptorSetCount = 3 * MAXCH, .pSetLayouts = layouts };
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
    uint32_t pc[2];

    // IR partitions per channel
    float *tmp = calloc((size_t)parts * BLK, sizeof(float));
    VK_CHECK(vkBeginCommandBuffer(cb, &cbbi));
    for (int ch = 0; ch < channels; ch++) {
        int irc = ch < ir.channels ? ch : 0;
        memset(tmp, 0, (size_t)parts * BLK * sizeof(float));
        for (long i = 0; i < ir.frames; i++) tmp[i] = ir.data[i * ir.channels + irc];
        memcpy(bir[ch].ptr, tmp, (size_t)parts * BLK * 4);

        write_set(dev, sets[ch * 3 + 0], bir[ch].buf, 0, VK_WHOLE_SIZE, bX[ch].buf, 0, VK_WHOLE_SIZE, bX[ch].buf);
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[0]);
        vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[ch * 3 + 0], 0, NULL);
        pc[0] = (uint32_t)parts; pc[1] = 0;
        vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
        vkCmdDispatch(cb, (uint32_t)parts, 1, 1);
        vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);
    }
    VK_CHECK(vkEndCommandBuffer(cb));
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb };
    VK_CHECK(vkQueueSubmit(q, 1, &si, fence));
    VK_CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX));
    VK_CHECK(vkResetFences(dev, 1, &fence));
    for (int ch = 0; ch < channels; ch++) {
        memcpy(bh[ch].ptr, bX[ch].ptr, (size_t)parts * FFT_N * 8);
        memset(bX[ch].ptr, 0, (size_t)parts * FFT_N * 8);
    }
    free(tmp);
    fprintf(stderr, "IR FFT done\n");

    // ---- streaming loop ----
    float tail[MAXCH][BLK];
    memset(tail, 0, sizeof(tail));
    long head = 0, blocks_done = 0;
    double t_start = now_ms();
    double stat_in = 0, stat_out = 0;
    float inbuf[MAXCH * BLK];
    int flush = 0, flush_left = 0;

    // ---- post effects state ----
    const double PI = 3.14159265358979323846;
    double a_lp = lowcut > 0.0 ? 1.0 - exp(-2.0 * PI * lowcut / rate) : 0.0;
    double a_hp = highcut > 0.0 ? 1.0 - exp(-2.0 * PI * highcut / rate) : 0.0;
    int dlen = (int)(delay_ms * rate / 1000.0);
    float *dbuf[MAXCH] = {0};
    if (dlen > 0) for (int ch = 0; ch < channels; ch++) dbuf[ch] = calloc((size_t)dlen, sizeof(float));
    long didx = 0;
    double lpL = 0, lpR = 0, hpL = 0, hpR = 0;
    double guard_gain = 1.0;
    int hot_blocks = 0;
    int guard_muted = 0;
    double ring_ph = 0.0, trem_ph = 0.0;

    for (;;) {
        if (flush) {
            if (flush_left-- <= 0) break;
            memset(inbuf, 0, sizeof(inbuf));
        } else {
            size_t want = (size_t)BLK * channels;
            size_t got = fread(inbuf, 4, want, stdin);
            if (got < want) {
                memset(inbuf + got, 0, (want - got) * 4);
                flush = 1; flush_left = (int)parts;
            }
        }
        if (warmup > 0 && !flush) {
            memset(inbuf, 0, (size_t)BLK * channels * 4);
            warmup--;
        }
#ifndef _WIN32
        pos_poll();
#endif
        // PipeWire can hand us an uninitialized first buffer (huge/NaN values);
        // never let that reach the convolution.
        {
            int bad = 0;
            size_t n = (size_t)BLK * channels;
            for (size_t i = 0; i < n; i++) {
                if (inbuf[i] != inbuf[i] || fabsf(inbuf[i]) > 1e6f) { bad = 1; break; }
            }
            if (bad) memset(inbuf, 0, n * 4);
        }

        VK_CHECK(vkResetCommandBuffer(cb, 0));
        VK_CHECK(vkBeginCommandBuffer(cb, &cbbi));
        for (int ch = 0; ch < channels; ch++) {
            float dry[BLK];
            for (int i = 0; i < BLK; i++) dry[i] = inbuf[i * channels + ch];
            memcpy(bx[ch].ptr, dry, BLK * 4);

            write_set(dev, sets[ch * 3 + 0], bx[ch].buf, 0, BLK * 4, bX[ch].buf, (VkDeviceSize)head * FFT_N * 8, FFT_N * 8, bX[ch].buf);
            vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[0]);
            vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[ch * 3 + 0], 0, NULL);
            pc[0] = 1; pc[1] = 0;
            vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
            vkCmdDispatch(cb, 1, 1, 1);
            vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);

            write_set(dev, sets[ch * 3 + 1], bX[ch].buf, 0, VK_WHOLE_SIZE, bh[ch].buf, 0, VK_WHOLE_SIZE, bA[ch].buf);
            vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[2]);
            vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[ch * 3 + 1], 0, NULL);
            pc[0] = (uint32_t)parts; pc[1] = (uint32_t)head;
            vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
            vkCmdDispatch(cb, (FFT_N + 255) / 256, 1, 1);
            vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);

            write_set(dev, sets[ch * 3 + 2], bA[ch].buf, 0, FFT_N * 8, bY[ch].buf, 0, FFT_N * 8, bY[ch].buf);
            vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[1]);
            vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[ch * 3 + 2], 0, NULL);
            pc[0] = 1; pc[1] = 0;
            vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
            vkCmdDispatch(cb, 1, 1, 1);
            vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);
        }
        VK_CHECK(vkEndCommandBuffer(cb));
        VK_CHECK(vkQueueSubmit(q, 1, &si, fence));
        VK_CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX));
        VK_CHECK(vkResetFences(dev, 1, &fence));

        float out[MAXCH * BLK];
        float wetbuf[MAXCH][BLK];
        float block_peak = 0.0f;
#define VIZ_BINS 32
        float viz_in[VIZ_BINS] = {0}, viz_out[VIZ_BINS] = {0};
        for (int ch = 0; ch < channels; ch++) {
            const float *y = (const float *)bY[ch].ptr;
            for (int i = 0; i < BLK; i++) {
                float wet = y[2 * i] + tail[ch][i];
                tail[ch][i] = y[2 * (BLK + i)];
                float dry = inbuf[i * channels + ch];
                wetbuf[ch][i] = (float)(mix * wet + (1.0 - mix) * dry);
            }
        }
        for (int i = 0; i < BLK; i++) {
            float l = wetbuf[0][i];
            float r = channels > 1 ? wetbuf[1][i] : 0.0f;
            if (lowcut > 0.0) {
                hpL += a_lp * (l - hpL); l -= (float)hpL;
                if (channels > 1) { hpR += a_lp * (r - hpR); r -= (float)hpR; }
            }
            if (highcut > 0.0) {
                lpL += a_hp * (l - lpL); l = (float)lpL;
                if (channels > 1) { lpR += a_hp * (r - lpR); r = (float)lpR; }
            }
            if (channels > 1 && width != 1.0) {
                float m = 0.5f * (l + r), s = 0.5f * (l - r);
                l = m + s * (float)width; r = m - s * (float)width;
            }
            if (dlen > 0) {
                float dl = dbuf[0][didx];
                float dr = channels > 1 ? dbuf[1][didx] : 0.0f;
                float in_l = l, in_r = r;
                l += dl;
                if (channels > 1) r += dr;
                if (pingpong && channels > 1) {
                    dbuf[0][didx] = in_l + dr * (float)feedback;
                    dbuf[1][didx] = in_r + dl * (float)feedback;
                } else {
                    dbuf[0][didx] = in_l + dl * (float)feedback;
                    if (channels > 1) dbuf[1][didx] = in_r + dr * (float)feedback;
                }
            }
            l *= (float)guard_gain;
            if (channels > 1) r *= (float)guard_gain;
            if (drive > 0.0) {
                l = tanhf(l * (float)(1.0 + 8.0 * drive)) / (float)(1.0 + 3.0 * drive);
                if (channels > 1) r = tanhf(r * (float)(1.0 + 8.0 * drive)) / (float)(1.0 + 3.0 * drive);
            }
            if (ring > 0.0) {
                float m = (float)cos(ring_ph);
                l *= m; if (channels > 1) r *= m;
                ring_ph += 2.0 * PI * ring / rate;
                if (ring_ph > 2.0 * PI) ring_ph -= 2.0 * PI;
            }
            if (tremolo > 0.0) {
                float m = (float)(1.0 - 0.45 * (1.0 + sin(trem_ph)));
                l *= m; if (channels > 1) r *= m;
                trem_ph += 2.0 * PI * tremolo / rate;
                if (trem_ph > 2.0 * PI) trem_ph -= 2.0 * PI;
            }
            l *= (float)gain;
            if (channels > 1) r *= (float)gain;
#ifndef _WIN32
            if (pos_fd >= 0 && channels > 1) {
                float py = fabsf(pos_y) > 1e-4f ? pos_y : 1e-4f;
                float az = atan2f(pos_x, py);
                float gl = cosf((az + 1.57079632679f) * 0.5f);
                float gr = sinf((az + 1.57079632679f) * 0.5f);
                float dist = sqrtf(pos_x * pos_x + pos_y * pos_y + pos_z * pos_z);
                float att = 1.0f / (1.0f + dist);
                float occ = 1.0f - 0.7f * pos_occl;
                l *= gl * att * occ;
                r *= gr * att * occ;
            }
#endif
            if (viz) {
                int b = i * VIZ_BINS / BLK;
                float ai = fabsf(inbuf[i * channels]);
                if (channels > 1 && fabsf(inbuf[i * channels + 1]) > ai) ai = fabsf(inbuf[i * channels + 1]);
                float ao = fabsf(l);
                if (channels > 1 && fabsf(r) > ao) ao = fabsf(r);
                if (ai > viz_in[b]) viz_in[b] = ai;
                if (ao > viz_out[b]) viz_out[b] = ao;
            }
            float ap = fabsf(l);
            if (channels > 1 && fabsf(r) > ap) ap = fabsf(r);
            if (ap > block_peak) block_peak = ap;
            if (limit) {
                l = tanhf(l); if (channels > 1) r = tanhf(r);
            }
            float dry = inbuf[i * channels];
            out[i * channels] = l;
            if (channels > 1) out[i * channels + 1] = r;
            stat_in += dry * dry;
            stat_out += l * l + (channels > 1 ? r * r : 0.0f);
        }
        if (dlen > 0) didx = (didx + 1) % dlen;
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
        if (viz) {
            fprintf(stderr, "VIZ");
            for (int b = 0; b < VIZ_BINS; b++)
                fprintf(stderr, " %.3f %.3f", viz_in[b], viz_out[b]);
            fprintf(stderr, "\n");
            fflush(stderr);
        }
        fwrite(out, 4, (size_t)BLK * channels, stdout);
        fflush(stdout);
        head = (head + 1) % parts;
        blocks_done++;
        if (status && blocks_done % 8 == 0) {
            double n = 8.0 * BLK * channels;
            fprintf(stderr, "STATUS %.5f %.5f\n", sqrt(stat_in / n), sqrt(stat_out / n));
            fflush(stderr);
            stat_in = stat_out = 0;
        }
    }
    double dt = (now_ms() - t_start) / 1e3;
    fprintf(stderr, "done: %ld blocks, %.2f s wall, block=%.1f ms → %.1fx realtime\n",
            blocks_done, dt, 1000.0 * BLK / rate, (blocks_done * (double)BLK / rate) / dt);
    return 0;
}
