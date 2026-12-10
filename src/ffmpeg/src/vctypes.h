/*
 * MPEG/H264 muxer/cutter/transcoder - shared types
 * Copyright (c) 2018-2026 Kanehekili/Corubba
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
 * THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */
#ifndef VCTYPES_H
#define VCTYPES_H

/*
 * Versions supported: ffmpeg 6.0 and up.
 * ffmpeg 6.x  LIBAVCODEC_VERSION_MAJOR=60
 * ffmpeg 7.x  61     ffmpeg 8.x  62     ffmpeg 9.x  63
 * Newer majors fall into the modern branches below.
 * ch_layout.nb_channels, AVFrame.duration and AVCodecContext.frame_num all
 * exist from 6.0 on, verified by building on Ubuntu 24.04 / libavcodec 60.
 */
#include <libavcodec/version.h>
#if (LIBAVCODEC_VERSION_MAJOR < 60)
  #error "Ffmpeg 6.0 or newer is required"
#endif
#if (LIBAVCODEC_VERSION_MAJOR <= 61)
  #define AVCODECCONTEXT_PIXFMTS 1
  #define AVCODECCONTEXT_TICKSPERFRAME 1
  #define AVSTREAM_SIDEDATA 1
  #define AVFRAME_KEYFRAME(frame) (frame->key_frame)
#else
  #define AVFRAME_KEYFRAME(frame) (!!(frame->flags & AV_FRAME_FLAG_KEY))
#endif

#include <libavutil/timestamp.h>
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libavcodec/bsf.h>
#include <libavutil/opt.h>
#include <libavutil/frame.h>
#include <libavutil/mathematics.h>
#include <libavutil/pixdesc.h>
#include <unistd.h>
#include <sys/sysinfo.h>
#include <stdio.h>
#include <string.h>

#define max(a,b) (a>b?a:b)
#define min(a,b) (a<b?a:b)
#define round(x) ((x)>=0?(long)((x)+0.5):(long)((x)-0.5))

/* Cut modes. Dispatch must name these explicitly - a ">= MODE_DUMP" test once
 * swallowed a newly added mode and dumped the whole file instead of cutting. */
#define MODE_FAST 0
#define MODE_TRANSCODE 1
#define MODE_DUMP 2
#define MODE_DUMPFRAMES 3
#define MODE_SPLIT 4
#define MODE_SMART 5

#define LANG_COUNT 3
#define SUBTEXT_IDX LANG_COUNT+1
#define MAX_STREAM_SIZE 1+2*LANG_COUNT

#define TYPE_VIDEO 0x4
#define TYPE_AUDIO 0x6
#define TYPE_SUBTITLE 0x8

struct StreamInfo{
    int srcIndex; //Index of ifmt_ctx stream
    int dstIndex; //Index of out stream
    AVStream *outStream;
    AVStream *inStream;
    AVCodecContext *in_codec_ctx; //Decode
    AVCodecContext *out_codec_ctx; //Encode
	double_t deltaDTS;//Time diff from one frame to another.
	int64_t frame_nbr; //count the frame number, since stream->nb_frames fails...
	int64_t writtenDTS; //last written dts (inStream TB)
	int64_t outDTS; //output stream pos
	int type; //either video or audio
	char *lang;
    short isTransportStream;
};

typedef struct {
    AVFormatContext *ifmt_ctx;
    AVFormatContext *ofmt_ctx;
    int64_t video_trail_dts;//last transcoded video dts for audio sync (outstream TB)
	int64_t audio_sync_dts; //Sync point audio for every scene
    double_t videoLen; //Approx duration in seconds
    int isDebug;
    int muteAudio;
    int noSubtitles;
    int muxMode;
    char* sourceFile;
    char* targetFile;
    int nprocs; //Number of (hyper)threads
    int fmtFlags;
    int *stream_mapping; //Multi audio support
    int videoIndex; //index of video in allStreams
    int refAudioIndex; //index of first audio in allStreams
    int64_t refTime; //video DTS first frame cut
    int64_t audioRef; //same for audio
    int64_t deltaTotal; //used for variable fps cascade rounding
    int calcZeroTime;//Hook to calc zerotime between audio/video (Opencv hook)
    /* --- smart cut --- */
    //the stream's constant coded-order lead, max(pts-dts). Re-encoded packets
    //get dts=pts-reorderLead so they splice onto copied ones without inverting.
    int64_t reorderLead;
    //last video dts handed to the muxer, input time base. Encoded packets clamp
    //against it: subtracting the full lead would undercut the copied run.
    int64_t smartLastDts;
    int64_t smartEncIndex; //frame number handed to the smart encoder
    //unwraps length prefixed NALs on copied packets so they match what the
    //encoder emits. NULL when the source is annex-B already.
    AVBSFContext *annexbBsf;
    /* --- hardware / target codec (-a, -c) --- */
    int hwMode;                   //HW_NONE unless -a asked for hardware
    enum AVCodecID targetCodec;   //AV_CODEC_ID_NONE: the container's default
} SourceContext;

typedef struct {
    int64_t start;
    int64_t end;
    int64_t dts;
    int64_t pts;
    /* smart cut only: the keyframes around the cut, straight from VCGop. Real
     * timestamps or AV_NOPTS_VALUE - never 0 as a sentinel. */
    int64_t gopPrev;
    int64_t gopStart;
    int64_t gopNext;
} CutData;

/* Defined in vcmux.c. The split keeps them global for now: threading a context
 * through every call is a separate change, and this step must not alter
 * behaviour. */
extern struct StreamInfo *allStreams;
extern SourceContext context;
extern char* lang[LANG_COUNT];

#include "vccodec.h"
#include "vcgop.h"
#include "vcmux.h"
#include "vcmode.h"
#include "vcsmart.h"
#include "vchw.h"

#endif
