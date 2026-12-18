#include "media/video_encoder.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <sstream>
#include <unordered_map>
#include <vector>

#ifdef UV_HAS_FFMPEG
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavcodec/bsf.h>
#include <libavformat/avformat.h>
#include <libavutil/error.h>
#include <libavutil/imgutils.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
}
#endif

namespace uv::media {

#ifdef UV_HAS_FFMPEG

namespace {

constexpr uint64_t kMaxFaststartBytes = 256ULL * 1024ULL * 1024ULL;

std::string av_err_string(int errnum) {
    char buf[AV_ERROR_MAX_STRING_SIZE] = {};
    av_strerror(errnum, buf, sizeof(buf));
    return std::string(buf);
}

std::string get_env_str(const char* name) {
#ifdef _WIN32
    char* raw = nullptr;
    size_t len = 0;
    if (_dupenv_s(&raw, &len, name) != 0 || !raw) {
        return {};
    }
    std::string result(raw);
    std::free(raw);
    return result;
#else
    const char* raw = std::getenv(name);
    return raw ? std::string(raw) : std::string();
#endif
}

struct EncoderSpec {
    std::string key;           // nvenc, qsv, amf, mf, videotoolbox, software
    std::string codec_name;    // h264_nvenc, h264_qsv, ...
    std::string backend;       // FFmpeg / NVENC, ...
    std::string state;         // hardware | software
    AVPixelFormat pix_fmt = AV_PIX_FMT_NV12;
    int min_width = 64;
    int min_height = 64;
    bool h264_bsf = true;
};

std::vector<EncoderSpec> platform_encoder_specs() {
    std::vector<EncoderSpec> specs;
#if defined(_WIN32)
    specs.push_back({"nvenc", "h264_nvenc", "FFmpeg / NVENC", "hardware", AV_PIX_FMT_NV12, 160, 120, true});
    specs.push_back({"qsv", "h264_qsv", "FFmpeg / QSV", "hardware", AV_PIX_FMT_NV12, 160, 120, true});
    specs.push_back({"amf", "h264_amf", "FFmpeg / AMF", "hardware", AV_PIX_FMT_NV12, 160, 120, true});
    specs.push_back({"mf", "h264_mf", "FFmpeg / MediaFoundation", "hardware", AV_PIX_FMT_NV12, 64, 64, true});
#elif defined(__APPLE__)
    specs.push_back({"videotoolbox", "h264_videotoolbox", "FFmpeg / VideoToolbox", "hardware", AV_PIX_FMT_NV12, 64, 64, true});
#endif
    specs.push_back({"software", "libx264", "FFmpeg / x264", "software", AV_PIX_FMT_YUV420P, 32, 32, true});
    specs.push_back({"software", "libopenh264", "FFmpeg / OpenH264", "software", AV_PIX_FMT_YUV420P, 32, 32, true});
    specs.push_back({"software", "mpeg4", "FFmpeg / MPEG-4", "software", AV_PIX_FMT_YUV420P, 16, 16, false});
    specs.push_back({"lossless", "libx264rgb", "FFmpeg / x264rgb (Lossless)", "lossless", AV_PIX_FMT_RGB24, 16, 16, false});
    return specs;
}

int64_t target_bitrate_for(int width, int height, double fps) {
    const double eff_fps = std::clamp(fps, 1.0, 120.0);
    const double raw = static_cast<double>(width) * static_cast<double>(height) * eff_fps * 0.22;
    return std::clamp<int64_t>(static_cast<int64_t>(std::llround(raw)), 6'000'000, 20'000'000);
}

void apply_codec_options(AVCodecContext* ctx, const EncoderSpec& spec, int width, int height, double fps) {
    ctx->color_range = AVCOL_RANGE_JPEG;
    ctx->color_primaries = AVCOL_PRI_BT709;
    ctx->color_trc = AVCOL_TRC_BT709;
    ctx->colorspace = AVCOL_SPC_BT709;
    ctx->max_b_frames = 0;

    if (spec.codec_name == "h264_nvenc") {
        av_opt_set(ctx->priv_data, "preset", "p2", 0);
        av_opt_set(ctx->priv_data, "rc", "vbr", 0);
        av_opt_set(ctx->priv_data, "cq", "18", 0);
        ctx->bit_rate = 0;
        ctx->rc_max_rate = 24'000'000;
        ctx->rc_buffer_size = 48'000'000;
    } else if (spec.codec_name == "h264_qsv") {
        av_opt_set(ctx->priv_data, "preset", "veryfast", 0);
        av_opt_set(ctx->priv_data, "global_quality", "18", 0);
        av_opt_set(ctx->priv_data, "look_ahead", "0", 0);
    } else if (spec.codec_name == "h264_amf") {
        av_opt_set(ctx->priv_data, "usage", "transcoding", 0);
        av_opt_set(ctx->priv_data, "quality", "balanced", 0);
        av_opt_set(ctx->priv_data, "rc", "cqp", 0);
        av_opt_set(ctx->priv_data, "qp_i", "18", 0);
        av_opt_set(ctx->priv_data, "qp_p", "18", 0);
    } else if (spec.codec_name == "h264_mf") {
        av_opt_set(ctx->priv_data, "scenario", "live_streaming", 0);
        ctx->bit_rate = target_bitrate_for(width, height, fps);
    } else if (spec.codec_name == "h264_videotoolbox") {
        av_opt_set(ctx->priv_data, "realtime", "1", 0);
        ctx->bit_rate = target_bitrate_for(width, height, fps);
    } else if (spec.codec_name == "libx264") {
        av_opt_set(ctx->priv_data, "preset", "ultrafast", 0);
        av_opt_set(ctx->priv_data, "crf", "17", 0);
    } else if (spec.codec_name == "libx264rgb") {
        ctx->colorspace = AVCOL_SPC_RGB;
        av_opt_set(ctx->priv_data, "preset", "ultrafast", 0);
        av_opt_set(ctx->priv_data, "qp", "0", 0);
    } else if (spec.codec_name == "libopenh264") {
        ctx->bit_rate = target_bitrate_for(width, height, fps);
    } else if (spec.codec_name == "mpeg4") {
        ctx->flags |= AV_CODEC_FLAG_QSCALE;
        ctx->global_quality = FF_QP2LAMBDA * 2;
    }
}

std::mutex g_probe_mutex;
std::unordered_map<std::string, bool> g_probe_cache;

bool probe_encoder_spec(const EncoderSpec& spec, std::string* reason_out) {
    {
        std::lock_guard<std::mutex> lock(g_probe_mutex);
        auto it = g_probe_cache.find(spec.codec_name);
        if (it != g_probe_cache.end()) {
            return it->second;
        }
    }

    const AVCodec* codec = avcodec_find_encoder_by_name(spec.codec_name.c_str());
    if (!codec) {
        std::lock_guard<std::mutex> lock(g_probe_mutex);
        g_probe_cache[spec.codec_name] = false;
        if (reason_out) *reason_out = "encoder not compiled in";
        return false;
    }

    const int pw = std::max(256, spec.min_width);
    const int ph = std::max(144, spec.min_height);

    AVCodecContext* ctx = avcodec_alloc_context3(codec);
    AVFrame* frame = av_frame_alloc();
    AVPacket* pkt = av_packet_alloc();
    bool ok = false;

    if (ctx && frame && pkt) {
        ctx->width = pw;
        ctx->height = ph;
        ctx->pix_fmt = spec.pix_fmt;
        ctx->time_base = AVRational{1, 30};
        ctx->framerate = AVRational{30, 1};
        ctx->gop_size = 30;
        apply_codec_options(ctx, spec, pw, ph, 30.0);

        int ret = avcodec_open2(ctx, codec, nullptr);
        if (ret >= 0) {
            frame->format = ctx->pix_fmt;
            frame->width = pw;
            frame->height = ph;
            frame->color_range = AVCOL_RANGE_JPEG;
            frame->pts = 0;
            if (av_frame_get_buffer(frame, 32) >= 0) {
                for (int p = 0; p < AV_NUM_DATA_POINTERS && frame->data[p]; ++p) {
                    const int plane_h = (p == 0 || spec.pix_fmt == AV_PIX_FMT_RGB24) ? ph : ph / 2;
                    std::memset(frame->data[p], (p == 0) ? 0 : 128,
                                static_cast<size_t>(frame->linesize[p]) * static_cast<size_t>(plane_h));
                }
                if (avcodec_send_frame(ctx, frame) >= 0 &&
                    avcodec_send_frame(ctx, nullptr) >= 0) {
                    while (true) {
                        ret = avcodec_receive_packet(ctx, pkt);
                        if (ret == 0) {
                            ok = true;
                            av_packet_unref(pkt);
                            break;
                        }
                        if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF || ret < 0) {
                            break;
                        }
                    }
                }
            }
        } else if (reason_out) {
            *reason_out = av_err_string(ret);
        }
    }

