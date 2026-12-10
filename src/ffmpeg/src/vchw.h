/*
 * Hardware encoding for the exact cut.
 *
 * -r decodes and re-encodes every frame, which is the slow half of remux6; on a
 * card that can encode, that work belongs on the GPU. Nothing about the cut
 * changes - the same frames go in, only the encoder differs.
 *
 * Which hardware actually works is decided by opening it, never by a list: a
 * codec can be listed and still fail. Measured on this machine's Intel Arc
 * A380, h264_qsv is advertised but there is no usable MFX runtime
 * ("Error creating a MFX session: -9"), while VAAPI encodes h264, hevc, av1 and
 * vp9 - and mpeg2 not at all, though it decodes. So capability is per codec and
 * per direction, and VAAPI is tried before QSV on Intel.
 *
 * Detection reads the same files as GPUTools in FFMPEGTools.py, so the C and
 * python sides cannot disagree: /proc/driver/nvidia/version, the vendor id
 * under /sys/class/drm, and /dev/dri/renderD* for the node.
 */
#ifndef VCHW_H
#define VCHW_H
#include "vctypes.h"

#define HW_NONE  0
#define HW_AUTO  1
#define HW_VAAPI 2
#define HW_QSV   3
#define HW_NVENC 4
#define HW_AMF   5

/* -a argument to HW_*; -1 when the name is unknown */
int vcHwParseMode(const char *name);

/* -c argument to a codec id; AV_CODEC_ID_NONE when unknown */
enum AVCodecID vcParseTargetCodec(const char *name);

/*
 * Put the decoder on the GPU, before it is opened. Returns 1 when it will emit
 * hardware surfaces, which the encoder then takes without any copy at all -
 * the largest win here, because it removes the per-frame upload. Returns 0 to
 * decode in software, which is always safe.
 *
 * Only engaged when the ENCODE half can run on the card too. Measured on an
 * Arc with an mpeg2 target, which it cannot encode: hardware decode plus a
 * software encoder took 26.0s where all-software took 0.73s, because every
 * frame has to be copied back into system memory. So the encoder is probed
 * first and both halves move together or not at all.
 */
int vcHwOpenDecoder(struct StreamInfo *info, const AVCodec *dec, AVCodecContext *dec_ctx);

/*
 * Open a hardware encoder for codecId, configured as the software one would be.
 * Returns 1 with *enc open and ready, or 0 when no hardware path works - the
 * caller then carries on with the software encoder. Never fatal.
 */
int vcHwOpenEncoder(enum AVCodecID codecId, struct StreamInfo *src, AVCodecContext **enc);

/*
 * The frame to hand the encoder. Surfaces are passed straight through to a
 * surface based encoder, uploaded for one, or downloaded for a software one.
 *
 * wantFmt is the encoder's own pixel format and matters only for a download:
 * the surface pool holds nv12 while a software mpeg2 or x264 encoder wants
 * yuv420p, and handing over the wrong one crashes the encoder. Pass
 * AV_PIX_FMT_NONE when it does not matter.
 *
 * The returned frame is owned here - do not free it, and use it before the
 * next call.
 */
int vcHwPrepareFrame(AVFrame *in, enum AVPixelFormat wantFmt, AVFrame **out);

/* true once an encoder from here is in use */
int vcHwActive(void);

/*
 * Is this frame a GPU surface rather than system memory? Callers need it
 * because av_frame_make_writable fails on a surface - it has no pixel buffer to
 * copy - and a transcode loop that treats that as an error drops nearly every
 * frame (measured: 502 of 501 rejected, 0.32s of a 10s cut written).
 */
int vcHwIsSurface(const AVFrame *f);

/* one line naming what the run used: stream copy, software, or the hardware */
void vcHwReportPipeline(void);

void vcHwClose(void);

#endif
