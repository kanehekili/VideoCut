#include "vctypes.h"

/*
 * Three phases over one av_read_frame pass per segment, so audio and subtitles
 * keep the fast cut's handling untouched - re-seeking per phase would read them
 * out of order.
 *
 *  head.keyAt ... startDts ...... head.keyNext ... tail.keyPrev ... stopDts
 *  [------ ENCODE_HEAD -------][------ COPY ------][--- ENCODE_TAIL ---]
 *
 * Phases switch on dts, which is coded order - a packet-range question. Which
 * frames get written is decided on pts, display order, because a decoded
 * AVFrame has no dts of its own. The window bounds are the same dts values
 * transcode() is handed, so the smart cut lands on the frame -r lands on.
 */
#define PHASE_HEAD 0
#define PHASE_COPY 1
#define PHASE_TAIL 2

/*
 * The encoder counts frames in its own time base, so the source pts cannot ride
 * along on the frame. They are queued here and handed back to the packets in
 * order - safe because max_b_frames is 0, so one frame in means one packet out
 * with no reordering. Restoring the original value beats rescaling twice: at
 * 24000/1001 a frame is 3753.75 ticks and the round trip drifts.
 */
#define SMART_PTSQ 4096
static int64_t smartPtsQ[SMART_PTSQ];
static int smartQHead, smartQTail;

static void smartQReset(void){
    smartQHead = smartQTail = 0;
}

static void smartQPush(int64_t pts){
    int next = (smartQTail+1) % SMART_PTSQ;
    if (next == smartQHead){
        av_log(NULL, AV_LOG_ERROR,"Err: smart pts queue overflow\n");
        return;
    }
    smartPtsQ[smartQTail] = pts;
    smartQTail = next;
}

static int64_t smartQPop(void){
    if (smartQHead == smartQTail)
        return AV_NOPTS_VALUE;
    int64_t v = smartPtsQ[smartQHead];
    smartQHead = (smartQHead+1) % SMART_PTSQ;
    return v;
}

/*
 * The decoder hands frames over out of display order - measured seven frames
 * apart on an hevc recording whose has_b_frames claims three. The encoder is
 * fed in coded order then, and smartEmit drops every frame that arrives behind
 * the one it already wrote, because its dts would overtake its own pts: half
 * the frames of a smart cut were lost that way. Frames are held here and
 * released lowest pts first, which is also the order an I/P encode references.
 */
#define SMART_REORDER 16
static AVFrame *smartReorderBuf[SMART_REORDER];
static int smartReorderCount;

static void smartReorderReset(void){
    while (smartReorderCount > 0)
        av_frame_free(&smartReorderBuf[--smartReorderCount]);
}

//keeps a copy of the frame, the buffer sorted by pts
static int smartReorderPush(AVFrame *frame){
    AVFrame *copy = av_frame_clone(frame);
    if (!copy){
        av_log(NULL, AV_LOG_ERROR,"Err: smart reorder out of memory\n");
        return -1;
    }
    int i = smartReorderCount++;
    while (i > 0 && smartReorderBuf[i-1]->pts > copy->pts){
        smartReorderBuf[i] = smartReorderBuf[i-1];
        i--;
    }
    smartReorderBuf[i] = copy;
    return 0;
}

static AVFrame *smartReorderPop(void){
    if (smartReorderCount == 0)
        return NULL;
    AVFrame *held = smartReorderBuf[0];
    for (int i = 1; i < smartReorderCount; i++)
        smartReorderBuf[i-1] = smartReorderBuf[i];
    smartReorderCount--;
    return held;
}

/**************** eligibility ***********************/
//length prefixed, so copied packets need unwrapping before they can sit next to
//the encoder's annex-B output. avcC and hvcC both start with a version byte of 1.
static short _isAvccSource(struct StreamInfo *info){
    AVCodecParameters *p = info->inStream->codecpar;
    if (!vcOpsFor(p->codec_id)->annexbFilter)
        return 0;
    return p->extradata_size > 0 && p->extradata[0] == 1;
}

/*
 * Copied packets are length prefixed, the encoder emits annex-B - one stream
 * cannot be both. Everything is put into annex-B and the output stream then
 * declares the filter's own parameters, so its extradata agrees with the
 * packets. The muxer converts back where its container wants it, exactly as it
 * does for any plain encode.
 */