    av_packet_free(&pkt);
    av_frame_free(&frame);
    avcodec_free_context(&ctx);

    {
        std::lock_guard<std::mutex> lock(g_probe_mutex);
        g_probe_cache[spec.codec_name] = ok;
    }
    return ok;
}

bool remux_faststart(const std::filesystem::path& path) {
    std::error_code ec;
    const auto sz = std::filesystem::file_size(path, ec);
    if (ec || sz == 0 || sz > kMaxFaststartBytes) {
        return false;
    }

    const auto tmp_path = path.parent_path() / (path.stem().string() + ".faststart.tmp.mp4");
    const std::string in_str = path.string();
    const std::string out_str = tmp_path.string();

    AVFormatContext* in_ctx = nullptr;
    AVFormatContext* out_ctx = nullptr;
    AVPacket* pkt = nullptr;
    bool ok = false;

    do {
        if (avformat_open_input(&in_ctx, in_str.c_str(), nullptr, nullptr) < 0) break;
        if (avformat_find_stream_info(in_ctx, nullptr) < 0) break;
        if (avformat_alloc_output_context2(&out_ctx, nullptr, "mp4", out_str.c_str()) < 0 || !out_ctx) break;

        std::vector<int> stream_map(in_ctx->nb_streams, -1);
        int out_index = 0;
        for (unsigned int i = 0; i < in_ctx->nb_streams; ++i) {
            AVStream* in_stream = in_ctx->streams[i];
            if (in_stream->codecpar->codec_type != AVMEDIA_TYPE_VIDEO) continue;
            AVStream* out_stream = avformat_new_stream(out_ctx, nullptr);
            if (!out_stream) break;
            if (avcodec_parameters_copy(out_stream->codecpar, in_stream->codecpar) < 0) break;
            out_stream->codecpar->codec_tag = 0;
            out_stream->time_base = in_stream->time_base;
            stream_map[i] = out_index++;
        }
        if (out_index == 0) break;

        if (!(out_ctx->oformat->flags & AVFMT_NOFILE)) {
            if (avio_open(&out_ctx->pb, out_str.c_str(), AVIO_FLAG_WRITE) < 0) break;
        }

        AVDictionary* opts = nullptr;
        av_dict_set(&opts, "movflags", "+faststart", 0);
        const int hdr_ret = avformat_write_header(out_ctx, &opts);
        av_dict_free(&opts);
        if (hdr_ret < 0) break;

        pkt = av_packet_alloc();
        if (!pkt) break;

        bool copy_ok = true;
        while (av_read_frame(in_ctx, pkt) >= 0) {
            if (pkt->stream_index < 0 ||
                static_cast<unsigned int>(pkt->stream_index) >= in_ctx->nb_streams ||
                stream_map[pkt->stream_index] < 0) {
                av_packet_unref(pkt);
                continue;
            }
            AVStream* in_s = in_ctx->streams[pkt->stream_index];
            AVStream* out_s = out_ctx->streams[stream_map[pkt->stream_index]];
            pkt->stream_index = stream_map[pkt->stream_index];
            av_packet_rescale_ts(pkt, in_s->time_base, out_s->time_base);
            pkt->pos = -1;
            if (av_interleaved_write_frame(out_ctx, pkt) < 0) {
                copy_ok = false;
                av_packet_unref(pkt);
                break;
            }
            av_packet_unref(pkt);
        }
        if (copy_ok && av_write_trailer(out_ctx) >= 0) {
            ok = true;
        }
    } while (false);

    av_packet_free(&pkt);
    if (out_ctx) {
        if (!(out_ctx->oformat->flags & AVFMT_NOFILE) && out_ctx->pb) {
            avio_closep(&out_ctx->pb);
        }
        avformat_free_context(out_ctx);
    }
    if (in_ctx) {
        avformat_close_input(&in_ctx);
    }

    if (ok) {
        std::filesystem::rename(tmp_path, path, ec);
        if (ec) {
            std::filesystem::remove(path, ec);
            ec.clear();
            std::filesystem::rename(tmp_path, path, ec);
        }
        return !ec;
    } else {
        std::filesystem::remove(tmp_path, ec);
        return false;
    }
}

}  // namespace

