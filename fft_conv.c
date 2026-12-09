// fft_conv.c — GPU FFT convolution reverb (Vulkan compute, RADV/Fiji)
// Usage: ./fft_conv input.wav impulse.wav output.wav
// Uniform partitioned convolution (FFT_N=1024, B=512) + overlap-add.
// Поддерживает моно/стерео вход и моно/стерео IR (каждый канал — отдельный прогон).
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define FFT_N 1024
#define BLK   512

#define VK_CHECK(x) do { VkResult _r = (x); if (_r != VK_SUCCESS) { \
    fprintf(stderr, "Vulkan error %d at %s:%d\n", _r, __FILE__, __LINE__); exit(1); } } while (0)

static double now_ms(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

// ---------------- WAV I/O ----------------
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
    if (sz < 44 || memcmp(buf, "RIFF", 4) || memcmp(buf + 8, "WAVE", 4)) {
        fprintf(stderr, "%s: not WAV\n", path); free(buf); return -1;
    }
    int fmt = 0, ch = 0, rate = 0, bits = 0;
    const uint8_t *data = NULL; long data_sz = 0;
    long pos = 12;
    while (pos + 8 <= sz) {
        uint32_t csz = rd32(buf + pos + 4);
        const uint8_t *c = buf + pos + 8;
        if (!memcmp(buf + pos, "fmt ", 4) && csz >= 16) {
            fmt = rd16(c); ch = rd16(c + 2); rate = (int)rd32(c + 4); bits = rd16(c + 14);
        } else if (!memcmp(buf + pos, "data", 4)) {
            data = c; data_sz = csz; if (pos + 8 + csz > sz) data_sz = sz - (pos + 8);
        }
        pos += 8 + csz + (csz & 1);
    }
    if (!data || ch < 1 || rate < 8000 || bits < 8) { fprintf(stderr, "%s: bad fmt\n", path); free(buf); return -1; }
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
        else if (fmt == 1 && bits == 8) v = (p[0] - 128) / 128.0f;
        out[i] = v;
    }
    free(buf);
    w->channels = ch; w->rate = rate; w->bits = bits; w->is_float = (fmt == 3); w->frames = frames; w->data = out;
    return 0;
}

static void wr32(uint8_t *p, uint32_t v) { p[0]=v; p[1]=v>>8; p[2]=v>>16; p[3]=v>>24; }
static void wr16(uint8_t *p, uint16_t v) { p[0]=v; p[1]=v>>8; }

static int write_wav_f32(const char *path, const float *data, long frames, int ch, int rate) {
    FILE *f = fopen(path, "wb");
    if (!f) { perror(path); return -1; }
    uint32_t data_sz = (uint32_t)((uint64_t)frames * ch * 4);
    uint8_t hdr[44];
    memcpy(hdr, "RIFF", 4); wr32(hdr + 4, 36 + data_sz); memcpy(hdr + 8, "WAVE", 4);
    memcpy(hdr + 12, "fmt ", 4); wr32(hdr + 16, 16); wr16(hdr + 20, 3); wr16(hdr + 22, (uint16_t)ch);
    wr32(hdr + 24, (uint32_t)rate); wr32(hdr + 28, (uint32_t)(rate * ch * 4));
    wr16(hdr + 32, (uint16_t)(ch * 4)); wr16(hdr + 34, 32);
    memcpy(hdr + 36, "data", 4); wr32(hdr + 40, data_sz);
    fwrite(hdr, 1, 44, f);
    fwrite(data, 4, (size_t)frames * ch, f);
    fclose(f);
    return 0;
}

// ---------------- Vulkan ----------------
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
    uint32_t mt = find_mem(pd, req.memoryTypeBits,
        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    if (mt == UINT32_MAX) { fprintf(stderr, "no host-visible mem\n"); exit(1); }
    VkMemoryAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = req.size, .memoryTypeIndex = mt };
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
    VkShaderModuleCreateInfo ci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = (size_t)sz, .pCode = code };
    VkShaderModule m; VK_CHECK(vkCreateShaderModule(dev, &ci, NULL, &m));
    free(code);
    return m;
}

