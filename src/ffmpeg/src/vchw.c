#include "vctypes.h"
#include <libavutil/hwcontext.h>
#include <libavutil/imgutils.h>
#include <glob.h>

/* mirrors GPUTools in FFMPEGTools.py - same files, same vendor ids */
#define NVIDIA_PROC "/proc/driver/nvidia/version"
#define DRM_VENDOR_GLOB "/sys/class/drm/card*/device/vendor"
#define RENDER_NODE_GLOB "/dev/dri/renderD*"
#define VENDOR_INTEL "0x8086"
#define VENDOR_AMD "0x1002"

/* emulated adapters - nothing here offers an encoder, whatever mesa pretends */
static const char *VIRTUAL_VENDORS[] = {"0x1af4","0x1b36","0x15ad","0x1234","0x5853",NULL};

/* module state: one device, one surface pool, shared by decoder and encoder */
static AVBufferRef *hwDevice;
static AVBufferRef *hwFrames;
static AVFrame *hwFrame;      //reused surface for uploads, owned here
static AVFrame *hwSwFrame;    //reused system memory frame for downloads
static short hwIsSurfaceBased;//vaapi/qsv need an upload, nvenc does not
static short hwInUse;
//the format the decoder emits when it runs on the GPU, AV_PIX_FMT_NONE when not
static enum AVPixelFormat hwDecFmt = AV_PIX_FMT_NONE;
//the flavour that already proved itself, so later segments neither probe nor
//re-log. -2 once hardware is known to be hopeless for this run
#define HW_HOPELESS (-2)
static int hwChosenMode = -1;
static short hwChosenLowPower;
static short hwQuiet;          //set while the decoder only probes the encoder
static char hwEncName[80];     //the encoder that opened, empty while software
static short hwDecUsedSurface; //a frame really arrived as a hardware surface
static short hwPipelineReported;
static short hwEncFailReported;

int vcHwActive(void){
    return hwInUse;
}

int vcHwIsSurface(const AVFrame *f){
    return hwDecFmt != AV_PIX_FMT_NONE && f && f->format == hwDecFmt;
}

int vcHwParseMode(const char *name){
    if (!name) return -1;
    if (!strcmp(name,"none"))  return HW_NONE;
    if (!strcmp(name,"auto"))  return HW_AUTO;
    if (!strcmp(name,"vaapi")) return HW_VAAPI;
    if (!strcmp(name,"qsv"))   return HW_QSV;
    if (!strcmp(name,"nvenc")) return HW_NVENC;
    if (!strcmp(name,"amf"))   return HW_AMF;
    return -1;
}

enum AVCodecID vcParseTargetCodec(const char *name){
    if (!name) return AV_CODEC_ID_NONE;
    if (!strcmp(name,"h264")) return AV_CODEC_ID_H264;
    if (!strcmp(name,"hevc") || !strcmp(name,"h265")) return AV_CODEC_ID_HEVC;
    if (!strcmp(name,"av1"))  return AV_CODEC_ID_AV1;
    if (!strcmp(name,"vp9"))  return AV_CODEC_ID_VP9;
    if (!strcmp(name,"vp8"))  return AV_CODEC_ID_VP8;
    if (!strcmp(name,"mpeg2")) return AV_CODEC_ID_MPEG2VIDEO;
    if (!strcmp(name,"mpeg1")) return AV_CODEC_ID_MPEG1VIDEO;
    return AV_CODEC_ID_NONE;
}

/**************** what is in this machine ***********************/
static short _hasNvidia(void){
    return access(NVIDIA_PROC, F_OK) == 0;
}

//reads every real DRM card's vendor id; connector dirs carry no vendor file so
//they drop out of the glob by themselves
static short _vendorPresent(const char *want, short *onlyVirtual){
    glob_t g;
    short found = 0, real = 0, any = 0;
    if (glob(DRM_VENDOR_GLOB, 0, NULL, &g) == 0){
        for (size_t i = 0; i < g.gl_pathc; i++){
            FILE *f = fopen(g.gl_pathv[i],"r");
            char id[32];
            if (!f) continue;
            if (fgets(id,sizeof(id),f)){
                char *nl = strchr(id,'\n');
                if (nl) *nl = 0;
                any = 1;
                short virt = 0;
                for (int v = 0; VIRTUAL_VENDORS[v]; v++)
                    if (!strcmp(id,VIRTUAL_VENDORS[v])) virt = 1;
                if (!virt) real = 1;
                if (want && !strcmp(id,want)) found = 1;
            }
            fclose(f);
        }
        globfree(&g);
    }
    if (onlyVirtual)
        *onlyVirtual = !any || !real;
    return found;
}

