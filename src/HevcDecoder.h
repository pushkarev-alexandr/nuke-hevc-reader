#pragma once

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
}

#include <algorithm>
#include <cstddef>
#include <cstring>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>

namespace hevc {

template<class T, void (*Free)(T**)>
struct AvDeleter {
    void operator()(T* value) const { Free(&value); }
};

using Input = std::unique_ptr<AVFormatContext, AvDeleter<AVFormatContext, avformat_close_input>>;
using Codec = std::unique_ptr<AVCodecContext, AvDeleter<AVCodecContext, avcodec_free_context>>;
using Packet = std::unique_ptr<AVPacket, AvDeleter<AVPacket, av_packet_free>>;
using FrameDeleter = AvDeleter<AVFrame, av_frame_free>;
using Frame = std::unique_ptr<AVFrame, FrameDeleter>;

inline void checkAv(int status, const char* operation)
{
    if (status >= 0)
        return;
    char message[AV_ERROR_MAX_STRING_SIZE]{};
    av_strerror(status, message, sizeof(message));
    throw std::runtime_error(std::string(operation) + ": " + message);
}

inline bool isHevc(AVCodecID codec)
{
    // Foundry's FFmpeg assigns different enum values than the upstream headers.
    return std::strcmp(avcodec_get_name(codec), "hevc") == 0;
}

inline bool canRead(const char* path)
{
    AVFormatContext* context = nullptr;
    if (avformat_open_input(&context, path, av_find_input_format("mov"), nullptr) < 0)
        return false;
    const Input input(context);
    const int video = av_find_best_stream(input.get(), AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
    return video >= 0 && isHevc(input->streams[video]->codecpar->codec_id);
}

class Decoder {
public:
    explicit Decoder(const char* path)
        : packet_(av_packet_alloc()), frame_(av_frame_alloc())
    {
        if (!packet_ || !frame_)
            throw std::bad_alloc();

        AVFormatContext* input = nullptr;
        checkAv(avformat_open_input(&input, path, av_find_input_format("mov"), nullptr),
                "Opening MP4/MOV");
        input_.reset(input);
        checkAv(avformat_find_stream_info(input_.get(), nullptr), "Reading stream information");
        streamIndex_ = av_find_best_stream(input_.get(), AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
        checkAv(streamIndex_, "Finding video stream");
        const AVCodecParameters* parameters = stream().codecpar;
        if (!isHevc(parameters->codec_id))
            throw std::runtime_error("The selected video stream is not HEVC");

        const AVCodec* decoder = avcodec_find_decoder(parameters->codec_id);
        if (!decoder)
            throw std::runtime_error("FFmpeg HEVC decoder is unavailable");
        codec_.reset(avcodec_alloc_context3(decoder));
        if (!codec_)
            throw std::bad_alloc();
        checkAv(avcodec_parameters_to_context(codec_.get(), parameters), "Setting decoder parameters");
        codec_->pkt_timebase = stream().time_base;
        codec_->thread_count = 4;
        checkAv(avcodec_open2(codec_.get(), decoder, nullptr), "Opening HEVC decoder");
    }

    const AVStream& stream() const { return *input_->streams[streamIndex_]; }

    AVRational frameRate() const
    {
        return av_guess_frame_rate(input_.get(), input_->streams[streamIndex_], nullptr);
    }

    const AVFrame* next()
    {
        for (;;) {
            const int result = avcodec_receive_frame(codec_.get(), frame_.get());
            if (result == AVERROR_EOF)
                return nullptr;
            if (result != AVERROR(EAGAIN)) {
                checkAv(result, "Decoding HEVC frame");
                return frame_.get();
            }

            int status;
            do {
                av_packet_unref(packet_.get());
                status = av_read_frame(input_.get(), packet_.get());
            } while (status >= 0 && packet_->stream_index != streamIndex_);

            if (status == AVERROR_EOF)
                checkAv(avcodec_send_packet(codec_.get(), nullptr), "Draining HEVC decoder");
            else {
                checkAv(status, "Reading video packet");
                checkAv(avcodec_send_packet(codec_.get(), packet_.get()), "Sending HEVC packet");
            }
        }
    }

private:
    Input input_;
    Codec codec_;
    Packet packet_;
    Frame frame_;
    int streamIndex_ = -1;
};

inline int matrixFor(AVColorSpace matrix, int height)
{
    switch (matrix) {
    case AVCOL_SPC_BT709: return SWS_CS_ITU709;
    case AVCOL_SPC_BT470BG:
    case AVCOL_SPC_SMPTE170M: return SWS_CS_ITU601;
    case AVCOL_SPC_SMPTE240M: return SWS_CS_SMPTE240M;
    case AVCOL_SPC_FCC: return SWS_CS_FCC;
    case AVCOL_SPC_BT2020_NCL: return SWS_CS_BT2020;
    case AVCOL_SPC_UNSPECIFIED: return height > 576 ? SWS_CS_ITU709 : SWS_CS_ITU601;
    default: throw std::runtime_error("Unsupported HEVC YCbCr matrix");
    }
}

} // namespace hevc
