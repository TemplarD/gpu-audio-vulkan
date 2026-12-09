// vk_fir.c — Vulkan compute FIR convolution demo (TrueAudio-Next-style on RADV).
// Build: glslc fir.comp -o fir.spv && gcc -O2 vk_fir.c -lvulkan -lm -o vk_fir
// Run:   ./vk_fir [taps] [samples] [iters]
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define VK_CHECK(x) do { VkResult r = (x); if (r != VK_SUCCESS) { \
    fprintf(stderr, "Vulkan error %d at %s:%d\n", r, __FILE__, __LINE__); exit(1); } } while (0)

static double now_ms(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

static uint32_t find_mem_type(VkPhysicalDevice pd, uint32_t bits, VkMemoryPropertyFlags props) {
    VkPhysicalDeviceMemoryProperties mp; vkGetPhysicalDeviceMemoryProperties(pd, &mp);
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & props) == props) return i;
    return UINT32_MAX;
}

static uint32_t make_buffer(VkPhysicalDevice pd, VkDevice dev, VkDeviceSize size,
                            VkBufferUsageFlags usage, VkMemoryPropertyFlags props,
                            VkBuffer *buf, VkDeviceMemory *mem) {
    VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = size, .usage = usage, .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
    VK_CHECK(vkCreateBuffer(dev, &bi, NULL, buf));
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(dev, *buf, &req);
    uint32_t mt = find_mem_type(pd, req.memoryTypeBits, props);
    if (mt == UINT32_MAX) { fprintf(stderr, "no memory type\n"); exit(1); }
    VkMemoryAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = req.size, .memoryTypeIndex = mt };
    VK_CHECK(vkAllocateMemory(dev, &ai, NULL, mem));
    VK_CHECK(vkBindBufferMemory(dev, *buf, *mem, 0));
    return mt;
}