static const char* _renderNode(void){
    static char node[64];
    glob_t g;
    node[0] = 0;
    if (glob(RENDER_NODE_GLOB, 0, NULL, &g) == 0){
        if (g.gl_pathc > 0)
            snprintf(node,sizeof(node),"%s",g.gl_pathv[0]);
        globfree(&g);
    }
    return node[0] ? node : NULL;
}

/**************** candidates ***********************/
typedef struct {
    const char *suffix;            //"_vaapi", "_nvenc", ...
    enum AVHWDeviceType devType;
    int mode;
    short surfaceBased;
} VCHwFlavour;

/*
 * VAAPI before QSV on Intel, deliberately: QSV is listed on this Arc and fails
 * at session creation. AMF before nothing on AMD - vaapi is the tested path
 * there too.
 */
static const VCHwFlavour FLAVOURS[] = {
    {"_vaapi", AV_HWDEVICE_TYPE_VAAPI, HW_VAAPI, 1},
    {"_qsv",   AV_HWDEVICE_TYPE_QSV,   HW_QSV,   1},
    {"_nvenc", AV_HWDEVICE_TYPE_CUDA,  HW_NVENC, 0},
    {"_amf",   AV_HWDEVICE_TYPE_NONE,  HW_AMF,   0},
};

//does this machine plausibly have the hardware this flavour needs? A cheap
//pre-filter only - the encoder still has to open.
static short _flavourPlausible(int mode){
    short onlyVirtual = 0;
    short intel = _vendorPresent(VENDOR_INTEL,&onlyVirtual);
    short amd = _vendorPresent(VENDOR_AMD,NULL);
    if (onlyVirtual)
        return 0;
    switch (mode){
        case HW_VAAPI: return intel || amd;
        case HW_QSV:   return intel;
        case HW_NVENC: return _hasNvidia();
        case HW_AMF:   return amd;
    }
    return 0;
}

/**************** opening one candidate ***********************/
/*
 * Everything. Only safe once nothing is decoding any more - the decoder holds
 * its own references, but this module loses sight of the pool, and then the
 * download path cannot tell what the surfaces hold.
 */
static void _dropState(void){
    av_frame_free(&hwFrame);
    av_buffer_unref(&hwFrames);
    av_buffer_unref(&hwDevice);
    hwIsSurfaceBased = 0;
}

/*
 * Just the encoder's share. Used when an encoder candidate fails but the
 * decoder is already on the GPU: dropping the pool there left _downloadFormat
 * blind, so it handed a software mpeg2 encoder nv12 where yuv420p was wanted
 * and the encoder walked off the end of it.
 */
static void _dropEncoderState(void){
    av_frame_free(&hwFrame);
    hwIsSurfaceBased = 0;
    if (hwDecFmt == AV_PIX_FMT_NONE)
        _dropState();//nothing is using the device, so let it go
}

/* the device type a given mode wants */
static enum AVHWDeviceType _devTypeFor(int mode){
    switch (mode){
        case HW_VAAPI: return AV_HWDEVICE_TYPE_VAAPI;
        case HW_QSV:   return AV_HWDEVICE_TYPE_QSV;
        case HW_NVENC: return AV_HWDEVICE_TYPE_CUDA;
    }
    return AV_HWDEVICE_TYPE_NONE;
}

/* create the shared device once; both halves reference it */
static int _ensureDevice(enum AVHWDeviceType type){
    if (hwDevice){
        AVHWDeviceContext *d = (AVHWDeviceContext*)hwDevice->data;
        if (d->type == type)
            return 0;
        return -1;//a different type is wanted - caller must drop state first
    }
    const char *node = type==AV_HWDEVICE_TYPE_VAAPI ? _renderNode() : NULL;
    int ret = av_hwdevice_ctx_create(&hwDevice, type, node, NULL, 0);
    if (ret < 0){
        av_log(NULL, AV_LOG_VERBOSE,"  no %s device (%s)\n",
               av_hwdevice_get_type_name(type),av_err2str(ret));
        return -1;
    }
    return 0;
}