struct VideoEncoder::Impl {
    AVFormatContext* fmt_ctx = nullptr;
    AVCodecContext* codec_ctx = nullptr;
    AVStream* stream = nullptr;
    AVBSFContext* bsf_ctx = nullptr;
    SwsContext* sws_ctx = nullptr;
    AVFrame* dst_frame = nullptr;
    AVPacket* pkt = nullptr;
    AVPacket* bsf_pkt = nullptr;

    int width = 0;
    int height = 0;
    int encoded_width = 0;
    int encoded_height = 0;
    int last_src_channels = 0;
    double nominal_fps = 30.0;
    int64_t frame_index = 0;
    int64_t last_pts = -1;
    bool header_written = false;
    bool open = false;
    EncodeInfo info;
    std::filesystem::path output_path;

    void cleanup() {
        av_packet_free(&bsf_pkt);
        av_packet_free(&pkt);
        av_frame_free(&dst_frame);
        if (sws_ctx) {
            sws_freeContext(sws_ctx);
            sws_ctx = nullptr;
        }
        if (bsf_ctx) {
            av_bsf_free(&bsf_ctx);
            bsf_ctx = nullptr;
        }
        if (codec_ctx) {
            avcodec_free_context(&codec_ctx);
            codec_ctx = nullptr;
        }
        if (fmt_ctx) {
            if (!(fmt_ctx->oformat->flags & AVFMT_NOFILE) && fmt_ctx->pb) {
                avio_closep(&fmt_ctx->pb);
            }
            avformat_free_context(fmt_ctx);
            fmt_ctx = nullptr;
        }
        stream = nullptr;
        header_written = false;
        open = false;
    }

