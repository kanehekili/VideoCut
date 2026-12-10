#include "vctypes.h"

int64_t ptsFromTime(double_t ts,AVRational time_base){
    int64_t res = (int64_t)(ts*time_base.den/time_base.num);
    return res;
}

/*
 * Reach back far enough to see two keyframes before the cut. remux5 used 4
 * seconds for the head and 10 for the tail; broadcast GOPs run well under a
 * second, disc rips a few, so 12 covers both with room to spare. The cost is
 * one sequential read of that span.
 */
#define GOP_LOOKBACK_SECONDS 12.0

static void _gopReset(VCGop *g){
    g->keyPrev = g->keyAt = g->keyNext = g->keyAfter = AV_NOPTS_VALUE;
    g->floorDts = g->floorPts = AV_NOPTS_VALUE;
    g->ceilDts = g->ceilPts = AV_NOPTS_VALUE;
    g->lastDts = AV_NOPTS_VALUE;
    g->reorderLead = 0;
    g->keyCount = 0;
    g->ceilIsKey = 0;
    g->hitEof = 1;//cleared as soon as ts is reached
}

/*
 * Keyframes arrive in stream order, so they are pushed through the four slots:
 * before the cut only keyPrev/keyAt are kept moving, after it keyNext and
 * keyAfter fill once and stay.
 */
static void _gopPushKey(VCGop *g, int64_t ts, int64_t keyTs, short pastCut){
    g->keyCount++;
    if (!pastCut){
        g->keyPrev = g->keyAt;
        g->keyAt = keyTs;
        return;
    }
    if (g->keyNext == AV_NOPTS_VALUE)
        g->keyNext = keyTs;
    else if (g->keyAfter == AV_NOPTS_VALUE)
        g->keyAfter = keyTs;
}

int vcGopLocate(struct StreamInfo *info, int64_t ts, VCGop *out){
    AVRational tb = info->inStream->time_base;
    int64_t lookback = ptsFromTime(GOP_LOOKBACK_SECONDS,tb);
    int64_t from = ts > lookback ? ts-lookback : 0;
    int64_t prevDts = AV_NOPTS_VALUE;
    int64_t prevPts = AV_NOPTS_VALUE;
    short pastCut = 0;

    _gopReset(out);
    AVPacket *pkt = av_packet_alloc();
    if (!pkt)
        return -1;
    if (av_seek_frame(context.ifmt_ctx, info->srcIndex, from, AVSEEK_FLAG_BACKWARD) < 0){
        av_log(NULL, AV_LOG_ERROR,"Err: av_seek_frame failed.\n");
        av_packet_free(&pkt);
        return -1;
    }

    while (av_read_frame(context.ifmt_ctx, pkt) >= 0){
        if (pkt->stream_index != info->srcIndex){
            av_packet_unref(pkt);
            continue;
        }
        int64_t secureTs = pkt->dts==AV_NOPTS_VALUE?pkt->pts:pkt->dts;
        if (secureTs == AV_NOPTS_VALUE){
            av_packet_unref(pkt);
            continue;
        }
        out->lastDts = secureTs;
        if (pkt->pts != AV_NOPTS_VALUE && pkt->dts != AV_NOPTS_VALUE
                && pkt->pts-pkt->dts > out->reorderLead)
            out->reorderLead = pkt->pts-pkt->dts;

        short isKey = isRealIFrame(info,pkt);

        /* the cut point, both sides of it */
        if (!pastCut && secureTs >= ts){
            pastCut = 1;
            out->hitEof = 0;
            out->ceilDts = secureTs;
            out->ceilPts = pkt->pts;
            out->ceilIsKey = isKey;
            /* the picture displayed at ts: the previous packet, unless ts falls
             * exactly on a border - interlaced material marks field times */
            if (secureTs > ts && prevDts != AV_NOPTS_VALUE){
                out->floorDts = prevDts;
                out->floorPts = prevPts;
            } else {
                out->floorDts = secureTs;
                out->floorPts = pkt->pts;
            }
        }

        if (isKey)
            _gopPushKey(out,ts,secureTs,pastCut);

        prevDts = secureTs;
        prevPts = pkt->pts;
        av_packet_unref(pkt);

        /* two keyframes past the cut answer every caller: the head needs the
         * next two, the tail only the next one */
        if (out->keyAfter != AV_NOPTS_VALUE)
            break;
    }

    av_packet_unref(pkt);
    av_packet_free(&pkt);

    if (out->floorDts == AV_NOPTS_VALUE)
        out->floorDts = out->lastDts;//ts lies past the end of the stream
    if (out->ceilDts == AV_NOPTS_VALUE)
        out->ceilDts = out->lastDts;

    double_t offset = info->inStream->start_time!=AV_NOPTS_VALUE?info->inStream->start_time:0;
    av_log(NULL, AV_LOG_VERBOSE,
           "GOP @%ld (%.3f): prev=%ld at=%ld next=%ld after=%ld | floor=%ld ceil=%ld key=%d | keys=%d lead=%ld%s\n",
           ts, av_q2d(tb)*(ts-offset), out->keyPrev, out->keyAt, out->keyNext, out->keyAfter,
           out->floorDts, out->ceilDts, out->ceilIsKey, out->keyCount, out->reorderLead,
           out->hitEof?" EOF":"");
    return 0;
}