static int _initAnnexbBsf(struct StreamInfo *info){
    const char *name = vcOpsFor(info->inStream->codecpar->codec_id)->annexbFilter;
    const AVBitStreamFilter *filter = name ? av_bsf_get_by_name(name) : NULL;
    int ret;

    if (!filter){
        av_log(NULL, AV_LOG_INFO,"Smart cut: no %s filter available\n",name?name:"annexb");
        return -1;
    }
    if ((ret = av_bsf_alloc(filter,&context.annexbBsf)) < 0)
        return -1;
    if ((ret = avcodec_parameters_copy(context.annexbBsf->par_in,info->inStream->codecpar)) < 0){
        av_bsf_free(&context.annexbBsf);
        return -1;
    }
    context.annexbBsf->time_base_in = info->inStream->time_base;
    if ((ret = av_bsf_init(context.annexbBsf)) < 0){
        av_log(NULL, AV_LOG_INFO,"Smart cut: %s init failed: %s\n",name,av_err2str(ret));
        av_bsf_free(&context.annexbBsf);
        return -1;
    }
    av_log(NULL, AV_LOG_INFO,"Smart cut: %s on the copied packets\n",name);
    return 1;
}

int vcSmartPrepare(struct StreamInfo *info){
    AVCodecParameters *inParm = info->inStream->codecpar;
    enum AVCodecID id = inParm->codec_id;
    const VCCodecOps *ops = vcOpsFor(id);
    const char *why = NULL;

    /*
     * A smart cut rebuilds the first and last GOP in the SOURCE's codec,
     * because those frames are spliced next to copied ones - so it needs a
     * software encoder for that exact codec and cannot substitute another.
     * vc1, wmv3 and vp6 have decoders but no encoder of any kind in ffmpeg,
     * which rules them out for good. -r is unaffected: it re-encodes
     * everything and is free to change codec, which is how a vc1 rip still
     * cuts frame exact.
     *
     * None of this has anything to do with -a. That picks whether -r's encoder
     * runs on the graphics card; the smart cut always encodes in software.
     */
    if (!ops->smartCapable)
        why = "the smart cut cannot rebuild its GOPs cleanly for this codec - "
              "use -r for a frame exact cut, it may change the codec";
    else if (!avcodec_find_encoder(id))
        why = "ffmpeg has no encoder for it, so the GOPs at the cut cannot be "
              "rebuilt - use -r for a frame exact cut, it may change the codec";
    else if (!avformat_query_codec(context.ofmt_ctx->oformat, id, FF_COMPLIANCE_NORMAL))
        why = "the output container will not take this codec";
    else if (vcSmartFrameRate(info).num <= 0)
        why = "no frame rate - the encoder needs one for its time base";

    if (!why){
        /*
         * The decisive check, and the only one that generalises: open the
         * encoder with the real configuration. A codec listed as available
         * proves nothing - mpeg2 rejects a 1/90000 time base, the vpx encoders
         * refuse 4:2:2 input. Whatever fails here falls back to the fast cut
         * rather than producing a broken or empty file.
         */
        AVFrame *probe = av_frame_alloc();
        int ok = probe && vcSmartOpenEncoder(info,probe) >= 0;
        if (ok)
            avcodec_free_context(&info->out_codec_ctx);
        av_frame_free(&probe);
        if (!ok)
            why = "the encoder refused this configuration";
    }

    if (!why && _isAvccSource(info) && _initAnnexbBsf(info) < 0)
        why = "the annexb filter could not be set up";

    if (why){
        av_log(NULL, AV_LOG_INFO,"Smart cut unavailable for %s (%s) - using fast cut\n",
               avcodec_get_name(id),why);
        return 0;
    }
    av_log(NULL, AV_LOG_INFO,"Smart cut enabled for %s\n",avcodec_get_name(id));
    return 1;
}

void vcSmartClose(void){
    av_bsf_free(&context.annexbBsf);
}

/**************** writing ***********************/
/*
 * The encoder's own timestamps count frames in its time base - swap in the
 * source pts this packet was made from, then put the coded-order lead back on
 * as the dts so the packet splices onto the copied ones.
 *
 * The encoded frames are I/P only, so any dts works as long as it stays
 * monotonic and no later than its own pts. The full lead is what a reordered
 * source needs at the head; at the tail it would land behind the copied run,
 * which the muxer rejects outright ("non monotonically increasing dts").
 */