/*
 * The system memory format of every surface pool here, decoder's and encoder's
 * alike. A surface encoder reads nv12, whatever the pool was told to hold: an
 * i420 pool is accepted by the driver and then read as interleaved chroma, so
 * both planes come out as their average and the picture loses its colours.
 */
static enum AVPixelFormat _poolSwFormat(AVCodecContext *dec){
    const AVPixFmtDescriptor *d = av_pix_fmt_desc_get(dec->pix_fmt);
    return (d && d->comp[0].depth > 8) ? AV_PIX_FMT_P010 : AV_PIX_FMT_NV12;
}

/**************** hardware decode ***********************/
/*
 * libavcodec asks which format to decode into. Picking the hardware one is what
 * keeps the frames on the GPU; anything else and it silently decodes in
 * software, which is a valid outcome but not the one asked for.
 */
/* the first format that is not a surface - what the decoder falls back to */
static enum AVPixelFormat _firstSwFormat(const enum AVPixelFormat *fmts){
    for (const enum AVPixelFormat *p = fmts; *p != AV_PIX_FMT_NONE; p++){
        const AVPixFmtDescriptor *d = av_pix_fmt_desc_get(*p);
        if (d && !(d->flags & AV_PIX_FMT_FLAG_HWACCEL))
            return *p;
    }
    return fmts[0];
}

/*
 * Nothing is reported here: a match only means libavcodec was offered the
 * surface format, not that the hwaccel initialised. On a vc1 profile 3 it says
 * yes, fails to set the hwaccel up, and asks again - so the verdict waits for
 * the first frame, where vcHwPrepareFrame sees what really arrived.
 */
static enum AVPixelFormat _getHwFormat(AVCodecContext *ctx, const enum AVPixelFormat *fmts){
    for (const enum AVPixelFormat *p = fmts; *p != AV_PIX_FMT_NONE; p++){
        if (*p == hwDecFmt)
            return *p;
    }
    /*
     * The fallback must name a software format: returning fmts[0] handed back
     * cuda and then vdpau, which libavcodec set up, failed, and asked again -
     * three log lines and two bogus errors for one outcome.
     */
    av_log(NULL, AV_LOG_VERBOSE,"Decoder will not use %s - %s decodes in software\n",
           av_get_pix_fmt_name(hwDecFmt),avcodec_get_name(ctx->codec_id));
    hwDecFmt = AV_PIX_FMT_NONE;
    return _firstSwFormat(fmts);
}

/*
 * Which codec the transcode will write. Needed before the output context
 * exists, so the container's default is taken from the file name the same way
 * avformat would.
 */
static enum AVCodecID _plannedTarget(void){
    if (context.targetCodec != AV_CODEC_ID_NONE)
        return context.targetCodec;
    const AVOutputFormat *f = context.targetFile ?
            av_guess_format(NULL,context.targetFile,NULL) : NULL;
    return f ? f->video_codec : AV_CODEC_ID_NONE;
}