    bool write_packet(AVPacket* packet, std::string* error_out) {
        if (bsf_ctx) {
            int ret = av_bsf_send_packet(bsf_ctx, packet);
            if (ret < 0) {
                if (error_out) *error_out = "BSF send_packet 失败：" + av_err_string(ret);
                return false;
            }
            while (true) {
                ret = av_bsf_receive_packet(bsf_ctx, bsf_pkt);
                if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
                    break;
                }
                if (ret < 0) {
                    if (error_out) *error_out = "BSF receive_packet 失败：" + av_err_string(ret);
                    return false;
                }
                av_packet_rescale_ts(bsf_pkt, codec_ctx->time_base, stream->time_base);
                bsf_pkt->stream_index = stream->index;
                ret = av_interleaved_write_frame(fmt_ctx, bsf_pkt);
                av_packet_unref(bsf_pkt);
                if (ret < 0) {
                    if (error_out) *error_out = "写入视频包失败：" + av_err_string(ret);
                    return false;
                }
            }
            return true;
        }
        av_packet_rescale_ts(packet, codec_ctx->time_base, stream->time_base);
        packet->stream_index = stream->index;
        const int ret = av_interleaved_write_frame(fmt_ctx, packet);
        if (ret < 0) {
            if (error_out) *error_out = "写入视频包失败：" + av_err_string(ret);
            return false;
        }
        return true;
    }

    bool drain_encoder(std::string* error_out) {
        while (true) {
            const int ret = avcodec_receive_packet(codec_ctx, pkt);
            if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
                return true;
            }
            if (ret < 0) {
                if (error_out) *error_out = "编码器接收数据失败：" + av_err_string(ret);
                return false;
            }
            const bool ok = write_packet(pkt, error_out);
            av_packet_unref(pkt);
            if (!ok) {
                return false;
            }
        }
    }
};