static void smartEmit(struct StreamInfo *info,AVPacket *enc_pkt,int *fcnt){
    int64_t srcPts = smartQPop();
    if (srcPts != AV_NOPTS_VALUE)
        enc_pkt->pts = srcPts;
    else if (enc_pkt->pts == AV_NOPTS_VALUE)
        enc_pkt->pts = enc_pkt->dts;

    int64_t want = enc_pkt->pts - context.reorderLead;
    if (context.smartLastDts != AV_NOPTS_VALUE && want <= context.smartLastDts)
        want = context.smartLastDts+1;
    if (want > enc_pkt->pts){
        av_log(NULL, AV_LOG_VERBOSE,"Smart: drop frame behind the splice, pts %ld\n",enc_pkt->pts);
        av_packet_unref(enc_pkt);
        return;
    }
    enc_pkt->dts = want;
    context.smartLastDts = want;
    if (*fcnt == 0)
        updateRefTime(enc_pkt->dts, info);
    (*fcnt)++;
    write_packet(info, enc_pkt);//unrefs
}

static void smartDrainEncoder(struct StreamInfo *info,int *fcnt){
    AVPacket *enc_pkt = av_packet_alloc();
    if (!enc_pkt)
        return;
    while (avcodec_receive_packet(info->out_codec_ctx,enc_pkt)>=0){
        enc_pkt->stream_index=info->inStream->index;//compatibility
        smartEmit(info,enc_pkt,fcnt);
    }
    av_packet_free(&enc_pkt);
}

static int smartEncodeFrame(struct StreamInfo *info,AVFrame *frame,int *fcnt){
    int ret;
    if ((ret = av_frame_make_writable(frame)) < 0){
        av_log(NULL, AV_LOG_ERROR,"Err: frame not writable\n");
        return ret;
    }
    frame->pict_type = AV_PICTURE_TYPE_NONE;//let the encoder choose, I first
    //queue the real pts, hand the encoder a plain frame number in its own base
    smartQPush(frame->pts);
    frame->pts = context.smartEncIndex++;
    ret = avcodec_send_frame(info->out_codec_ctx,frame);
    av_frame_remove_side_data(frame, AV_FRAME_DATA_A53_CC);//no duplicated CC
    if (ret < 0){
        av_log(NULL, AV_LOG_ERROR,"Err: smart encode send: %s\n",av_err2str(ret));
        return ret;
    }
    smartDrainEncoder(info,fcnt);
    return 0;
}

//hands held frames to the encoder, lowest pts first
static int smartReorderRelease(struct StreamInfo *info,int *fcnt,int64_t *lastPts,int count){
    int ret = 0;
    while (smartReorderCount > 0 && count-- > 0){
        AVFrame *held = smartReorderPop();
        int64_t pts = held->pts;//smartEncodeFrame puts its own index in its place
        ret = smartEncodeFrame(info,held,fcnt);
        if (ret == 0 && pts > *lastPts)
            *lastPts = pts;
        av_frame_free(&held);
        if (ret < 0)
            break;
    }
    return ret;
}

//everything still held, in display order
static int smartReorderFlush(struct StreamInfo *info,int *fcnt,int64_t *lastPts){
    return smartReorderRelease(info,fcnt,lastPts,SMART_REORDER);
}

//encode in display order: a frame waits until the buffer is full
static int smartEncodeOrdered(struct StreamInfo *info,AVFrame *frame,int *fcnt,int64_t *lastPts){
    if (smartReorderPush(frame) < 0)
        return -1;
    if (smartReorderCount < SMART_REORDER)
        return 0;
    return smartReorderRelease(info,fcnt,lastPts,1);
}

//one written video packet of the copied run, with the bookkeeping the splice needs
static void smartCopyOne(struct StreamInfo *info,AVPacket *pkt,int *fcnt,int64_t *lastPts){
    if (pkt->pts != AV_NOPTS_VALUE && pkt->pts > *lastPts)
        *lastPts = pkt->pts;
    if (*fcnt == 0)
        updateRefTime(pkt->dts,info);
    (*fcnt)++;
    context.smartLastDts = pkt->dts;
    write_packet(info,pkt);//unrefs
}

/*
 * With a length prefixed source the packet goes through the annexb filter
 * first, which may hand back more than one - the first of a run carries the
 * parameter sets it unpacked from the extradata.
 */
static void smartCopyVideo(struct StreamInfo *info,AVPacket *pkt,int *fcnt,int64_t *lastPts){
    if (!context.annexbBsf){
        smartCopyOne(info,pkt,fcnt,lastPts);
        return;
    }
    int ret = av_bsf_send_packet(context.annexbBsf,pkt);//takes the reference
    if (ret < 0){
        av_log(NULL, AV_LOG_ERROR,"Err: annexb filter rejected a packet: %s\n",av_err2str(ret));
        av_packet_unref(pkt);
        return;
    }
    AVPacket *out = av_packet_alloc();
    if (!out)
        return;
    while (av_bsf_receive_packet(context.annexbBsf,out) == 0)
        smartCopyOne(info,out,fcnt,lastPts);
    av_packet_free(&out);
}

