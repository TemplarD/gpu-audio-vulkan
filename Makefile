CC      ?= gcc
CFLAGS  ?= -O2 -Wall
GLSL    ?= glslc
LDLIBS  ?= -lvulkan -lm

SHADERS = fir.spv fft_fwd.spv fft_inv.spv cmul_accum.spv cmul_ring.spv overlap_add.spv
BINS    = vk_fir fft_conv fft_stream fft_live

all: $(BINS)

%.spv: %.comp
	$(GLSL) $< -o $@

vk_fir: vk_fir.c fir.spv
	$(CC) $(CFLAGS) vk_fir.c $(LDLIBS) -o $@

fft_conv: fft_conv.c fft_fwd.spv fft_inv.spv cmul_accum.spv overlap_add.spv
	$(CC) $(CFLAGS) fft_conv.c $(LDLIBS) -o $@

fft_stream: fft_stream.c fft_fwd.spv fft_inv.spv cmul_ring.spv
	$(CC) $(CFLAGS) fft_stream.c $(LDLIBS) -o $@

fft_live: fft_live.c fft_fwd.spv fft_inv.spv cmul_ring.spv
	$(CC) $(CFLAGS) fft_live.c $(LDLIBS) -ldl -o $@

test: all
	python3 test_conv.py
	python3 test_stereo.py
	python3 test_stream.py
	python3 test_stream_stereo.py
	python3 test_scene.py
	python3 test_events.py
	python3 test_scene3d.py
	python3 test_scene_schema.py
	python3 test_ambisonic.py
	python3 test_viz.py
	python3 test_live3d.py
	python3 test_live_effects.py
	python3 test_room3d.py
	python3 test_extremes.py

install: all
	./install.sh

clean:
	rm -f $(BINS) $(SHADERS) *.wav *.raw scene.json
	rm -rf __pycache__

.PHONY: all test clean
