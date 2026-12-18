#include "media/ffmpeg_decoder.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstring>

#ifdef UV_HAS_FFMPEG
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/error.h>
#include <libavutil/hwcontext.h>
#include <libavutil/imgutils.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
}
#endif

namespace uv::media {

std::string DecodeInfo::display_text() const {
    std::string st = state;
    if (state == "hardware") st = "硬件解码";
    else if (state == "software") st = "软件解码";
    else if (state == "unknown") st = "未知";

    std::string out = "解码状态：" + st;
    if (!backend.empty()) out += " · " + backend;
    if (!codec.empty()) out += " (" + codec + ")";
    if (!detail.empty()) out += " · " + detail;
    return out;
}

std::string FfmpegDecoder::sanitize_rtsp_label(const std::string& rtsp_url) {
    // Strip scheme (rtsp:// or rtsps://)
    size_t pos = rtsp_url.find("://");
    size_t host_start = (pos == std::string::npos) ? 0 : pos + 3;
    // Cut at path / query / fragment
    size_t authority_end = rtsp_url.find_first_of("/?#", host_start);
    std::string authority = rtsp_url.substr(
        host_start,
        authority_end == std::string::npos ? std::string::npos : authority_end - host_start);
    // Strip userinfo (user:pass@)
    size_t at_pos = authority.rfind('@');
    if (at_pos != std::string::npos) {
        authority = authority.substr(at_pos + 1);
    }
    if (authority.empty()) {
        return "RTSP";
    }
    return "RTSP (" + authority + ")";
}

#ifdef UV_HAS_FFMPEG

namespace {

std::string av_err_str(int err) {
    char buf[AV_ERROR_MAX_STRING_SIZE] = {};
    av_strerror(err, buf, sizeof(buf));
    return std::string(buf);
}

struct HwState {
    AVPixelFormat hw_pix_fmt = AV_PIX_FMT_NONE;
};

AVPixelFormat get_hw_format_cb(AVCodecContext* ctx, const AVPixelFormat* pix_fmts) {
    const auto* st = static_cast<const HwState*>(ctx->opaque);
    if (st && st->hw_pix_fmt != AV_PIX_FMT_NONE) {
        for (const AVPixelFormat* p = pix_fmts; *p != AV_PIX_FMT_NONE; ++p) {
            if (*p == st->hw_pix_fmt) {
                return *p;
            }
        }
    }
    return pix_fmts[0];
}

int interrupt_cb(void* opaque) {
    auto* flag = static_cast<std::atomic<bool>*>(opaque);
    return (flag && flag->load(std::memory_order_relaxed)) ? 1 : 0;
}

}  // namespace

struct FfmpegDecoder::Impl {
    AVFormatContext* fmt_ctx = nullptr;
    AVCodecContext* codec_ctx = nullptr;
    AVBufferRef* hw_device_ctx = nullptr;
    SwsContext* sws_ctx = nullptr;
    AVFrame* frame = nullptr;
    AVFrame* sw_frame = nullptr;
    AVPacket* pkt = nullptr;
    HwState hw_state;
    std::atomic<bool> interrupt_flag{false};

    int video_stream_idx = -1;
    int width = 0;
    int height = 0;
    double fps = 30.0;
    int64_t estimated_frames = 0;
    AVPixelFormat last_src_fmt = AV_PIX_FMT_NONE;
    int last_dst_channels = 0;
    int last_src_w = 0;
    int last_src_h = 0;
    bool open = false;
    DecodeInfo info;

    void cleanup() {
        av_packet_free(&pkt);
        av_frame_free(&sw_frame);
        av_frame_free(&frame);
        if (sws_ctx) {
            sws_freeContext(sws_ctx);
            sws_ctx = nullptr;
        }
        if (codec_ctx) {
            avcodec_free_context(&codec_ctx);
            codec_ctx = nullptr;
        }
        if (hw_device_ctx) {
            av_buffer_unref(&hw_device_ctx);
            hw_device_ctx = nullptr;
        }
        if (fmt_ctx) {
            avformat_close_input(&fmt_ctx);
            fmt_ctx = nullptr;
        }
        video_stream_idx = -1;
        width = 0;
        height = 0;
        fps = 30.0;
        estimated_frames = 0;
        last_src_fmt = AV_PIX_FMT_NONE;
        last_dst_channels = 0;
        last_src_w = 0;
        last_src_h = 0;
        hw_state.hw_pix_fmt = AV_PIX_FMT_NONE;
        open = false;
    }

