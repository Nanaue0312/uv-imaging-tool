#pragma once

namespace uv::benchmark {

/**
 * Run headless C++ benchmark equivalent to `python -m noise_detect.benchmark`.
 * Supports:
 *   --benchmark
 *   --synthetic (default)
 *   --frames <N> (default 300)
 *   --width <W> (default 1920)
 *   --height <H> (default 1080)
 *   --mode <monitor|record> (default monitor)
 *   --record-video
 *   --video-encoder <auto|nvenc|qsv|amf|mf|videotoolbox|software>
 *   --output <DIR>
 *   --opencv-threads <N> (default 1)
 */
int run_benchmark_cli(int argc, char** argv);

}  // namespace uv::benchmark