VideoEncoder::VideoEncoder() : impl_(std::make_unique<Impl>()) {}
VideoEncoder::~VideoEncoder() { abort(); }

void VideoEncoder::clear_probe_cache() {
    std::lock_guard<std::mutex> lock(g_probe_mutex);
    g_probe_cache.clear();
}

bool VideoEncoder::open(const std::filesystem::path& output_stem,
                        int width,
                        int height,
                        double fps,
                        const std::string& preferred_mode,
                        std::string* error_out) {
    abort();
    if (width <= 0 || height <= 0) {
        if (error_out) *error_out = "无效的视频分辨率";
        return false;
    }

    // Even dimensions required by 4:2:0 encoders
    const int enc_w = (width + 1) & ~1;
    const int enc_h = (height + 1) & ~1;
    const double eff_fps = std::clamp(fps > 0.0 ? fps : 30.0, 1.0, 240.0);
    const int fps_num = std::max(1, static_cast<int>(std::llround(eff_fps * 1000.0)));
    const int fps_den = 1000;

    std::string mode = preferred_mode;
    if (mode != "lossless") {
        const std::string env_mode = get_env_str("NOISE_DETECT_VIDEO_ENCODER");
        if (!env_mode.empty()) {
            mode = env_mode;
        }
    }
    if (mode.empty()) {
        mode = "auto";
    }

    const auto all_specs = platform_encoder_specs();
    std::vector<EncoderSpec> candidates;
    for (const auto& s : all_specs) {
        if (enc_w < s.min_width || enc_h < s.min_height) {
            continue;
        }
        if (mode == "auto") {
            if (s.key != "lossless") {
                candidates.push_back(s);
            }
        } else if (s.key == mode) {
            candidates.push_back(s);
        }
    }
    if (candidates.empty() && mode != "auto" && mode != "lossless") {
        for (const auto& s : all_specs) {
            if (enc_w >= s.min_width && enc_h >= s.min_height && s.key == "software") {
                candidates.push_back(s);
            }
        }
    }

    const EncoderSpec* chosen = nullptr;
    std::string last_probe_reason;
    for (const auto& s : candidates) {
        std::string reason;
        if (probe_encoder_spec(s, &reason)) {
            chosen = &s;
            break;
        }
        last_probe_reason = s.codec_name + ": " + reason;
    }

    if (!chosen) {
        impl_->info.state = "unavailable";
        impl_->info.backend = "FFmpeg";
        impl_->info.reason = last_probe_reason.empty() ? "未找到可用视频编码器" : last_probe_reason;
        if (error_out) *error_out = impl_->info.reason;
        return false;
    }

    const AVCodec* codec = avcodec_find_encoder_by_name(chosen->codec_name.c_str());
    if (!codec) {
        if (error_out) *error_out = "找不到编码器 " + chosen->codec_name;
        return false;
    }

    impl_->output_path = output_stem;
    if (impl_->output_path.extension() != ".mp4" && impl_->output_path.extension() != ".MP4") {
        impl_->output_path += ".mp4";
    }
    const std::string out_str = impl_->output_path.string();

    if (avformat_alloc_output_context2(&impl_->fmt_ctx, nullptr, "mp4", out_str.c_str()) < 0 ||
        !impl_->fmt_ctx) {
        if (error_out) *error_out = "无法创建 MP4 封装上下文";
        impl_->cleanup();
        return false;
    }

    impl_->stream = avformat_new_stream(impl_->fmt_ctx, codec);
    if (!impl_->stream) {
        if (error_out) *error_out = "无法创建视频流";
        impl_->cleanup();
        return false;
    }

    impl_->codec_ctx = avcodec_alloc_context3(codec);
    if (!impl_->codec_ctx) {
        if (error_out) *error_out = "无法分配编码器上下文";
        impl_->cleanup();
        return false;
    }

    // Use a 10 kHz (100 us) codec timebase so both constant-FPS and variable-FPS
    // real-time streams preserve exact wall-clock duration without speed distortion.
    constexpr int kTimebaseDen = 10000;
    impl_->codec_ctx->width = enc_w;
    impl_->codec_ctx->height = enc_h;
    impl_->codec_ctx->pix_fmt = chosen->pix_fmt;
    impl_->codec_ctx->time_base = AVRational{1, kTimebaseDen};
    impl_->codec_ctx->framerate = AVRational{fps_num, fps_den};
    impl_->codec_ctx->gop_size = std::max(10, static_cast<int>(std::llround(eff_fps)));
    if (impl_->fmt_ctx->oformat->flags & AVFMT_GLOBALHEADER) {
        impl_->codec_ctx->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
    }
    apply_codec_options(impl_->codec_ctx, *chosen, enc_w, enc_h, eff_fps);

    int ret = avcodec_open2(impl_->codec_ctx, codec, nullptr);
    if (ret < 0) {
        if (error_out) *error_out = "打开编码器失败：" + av_err_string(ret);
        impl_->cleanup();
        return false;
    }

    ret = avcodec_parameters_from_context(impl_->stream->codecpar, impl_->codec_ctx);
    if (ret < 0) {
        if (error_out) *error_out = "拷贝编码器参数失败：" + av_err_string(ret);
        impl_->cleanup();
        return false;
    }
    impl_->stream->time_base = impl_->codec_ctx->time_base;
    impl_->stream->avg_frame_rate = impl_->codec_ctx->framerate;

    // Optional h264_metadata BSF to explicitly tag full-range 0..255 + BT.709 in VUI
    if (chosen->h264_bsf) {
        const AVBitStreamFilter* bsf = av_bsf_get_by_name("h264_metadata");
        if (bsf && av_bsf_alloc(bsf, &impl_->bsf_ctx) >= 0) {
            avcodec_parameters_copy(impl_->bsf_ctx->par_in, impl_->stream->codecpar);
            impl_->bsf_ctx->time_base_in = impl_->codec_ctx->time_base;
            av_opt_set(impl_->bsf_ctx->priv_data, "video_full_range_flag", "1", 0);
            av_opt_set(impl_->bsf_ctx->priv_data, "colour_primaries", "1", 0);
            av_opt_set(impl_->bsf_ctx->priv_data, "transfer_characteristics", "1", 0);
            av_opt_set(impl_->bsf_ctx->priv_data, "matrix_coefficients", "1", 0);
            if (av_bsf_init(impl_->bsf_ctx) < 0) {
                av_bsf_free(&impl_->bsf_ctx);
                impl_->bsf_ctx = nullptr;
            } else {
                avcodec_parameters_copy(impl_->stream->codecpar, impl_->bsf_ctx->par_out);
            }
        }
    }

    if (!(impl_->fmt_ctx->oformat->flags & AVFMT_NOFILE)) {
        ret = avio_open(&impl_->fmt_ctx->pb, out_str.c_str(), AVIO_FLAG_WRITE);
        if (ret < 0) {
            if (error_out) *error_out = "无法打开输出视频文件：" + av_err_string(ret);
            impl_->cleanup();
            return false;
        }
    }

    // Fragmented MP4 during recording for crash resilience
    AVDictionary* mux_opts = nullptr;
    av_dict_set(&mux_opts, "movflags", "frag_keyframe+empty_moov+default_base_moof", 0);
    ret = avformat_write_header(impl_->fmt_ctx, &mux_opts);
    av_dict_free(&mux_opts);
    if (ret < 0) {
        if (error_out) *error_out = "写入 MP4 文件头失败：" + av_err_string(ret);
        impl_->cleanup();
        return false;
    }
    impl_->header_written = true;

    impl_->dst_frame = av_frame_alloc();
    impl_->pkt = av_packet_alloc();
    impl_->bsf_pkt = av_packet_alloc();
    if (!impl_->dst_frame || !impl_->pkt || !impl_->bsf_pkt) {
        if (error_out) *error_out = "分配帧/包缓冲失败";
        impl_->cleanup();
        return false;
    }
    impl_->dst_frame->format = impl_->codec_ctx->pix_fmt;
    impl_->dst_frame->width = enc_w;
    impl_->dst_frame->height = enc_h;
    impl_->dst_frame->color_range = AVCOL_RANGE_JPEG;
    impl_->dst_frame->color_primaries = AVCOL_PRI_BT709;
    impl_->dst_frame->color_trc = AVCOL_TRC_BT709;
    impl_->dst_frame->colorspace =
        (impl_->codec_ctx->pix_fmt == AV_PIX_FMT_RGB24) ? AVCOL_SPC_RGB : AVCOL_SPC_BT709;
    ret = av_frame_get_buffer(impl_->dst_frame, 32);
    if (ret < 0) {
        if (error_out) *error_out = "分配视频帧缓冲失败：" + av_err_string(ret);
        impl_->cleanup();
        return false;
    }

    impl_->width = width;
    impl_->height = height;
    impl_->encoded_width = enc_w;
    impl_->encoded_height = enc_h;
    impl_->last_src_channels = 0;
    impl_->nominal_fps = eff_fps;
    impl_->frame_index = 0;
    impl_->last_pts = -1;
    impl_->open = true;

    impl_->info.state = chosen->state;
    impl_->info.backend = chosen->backend;
    impl_->info.codec = chosen->codec_name;
    const char* pf_name = av_get_pix_fmt_name(chosen->pix_fmt);
    impl_->info.pixel_format = pf_name ? pf_name : "";
    impl_->info.color_range = "full";
    impl_->info.reason.clear();
    return true;
}