    bool open_internal(const std::string& url,
                       bool is_rtsp,
                       bool prefer_hwaccel,
                       int timeout_ms,
                       std::string* error_out) {
        cleanup();
        interrupt_flag.store(false, std::memory_order_relaxed);

        fmt_ctx = avformat_alloc_context();
        if (!fmt_ctx) {
            if (error_out) *error_out = "无法分配 AVFormatContext";
            return false;
        }
        fmt_ctx->interrupt_callback.callback = interrupt_cb;
        fmt_ctx->interrupt_callback.opaque = &interrupt_flag;

        AVDictionary* opts = nullptr;
        if (is_rtsp) {
            av_dict_set(&opts, "rtsp_transport", "tcp", 0);
            av_dict_set(&opts, "fflags", "nobuffer", 0);
            av_dict_set(&opts, "flags", "low_delay", 0);
            av_dict_set(&opts, "max_delay", "500000", 0);
            const std::string timeout_us = std::to_string(std::max(1000, timeout_ms) * 1000LL);
            av_dict_set(&opts, "stimeout", timeout_us.c_str(), 0);
            av_dict_set(&opts, "rw_timeout", timeout_us.c_str(), 0);
        }

        int ret = avformat_open_input(&fmt_ctx, url.c_str(), nullptr, &opts);
        av_dict_free(&opts);
        if (ret < 0) {
            if (error_out) *error_out = "打开输入流失败：" + av_err_str(ret);
            cleanup();
            return false;
        }

        ret = avformat_find_stream_info(fmt_ctx, nullptr);
        if (ret < 0) {
            if (error_out) *error_out = "读取流信息失败：" + av_err_str(ret);
            cleanup();
            return false;
        }

        const AVCodec* decoder = nullptr;
        video_stream_idx = av_find_best_stream(fmt_ctx, AVMEDIA_TYPE_VIDEO, -1, -1, &decoder, 0);
        if (video_stream_idx < 0 || !decoder) {
            if (error_out) *error_out = "未找到可用的视频流";
            cleanup();
            return false;
        }

        AVStream* stream = fmt_ctx->streams[video_stream_idx];
        codec_ctx = avcodec_alloc_context3(decoder);
        if (!codec_ctx) {
            if (error_out) *error_out = "无法分配解码器上下文";
            cleanup();
            return false;
        }
        if (avcodec_parameters_to_context(codec_ctx, stream->codecpar) < 0) {
            if (error_out) *error_out = "拷贝流解码参数失败";
            cleanup();
            return false;
        }
        codec_ctx->thread_count = is_rtsp ? 2 : 0;

        bool hw_ok = false;
        if (prefer_hwaccel) {
            std::vector<AVHWDeviceType> hw_candidates;
#if defined(_WIN32)
            hw_candidates.push_back(AV_HWDEVICE_TYPE_D3D11VA);
            hw_candidates.push_back(AV_HWDEVICE_TYPE_QSV);
#elif defined(__APPLE__)
            hw_candidates.push_back(AV_HWDEVICE_TYPE_VIDEOTOOLBOX);
#endif
            for (AVHWDeviceType hw_type : hw_candidates) {
                AVPixelFormat matched_fmt = AV_PIX_FMT_NONE;
                for (int i = 0;; ++i) {
                    const AVCodecHWConfig* cfg = avcodec_get_hw_config(decoder, i);
                    if (!cfg) break;
                    if ((cfg->methods & AV_CODEC_HW_CONFIG_METHOD_HW_DEVICE_CTX) &&
                        cfg->device_type == hw_type) {
                        matched_fmt = cfg->pix_fmt;
                        break;
                    }
                }
                if (matched_fmt == AV_PIX_FMT_NONE) {
                    continue;
                }
                if (av_hwdevice_ctx_create(&hw_device_ctx, hw_type, nullptr, nullptr, 0) >= 0) {
                    hw_state.hw_pix_fmt = matched_fmt;
                    codec_ctx->opaque = &hw_state;
                    codec_ctx->get_format = get_hw_format_cb;
                    codec_ctx->hw_device_ctx = av_buffer_ref(hw_device_ctx);
                    hw_ok = true;
                    info.state = "hardware";
                    const char* type_name = av_hwdevice_get_type_name(hw_type);
                    info.backend = type_name ? type_name : "hwaccel";
                    break;
                }
            }
        }

        ret = avcodec_open2(codec_ctx, decoder, nullptr);
        if (ret < 0 && hw_ok) {
            // Fallback to pure software decode if hardware context failed to open
            avcodec_free_context(&codec_ctx);
            av_buffer_unref(&hw_device_ctx);
            hw_ok = false;
            hw_state.hw_pix_fmt = AV_PIX_FMT_NONE;

            codec_ctx = avcodec_alloc_context3(decoder);
            avcodec_parameters_to_context(codec_ctx, stream->codecpar);
            codec_ctx->thread_count = is_rtsp ? 2 : 0;
            ret = avcodec_open2(codec_ctx, decoder, nullptr);
        }
        if (ret < 0) {
            if (error_out) *error_out = "打开解码器失败：" + av_err_str(ret);
            cleanup();
            return false;
        }

        if (!hw_ok) {
            info.state = "software";
            info.backend = "FFmpeg CPU";
        }
        info.codec = decoder->name ? decoder->name : "";
        info.detail.clear();

        width = codec_ctx->width;
        height = codec_ctx->height;

        AVRational r_fps = av_guess_frame_rate(fmt_ctx, stream, nullptr);
        if (r_fps.num > 0 && r_fps.den > 0) {
            fps = av_q2d(r_fps);
        } else {
            fps = 30.0;
        }
        if (!std::isfinite(fps) || fps < 1.0 || fps > 240.0) {
            fps = 30.0;
        }

        if (stream->nb_frames > 0) {
            estimated_frames = stream->nb_frames;
        } else if (fmt_ctx->duration > 0) {
            const double sec = static_cast<double>(fmt_ctx->duration) / static_cast<double>(AV_TIME_BASE);
            estimated_frames = static_cast<int64_t>(std::llround(sec * fps));
        }

        frame = av_frame_alloc();
        sw_frame = av_frame_alloc();
        pkt = av_packet_alloc();
        if (!frame || !sw_frame || !pkt) {
            if (error_out) *error_out = "无法分配解码缓冲";
            cleanup();
            return false;
        }

        open = true;
        return true;
    }

