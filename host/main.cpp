// Process one raw gray8 frame. Keep stdout binary and send diagnostics to stderr.
#include "../src/sobel.h"

#include <charconv>
#include <cstdio>
#include <cstring>
#include <exception>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static bool dimension(const char *text, int limit, int &value) {
    const char *end = text + std::strlen(text);
    const auto parsed = std::from_chars(text, end, value);
    return parsed.ec == std::errc{} && parsed.ptr == end && value >= MIN_DIM && value <= limit;
}

int main(int argc, char **argv) try {
    int width, height;
    if (argc != 3 || !dimension(argv[1], MAX_WIDTH, width) || !dimension(argv[2], MAX_HEIGHT, height)) {
        std::fprintf(stderr, "Usage: sobel_host WIDTH HEIGHT (width %d..%d, height %d..%d)\n",
                     MIN_DIM, MAX_WIDTH, MIN_DIM, MAX_HEIGHT);
        return 2;
    }
#ifdef _WIN32
    if (_setmode(_fileno(stdin), _O_BINARY) == -1 || _setmode(_fileno(stdout), _O_BINARY) == -1) {
        std::fprintf(stderr, "Cannot enable binary standard I/O\n");
        return 1;
    }
#endif

    std::vector<unsigned char> frame(static_cast<std::size_t>(width) * height);
    if (std::fread(frame.data(), 1, frame.size(), stdin) != frame.size() ||
        std::fgetc(stdin) != EOF || std::ferror(stdin)) {
        std::fprintf(stderr, "Expected exactly %zu raw grayscale bytes on stdin\n", frame.size());
        return 2;
    }

    pixel_stream_t in("in"), out("out");
    for (std::size_t i = 0; i < frame.size(); ++i) {
        pixel_t p;
        p.data = frame[i];
        p.keep = p.strb = 1;
        p.user = (i == 0);
        p.last = ((i + 1) % width == 0);
        p.id = p.dest = 0;
        in.write(p);
    }
    sobel_accel(in, out, width, height);
    if (!in.empty() || out.size() != frame.size()) {
        std::fprintf(stderr, "Stream length error: %zu unread, %zu output, expected %zu output\n",
                     in.size(), out.size(), frame.size());
        return 1;
    }
    for (std::size_t i = 0; i < frame.size(); ++i) {
        const pixel_t p = out.read();
        if (p.user != (i == 0) || p.last != ((i + 1) % width == 0) ||
            p.keep != 1 || p.strb != 1 || p.id != 0 || p.dest != 0) {
            std::fprintf(stderr, "Invalid AXI4-Stream sideband at pixel %zu\n", i);
            return 1;
        }
        frame[i] = p.data;
    }

    if (std::fwrite(frame.data(), 1, frame.size(), stdout) != frame.size() || std::fflush(stdout)) {
        std::fprintf(stderr, "Cannot write output frame\n");
        return 1;
    }
    return 0;
} catch (const std::exception &e) {
    std::fprintf(stderr, "sobel_host: %s\n", e.what());
    return 1;
}