bool VideoEncoder::write_frame(const uint8_t* data,
                               int width,
                               int height,
                               int stride_bytes,
                               int channels,
                               std::string* error_out,
                               std::optional<double> pts_seconds) {
    if (!impl_->open || !data) {
        if (error_out) *error_out = "视频编码器未打开";
        return false;
    }
    if (channels != 1 && channels != 3 && channels != 4) {
        if (error_out) *error_out = "不支持的编码通道数";
        return false;
    }

    AVPixelFormat src_fmt = AV_PIX_FMT_RGB24;
    if (channels == 1) src_fmt = AV_PIX_FMT_GRAY8;
    else if (channels == 4) src_fmt = AV_PIX_FMT_RGBA;

    int ret = av_frame_make_writable(impl_->dst_frame);
    if (ret < 0) {
        if (error_out) *error_out = "视频帧不可写：" + av_err_string(ret);
        return false;
    }

    const int src_row_stride = stride_bytes > 0 ? stride_bytes : width * channels;
    if (src_fmt == AV_PIX_FMT_RGB24 &&
        impl_->codec_ctx->pix_fmt == AV_PIX_FMT_RGB24 &&
        width == impl_->encoded_width &&
        height == impl_->encoded_height) {
        const size_t row_bytes = static_cast<size_t>(width) * 3u;
        for (int y = 0; y < height; ++y) {
            std::memcpy(impl_->dst_frame->data[0] + static_cast<size_t>(y) * static_cast<size_t>(impl_->dst_frame->linesize[0]),
                        data + static_cast<size_t>(y) * static_cast<size_t>(src_row_stride),
                        row_bytes);
        }
    } else {
        if (!impl_->sws_ctx || impl_->last_src_channels != channels ||
            width != impl_->width || height != impl_->height) {
            if (impl_->sws_ctx) {
                sws_freeContext(impl_->sws_ctx);
            }
            impl_->sws_ctx = sws_getContext(
                width, height, src_fmt,
                impl_->encoded_width, impl_->encoded_height, impl_->codec_ctx->pix_fmt,
                SWS_FAST_BILINEAR, nullptr, nullptr, nullptr);
            if (!impl_->sws_ctx) {
                if (error_out) *error_out = "无法初始化像素格式转换器";
                return false;
            }
            // Explicitly preserve Full Range (0..255) BT.709 conversion
            const int* coeffs = sws_getCoefficients(SWS_CS_ITU709);
            sws_setColorspaceDetails(impl_->sws_ctx,
                                     coeffs, 1,  // srcRange = full
                                     coeffs, 1,  // dstRange = full
                                     0, 1 << 16, 1 << 16);
            impl_->last_src_channels = channels;
            impl_->width = width;
            impl_->height = height;
        }

        const uint8_t* src_slices[1] = {data};
        const int src_stride[1] = {src_row_stride};
        sws_scale(impl_->sws_ctx, src_slices, src_stride, 0, height,
                  impl_->dst_frame->data, impl_->dst_frame->linesize);
    }

    int64_t next_pts = 0;
    if (pts_seconds.has_value() && std::isfinite(*pts_seconds)) {
        const double clamped_sec = std::max(0.0, *pts_seconds);
        next_pts = static_cast<int64_t>(std::llround(clamped_sec * static_cast<double>(impl_->codec_ctx->time_base.den)));
    } else {
        const double nominal_sec = static_cast<double>(impl_->frame_index) / std::max(1.0, impl_->nominal_fps);
        next_pts = static_cast<int64_t>(std::llround(nominal_sec * static_cast<double>(impl_->codec_ctx->time_base.den)));
    }
    if (next_pts <= impl_->last_pts) {
        next_pts = impl_->last_pts + 1;
    }
    impl_->last_pts = next_pts;
    ++impl_->frame_index;
    impl_->dst_frame->pts = next_pts;
    ret = avcodec_send_frame(impl_->codec_ctx, impl_->dst_frame);
    if (ret < 0) {
        if (error_out) *error_out = "提交视频帧失败：" + av_err_string(ret);
        return false;
    }
    return impl_->drain_encoder(error_out);
}