/*
 * The start border. gop[0]/gop[1] of remux5's scan are keyAt/keyNext here.
 */
int seekHeadGOP(struct StreamInfo *info, int64_t ts,CutData *borders) {
    VCGop g;
    if (vcGopLocate(info,ts,&g) < 0)
        return -1;

    int64_t start = g.keyAt;
    int64_t end = g.keyNext;
    /* only the fast cut may jump to the nearer keyframe - that is precisely
     * what makes it inexact. Everything else decodes from the keyframe at or
     * before the cut, so it has the whole leading GOP. */
    if (context.muxMode == MODE_FAST && start != AV_NOPTS_VALUE && end != AV_NOPTS_VALUE
            && llabs(ts-end) < llabs(ts-start)){
        start = end;
        end = g.keyAfter;
    }
    borders->start = start;
    borders->end = end;
    borders->dts = g.floorDts;
    borders->pts = g.floorPts;
    //the smart cut decodes from keyAt and junctions at keyNext
    borders->gopPrev = g.keyPrev;
    borders->gopStart = g.keyAt;
    borders->gopNext = g.keyNext;
    context.reorderLead = g.reorderLead;
    if (g.hitEof)
        av_log(NULL, AV_LOG_INFO,"HeadGOP: cut beyond the last packet, using %ld\n",g.lastDts);
    return g.keyCount<4;
}

/*
 * The stop border. remux5's window held keyPrev/keyAt/keyNext here, and its
 * nearness test chose whether the last copied GOP is the one holding ts or the
 * one before it.
 */
int seekTailGOP(struct StreamInfo *info, int64_t ts,CutData *borders) {
    VCGop g;
    if (vcGopLocate(info,ts,&g) < 0)
        return -1;

    /*
     * The GOP holding the stop frame is kept whole, so the frame the user asked
     * for is in the output - a fast cut may run past the mark, it must not fall
     * short of it. That is what remux5 produced on every real file measured
     * (20.312s and 20.48s and 4.32s against requests of 20, 20 and 4), though
     * by accident: its keyframe window often held only one entry, and the
     * nearness test then compared the stop against a zero sentinel, which
     * happened to select the later keyframe. Stated outright here instead.
     */
    borders->start = g.keyAt != AV_NOPTS_VALUE ? g.keyAt : g.keyPrev;
    borders->dts = g.ceilDts;
    borders->pts = g.ceilPts;
    //the smart cut re-encodes the tail from gopPrev, one GOP before the stop's
    //own, so the stop GOP's leading pictures keep their references
    borders->gopPrev = g.keyPrev;
    borders->gopStart = g.keyAt;
    borders->gopNext = g.keyNext;
    int64_t afterStop = g.keyNext != AV_NOPTS_VALUE ? g.keyNext : g.lastDts;

    /* where the tail ends is the codec's call - see vccodec.c */
    borders->end = vcOpsFor(info->in_codec_ctx->codec_id)->tailBorder(info,&g,afterStop);
    av_log(NULL, AV_LOG_VERBOSE,"tail border %ld (stop %ld, next key %ld)\n",
           borders->end,borders->dts,afterStop);
    if (g.hitEof)
        av_log(NULL, AV_LOG_INFO,"TailGOP: stop beyond the last packet, using %ld\n",g.lastDts);
    return 1;
}

//find offset correction: Take the first I Frame
int64_t seekPrimaryOffset(struct StreamInfo *info){
    int64_t first_dts = 0;
    AVPacket *pkt = av_packet_alloc();
    if(av_seek_frame(context.ifmt_ctx, info->srcIndex,0, AVSEEK_FLAG_BACKWARD) < 0){
        av_log(NULL, AV_LOG_ERROR,"Err: av_seek_frame failed.\n");
        av_packet_free(&pkt);
        return -1;
    }

    while (av_read_frame(context.ifmt_ctx, pkt)>=0) {
       if (pkt->stream_index != info->srcIndex){
            av_packet_unref(pkt);
            continue;
        }
        if (pkt->flags & AV_PKT_FLAG_KEY ){
            first_dts = pkt->dts;
            break;
        }
        av_packet_unref(pkt);
    }
    av_packet_unref(pkt);
    av_packet_free(&pkt);

    avcodec_flush_buffers(info->in_codec_ctx);

    return first_dts;
}
