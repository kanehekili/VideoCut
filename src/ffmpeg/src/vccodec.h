/*
 * Per-codec operations.
 *
 * Codecs do not differ by a flag, they differ by which call is right. vc1
 * cannot trust AV_PKT_FLAG_KEY and has to read the bitstream; h264 in a
 * transport stream has no IDRs and finds its leading pictures by pts; mpeg2
 * rejects anything but a standard frame rate and wants a program stream as its
 * target. Previously those differences sat as fourteen branches spread over six
 * functions in one file, so adding a codec meant finding all of them.
 *
 * Here each codec is one entry with real functions, and shared defaults cover
 * the ordinary case. A codec overrides only what genuinely differs.
 */
#ifndef VCCODEC_H
#define VCCODEC_H
#include "vctypes.h"

struct VCGop;

typedef struct VCCodecOps {
    enum AVCodecID id;

    /* --- bitstream shape --- */
    /* unwraps length prefixed NALs into annex-B; NULL when the codec has only
     * one bitstream form. Mirrors FFStreamProbe.TS_BITSTREAM_FILTER. */
    const char *annexbFilter;

    /* --- container --- */
    /* the muxer to write with; the default guesses from the file name */
    const AVOutputFormat* (*pickMuxer)(struct StreamInfo *info, char *outFile);
    unsigned fmtFlags;          /* OR'ed into context.fmtFlags (vc1)           */

    /* --- random access --- */
    /* a keyframe that really is a random access point */
    int (*isRandomAccess)(struct StreamInfo *info, const AVPacket *pkt);
    /* a picture that displays before the keyframe it follows in coded order,
     * so it references content outside the cut. Open GOPs are the norm. */
    int (*isLeadingPicture)(struct StreamInfo *info, const AVPacket *pkt, int64_t headKeyPts);
    /* where the tail of a cut ends. afterStop is the keyframe past the stop. */
    int64_t (*tailBorder)(struct StreamInfo *info, const struct VCGop *g, int64_t afterStop);

    /* --- splicing --- */
    /*
     * Whether a keyframe can start the copied run of a smart cut. Not the same
     * question as isRandomAccess: hevc's CRA is a valid random access point but
     * does not reset the picture order count, so copied pictures end up
     * referencing POCs that the re-encoded head never produced ("Could not find
     * ref with POC 22"). Only an IDR resets it. NULL means every random access
     * point will do, which is true for mpeg1/2 and the rest; h264 and hevc both
     * need the test, and for the same reason.
     */
    int (*isSpliceable)(struct StreamInfo *info, const AVPacket *pkt);

    /* --- re-encoding --- */
    /* 0 where ffmpeg ships no encoder at all, so a smart cut is impossible and
     * the codec can only ever be copied: vc1, wmv3, vp6. */
    short smartCapable;
    /* the encoder to ask for by name, where the one ffmpeg picks by codec id is
     * a poor choice: av1 resolves to libaom-av1, which took 160 s for a 4 s cut
     * libsvtav1 encodes in about a second. NULL takes whatever the id gives. */
    const char *preferredEncoder;
    /* the knobs that differ per codec once the encoder context exists */
    void (*tuneEncoder)(AVCodecContext *enc, struct StreamInfo *src);
} VCCodecOps;

/* Never NULL - unlisted codecs get the defaults. */
const VCCodecOps* vcOpsFor(enum AVCodecID id);

/* The encoder to open for a codec, preferredEncoder first. Never assume it is
 * the one avcodec_find_encoder returns. */
const AVCodec *vcEncoderFor(enum AVCodecID id);

/* convenience wrappers, so call sites read as before */
int isRealIFrame(struct StreamInfo *info, const AVPacket *pkt);
int isLeadingPicture(struct StreamInfo *info, const AVPacket *pkt, int64_t headKeyPts);

/*
 * The frame rate the smart encoder counts in. av_guess_frame_rate leaves it at
 * zero on some containers (av1 in matroska), and no encoder opens without one,
 * so the stream's own figures stand in.
 */
AVRational vcSmartFrameRate(struct StreamInfo *info);

/*
 * An encoder for the source's own codec, because the frames it produces are
 * spliced between copied ones: codec, geometry, pixel format and aspect must
 * match what the output stream already declares or the decoder trips at the
 * junction. Stores it in info->out_codec_ctx and prepares frame.
 */
int vcSmartOpenEncoder(struct StreamInfo *info, AVFrame *frame);

/* Can the copied run of a smart cut start on this packet? */
int vcIsSpliceable(struct StreamInfo *info, const AVPacket *pkt);

#endif