    bool convert_frame(AVFrame* decoded, bool grayscale_only, DecodedFrame& out, std::string* error_out) {
        AVFrame* src = decoded;
        if (hw_state.hw_pix_fmt != AV_PIX_FMT_NONE && decoded->format == hw_state.hw_pix_fmt) {
            av_frame_unref(sw_frame);
            const int ret = av_hwframe_transfer_data(sw_frame, decoded, 0);
            if (ret < 0) {
                if (error_out) *error_out = "硬解帧回传失败：" + av_err_str(ret);
                return false;
            }
            sw_frame->pts = decoded->pts;
            sw_frame->color_range = decoded->color_range;
            src = sw_frame;
        }

        const int w = src->width;
        const int h = src->height;
        const int dst_ch = grayscale_only ? 1 : 3;
        const AVPixelFormat src_fmt = static_cast<AVPixelFormat>(src->format);
        const AVPixelFormat dst_fmt = grayscale_only ? AV_PIX_FMT_GRAY8 : AV_PIX_FMT_RGB24;

        out.width = w;
        out.height = h;
        out.channels = dst_ch;
        out.stride = w * dst_ch;
        out.data.resize(static_cast<size_t>(out.stride) * static_cast<size_t>(h));

        if (!grayscale_only && src_fmt == AV_PIX_FMT_GBRP &&
            src->data[0] && src->data[1] && src->data[2]) {
            // Exact lossless planar GBR -> packed RGB24 reorder (used by libx264rgb lossless streams)
            for (int y = 0; y < h; ++y) {
                const uint8_t* g_row = src->data[0] + static_cast<size_t>(y) * static_cast<size_t>(src->linesize[0]);
                const uint8_t* b_row = src->data[1] + static_cast<size_t>(y) * static_cast<size_t>(src->linesize[1]);
                const uint8_t* r_row = src->data[2] + static_cast<size_t>(y) * static_cast<size_t>(src->linesize[2]);
                uint8_t* dst = out.data.data() + static_cast<size_t>(y) * static_cast<size_t>(out.stride);
                for (int x = 0; x < w; ++x) {
                    dst[x * 3 + 0] = r_row[x];
                    dst[x * 3 + 1] = g_row[x];
                    dst[x * 3 + 2] = b_row[x];
                }
            }
        } else {
            if (!sws_ctx || last_src_fmt != src_fmt || last_dst_channels != dst_ch ||
                last_src_w != w || last_src_h != h) {
                if (sws_ctx) {
                    sws_freeContext(sws_ctx);
                }
                sws_ctx = sws_getContext(w, h, src_fmt, w, h, dst_fmt,
                                         SWS_FAST_BILINEAR, nullptr, nullptr, nullptr);
                if (!sws_ctx) {
                    if (error_out) *error_out = "无法初始化解码格式转换器";
                    return false;
                }
                const int src_full = (src->color_range == AVCOL_RANGE_JPEG) ? 1 : 0;
                const int* coeffs = sws_getCoefficients(SWS_CS_ITU709);
                sws_setColorspaceDetails(sws_ctx, coeffs, src_full, coeffs, 1, 0, 1 << 16, 1 << 16);
                last_src_fmt = src_fmt;
                last_dst_channels = dst_ch;
                last_src_w = w;
                last_src_h = h;
            }

            uint8_t* dst_slices[1] = {out.data.data()};
            int dst_strides[1] = {out.stride};
            sws_scale(sws_ctx, src->data, src->linesize, 0, h, dst_slices, dst_strides);
        }

        AVStream* stream = fmt_ctx->streams[video_stream_idx];
        if (decoded->pts != AV_NOPTS_VALUE) {
            out.pts_seconds = static_cast<double>(decoded->pts) * av_q2d(stream->time_base);
        } else {
            out.pts_seconds = 0.0;
        }
        return true;
    }