int vcHwOpenDecoder(struct StreamInfo *info, const AVCodec *dec, AVCodecContext *dec_ctx){
    hwDecFmt = AV_PIX_FMT_NONE;
    /*
     * Only the full transcode decodes every frame, so only it gains anything.
     * The fast cut decodes nothing, and the smart cut stays in software because
     * its re-encoded GOPs have to match the copied ones byte for byte.
     */
    if (context.hwMode == HW_NONE || context.muxMode != MODE_TRANSCODE)
        return 0;

    /*
     * Pointless unless the encoder is on the GPU too. Measured on an Arc with
     * an mpeg2 target, which this card cannot encode: hardware decode plus a
     * software encoder took 26.0s where all-software took 0.73s - the per frame
     * download back into system memory costs far more than the decode saves.
     * So the encoder is probed first, and the whole thing stays in software
     * unless both halves can run on the card.
     */
    enum AVCodecID target = _plannedTarget();
    AVCodecContext *probe = NULL;
    info->in_codec_ctx = dec_ctx;//_tryOpen reads geometry from it
    hwQuiet = 1;//only a probe - the encoder reports itself when it really opens
    int probed = vcHwOpenEncoder(target,info,&probe);
    /*
     * -e named a codec this card cannot encode. Together with -a that is a
     * preference, not a demand: the container's own codec is tried instead,
     * which keeps the cut on the GPU rather than taking both halves down to
     * software. Reset to NONE rather than to an id, so _targetVideoCodec reads
     * the real muxer's default later instead of this guess from the file name.
     */
    if (probed <= 0 && context.targetCodec != AV_CODEC_ID_NONE){
        context.targetCodec = AV_CODEC_ID_NONE;
        av_log(NULL, AV_LOG_INFO,"No hardware encoder for %s - writing the container's codec\n",
               avcodec_get_name(target));
        target = _plannedTarget();
        probed = vcHwOpenEncoder(target,info,&probe);
    }
    hwQuiet = 0;
    if (probed <= 0){
        //the encoder probe reports the software fallback when it runs for real
        av_log(NULL, AV_LOG_VERBOSE,"No hardware encoder for %s - decoding in software too\n",
               avcodec_get_name(target));
        info->in_codec_ctx = NULL;
        _dropState();
        hwInUse = 0;
        return 0;
    }
    avcodec_free_context(&probe);//the real one is opened later, with the output stream
    info->in_codec_ctx = NULL;
    _dropEncoderState();

    for (int i = 0;; i++){
        const AVCodecHWConfig *cfg = avcodec_get_hw_config(dec,i);
        if (!cfg)
            break;
        if (!(cfg->methods & AV_CODEC_HW_CONFIG_METHOD_HW_DEVICE_CTX))
            continue;
        /*
         * Only the device types this module handles. An h264 decoder also
         * advertises cuda and vulkan here, and reaching for one of those took
         * avcodec_get_hw_frames_parameters into a segfault - it has no hwaccel
         * to answer with and dereferences it anyway.
         */
        if (cfg->device_type != AV_HWDEVICE_TYPE_VAAPI
                && cfg->device_type != AV_HWDEVICE_TYPE_QSV
                && cfg->device_type != AV_HWDEVICE_TYPE_CUDA)
            continue;
        //honour an explicit -a; with auto take whatever the codec offers
        if (context.hwMode != HW_AUTO && cfg->device_type != _devTypeFor(context.hwMode))
            continue;
        if (_ensureDevice(cfg->device_type) < 0)
            continue;

        hwDecFmt = cfg->pix_fmt;
        /*
         * The pool is built here rather than left to libavcodec, so the encoder
         * can reference the very same surfaces - that is what makes this a zero
         * copy path. Sized by hand with room for the decoder's reference frames
         * and the encoder's working set; avcodec_get_hw_frames_parameters would
         * size it exactly but cannot be called safely here.
         */
        av_buffer_unref(&hwFrames);
        hwFrames = av_hwframe_ctx_alloc(hwDevice);
        if (hwFrames){
            AVHWFramesContext *fc = (AVHWFramesContext*)hwFrames->data;
            fc->format = hwDecFmt;
            fc->sw_format = _poolSwFormat(dec_ctx);//the encoder shares this pool
            fc->width = dec_ctx->coded_width ? dec_ctx->coded_width : dec_ctx->width;
            fc->height = dec_ctx->coded_height ? dec_ctx->coded_height : dec_ctx->height;
            fc->initial_pool_size = 48;//decoder references plus encoder in flight
            if (av_hwframe_ctx_init(hwFrames) < 0){
                av_buffer_unref(&hwFrames);
            } else {
                dec_ctx->hw_frames_ctx = av_buffer_ref(hwFrames);
                av_log(NULL, AV_LOG_VERBOSE,"Hardware decode: %s, pool %s/%s %dx%d\n",
                       av_hwdevice_get_type_name(cfg->device_type),
                       av_get_pix_fmt_name(fc->format),av_get_pix_fmt_name(fc->sw_format),
                       fc->width,fc->height);
            }
        }
        if (!hwFrames)
            av_log(NULL, AV_LOG_VERBOSE,"Hardware decode: %s, pool left to libavcodec\n",
                   av_hwdevice_get_type_name(cfg->device_type));
        dec_ctx->hw_device_ctx = av_buffer_ref(hwDevice);
        dec_ctx->get_format = _getHwFormat;
        return 1;
    }
    av_log(NULL, AV_LOG_VERBOSE,"No hwaccel for %s - decoding in software\n",
           avcodec_get_name(dec_ctx->codec_id));
    return 0;
}

/*
 * A surface pool the encoder draws from. av_hwframe_transfer_data takes the
 * decoder's yuv420p straight into an nv12 pool, so the upload needs no help
 * from a matching sw_format - and asking for one hands the encoder i420
 * surfaces it misreads.
 */