/*
 * Drain the decoder, encode whatever falls inside the window, then flush and
 * drop the encoder. Must run before the first copied packet of the next phase,
 * or this phase's tail would be written after it.
 */
static void smartClosePhase(struct StreamInfo *info,AVFrame *frame,int *fcnt,
                            int64_t fromPts,int64_t toPts,int64_t *lastPts){
    if (avcodec_send_packet(info->in_codec_ctx, NULL) >= 0){
        while (avcodec_receive_frame(info->in_codec_ctx,frame) == 0){
            if (frame->flags & AV_FRAME_FLAG_DISCARD)
                continue;
            int64_t pts = frame->pts != AV_NOPTS_VALUE ? frame->pts : frame->best_effort_timestamp;
            if (pts == AV_NOPTS_VALUE || pts < fromPts || pts > toPts)
                continue;
            frame->pts = pts;
            smartEncodeOrdered(info,frame,fcnt,lastPts);
        }
    }
    smartReorderFlush(info,fcnt,lastPts);//nothing may outlive the encoder
    if (info->out_codec_ctx){
        if (avcodec_send_frame(info->out_codec_ctx, NULL) >= 0)
            smartDrainEncoder(info,fcnt);
        avcodec_free_context(&info->out_codec_ctx);
    }
    avcodec_flush_buffers(info->in_codec_ctx);
}