int main(int argc, char **argv) {
    uint32_t K = argc > 1 ? (uint32_t)atoi(argv[1]) : 512;      // taps
    uint32_t N = argc > 2 ? (uint32_t)atoi(argv[2]) : (1u << 20); // samples
    uint32_t ITERS = argc > 3 ? (uint32_t)atoi(argv[3]) : 20;

    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "vk_fir", .apiVersion = VK_API_VERSION_1_1 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo = &app };
    VkInstance inst; VK_CHECK(vkCreateInstance(&ici, NULL, &inst));

    uint32_t ndev = 0; VK_CHECK(vkEnumeratePhysicalDevices(inst, &ndev, NULL));
    if (!ndev) { fprintf(stderr, "no Vulkan devices\n"); return 1; }
    VkPhysicalDevice *pds = calloc(ndev, sizeof(*pds));
    VK_CHECK(vkEnumeratePhysicalDevices(inst, &ndev, pds));
    VkPhysicalDevice pd = pds[0];
    for (uint32_t i = 0; i < ndev; i++) {
        VkPhysicalDeviceProperties p; vkGetPhysicalDeviceProperties(pds[i], &p);
        if (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU) { pd = pds[i]; break; }
    }
    VkPhysicalDeviceProperties props; vkGetPhysicalDeviceProperties(pd, &props);
    printf("device: %s\n", props.deviceName);

    uint32_t nqf = 0; vkGetPhysicalDeviceQueueFamilyProperties(pd, &nqf, NULL);
    VkQueueFamilyProperties *qfs = calloc(nqf, sizeof(*qfs));
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nqf, qfs);
    uint32_t qf = UINT32_MAX;
    for (uint32_t i = 0; i < nqf; i++) if (qfs[i].queueFlags & VK_QUEUE_COMPUTE_BIT) { qf = i; break; }
    if (qf == UINT32_MAX) { fprintf(stderr, "no compute queue\n"); return 1; }

    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = qf, .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qci };
    VkDevice dev; VK_CHECK(vkCreateDevice(pd, &dci, NULL, &dev));
    VkQueue q; vkGetDeviceQueue(dev, qf, 0, &q);

    // shader
    FILE *f = fopen("fir.spv", "rb");
    if (!f) { fprintf(stderr, "fir.spv not found (run glslc)\n"); return 1; }
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    uint32_t *code = malloc(sz); fread(code, 1, sz, f); fclose(f);
    VkShaderModuleCreateInfo smci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = (size_t)sz, .pCode = code };
    VkShaderModule sm; VK_CHECK(vkCreateShaderModule(dev, &smci, NULL, &sm));

    // buffers
    VkDeviceSize in_bytes = (VkDeviceSize)(N + K) * 4;
    VkBuffer bin, btap, bout; VkDeviceMemory min, mtap, mout;
    VkMemoryPropertyFlags host = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    make_buffer(pd, dev, in_bytes, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, host, &bin, &min);
    make_buffer(pd, dev, (VkDeviceSize)K * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, host, &btap, &mtap);
    make_buffer(pd, dev, (VkDeviceSize)N * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, host, &bout, &mout);

    float *hx, *hh, *hy;
    vkMapMemory(dev, min, 0, VK_WHOLE_SIZE, 0, (void **)&hx);
    vkMapMemory(dev, mtap, 0, VK_WHOLE_SIZE, 0, (void **)&hh);
    vkMapMemory(dev, mout, 0, VK_WHOLE_SIZE, 0, (void **)&hy);
    for (uint32_t i = 0; i < N + K; i++) hx[i] = sinf((float)i * 0.001f) + 0.3f * sinf((float)i * 0.013f);
    for (uint32_t i = 0; i < K; i++) hh[i] = expf(-3.0f * (float)i / (float)K) * cosf((float)i * 0.05f);

    // descriptor set
    VkDescriptorSetLayoutBinding binds[3] = {
        { .binding = 0, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT },
        { .binding = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT },
        { .binding = 2, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT },
    };
    VkDescriptorSetLayoutCreateInfo dslci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = 3, .pBindings = binds };
    VkDescriptorSetLayout dsl; VK_CHECK(vkCreateDescriptorSetLayout(dev, &dslci, NULL, &dsl));

    VkDescriptorPoolSize ps = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 3 };
    VkDescriptorPoolCreateInfo dpci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &ps };
    VkDescriptorPool dp; VK_CHECK(vkCreateDescriptorPool(dev, &dpci, NULL, &dp));
    VkDescriptorSetAllocateInfo dsai = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = dp, .descriptorSetCount = 1, .pSetLayouts = &dsl };
    VkDescriptorSet ds; VK_CHECK(vkAllocateDescriptorSets(dev, &dsai, &ds));

    VkDescriptorBufferInfo dbi[3] = {
        { .buffer = bin, .range = VK_WHOLE_SIZE }, { .buffer = btap, .range = VK_WHOLE_SIZE },
        { .buffer = bout, .range = VK_WHOLE_SIZE } };
    VkWriteDescriptorSet w[3];
    for (int i = 0; i < 3; i++) w[i] = (VkWriteDescriptorSet){
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = ds, .dstBinding = (uint32_t)i,
        .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &dbi[i] };
    vkUpdateDescriptorSets(dev, 3, w, 0, NULL);

    // pipeline
    VkPushConstantRange pcr = { .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .offset = 0, .size = 8 };
    VkPipelineLayoutCreateInfo plci = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1, .pSetLayouts = &dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr };
    VkPipelineLayout pl; VK_CHECK(vkCreatePipelineLayout(dev, &plci, NULL, &pl));
    VkComputePipelineCreateInfo cpci = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                   .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = sm, .pName = "main" },
        .layout = pl };
    VkPipeline pipe; VK_CHECK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci, NULL, &pipe));

    // command buffer
    VkCommandPoolCreateInfo cpi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = qf };
    VkCommandPool cp; VK_CHECK(vkCreateCommandPool(dev, &cpi, NULL, &cp));
    VkCommandBufferAllocateInfo cai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = cp, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkCommandBuffer cb; VK_CHECK(vkAllocateCommandBuffers(dev, &cai, &cb));
    VkCommandBufferBeginInfo cbbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
    VK_CHECK(vkBeginCommandBuffer(cb, &cbbi));
    vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipe);
    vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &ds, 0, NULL);
    uint32_t pcs[2] = { N, K };
    vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 8, pcs);
    vkCmdDispatch(cb, (N + 255) / 256, 1, 1);
    VK_CHECK(vkEndCommandBuffer(cb));

    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VkFence fence; VK_CHECK(vkCreateFence(dev, &fci, NULL, &fence));
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1, .pCommandBuffers = &cb };

    // warmup
    VK_CHECK(vkQueueSubmit(q, 1, &si, fence));
    VK_CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX));
    vkResetFences(dev, 1, &fence);

    double t0 = now_ms();
    for (uint32_t it = 0; it < ITERS; it++) {
        VK_CHECK(vkQueueSubmit(q, 1, &si, fence));
        VK_CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX));
        vkResetFences(dev, 1, &fence);
    }
    double dt = (now_ms() - t0) / 1e3;
    vkDeviceWaitIdle(dev);

    double samples = (double)N * ITERS;
    double sps = samples / dt;
    double gflops = 2.0 * K * samples / dt / 1e9;
    printf("taps=%u samples=%u iters=%u  time=%.3f s\n", K, N, ITERS, dt);
    printf("GPU: %.1f Msamples/s  %.2f GFLOPS  → %.0f моно-потоков 48kHz (или %.0f стерео)\n",
           sps / 1e6, gflops, sps / 48000.0, sps / 48000.0 / 2.0);

    // CPU reference (single thread, naive) — копируем во избежание WC-памяти
    float *mx = malloc((size_t)(N + K) * 4), *mh = malloc((size_t)K * 4);
    memcpy(mx, hx, (size_t)(N + K) * 4); memcpy(mh, hh, (size_t)K * 4);
    double c0 = now_ms();
    double acc = 0;
    for (uint32_t i = 0; i < N; i++) {
        float s = 0;
        for (uint32_t t = 0; t < K; t++) s += mx[i + t] * mh[t];
        acc += s;
    }
    double cdt = (now_ms() - c0) / 1e3;
    double csps = N / cdt;
    printf("CPU 1 thread: %.2f Msamples/s  (sum %.3f)  ускорение %.1fx\n",
           csps / 1e6, acc, sps / csps);
    free(mx); free(mh);

    vkDestroyFence(dev, fence, NULL);
    vkDestroyPipeline(dev, pipe, NULL);
    vkDestroyPipelineLayout(dev, pl, NULL);
    vkDestroyCommandPool(dev, cp, NULL);
    vkDestroyShaderModule(dev, sm, NULL);
    vkDestroyDescriptorPool(dev, dp, NULL);
    vkDestroyDescriptorSetLayout(dev, dsl, NULL);
    vkDestroyBuffer(dev, bin, NULL); vkDestroyBuffer(dev, btap, NULL); vkDestroyBuffer(dev, bout, NULL);
    vkFreeMemory(dev, min, NULL); vkFreeMemory(dev, mtap, NULL); vkFreeMemory(dev, mout, NULL);
    vkDestroyDevice(dev, NULL);
    vkDestroyInstance(inst, NULL);
    return 0;
}
