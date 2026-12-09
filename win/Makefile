# mingw-w64 cross build for the Windows front-end.
# The Vulkan engine needs a Vulkan import library; build it with MSVC/CMake,
# or generate libvulkan-1.a from vulkan-1.dll with dlltool.
CC      ?= x86_64-w64-mingw32-gcc
CFLAGS  ?= -O2 -Wall -D_WIN32_WINNT=0x0601
LDLIBS  ?= -lole32 -luuid

all: fft_wasapi.exe

wasapi.o: wasapi.c wasapi.h
	$(CC) $(CFLAGS) -c wasapi.c -o $@

fft_wasapi.o: fft_wasapi.c wasapi.h
	$(CC) $(CFLAGS) -c fft_wasapi.c -o $@

fft_wasapi.exe: fft_wasapi.o wasapi.o
	$(CC) $^ $(LDLIBS) -o $@

clean:
	rm -f *.o *.exe

.PHONY: all clean