/**************** the cut ***********************/
int muxSmart(CutData head,CutData tail){
    struct StreamInfo *streamInfo;
    struct StreamInfo *audioref = getAudioRef();
    struct StreamInfo *videoStream = getVideoRef();
    int phase = PHASE_HEAD;
    int fcnt = 0;
    int res = 1;
    int64_t lastPts = AV_NOPTS_VALUE;
    //the very bounds transcode() is handed, so smart lands on the frame -r does
    int64_t startDts = head.dts;
    int64_t stopDts = tail.dts;
    context.audioRef = 0;
    context.smartLastDts = AV_NOPTS_VALUE;

    AVFrame *frame = av_frame_alloc();
    AVPacket *pkt = av_packet_alloc();
    if (!frame || !pkt){
        av_frame_free(&frame);
        av_packet_free(&pkt);
        return -1;
    }
    smartQReset();
    smartReorderReset();//statics outlive a segment, the next one starts empty
    if (vcSmartOpenEncoder(videoStream,frame) < 0){
        av_frame_free(&frame);
        av_packet_free(&pkt);
        return -1;
    }

    /*
     * The tail is re-encoded from the GOP before the stop's own, so the stop
     * GOP's leading pictures keep their references and the copied run cannot
     * overshoot the stop by up to the reorder lead. If that keyframe is missing
     * or lands at/before the head's junction - a cut shorter than three GOPs -
     * there is no copied middle to protect: re-encode the span and say so.
     */
    int64_t tailFrom = tail.gopPrev;
    if (tailFrom == AV_NOPTS_VALUE || (head.gopNext != AV_NOPTS_VALUE && tailFrom <= head.gopNext)){
        tailFrom = head.gopNext;
        av_log(NULL, AV_LOG_INFO,"Smart cut: span under three GOPs - re-encoding all of it\n");
    }

    int64_t audioTail = audioref->inStream ?
        av_rescale_q(stopDts,videoStream->inStream->time_base,audioref->inStream->time_base) : 0;
    short audioAtEnd = audioTail==0;
    short videoAtEnd = 0;
    short spliceWarned = 0;
    av_log(NULL, AV_LOG_VERBOSE,
           ">>> Smart: head gop %ld start %ld junction %ld | tail from %ld stop %ld | lead %ld\n",
           head.gopStart,startDts,head.gopNext,tailFrom,stopDts,context.reorderLead);

    while (av_read_frame(context.ifmt_ctx, pkt)>=0) {
        streamInfo = getStream(pkt->stream_index);
        if (!streamInfo){
            av_packet_unref(pkt);
            continue;
        }
        int isVideo = streamInfo->type==TYPE_VIDEO;
        int isAudio = streamInfo->type==TYPE_AUDIO;

        if (isVideo){
            int64_t secureTS = pkt->dts==AV_NOPTS_VALUE?pkt->pts:pkt->dts;
            if (secureTS == AV_NOPTS_VALUE || secureTS < head.gopStart){
                av_packet_unref(pkt);
                continue;
            }

            /*
             * HEAD -> COPY at the junction keyframe, but only where the copied
             * run may actually begin. hevc's CRA is a random access point that
             * does not reset the picture order count, so splicing there leaves
             * the copied pictures referencing POCs the new head never produced.
             * Where that happens the head simply keeps encoding until a
             * spliceable keyframe turns up - and if none does before the tail,
             * the whole span ends up re-encoded, which is correct if slower.
             */
            if (phase == PHASE_HEAD && head.gopNext != AV_NOPTS_VALUE && secureTS >= head.gopNext){
                if (vcIsSpliceable(videoStream,pkt)){
                    smartClosePhase(videoStream,frame,&fcnt,startDts,INT64_MAX,&lastPts);
                    phase = PHASE_COPY;
                    av_log(NULL, AV_LOG_VERBOSE,"Smart: head done at %ld, last pts %ld\n",secureTS,lastPts);
                } else if (!spliceWarned && (pkt->flags & AV_PKT_FLAG_KEY)){
                    spliceWarned = 1;
                    av_log(NULL, AV_LOG_INFO,"Smart cut: keyframe at %ld cannot start a copy "
                           "(no POC reset) - re-encoding further\n",secureTS);
                }
            }
            //COPY -> TAIL one GOP before the stop's own
            if (phase == PHASE_COPY && tailFrom != AV_NOPTS_VALUE && secureTS >= tailFrom){
                smartQReset();
                if (vcSmartOpenEncoder(videoStream,frame) < 0){
                    res = -1;
                    break;
                }
                phase = PHASE_TAIL;
                av_log(NULL, AV_LOG_VERBOSE,"Smart: tail starts at %ld, after pts %ld\n",secureTS,lastPts);
            }

            if (phase == PHASE_COPY){
                smartCopyVideo(streamInfo,pkt,&fcnt,&lastPts);
                continue;
            }

            //HEAD or TAIL: decode, then encode what lies inside the window.
            //A head that never meets a spliceable keyframe still ends at the
            //stop - re-encoding the span is the fallback, not the whole file
            int64_t from = phase==PHASE_HEAD ? startDts : lastPts+1;
            int64_t to = stopDts;
            if (avcodec_send_packet(videoStream->in_codec_ctx,pkt) >= 0){
                while (avcodec_receive_frame(videoStream->in_codec_ctx,frame) == 0){
                    if (frame->flags & AV_FRAME_FLAG_DISCARD)
                        continue;
                    int64_t fpts = frame->pts != AV_NOPTS_VALUE ? frame->pts : frame->best_effort_timestamp;
                    if (fpts == AV_NOPTS_VALUE || fpts < from || fpts > to)
                        continue;
                    frame->pts = fpts;
                    smartEncodeOrdered(videoStream,frame,&fcnt,&lastPts);
                }
            }
            //the phase is finished once the stop frame has been coded past
            if (phase != PHASE_COPY && secureTS > stopDts){
                if (audioAtEnd){
                    av_packet_unref(pkt);
                    break;
                }
                videoAtEnd = 1;
            }
            av_packet_unref(pkt);
            continue;
        }

        //audio and subtitles: the fast cut's handling, against the exact borders
        int64_t refTime = av_rescale_q(context.audio_sync_dts,audioref->inStream->time_base,streamInfo->inStream->time_base);
        if (pkt->dts < refTime){
            av_log(NULL,AV_LOG_VERBOSE,"Skip head A/S packet %ld [*]\n",pkt->dts);
            av_packet_unref(pkt);
            continue;
        }
        if (pkt->dts >= audioTail){
            if (videoAtEnd){
                av_log(NULL,AV_LOG_VERBOSE,"Stop audio packet %ld [*]\n",pkt->dts);
                av_packet_unref(pkt);
                break;
            }
            av_log(NULL,AV_LOG_VERBOSE,"Skip tail packet %ld [*]\n",pkt->dts);
            av_packet_unref(pkt);
            audioAtEnd = 1;
            continue;
        }
        if (isAudio)
            updateAudioRef(pkt->dts,streamInfo);
        write_packet(streamInfo,pkt);
    }

    //whatever is still inside the encoder belongs to the phase that was running
    if (phase == PHASE_TAIL)
        smartClosePhase(videoStream,frame,&fcnt,lastPts+1,stopDts,&lastPts);
    else if (videoStream->out_codec_ctx)
        smartClosePhase(videoStream,frame,&fcnt,startDts,stopDts,&lastPts);

    av_packet_unref(pkt);
    av_packet_free(&pkt);
    av_frame_free(&frame);
    smartQReset();
    smartReorderReset();
    av_log(NULL, AV_LOG_INFO,"Smart cut wrote %d video packets, last pts %ld\n",fcnt,lastPts);
    return res;
}