static int _initFrames(AVBufferRef *device, struct StreamInfo *src, enum AVPixelFormat hwFmt){
    AVCodecContext *dec = src->in_codec_ctx;
    enum AVPixelFormat swFmt = _poolSwFormat(dec);

    /*
     * When the decoder already runs on this device its pool is exactly what the
     * encoder should draw from - same surfaces in, same surfaces out, and no
     * copy anywhere. Only reuse it when geometry and format match, which they do
     * whenever decoder and encoder work on the same stream.
     */
    if (hwFrames && hwDecFmt != AV_PIX_FMT_NONE){
        AVHWFramesContext *fc = (AVHWFramesContext*)hwFrames->data;
        if (fc->format == hwFmt && fc->sw_format == swFmt
                && fc->width == dec->width && fc->height == dec->height){
            av_log(NULL, AV_LOG_VERBOSE,"Hardware surfaces: shared with the decoder (zero copy)\n");
            return 0;
        }
    }
    av_buffer_unref(&hwFrames);
    //the format the encoder reads, or no hardware at all: a second choice is
    //what mixed U and V on every segment after the first
    AVHWFramesConstraints *c = av_hwdevice_get_hwframe_constraints(device, NULL);
    if (c){
        short offered = 0;
        for (int i = 0; c->valid_sw_formats && c->valid_sw_formats[i] != AV_PIX_FMT_NONE; i++){
            if (c->valid_sw_formats[i] == swFmt){
                offered = 1;
                break;
            }
        }
        av_hwframe_constraints_free(&c);
        if (!offered){
            //said by the encoder that really opens, not by the decoder's probe
            if (!hwQuiet)
                av_log(NULL, AV_LOG_INFO,"Hardware surfaces: device does not offer %s\n",
                       av_get_pix_fmt_name(swFmt));
            return -1;
        }
    }

    hwFrames = av_hwframe_ctx_alloc(device);
    if (!hwFrames)
        return -1;
    AVHWFramesContext *fc = (AVHWFramesContext*)hwFrames->data;
    fc->format = hwFmt;
    fc->sw_format = swFmt;
    fc->width = dec->width;
    fc->height = dec->height;
    fc->initial_pool_size = 24;//enough for a GOP in flight
    if (av_hwframe_ctx_init(hwFrames) < 0){
        av_buffer_unref(&hwFrames);
        return -1;
    }
    av_log(NULL, AV_LOG_VERBOSE,"Hardware surfaces: %s in, %s pool\n",
           av_get_pix_fmt_name(swFmt), av_get_pix_fmt_name(hwFmt));
    return 0;
}

/*
 * One attempt. lowPower retries the Intel low-power entrypoint, which is the
 * only one some Arc profiles expose for hevc and vp9.
 */
