#include "DDImage/LUT.h"
#include "DDImage/Reader.h"
#include "DDImage/Row.h"
#include "DDImage/Thread.h"

#include "HevcDecoder.h"

namespace {

using namespace DD::Image;
using namespace hevc;

const char* colorspaceFor(AVColorTransferCharacteristic transfer)
{
    switch (transfer) {
    case AVCOL_TRC_LINEAR: return "linear";
    case AVCOL_TRC_IEC61966_2_1: return "sRGB";
    case AVCOL_TRC_SMPTE2084: return "st2084";
    case AVCOL_TRC_ARIB_STD_B67: return "HybridLogGamma";
    default: return "rec709";
    }
}

class HevcReader final : public Reader {
public:
    explicit HevcReader(Read* read) : Reader(read)
    {
        try {
            const char* path = read->filename();
            if (!path || !*path)
                throw std::runtime_error("Missing HEVC file path");
            path_ = std::strncmp(path, "hevc:", 5) == 0 ? path + 5 : path;
            decoder_ = std::make_unique<Decoder>(path_.c_str());
            const AVStream& stream = decoder_->stream();
            const AVCodecParameters& parameters = *stream.codecpar;
            if (parameters.width <= 0 || parameters.height <= 0)
                throw std::runtime_error("Invalid video dimensions");
            if (stream.nb_frames <= 0 || stream.nb_frames > std::numeric_limits<int>::max())
                throw std::runtime_error("MP4/MOV video track has no usable frame count");

            AVRational aspect = stream.sample_aspect_ratio;
            if (aspect.num <= 0 || aspect.den <= 0)
                aspect = parameters.sample_aspect_ratio;
            set_info(parameters.width, parameters.height, 3,
                     aspect.num > 0 && aspect.den > 0 ? av_q2d(aspect) : 1.0);
            info_.first_frame(1);
            info_.last_frame(static_cast<int>(stream.nb_frames));
            colorspace_ = colorspaceFor(parameters.color_trc);
            setLUT(LUT::Builtin(colorspace_, this));

            const AVRational rate = decoder_->frameRate();
            if (rate.num > 0 && rate.den > 0)
                metadata_.setData(MetaData::FRAME_RATE, av_q2d(rate));
            const AVPixFmtDescriptor* format = av_pix_fmt_desc_get(
                static_cast<AVPixelFormat>(parameters.format));
            if (format)
                metadata_.setData(MetaData::DEPTH, MetaData::DEPTH_FIXED(format->comp[0].depth));
            metadata_.setData("input/codec", "HEVC");
        } catch (const std::exception& error) {
            decoder_.reset();
            read->error("HEVC: %s", error.what());
        }
    }

    bool videosequence() const override { return true; }
    std::string getDefaultColorspace() const override { return colorspace_; }

protected:
    const MetaData::Bundle& fetchMetaData(const char*) override { return metadata_; }

    void open() override { pixelsFor(frame()); }

