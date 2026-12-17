#include "HevcDecoder.h"

extern "C" {
#include <libavutil/opt.h>
}

#include <array>
#include <filesystem>
#include <iostream>
#include <optional>

namespace {

using namespace hevc;

// Inspect only the container. Non-HEVC files remain the stock reader's responsibility.
void probe(const char* path)
{
    AVFormatContext* context = nullptr;
    if (avformat_open_input(&context, path, av_find_input_format("mov"), nullptr) < 0)
        return;
    const Input input(context);
    const int video = av_find_best_stream(context, AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
    if (video < 0)
        return;
    const AVStream& stream = *context->streams[video];
    if (isHevc(stream.codecpar->codec_id)) {
        std::cout << "hevc";
    } else if (stream.codecpar->codec_tag == MKTAG('a', 'p', '4', 'h') && stream.nb_frames > 0) {
        const auto* tag = av_dict_get(context->metadata, "comment", nullptr, 0);
        if (tag && std::strncmp(tag->value, "nuke-hevc:", 10) == 0) {
            const char* matrix = av_color_space_name(stream.codecpar->color_space);
            const char* transfer = av_color_transfer_name(stream.codecpar->color_trc);
            std::cout << tag->value << '\t' << (matrix ? matrix : "unknown")
                      << '\t' << (transfer ? transfer : "unknown");
        }
    }
}

struct CloseMovie {
    void operator()(AVFormatContext* movie) const
    {
        if (movie->pb)
            avio_closep(&movie->pb);
        avformat_free_context(movie);
    }
};

// Nuke's ProRes reader expects video levels. With high-bit-depth YUV,
// libswscale can skip range conversion when configured after sws_getContext.
// Keep scaling full-to-full, then map the 10-bit 4:4:4 samples exactly once.
class FullToVideoRange {
public:
    explicit FullToVideoRange(int depth)
    {
        // swscale expands 8-bit YUV by a left shift, so 255 becomes 1020.
        const int peak = depth == 8 ? 1020 : 1023;
        for (int i = 0; i < 1024; ++i) {
            // Y goes to 64..940. Cb and Cr keep neutral at 512.
            luma_[i] = static_cast<uint16_t>(64 + (std::min(i, peak) * 876 + peak / 2) / peak);
            chroma_[i] = static_cast<uint16_t>(512.5 + (i - 512) * 896.0 / peak);
        }
    }

    void apply(AVFrame& frame) const
    {
        for (int plane = 0; plane < 3; ++plane) {
            const auto& levels = plane == 0 ? luma_ : chroma_;
            for (int y = 0; y < frame.height; ++y) {
                auto* row = reinterpret_cast<uint16_t*>(frame.data[plane] + y * frame.linesize[plane]);
                for (int x = 0; x < frame.width; ++x)
                    row[x] = levels[row[x]];
            }
        }
    }

private:
    std::array<uint16_t, 1024> luma_, chroma_;
};

void convert(const char* source, const char* destination, const char* stamp)
{
    Decoder decoder(source);
    const AVStream& input = decoder.stream();
    const AVFrame* frame = decoder.next();
    if (!frame)
        throw std::runtime_error("No HEVC frames");
    const AVRational rate = decoder.frameRate();
    if (rate.num <= 0 || rate.den <= 0)
        throw std::runtime_error("Missing video frame rate");

    AVFormatContext* context = nullptr;
    checkAv(avformat_alloc_output_context2(&context, nullptr, "mov", destination), "Creating MOV");
    std::unique_ptr<AVFormatContext, CloseMovie> movie(context);
    const AVCodec* prores = avcodec_find_encoder_by_name("prores_ks");
    if (!prores)
        throw std::runtime_error("ProRes encoder unavailable");
    Codec encoder(avcodec_alloc_context3(prores));
    Packet packet(av_packet_alloc());
    Frame pixels(av_frame_alloc());
    AVStream* output = avformat_new_stream(context, nullptr);
    if (!encoder || !packet || !pixels || !output)
        throw std::bad_alloc();

    encoder->width = pixels->width = frame->width;
    encoder->height = pixels->height = frame->height;
    encoder->pix_fmt = av_get_pix_fmt("yuv444p10le");
    pixels->format = encoder->pix_fmt;
    encoder->time_base = output->time_base = input.time_base;
    encoder->framerate = output->avg_frame_rate = rate;
    encoder->thread_count = 4;
    encoder->sample_aspect_ratio = output->sample_aspect_ratio =
        input.sample_aspect_ratio.num > 0 ? input.sample_aspect_ratio : frame->sample_aspect_ratio;
    encoder->color_range = pixels->color_range = AVCOL_RANGE_MPEG;
    encoder->color_primaries = pixels->color_primaries = frame->color_primaries;
    encoder->color_trc = pixels->color_trc = frame->color_trc;
    encoder->colorspace = pixels->colorspace = frame->colorspace;
    if (context->oformat->flags & AVFMT_GLOBALHEADER)
        encoder->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
    checkAv(av_opt_set(encoder->priv_data, "profile", "4444", 0), "Selecting ProRes 4444");
    checkAv(avcodec_open2(encoder.get(), prores, nullptr), "Opening ProRes encoder");
    checkAv(avcodec_parameters_from_context(output->codecpar, encoder.get()), "Setting MOV track");
    output->codecpar->codec_tag = MKTAG('a', 'p', '4', 'h');
    size_t size = 0;
    if (const auto* matrix = av_stream_get_side_data(&input, AV_PKT_DATA_DISPLAYMATRIX, &size)) {
        auto* copy = av_stream_new_side_data(output, AV_PKT_DATA_DISPLAYMATRIX, size);
        if (!copy)
            throw std::bad_alloc();
        std::memcpy(copy, matrix, size);
    }
    checkAv(av_dict_set(&context->metadata, "comment", stamp, 0), "Setting source stamp");
    checkAv(avio_open(&context->pb, destination, AVIO_FLAG_WRITE), "Opening output");
    checkAv(avformat_write_header(context, nullptr), "Writing MOV header");

    const auto format = static_cast<AVPixelFormat>(frame->format);
    std::unique_ptr<SwsContext, decltype(&sws_freeContext)> scaler(
        sws_getContext(frame->width, frame->height, format, frame->width, frame->height,
                       encoder->pix_fmt, SWS_POINT | SWS_ACCURATE_RND, nullptr, nullptr, nullptr),
        sws_freeContext);
    if (!scaler)
        throw std::runtime_error("Cannot convert HEVC pixels to 10-bit 4:4:4");
    const auto transfer = frame->color_trc == AVCOL_TRC_UNSPECIFIED
        ? input.codecpar->color_trc : frame->color_trc;
    const bool hdr = transfer == AVCOL_TRC_SMPTE2084 || transfer == AVCOL_TRC_ARIB_STD_B67;
    // Keep the existing PQ/HLG path. Only SDR falls back to the container range.
    const auto range = !hdr && frame->color_range == AVCOL_RANGE_UNSPECIFIED
        ? input.codecpar->color_range : frame->color_range;
    const bool full = range == AVCOL_RANGE_JPEG;
    const auto* desc = av_pix_fmt_desc_get(format);
    std::optional<FullToVideoRange> levels;
    if (full && !hdr && desc && !(desc->flags & AV_PIX_FMT_FLAG_RGB))
        levels.emplace(desc->comp[0].depth);
    const int* matrix = sws_getCoefficients(matrixFor(frame->colorspace, frame->height));
    checkAv(sws_setColorspaceDetails(scaler.get(), matrix, full, matrix, levels.has_value(),
                                    0, 1 << 16, 1 << 16), "Setting video levels");
    checkAv(av_frame_get_buffer(pixels.get(), 64), "Allocating ProRes frame");

    const int64_t step = av_rescale_q(1, av_inv_q(rate), input.time_base);
    auto encode = [&](const AVFrame* image) {
        checkAv(avcodec_send_frame(encoder.get(), image), "Encoding ProRes");
        for (;;) {
            const int status = avcodec_receive_packet(encoder.get(), packet.get());
            if (status == AVERROR(EAGAIN) || status == AVERROR_EOF)
                return;
            checkAv(status, "Receiving ProRes packet");
            if (!packet->duration)
                packet->duration = step;
            av_packet_rescale_ts(packet.get(), encoder->time_base, output->time_base);
            checkAv(av_interleaved_write_frame(context, packet.get()), "Writing ProRes packet");
        }
    };

    const int64_t start = frame->best_effort_timestamp;
    int64_t count = 0;
    int progress = -1;
    do {
        if (frame->width != pixels->width || frame->height != pixels->height || frame->format != format)
            throw std::runtime_error("Video format changed during decoding");
        checkAv(av_frame_make_writable(pixels.get()), "Preparing frame");
        if (sws_scale(scaler.get(), frame->data, frame->linesize, 0, frame->height,
                      pixels->data, pixels->linesize) != frame->height)
            throw std::runtime_error("Incomplete ProRes frame");
        if (levels)
            levels->apply(*pixels);
        pixels->pts = start == AV_NOPTS_VALUE || frame->best_effort_timestamp == AV_NOPTS_VALUE
            ? count * step : frame->best_effort_timestamp - start;
        pixels->duration = frame->duration;
        encode(pixels.get());
        ++count;
        const int percent = input.nb_frames > 0 ? static_cast<int>(count * 100 / input.nb_frames) : 0;
        if (percent != progress) {
            progress = percent;
            std::cout << std::min(progress, 99) << std::endl;
        }
    } while ((frame = decoder.next()));
    if (input.nb_frames > 0 && count != input.nb_frames)
        throw std::runtime_error("Decoded frame count differs from the HEVC track");
    encode(nullptr);
    checkAv(av_write_trailer(context), "Finishing MOV");
    checkAv(avio_closep(&context->pb), "Closing MOV");
    std::cout << 100 << std::endl;
}

} // namespace

int wmain(int argc, wchar_t** argv)
{
    av_log_set_level(AV_LOG_ERROR);
    try {
        if (argc == 3 && std::wstring(argv[1]) == L"--probe") {
            probe(std::filesystem::path(argv[2]).u8string().c_str());
        } else if (argc == 4 && std::filesystem::path(argv[2]).extension() == L".part") {
            convert(std::filesystem::path(argv[1]).u8string().c_str(),
                    std::filesystem::path(argv[2]).u8string().c_str(),
                    std::filesystem::path(argv[3]).u8string().c_str());
        } else {
            throw std::runtime_error("Expected --probe SOURCE or SOURCE OUTPUT.part STAMP");
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << std::endl;
        return 1;
    }
}