bool VideoEncoder::close(std::string* error_out) {
    if (!impl_->open) {
        return true;
    }
    bool ok = true;
    if (impl_->codec_ctx) {
        if (avcodec_send_frame(impl_->codec_ctx, nullptr) >= 0) {
            ok = impl_->drain_encoder(error_out);
        }
        if (ok && impl_->bsf_ctx) {
            ok = impl_->write_packet(nullptr, error_out);
        }
    }
    if (impl_->header_written && impl_->fmt_ctx) {
        const int ret = av_write_trailer(impl_->fmt_ctx);
        if (ret < 0 && ok) {
            ok = false;
            if (error_out) *error_out = "写入 MP4 文件尾失败：" + av_err_string(ret);
        }
    }
    const auto final_path = impl_->output_path;
    impl_->cleanup();
    if (ok && !final_path.empty()) {
        remux_faststart(final_path);
    }
    return ok;
}

void VideoEncoder::abort() {
    if (impl_->open) {
        impl_->cleanup();
    }
}

bool VideoEncoder::is_open() const { return impl_->open; }
const EncodeInfo& VideoEncoder::encode_info() const { return impl_->info; }
const std::filesystem::path& VideoEncoder::output_path() const { return impl_->output_path; }

#else

struct VideoEncoder::Impl {
    EncodeInfo info;
    std::filesystem::path output_path;
};

VideoEncoder::VideoEncoder() : impl_(std::make_unique<Impl>()) {}
VideoEncoder::~VideoEncoder() = default;
void VideoEncoder::clear_probe_cache() {}
bool VideoEncoder::open(const std::filesystem::path&, int, int, double, const std::string&, std::string* error_out) {
    if (error_out) *error_out = "FFmpeg support is disabled (UV_ENABLE_FFMPEG=OFF).";
    return false;
}
bool VideoEncoder::write_frame(const uint8_t*, int, int, int, int, std::string* error_out, std::optional<double>) {
    if (error_out) *error_out = "FFmpeg support is disabled.";
    return false;
}
bool VideoEncoder::close(std::string*) { return true; }
void VideoEncoder::abort() {}
bool VideoEncoder::is_open() const { return false; }
const EncodeInfo& VideoEncoder::encode_info() const { return impl_->info; }
const std::filesystem::path& VideoEncoder::output_path() const { return impl_->output_path; }

#endif

}  // namespace uv::media
