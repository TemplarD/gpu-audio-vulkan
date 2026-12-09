# AMD TrueAudio / Tensilica DSP — research notes

## What it was

- Introduced 2013 as an on-die audio co-processor: **Cadence Tensilica HiFi EP**
  cores with 56-bit MAC, **32 KiB I-cache, 32 KiB D-cache, 8 KiB scratchpad**
  per core. Several cores could sit on one die.
- Programmed through AMD's **TrueAudio API** and an **Audiokinetic Wwise plugin**;
  GenAudio **AstoundSound** also used it. Games: **Thief (2014)**, **Murdered:
  Soul Suspect**, **Lichdom: Battlemage**, **Star Citizen** (alpha). Wikipedia
  also lists PlayStation 4 hardware support.
- AMD retired the original TrueAudio from Radeon Software **Crimson 16.40**
  (2016). Successor **TrueAudio Next (TAN, 2016)** dropped the DSP and ran the
  same algorithms as **OpenCL kernels on GCN compute units**, optionally
  reserving CUs for audio QoS. TAN was integrated into **Steam Audio** (2018)
  and FMOD; the GPUOpen TAN page is now **archived** (updated 2023).

## Why it never took off

- Four games, one middleware plugin, Windows-first API.
- Chicken-and-egg: few supported cards (R7 260/260X, R9 285/290/290X/295X2,
  Kaveri/Carrizo APUs) vs. developers' time; audio is rarely a selling point.
- Driver support removed in 2016, so even those games lost the DSP path on
  newer drivers.

## Status on Linux (verified on R9 Fury / Fiji, kernel 7.x, Mesa RADV)

| Check | Result |
|---|---|
| `CONFIG_DRM_AMD_ACP` | `=y` in the kernel |
| `amdgpu_acp.c` | handles APU audio only (`CHIP_STONEY`, I2S/PCM); no dGPU init call |
| ACP device in sysfs / ACPI | absent |
| ALSA cards | only Intel HDA + Fiji HDMI/DP audio (`1002:aae8`) |
| kernel log | no ACP/TrueAudio messages |
| ACP firmware for Fiji | absent (`/lib/firmware/amdgpu` has only `*_ta.bin` PSP blobs) |
| OpenCL | Mesa rusticl exposes the platform but **0 devices** (no gfx803 support); clover not installed |
| TrueAudio Next | requires OpenCL → cannot run |
| TAN SDK (GPUOpen, archived) | Windows 7/8.1/10 + AMD APP SDK requirement; Linux only in a beta branch, still needs OpenCL |

The marketing position is inconsistent: AMD's R9 Fury/Nano spec sheets listed
TrueAudio, while independent SIP lists attribute the block to Bonaire/Tonga/
Hawaii. Either way, the Linux driver never instantiates an ACP device for these
discrete GPUs, so the DSP is unreachable from userspace.

## What "programming the DSP ourselves" would require

A hypothetical out-of-tree driver would need, at minimum:

1. **Register map** of the ACP/DSP block (base address, ring buffers, doorbells,
   reset/power sequencing) — AMD NDA documentation; the mainline `amdgpu_acp`
   code covers the APU variant only.
2. **Firmware** for the Tensilica cores (and its signature/loading protocol).
   No TrueAudio firmware blob exists in linux-firmware for these GPUs.
3. **A Tensilica Xtensa toolchain** capable of the HiFi EP ISA extensions —
   Cadence's toolchain is commercial; upstream binutils has only partial Xtensa
   support and no HiFi EP DSP extensions.
4. **DMA/ring-buffer plumbing** between system memory and the DSP scratchpad
   (the block appears to share a mux with SDMA2: the driver contains the string
   "SDMA2 or ACP").
5. **Kernel integration** (PCI/GPU power domains, runtime PM, IOMMU) and a
   userspace ABI.
6. **Reverse engineering** if no documentation: sniffing the Windows driver,
   guessing register offsets, risking GPU hangs. Not realistically achievable
   without hardware documentation.

Without root access even reading the GPU BAR (`resource0` is root-only) is
blocked, so no non-invasive register poking is possible either.

## Speed comparison (published numbers + estimates)

| | XMOS xCORE-200 (XU208) | XMOS xCORE-200 (16-core) | AMD TrueAudio (R9 290/Fiji class) |
|---|---|---|---|
| Cores | 8 logical, 500 MHz | 16 logical, 2000 MIPS | 3 × Tensilica HiFi2 EP |
| MAC | 32×32→64, 64-bit acc | same | 24×24 MAC class, 56-bit acc |
| Peak | 500 MIPS / 1000 dual-issue | 2000 MIPS | not published |
| Sustained MAC | **250 MMAC/s** | **1000 MMAC/s** | ~0.3–1.5 GMAC/s (estimate) |
| Local memory | 256 KB–1 MB SRAM | 512 KB–1 MB | 32K I + 32K D + 8K scratch per core; 384 KB shared; up to 64 MB frame buffer |
| Programmable | yes, xcc/XC/C | yes | closed firmware/API |

AMD never published the TrueAudio clock or FLOPS; the estimate assumes 3 cores at
~400–500 MHz with one 24-bit MAC per cycle. Even at the high end the whole
TrueAudio block is in the same order as a 16-core XMOS part, and one 8-core XMOS
tile (250 MMAC/s) is comparable to a single TrueAudio core. For reference the
Fiji GPU does ~1750 GMAC/s peak fp32 (our measured FIR engine reaches
~244 GMAC/s) — 100–1000× either DSP, at 250 W instead of ~1 W.

Audio workloads are latency-bound, so raw MAC numbers matter less: a 48 kHz
stereo 512-tap convolution needs only ~50 MMAC/s, which both an 8-core XMOS and
the TrueAudio block handle easily.

## Is it like an XMOS chip?

No — despite both being "multi-core audio DSPs", they are different classes:

| | XMOS xCORE | AMD TrueAudio |
|---|---|---|
| Package | standalone SoC (USB/I2S/SPDIF) | SIP block inside the GPU die |
| Connection | external bus (USB, I2S, PCIe on some) | internal GPU fabric, no separate device |
| Programming | open xcc toolchain, documented ISA, dev boards | closed; NDA register map, signed firmware, commercial toolchain |
| OS support | class-compliant USB audio on Linux/macOS/Windows | Windows-only API; Linux never exposed for dGPUs |
| Can you "plug it in separately"? | yes (USB audio interface) | no — it only exists as part of the GPU |
| Status | active ecosystem | dead since 2016 (DSP), TAN archived |

So TrueAudio cannot be attached or reprogrammed like an XMOS board; it is a
fixed-function block that only the GPU driver can bring up.

## Practical alternative

`fft_conv` / `fft_stream` / `scene3d.py` in this repository implement the same
class of processing — partitioned FFT convolution, mixing, spatialization — on
the GPU's compute units through Vulkan. They run on Linux with Mesa, need no
OpenCL, and can coexist with other GPU workloads (verified alongside an LLM
server; no CU reservation, so throughput drops under contention).