    bool read_next(DecodedFrame& out, bool grayscale_only, bool* eof_out, std::string* error_out) {
        if (eof_out) *eof_out = false;
        if (!open) {
            if (error_out) *error_out = "解码器未打开";
            return false;
        }

        while (true) {
            int ret = avcodec_receive_frame(codec_ctx, frame);
            if (ret == 0) {
                const bool ok = convert_frame(frame, grayscale_only, out, error_out);
                av_frame_unref(frame);
                return ok;
            }
            if (ret == AVERROR_EOF) {
                if (eof_out) *eof_out = true;
                return false;
            }
            if (ret != AVERROR(EAGAIN)) {
                if (error_out) *error_out = "解码帧失败：" + av_err_str(ret);
                return false;
            }

            // Read next packet
            while (true) {
                ret = av_read_frame(fmt_ctx, pkt);
                if (ret == AVERROR_EOF) {
                    avcodec_send_packet(codec_ctx, nullptr);
                    break;
                }
                if (ret < 0) {
                    if (interrupt_flag.load(std::memory_order_relaxed)) {
                        if (eof_out) *eof_out = true;
                    } else if (error_out) {
                        *error_out = "读取流数据包失败：" + av_err_str(ret);
                    }
                    return false;
                }
                if (pkt->stream_index != video_stream_idx) {
                    av_packet_unref(pkt);
                    continue;
                }
                ret = avcodec_send_packet(codec_ctx, pkt);
                av_packet_unref(pkt);
                if (ret < 0 && ret != AVERROR(EAGAIN)) {
                    // Recover from occasional corrupted RTSP packet instead of aborting immediately
                    continue;
                }
                break;
            }
        }
    }
};

FfmpegDecoder::FfmpegDecoder() : impl_(std::make_unique<Impl>()) {}
FfmpegDecoder::~FfmpegDecoder() { close(); }

bool FfmpegDecoder::open_rtsp(const std::string& rtsp_url,
                              bool prefer_hwaccel,
                              int timeout_ms,
                              std::string* error_out) {
    return impl_->open_internal(rtsp_url, true, prefer_hwaccel, timeout_ms, error_out);
}

bool FfmpegDecoder::open_file(const std::filesystem::path& file_path,
                              bool prefer_hwaccel,
                              std::string* error_out) {
    return impl_->open_internal(file_path.string(), false, prefer_hwaccel, 5000, error_out);
}

bool FfmpegDecoder::read_frame(DecodedFrame& out,
                               bool grayscale_only,
                               bool* eof_out,
                               std::string* error_out) {
    return impl_->read_next(out, grayscale_only, eof_out, error_out);
}

void FfmpegDecoder::close() {
    impl_->interrupt_flag.store(true, std::memory_order_relaxed);
    impl_->cleanup();
}

void FfmpegDecoder::request_interrupt() {
    impl_->interrupt_flag.store(true, std::memory_order_relaxed);
}

bool FfmpegDecoder::is_open() const { return impl_->open; }
double FfmpegDecoder::fps() const { return impl_->fps; }
int FfmpegDecoder::width() const { return impl_->width; }
int FfmpegDecoder::height() const { return impl_->height; }
int64_t FfmpegDecoder::estimated_total_frames() const { return impl_->estimated_frames; }
const DecodeInfo& FfmpegDecoder::decode_info() const { return impl_->info; }

std::optional<DecodedFrame> FfmpegDecoder::extract_frame_rgb(
    const std::filesystem::path& video_path,
    int frame_index_1based,
    std::optional<double> target_elapsed_seconds) {
    FfmpegDecoder decoder;
    if (!decoder.open_file(video_path, false)) {
        return std::nullopt;
    }

    const int target_zero = std::max(0, frame_index_1based - 1);
    const double fps_val = decoder.fps();
    const bool use_timestamp = target_elapsed_seconds.has_value() &&
                               std::isfinite(*target_elapsed_seconds) &&
                               *target_elapsed_seconds >= 0.0;
    const double desired_pts = use_timestamp
        ? *target_elapsed_seconds
        : ((fps_val > 0.0) ? (static_cast<double>(target_zero) / fps_val) : 0.0);

    // Seek close to target timestamp when jumping deep into the file
    const bool should_seek = use_timestamp ? (desired_pts > 2.0) : (target_zero > 60 && fps_val > 0.0);
    if (should_seek) {
        AVStream* stream = decoder.impl_->fmt_ctx->streams[decoder.impl_->video_stream_idx];
        const double lead_sec = use_timestamp ? 0.5 : (10.0 / std::max(1.0, fps_val));
        const double target_sec = std::max(0.0, desired_pts - lead_sec);
        const int64_t seek_ts = static_cast<int64_t>(target_sec / av_q2d(stream->time_base));
        if (av_seek_frame(decoder.impl_->fmt_ctx, decoder.impl_->video_stream_idx,
                          seek_ts, AVSEEK_FLAG_BACKWARD) >= 0) {
            avcodec_flush_buffers(decoder.impl_->codec_ctx);
        }
    }

    DecodedFrame frame;
    DecodedFrame last_good;
    int decoded_count = 0;
    while (decoder.read_frame(frame, false)) {
        last_good = frame;
        if (!use_timestamp && target_zero <= 60) {
            if (decoded_count == target_zero) {
                return frame;
            }
        } else {
            if (frame.pts_seconds + (0.5 / std::max(1.0, fps_val)) >= desired_pts) {
                return frame;
            }
        }
        ++decoded_count;
    }
    if (!last_good.data.empty()) {
        return last_good;
    }
    return std::nullopt;
}

#else

struct FfmpegDecoder::Impl {
    DecodeInfo info;
};

FfmpegDecoder::FfmpegDecoder() : impl_(std::make_unique<Impl>()) {}
FfmpegDecoder::~FfmpegDecoder() = default;
bool FfmpegDecoder::open_rtsp(const std::string&, bool, int, std::string* error_out) {
    if (error_out) *error_out = "FFmpeg support is disabled (UV_ENABLE_FFMPEG=OFF).";
    return false;
}
bool FfmpegDecoder::open_file(const std::filesystem::path&, bool, std::string* error_out) {
    if (error_out) *error_out = "FFmpeg support is disabled (UV_ENABLE_FFMPEG=OFF).";
    return false;
}
bool FfmpegDecoder::read_frame(DecodedFrame&, bool, bool* eof_out, std::string* error_out) {
    if (eof_out) *eof_out = true;
    if (error_out) *error_out = "FFmpeg support is disabled.";
    return false;
}
void FfmpegDecoder::close() {}
void FfmpegDecoder::request_interrupt() {}
bool FfmpegDecoder::is_open() const { return false; }
double FfmpegDecoder::fps() const { return 0.0; }
int FfmpegDecoder::width() const { return 0; }
int FfmpegDecoder::height() const { return 0; }
int64_t FfmpegDecoder::estimated_total_frames() const { return 0; }
const DecodeInfo& FfmpegDecoder::decode_info() const { return impl_->info; }
std::optional<DecodedFrame> FfmpegDecoder::extract_frame_rgb(const std::filesystem::path&, int, std::optional<double>) {
    return std::nullopt;
}

#endif

}  // namespace uv::media