static int _tryOpen(const VCHwFlavour *fl, enum AVCodecID codecId,
                    struct StreamInfo *src, short lowPower, AVCodecContext **out){
    char name[64];
    const AVCodec *codec;
    AVCodecContext *enc = NULL;
    AVDictionary *opts = NULL;
    AVCodecContext *dec = src->in_codec_ctx;
    int ret;

    snprintf(name,sizeof(name),"%s%s",avcodec_get_name(codecId),fl->suffix);
    codec = avcodec_find_encoder_by_name(name);
    if (!codec)
        return -1;

    /*
     * Do not drop the device here: the decoder may already hold it, and tearing
     * it down would take its surfaces with it. _ensureDevice reuses what is
     * there when the type matches.
     */
    if (fl->devType != AV_HWDEVICE_TYPE_NONE){
        if (_ensureDevice(fl->devType) < 0){
            av_log(NULL, AV_LOG_INFO,"  %s: no device of that type\n",name);
            return -1;
        }
    }

    enc = avcodec_alloc_context3(codec);
    if (!enc){
        _dropEncoderState();
        return -1;
    }
    enc->width = dec->width;
    enc->height = dec->height;
    enc->sample_aspect_ratio = dec->sample_aspect_ratio;
    //vaapi and qsv write a VUI colour description only for what is set here
    enc->color_primaries = dec->color_primaries;
    enc->color_trc = dec->color_trc;
    enc->colorspace = dec->colorspace;
    enc->color_range = dec->color_range;
    enc->chroma_sample_location = dec->chroma_sample_location;
    AVRational fps = vcSmartFrameRate(src);
    enc->framerate = fps;
    enc->time_base = av_inv_q(fps);
    enc->max_b_frames = 0;
    enc->gop_size = 12;
    enc->bit_rate = context.ifmt_ctx->bit_rate;
    //plain rate control, for the reason GPUTools records: constqp exists on
    //every nvenc generation, unlike the p1..p7 presets a Kepler card rejects
    if (fl->mode == HW_NVENC){
        av_dict_set(&opts,"rc","constqp",0);
        av_dict_set(&opts,"qp","23",0);
        enc->pix_fmt = dec->pix_fmt;//nvenc takes system memory
    } else {
        av_dict_set(&opts,"qp","24",0);
        if (lowPower)
            av_dict_set(&opts,"low_power","1",0);
        enum AVPixelFormat hwFmt = fl->devType==AV_HWDEVICE_TYPE_QSV ? AV_PIX_FMT_QSV : AV_PIX_FMT_VAAPI;
        if (_initFrames(hwDevice,src,hwFmt) < 0){
            avcodec_free_context(&enc);
            av_dict_free(&opts);
            _dropEncoderState();
            return -1;
        }
        enc->pix_fmt = hwFmt;
        enc->hw_frames_ctx = av_buffer_ref(hwFrames);
    }
    if (hwDevice && !enc->hw_frames_ctx)
        enc->hw_device_ctx = av_buffer_ref(hwDevice);
    /*
     * NULL during the probe that runs at decoder-init time - the output context
     * does not exist until _initOutputContext, which comes later. The flag only
     * matters for the encoder that really writes, and that one is opened once
     * the output format is known.
     */
    if (context.ofmt_ctx && (context.ofmt_ctx->oformat->flags & AVFMT_GLOBALHEADER))
        enc->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;

    ret = avcodec_open2(enc,codec,&opts);
    av_dict_free(&opts);
    if (ret < 0){
        av_log(NULL, AV_LOG_INFO,"  %s%s: refused (%s)\n",name,lowPower?" low_power":"",av_err2str(ret));
        avcodec_free_context(&enc);
        _dropEncoderState();
        return -1;
    }

    hwIsSurfaceBased = fl->surfaceBased && hwFrames != NULL;
    hwInUse = 1;
    *out = enc;
    snprintf(hwEncName,sizeof(hwEncName),"%s%s",name,lowPower?" (low_power)":"");
    return 1;
}

/*
 * Push one frame through. Opening is not proof: vp9_vaapi on this Arc opens
 * happily and then fails every single picture ("internal encoding error"),
 * and because the old loop kept feeding it, ffmpeg's own DPB assertion
 * (nb_dpb_pics < 16) aborted the process. So a candidate has to encode
 * something before it is trusted.
 */
static int _probeEncode(AVCodecContext *enc, struct StreamInfo *src){
    AVFrame *sw = av_frame_alloc();
    AVFrame *send = NULL;
    AVPacket *pkt = av_packet_alloc();
    int ret = -1;
    //the black frame must not be mistaken for the first real one
    short wasQuiet = hwQuiet;
    hwQuiet = 1;

    if (!sw || !pkt)
        goto done;
    sw->format = hwIsSurfaceBased ?
            ((AVHWFramesContext*)hwFrames->data)->sw_format : enc->pix_fmt;
    sw->width = enc->width;
    sw->height = enc->height;
    if (av_frame_get_buffer(sw,0) < 0)
        goto done;
    /*
     * av_image_fill_black, not a memset per plane: chroma planes are subsampled,
     * so linesize*height overruns them - for yuv420p by a factor of two, which
     * corrupts the heap ("malloc(): invalid size").
     */
    if (av_image_fill_black(sw->data, (ptrdiff_t[4]){sw->linesize[0],sw->linesize[1],
                                                     sw->linesize[2],sw->linesize[3]},
                            sw->format, AVCOL_RANGE_MPEG, sw->width, sw->height) < 0)
        goto done;
    sw->pts = 0;
    if (vcHwPrepareFrame(sw,AV_PIX_FMT_NONE,&send) < 0)
        goto done;
    if ((ret = avcodec_send_frame(enc,send)) < 0)
        goto done;
    //flush, so a failure that only shows at end-of-picture is caught here
    if ((ret = avcodec_send_frame(enc,NULL)) < 0)
        goto done;
    ret = -1;
    while (avcodec_receive_packet(enc,pkt) >= 0){
        ret = 0;//at least one real packet came out
        av_packet_unref(pkt);
    }
done:
    hwQuiet = wasQuiet;
    av_frame_free(&sw);
    av_packet_free(&pkt);
    return ret;
}

