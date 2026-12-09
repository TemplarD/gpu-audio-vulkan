// fft_stream.c — real-time-capable streaming convolution (Vulkan compute).
//
// Reads raw mono float32 (f32le) blocks from stdin, writes processed f32le to
// stdout. Latency: one block (512 samples ~= 10.7 ms @ 48 kHz) + GPU time.
// Usage:  ./fft_stream impulse.wav < in.raw > out.raw
//         ffmpeg -i in.wav -f f32le -ac 1 -ar 48000 - | ./fft_stream ir.wav | \
//                aplay -f FLOAT_LE -c 1 -r 48000
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#define FFT_N 1024
#define BLK   512

#define VK_CHECK(x) do { VkResult _r = (x); if (_r != VK_SUCCESS) { \
    fprintf(stderr, "Vulkan error %d at %s:%d\n", _r, __FILE__, __LINE__); exit(1); } } while (0)

static double now_ms(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

// ---------- WAV (только чтение IR) ----------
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

typedef struct { VkBuffer buf; VkDeviceMemory mem; void *ptr; VkDeviceSize size; } GpuBuf;

static GpuBuf make_buf(VkPhysicalDevice pd, VkDevice dev, VkDeviceSize size) {
    GpuBuf b = { .size = size };
    VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
    VK_CHECK(vkCreateBuffer(dev, &bi, NULL, &b.buf));
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(dev, b.buf, &req);
    uint32_t mt = find_mem(pd, req.memoryTypeBits,
        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    if (mt == UINT32_MAX) { fprintf(stderr, "no host-visible mem\n"); exit(1); }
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
    if (argc < 2) { fprintf(stderr, "usage: %s impulse.wav [--status] [--mix 0..1] [--gain x] < in.f32le > out.f32le\n", argv[0]); return 1; }
    const char *ir_path = argv[1];
    double mix = 1.0, gain = 1.0;
    int status = 0;
    for (int i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "--status")) status = 1;
        else if (!strcmp(argv[i], "--mix") && i + 1 < argc) mix = atof(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) gain = atof(argv[++i]);
    }
    Wav ir;
    if (read_wav(ir_path, &ir)) { fprintf(stderr, "bad IR wav\n"); return 1; }
    const long parts = (ir.frames + BLK - 1) / BLK;
    fprintf(stderr, "IR: %ld frames @ %d Hz, %ld partitions; block=%d (%.1f ms)\n",
            ir.frames, ir.rate, parts, BLK, 1000.0 * BLK / ir.rate);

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

    GpuBuf bx = make_buf(pd, dev, BLK * 4);
    GpuBuf bX = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
    memset(bX.ptr, 0, (size_t)parts * FFT_N * 8);   // ринг должен стартовать с нулей
    GpuBuf bh = make_buf(pd, dev, (VkDeviceSize)parts * FFT_N * 8);
    GpuBuf bA = make_buf(pd, dev, FFT_N * 8);
    GpuBuf bY = make_buf(pd, dev, FFT_N * 8);

    // IR partitions -> bh (частотный домен)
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
    memcpy(bh.ptr, bX.ptr, (size_t)parts * FFT_N * 8);   // H(f) в bh
    memset(bX.ptr, 0, (size_t)parts * FFT_N * 8);         // ring снова пуст
    fprintf(stderr, "IR FFT done (%ld partitions)\n", parts);

    // ---- streaming loop ----
    float tail[BLK]; memset(tail, 0, sizeof(tail));
    long head = 0;                                // текущий слот в ринге
    double t_start = now_ms();
    long blocks_done = 0;
    double stat_in = 0.0, stat_out = 0.0;
    float inbuf[BLK];
    size_t got;
    int flush = 0, flush_left = 0;

    for (;;) {
        if (!flush) {
            got = fread(inbuf, 4, BLK, stdin);
            if (got < BLK) {
                for (size_t i = got; i < BLK; i++) inbuf[i] = 0;
                if (got == 0) { flush = 1; flush_left = (int)parts; }
                else { flush = 1; flush_left = (int)parts; } // последний неполный блок + хвост
            }
        } else {
            if (flush_left-- <= 0) break;
            memset(inbuf, 0, sizeof(inbuf));
        }

        // 1) input FFT -> Xring[head]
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

        // 2) ring multiply-accumulate
        write_set(dev, sets[1], bX.buf, 0, VK_WHOLE_SIZE, bh.buf, 0, VK_WHOLE_SIZE, bA.buf);
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipes[2]);
        vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &sets[1], 0, NULL);
        pc[0] = (uint32_t)parts; pc[1] = (uint32_t)head;
        vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pc);
        vkCmdDispatch(cb, (FFT_N + 255) / 256, 1, 1);
        vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, NULL, 0, NULL);

        // 3) inverse FFT -> bY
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

        const float *y = (const float *)bY.ptr;   // vec2: Re,Im
        float out[BLK];
        for (int i = 0; i < BLK; i++) {
            float wet = y[2 * i] + tail[i];
            tail[i] = y[2 * (BLK + i)];
            out[i] = (float)(gain * (mix * wet + (1.0 - mix) * inbuf[i]));
            stat_in += inbuf[i] * inbuf[i];
            stat_out += out[i] * out[i];
        }
        fwrite(out, 4, BLK, stdout);
        fflush(stdout);
        head = (head + 1) % parts;
        blocks_done++;
        if (status && blocks_done % 8 == 0) {
            fprintf(stderr, "STATUS %.5f %.5f\n",
                    sqrt(stat_in / (8.0 * BLK)), sqrt(stat_out / (8.0 * BLK)));
            fflush(stderr);
            stat_in = stat_out = 0.0;
        }
    }
    double dt = (now_ms() - t_start) / 1e3;
    fprintf(stderr, "done: %ld blocks, %.2f s wall, block=%.1f ms → %.1fx realtime\n",
            blocks_done, dt, 1000.0 * BLK / ir.rate, (blocks_done * (double)BLK / ir.rate) / dt);
    return 0;
}