typedef struct {
    VkDevice dev; VkQueue q; VkCommandBuffer cb; VkFence fence;
    VkPipelineLayout pl;
    VkPipeline p_fwd, p_inv, p_cmul, p_ovl;
    VkDescriptorSet sets[5];
    GpuBuf bir, bh, bx, bX, bA, bY, bo;
    long parts, blocks;
} Ctx;

static void record_passes(Ctx *c) {
    VK_CHECK(vkResetCommandBuffer(c->cb, 0));
    VkCommandBufferBeginInfo cbbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
    VK_CHECK(vkBeginCommandBuffer(c->cb, &cbbi));

    VkMemoryBarrier mb = { .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_SHADER_READ_BIT };
    #define BARRIER() vkCmdPipelineBarrier(c->cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, \
        VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL)
    uint32_t pc[2];

    vkCmdBindPipeline(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->p_fwd);
    vkCmdBindDescriptorSets(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->pl, 0, 1, &c->sets[0], 0, NULL);
    pc[0] = (uint32_t)c->parts; pc[1] = 0;
    vkCmdPushConstants(c->cb, c->pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
    vkCmdDispatch(c->cb, (uint32_t)c->parts, 1, 1);
    BARRIER();

    vkCmdBindDescriptorSets(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->pl, 0, 1, &c->sets[1], 0, NULL);
    pc[0] = (uint32_t)c->blocks; pc[1] = 0;
    vkCmdPushConstants(c->cb, c->pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
    vkCmdDispatch(c->cb, (uint32_t)c->blocks, 1, 1);
    BARRIER();

    vkCmdBindPipeline(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->p_cmul);
    vkCmdBindDescriptorSets(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->pl, 0, 1, &c->sets[2], 0, NULL);
    pc[0] = (uint32_t)c->blocks; pc[1] = (uint32_t)c->parts;
    vkCmdPushConstants(c->cb, c->pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
    vkCmdDispatch(c->cb, (uint32_t)((c->blocks * FFT_N + 255) / 256), 1, 1);
    BARRIER();

    vkCmdBindPipeline(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->p_inv);
    vkCmdBindDescriptorSets(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->pl, 0, 1, &c->sets[3], 0, NULL);
    pc[0] = (uint32_t)c->blocks; pc[1] = 0;
    vkCmdPushConstants(c->cb, c->pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
    vkCmdDispatch(c->cb, (uint32_t)c->blocks, 1, 1);
    BARRIER();

    vkCmdBindPipeline(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->p_ovl);
    vkCmdBindDescriptorSets(c->cb, VK_PIPELINE_BIND_POINT_COMPUTE, c->pl, 0, 1, &c->sets[4], 0, NULL);
    pc[0] = (uint32_t)c->blocks; pc[1] = 0;
    vkCmdPushConstants(c->cb, c->pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
    vkCmdDispatch(c->cb, (uint32_t)((c->blocks * BLK + 255) / 256), 1, 1);
    VK_CHECK(vkEndCommandBuffer(c->cb));
}

static void submit_and_wait(Ctx *c) {
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &c->cb };
    VK_CHECK(vkQueueSubmit(c->q, 1, &si, c->fence));
    VK_CHECK(vkWaitForFences(c->dev, 1, &c->fence, VK_TRUE, UINT64_MAX));
    VK_CHECK(vkResetFences(c->dev, 1, &c->fence));
}

static void bind_set(Ctx *c, int idx, VkBuffer b0, VkBuffer b1, VkBuffer b2) {
    VkDescriptorBufferInfo dbi[3] = {
        { .buffer = b0, .offset = 0, .range = VK_WHOLE_SIZE },
        { .buffer = b1, .offset = 0, .range = VK_WHOLE_SIZE },
        { .buffer = b2, .offset = 0, .range = VK_WHOLE_SIZE } };
    VkWriteDescriptorSet wr[3];
    for (int i = 0; i < 3; i++) wr[i] = (VkWriteDescriptorSet){
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = c->sets[idx], .dstBinding = (uint32_t)i,
        .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &dbi[i] };
    vkUpdateDescriptorSets(c->dev, 3, wr, 0, NULL);
}

int main(int argc, char **argv) {
    if (argc < 4) { fprintf(stderr, "usage: %s input.wav impulse.wav output.wav\n", argv[0]); return 1; }

    Wav in, ir;
    if (read_wav(argv[1], &in) || read_wav(argv[2], &ir)) return 1;
    printf("input: %ld frames, %d ch, %d Hz; IR: %ld frames, %d ch, %d Hz\n",
           in.frames, in.channels, in.rate, ir.frames, ir.channels, ir.rate);

    if (ir.rate != in.rate) {
        double ratio = (double)in.rate / ir.rate;
        long n = (long)(ir.frames * ratio);
        float *r = calloc((size_t)n * ir.channels, sizeof(float));
        for (long i = 0; i < n; i++) {
            double s = i / ratio; long i0 = (long)s; long i1 = i0 + 1 < ir.frames ? i0 + 1 : ir.frames - 1;
            double t = s - i0;
            for (int ch = 0; ch < ir.channels; ch++)
                r[i * ir.channels + ch] = (1 - t) * ir.data[i0 * ir.channels + ch] + t * ir.data[i1 * ir.channels + ch];
        }
        free(ir.data); ir.data = r; ir.frames = n; ir.rate = in.rate;
        printf("IR resampled -> %ld frames @ %d Hz\n", ir.frames, ir.rate);
    }

    const int out_ch = in.channels > 2 ? 2 : in.channels;
    const long parts = (ir.frames + BLK - 1) / BLK;
    const long out_frames = in.frames + ir.frames - 1;
    const long blocks = (out_frames + BLK - 1) / BLK;
    printf("parts=%ld blocks=%ld out_frames=%ld (IR %.3f s), channels=%d\n",
           parts, blocks, out_frames, (double)ir.frames / ir.rate, out_ch);

    // ---------------- Vulkan init ----------------
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "fft_conv", .apiVersion = VK_API_VERSION_1_1 };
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
    VkPhysicalDeviceProperties props; vkGetPhysicalDeviceProperties(pd, &props);
    printf("GPU: %s\n", props.deviceName);

    uint32_t nqf = 0; vkGetPhysicalDeviceQueueFamilyProperties(pd, &nqf, NULL);
    VkQueueFamilyProperties *qfs = calloc(nqf, sizeof(*qfs));
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nqf, qfs);
    uint32_t qf = UINT32_MAX;
    for (uint32_t i = 0; i < nqf; i++) if (qfs[i].queueFlags & VK_QUEUE_COMPUTE_BIT) { qf = i; break; }

    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = qf, .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qci };
    VkDevice dev; VK_CHECK(vkCreateDevice(pd, &dci, NULL, &dev));
    VkQueue q; vkGetDeviceQueue(dev, qf, 0, &q);

    Ctx c = { .dev = dev, .q = q, .parts = parts, .blocks = blocks };
    VkShaderModule sm_fwd = load_shader(dev, "fft_fwd.spv");
    VkShaderModule sm_inv = load_shader(dev, "fft_inv.spv");
    VkShaderModule sm_cmul = load_shader(dev, "cmul_accum.spv");
    VkShaderModule sm_ovl = load_shader(dev, "overlap_add.spv");

    c.bir = make_buf(pd, dev, (VkDeviceSize)parts * BLK * 4);
    c.bh  = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
    c.bx  = make_buf(pd, dev, (VkDeviceSize)blocks * BLK * 4);
    c.bX  = make_buf(pd, dev, (VkDeviceSize)blocks * FFT_N * 8);
    c.bA  = make_buf(pd, dev, (VkDeviceSize)blocks * FFT_N * 8);
    c.bY  = make_buf(pd, dev, (VkDeviceSize)blocks * FFT_N * 8);
    c.bo  = make_buf(pd, dev, (VkDeviceSize)blocks * BLK * 4);

    VkDescriptorSetLayoutBinding binds[3];
    for (int i = 0; i < 3; i++) binds[i] = (VkDescriptorSetLayoutBinding){
        .binding = (uint32_t)i, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT };
    VkDescriptorSetLayoutCreateInfo dslci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = 3, .pBindings = binds };
    VkDescriptorSetLayout dsl; VK_CHECK(vkCreateDescriptorSetLayout(dev, &dslci, NULL, &dsl));

    VkDescriptorPoolSize ps = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 15 };
    VkDescriptorPoolCreateInfo dpci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = 5, .poolSizeCount = 1, .pPoolSizes = &ps };
    VkDescriptorPool dp; VK_CHECK(vkCreateDescriptorPool(dev, &dpci, NULL, &dp));
    VkDescriptorSetLayout layouts[5] = {dsl,dsl,dsl,dsl,dsl};
    VkDescriptorSetAllocateInfo dsai = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = dp, .descriptorSetCount = 5, .pSetLayouts = layouts };
    VK_CHECK(vkAllocateDescriptorSets(dev, &dsai, c.sets));

    VkPushConstantRange pcr = { .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .offset = 0, .size = 8 };
    VkPipelineLayoutCreateInfo plci = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1, .pSetLayouts = &dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr };
    VK_CHECK(vkCreatePipelineLayout(dev, &plci, NULL, &c.pl));

    VkPipeline *targets[4] = { &c.p_fwd, &c.p_inv, &c.p_cmul, &c.p_ovl };
    VkShaderModule mods[4] = { sm_fwd, sm_inv, sm_cmul, sm_ovl };
    for (int i = 0; i < 4; i++) {
        VkComputePipelineCreateInfo cpci = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
            .stage = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                       .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = mods[i], .pName = "main" },
            .layout = c.pl };
        VK_CHECK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci, NULL, targets[i]));
    }

    VkCommandPoolCreateInfo cpi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = qf };
    VkCommandPool cp; VK_CHECK(vkCreateCommandPool(dev, &cpi, NULL, &cp));
    VkCommandBufferAllocateInfo cai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = cp, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VK_CHECK(vkAllocateCommandBuffers(dev, &cai, &c.cb));
    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VK_CHECK(vkCreateFence(dev, &fci, NULL, &c.fence));

    // ---------------- обработка каналов ----------------
    float *out_mix = calloc((size_t)out_frames * out_ch, sizeof(float));
    float *padded_in = calloc((size_t)blocks * BLK, sizeof(float));
    float *padded_ir = calloc((size_t)parts * BLK, sizeof(float));
    double t0 = now_ms();

    for (int oc = 0; oc < out_ch; oc++) {
        int ic = oc < in.channels ? oc : 0;
        int irc = oc < ir.channels ? oc : 0;

        memset(padded_in, 0, (size_t)blocks * BLK * sizeof(float));
        for (long i = 0; i < in.frames; i++) padded_in[i] = in.data[i * in.channels + ic];
        memcpy(c.bx.ptr, padded_in, (size_t)blocks * BLK * 4);

        memset(padded_ir, 0, (size_t)parts * BLK * sizeof(float));
        for (long p = 0; p < parts; p++)
            for (long i = 0; i < BLK && p * BLK + i < ir.frames; i++)
                padded_ir[p * BLK + i] = ir.data[(p * BLK + i) * ir.channels + irc];
        memcpy(c.bir.ptr, padded_ir, (size_t)parts * BLK * 4);

        bind_set(&c, 0, c.bir.buf, c.bh.buf, c.bh.buf);
        bind_set(&c, 1, c.bx.buf, c.bX.buf, c.bX.buf);
        bind_set(&c, 2, c.bX.buf, c.bh.buf, c.bA.buf);
        bind_set(&c, 3, c.bA.buf, c.bY.buf, c.bY.buf);
        bind_set(&c, 4, c.bY.buf, c.bo.buf, c.bo.buf);

        record_passes(&c);
        submit_and_wait(&c);

        const float *gpuout = (const float *)c.bo.ptr;
        for (long i = 0; i < out_frames; i++) out_mix[i * out_ch + oc] = gpuout[i];
    }
    double dt = (double)(now_ms() - t0) / 1e3;

    double audio_s = (double)in.frames / in.rate;
    printf("GPU total: %.3f s for %.2f s audio (RTF %.4f, %.1fx realtime)\n",
           dt, audio_s, dt / audio_s, audio_s / dt);
    if (write_wav_f32(argv[3], out_mix, out_frames, out_ch, in.rate)) return 1;
    printf("wrote %s (%ld frames, %d ch @ %d Hz)\n", argv[3], out_frames, out_ch, in.rate);

    free(out_mix); free(padded_in); free(padded_ir); free(in.data); free(ir.data);
    (void)props; (void)qfs; (void)pds;
    return 0;
}