    void engine(int y, int x, int r, ChannelMask channels, Row& row) override
    {
        const int left = std::max(x, 0);
        const int right = std::min(r, width());
        const auto pixels = pixelsFor(frame());
        if (!pixels || y < 0 || y >= height() || left >= right) {
            row.erase(channels);
            return;
        }

        const auto* line = reinterpret_cast<const U16*>(
            pixels->data[0] + static_cast<std::ptrdiff_t>(height() - 1 - y) * pixels->linesize[0]);
        foreach (channel, channels) {
            if (channel < Chan_Red || channel > Chan_Blue) {
                row.erase(channel);
                continue;
            }
            float* output = row.writable(channel);
            std::fill(output + x, output + left, 0.0f);
            from_short(channel, output + left, line + 3 * left + (channel - Chan_Red),
                       nullptr, right - left, 16, 3);
            std::fill(output + right, output + r, 0.0f);
        }
    }

private:
    std::shared_ptr<const AVFrame> pixelsFor(int requested)
    {
        Guard guard(mutex_);
        if (requested == cachedNumber_)
            return cached_;
        if (!decoder_ || requested < 1 || requested > last_frame())
            return {};

        try {
            if (requested <= decodedNumber_) {
                decoder_ = std::make_unique<Decoder>(path_.c_str());
                decodedNumber_ = 0;
            }
            const AVFrame* source = nullptr;
            while (decodedNumber_ < requested) {
                if (aborted())
                    return {};
                source = decoder_->next();
                if (!source)
                    throw std::runtime_error("Unexpected end of HEVC video");
                ++decodedNumber_;
            }
            cached_ = convert(*source);
            cachedNumber_ = requested;
            return cached_;
        } catch (const std::exception& error) {
            cached_.reset();
            cachedNumber_ = requested;
            decodedNumber_ = std::numeric_limits<int>::max();
            iop->error("HEVC frame %d: %s", requested, error.what());
            return {};
        }
    }

    std::shared_ptr<const AVFrame> convert(const AVFrame& source) const
    {
        if (source.width != width() || source.height != height())
            throw std::runtime_error("Video changed dimensions during decoding");

        static const AVPixelFormat rgbFormat = av_get_pix_fmt("rgb48le");
        const auto sourceFormat = static_cast<AVPixelFormat>(source.format);
        const AVPixFmtDescriptor* format = av_pix_fmt_desc_get(sourceFormat);
        const bool rgb = format && (format->flags & AV_PIX_FMT_FLAG_RGB);
        const AVCodecParameters& parameters = *decoder_->stream().codecpar;
        const AVColorSpace matrix = source.colorspace == AVCOL_SPC_UNSPECIFIED
            ? parameters.color_space : source.colorspace;
        const AVColorRange range = source.color_range == AVCOL_RANGE_UNSPECIFIED
            ? parameters.color_range : source.color_range;

        std::unique_ptr<SwsContext, decltype(&sws_freeContext)> scaler(
            sws_getContext(width(), height(), sourceFormat, width(), height(), rgbFormat,
                           SWS_POINT | SWS_ACCURATE_RND, nullptr, nullptr, nullptr),
            sws_freeContext);
        if (!scaler)
            throw std::runtime_error("Cannot convert video pixels to RGB");
        if (!rgb) {
            const int* coefficients = sws_getCoefficients(matrixFor(matrix, height()));
            checkAv(sws_setColorspaceDetails(scaler.get(), coefficients, range == AVCOL_RANGE_JPEG,
                                            coefficients, 1, 0, 1 << 16, 1 << 16),
                    "Setting video color matrix and range");
        }

        Frame output(av_frame_alloc());
        if (!output)
            throw std::bad_alloc();
        output->format = rgbFormat;
        output->width = width();
        output->height = height();
        checkAv(av_frame_get_buffer(output.get(), 64), "Allocating RGB frame");
        const int rows = sws_scale(scaler.get(), source.data, source.linesize, 0, height(),
                                   output->data, output->linesize);
        checkAv(rows, "Converting video pixels to RGB");
        if (rows != height())
            throw std::runtime_error("Incomplete RGB frame");
        return std::shared_ptr<const AVFrame>(output.release(), FrameDeleter{});
    }

    std::string path_;
    const char* colorspace_ = "rec709";
    MetaData::Bundle metadata_;
    Lock mutex_;
    std::unique_ptr<Decoder> decoder_;
    int decodedNumber_ = 0;
    int cachedNumber_ = 0;
    std::shared_ptr<const AVFrame> cached_;
};

Reader* build(Read* read, int, const unsigned char*, int)
{
    return new HevcReader(read);
}

const Reader::Description description("hevc\0", "HEVC (FFmpeg)", build);

} // namespace

extern "C" __declspec(dllexport) int nuke_hevc_can_read(const char* path)
{
    return hevc::canRead(path);
}