int vcHwOpenEncoder(enum AVCodecID codecId, struct StreamInfo *src, AVCodecContext **enc){
    if (context.hwMode == HW_NONE || hwChosenMode == HW_HOPELESS)
        return 0;

    av_log(NULL, AV_LOG_VERBOSE,"Probing hardware encoders for %s\n",avcodec_get_name(codecId));
    for (unsigned i = 0; i < sizeof(FLAVOURS)/sizeof(FLAVOURS[0]); i++){
        const VCHwFlavour *fl = &FLAVOURS[i];
        if (context.hwMode != HW_AUTO && context.hwMode != fl->mode)
            continue;
        if (!_flavourPlausible(fl->mode))
            continue;
        //the default entrypoint first, then the Intel low-power one
        for (short lp = 0; lp < 2; lp++){
            AVCodecContext *cand = NULL;
            if (lp && fl->mode == HW_NVENC)
                break;
            /*
             * The transcode frees its encoder after every cut and opens a new
             * one for the next, so without this the whole probe - black frame
             * encode included - ran once per segment.
             */
            short proven = (hwChosenMode == fl->mode && lp == hwChosenLowPower);
            if (hwChosenMode >= 0 && !proven)
                continue;
            if (_tryOpen(fl,codecId,src,lp,&cand) <= 0)
                continue;
            if (proven){
                *enc = cand;//nothing consumed it, so this is the real encoder
                return 1;
            }
            if (_probeEncode(cand,src) < 0){
                av_log(NULL, AV_LOG_INFO,"  %s%s%s: opens but cannot encode - skipped\n",
                       avcodec_get_name(codecId),fl->suffix,lp?" low_power":"");
                avcodec_free_context(&cand);
                hwInUse = 0;
                continue;
            }
            //the probe consumed the encoder's state, so take a fresh one
            avcodec_free_context(&cand);
            if (_tryOpen(fl,codecId,src,lp,enc) > 0){
                hwChosenMode = fl->mode;
                hwChosenLowPower = lp;
                return 1;
            }
        }
    }
    hwInUse = 0;
    hwEncName[0] = 0;
    _dropEncoderState();
    /*
     * Said once, and only for the encoder that really writes: the decoder's
     * probe runs before the output context exists, and every later cut would
     * repeat both the probe and this line.
     */
    if (!hwQuiet){
        hwChosenMode = HW_HOPELESS;
        if (!hwEncFailReported){
            hwEncFailReported = 1;
            av_log(NULL, AV_LOG_INFO,"No hardware encoder for %s - encoding in software\n",
                   avcodec_get_name(codecId));
        }
    }
    return 0;
}

/*
 * Four combinations, and which one applies is decided per frame by looking at
 * what the frame actually is - not by what was configured, because a hardware
 * decoder can quietly fall back to software mid-stream:
 *
 *   surface in, surface encoder -> hand it straight over, no copy at all
 *   surface in, software encoder -> download (mpeg2 on this card)
 *   memory in,  surface encoder -> upload
 *   memory in,  software encoder -> nothing to do
 */
/*
 * The format to download a surface into. The encoder's own is preferred - a
 * software mpeg2 encoder takes yuv420p and nothing else - but only if the
 * driver will actually transfer into it; otherwise the pool's own sw_format.
 */
static enum AVPixelFormat _downloadFormat(enum AVPixelFormat wantFmt){
    enum AVPixelFormat pool = hwFrames ?
            ((AVHWFramesContext*)hwFrames->data)->sw_format : AV_PIX_FMT_NV12;
    enum AVPixelFormat *fmts = NULL;
    enum AVPixelFormat chosen = pool;

    if (wantFmt == AV_PIX_FMT_NONE || wantFmt == pool || !hwFrames)
        return pool;
    if (av_hwframe_transfer_get_formats(hwFrames,AV_HWFRAME_TRANSFER_DIRECTION_FROM,&fmts,0) >= 0){
        for (int i = 0; fmts[i] != AV_PIX_FMT_NONE; i++){
            if (fmts[i] == wantFmt){
                chosen = wantFmt;
                break;
            }
        }
        av_freep(&fmts);
    }
    if (chosen != wantFmt)
        av_log(NULL, AV_LOG_INFO,"Hardware download: %s not transferable, using %s\n",
               av_get_pix_fmt_name(wantFmt),av_get_pix_fmt_name(chosen));
    return chosen;
}

/*
 * What the run really does, recorded at the first frame. Earlier is guesswork:
 * the decoder may accept the surface format and still fail to initialise its
 * hwaccel, and whether anything is copied only follows from both halves.
 * The exact cut (-r) prints it here, at its first frame: the encoder is open
 * by then, so both halves are what is really used. The other modes print it
 * in vcHwReportPipeline once the run is through.
 */
static void _printPipeline(void);

static void _notePipeline(short isSurface){
    if (hwPipelineReported || hwQuiet)
        return;
    hwPipelineReported = 1;
    hwDecUsedSurface = isSurface;
    if (context.muxMode == MODE_TRANSCODE)
        _printPipeline();
}

/*
 * One line per run naming what was used, not what was available. Called after
 * the mux, because the fast cut and the split never reach a frame at all.
 */
void vcHwReportPipeline(void){
    if (context.muxMode == MODE_FAST || context.muxMode == MODE_SPLIT){
        av_log(NULL, AV_LOG_INFO,"\nPipeline: stream copy - nothing decoded or encoded\n");
        return;
    }
    if (context.muxMode == MODE_SMART)
        _printPipeline();
}

static void _printPipeline(void){
    av_log(NULL, AV_LOG_INFO,"\nPipeline: decode %s, encode %s%s\n",
           hwDecUsedSurface ? av_get_pix_fmt_name(hwDecFmt) : "software",
           hwEncName[0] ? hwEncName : "software",
           context.muxMode == MODE_SMART ? " (boundary GOPs only)" :
           (hwDecUsedSurface && hwIsSurfaceBased) ? " (zero copy)" : "");
}

int vcHwPrepareFrame(AVFrame *in, enum AVPixelFormat wantFmt, AVFrame **out){
    int ret;
    short isSurface = hwDecFmt != AV_PIX_FMT_NONE && in->format == hwDecFmt;

    _notePipeline(isSurface);

    if (isSurface && hwIsSurfaceBased){
        *out = in;
        return 0;
    }

    if (isSurface){
        //the encoder wants system memory, so bring the picture back
        if (!hwSwFrame){
            hwSwFrame = av_frame_alloc();
            if (!hwSwFrame)
                return AVERROR(ENOMEM);
        }
        av_frame_unref(hwSwFrame);
        //name the format: an unset destination leaves the call guessing, and
        //the guess is the pool's nv12 where the encoder may want yuv420p
        hwSwFrame->format = _downloadFormat(wantFmt);
        hwSwFrame->width = in->width;
        hwSwFrame->height = in->height;
        if ((ret = av_frame_get_buffer(hwSwFrame,0)) < 0)
            return ret;
        if ((ret = av_hwframe_transfer_data(hwSwFrame,in,0)) < 0)
            return ret;
        av_log(NULL, AV_LOG_VERBOSE,"hw download: want %s got %s %dx%d ls %d/%d/%d\n",
               av_get_pix_fmt_name(wantFmt),av_get_pix_fmt_name(hwSwFrame->format),
               hwSwFrame->width,hwSwFrame->height,
               hwSwFrame->linesize[0],hwSwFrame->linesize[1],hwSwFrame->linesize[2]);
        hwSwFrame->pts = in->pts;
        hwSwFrame->duration = in->duration;
        hwSwFrame->pict_type = in->pict_type;
        *out = hwSwFrame;
        return 0;
    }

    if (!hwIsSurfaceBased){
        *out = in;//nvenc and the software path take the frame as it is
        return 0;
    }

    if (!hwFrame){
        hwFrame = av_frame_alloc();
        if (!hwFrame)
            return AVERROR(ENOMEM);
    }
    av_frame_unref(hwFrame);
    if ((ret = av_hwframe_get_buffer(hwFrames,hwFrame,0)) < 0)
        return ret;
    if ((ret = av_hwframe_transfer_data(hwFrame,in,0)) < 0)
        return ret;
    hwFrame->pts = in->pts;
    hwFrame->duration = in->duration;
    *out = hwFrame;
    return 0;
}

void vcHwClose(void){
    av_frame_free(&hwSwFrame);
    _dropState();
    hwDecFmt = AV_PIX_FMT_NONE;
    hwInUse = 0;
    hwChosenMode = -1;
    hwChosenLowPower = 0;
    hwQuiet = 0;
    hwEncName[0] = 0;
    hwPipelineReported = 0;
    hwDecUsedSurface = 0;
    hwEncFailReported = 0;
}
