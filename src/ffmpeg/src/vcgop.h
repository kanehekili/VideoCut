/*
 * Locating the GOP borders around a cut point.
 *
 * One scan serves every mode. remux5 had two sliding-window scans whose results
 * were only valid when the window happened to fill, and both failure shapes bit:
 * seekTailGOP left its oldest slot at zero whenever the lookback was clamped,
 * and its middle slot at zero when no keyframe followed the stop (a cut near
 * EOF). Read as timestamps, those zeros turned a smart cut into a silent full
 * re-encode twice over - the output still looked perfect.
 *
 * Hence the contract below: a keyframe field is a real timestamp or
 * AV_NOPTS_VALUE. Never 0 as a sentinel. Callers must test for AV_NOPTS_VALUE.
 */
#ifndef VCGOP_H
#define VCGOP_H
#include "vctypes.h"

/*
 * Everything the cut modes need to know about one point in the stream, in the
 * video stream's time base.
 *
 *     keyPrev        keyAt            ts          keyNext      keyAfter
 *        |             |---- GOP ------|------------|
 *                             floor <-- --> ceil
 *
 * keyAt opens the GOP that holds ts. keyPrev is the keyframe before it - the
 * decoder has to start there when the next GOP's leading pictures must be
 * decoded. keyNext opens the following GOP, keyAfter the one after that.
 *
 * floor/ceil are the two packets straddling ts: the head of a cut wants the
 * picture displayed at ts (floor), the tail wants the first one at or after it
 * (ceil). They are the same packet when ts lands exactly on a packet border.
 */
/* tagged so vccodec.h can forward declare it - the codec operations take one */
typedef struct VCGop {
    int64_t keyPrev;      /* AV_NOPTS_VALUE when the scan saw none           */
    int64_t keyAt;
    int64_t keyNext;
    int64_t keyAfter;
    int64_t floorDts;     /* last packet with dts <= ts                      */
    int64_t floorPts;
    int64_t ceilDts;      /* first packet with dts >= ts                     */
    int64_t ceilPts;
    int64_t lastDts;      /* last packet seen - ts lies past the end         */
    int64_t reorderLead;  /* max(pts-dts) over the scan; 0 without reordering*/
    int     keyCount;     /* keyframes seen, for diagnostics                 */
    short   ceilIsKey;    /* the ceil packet is itself a random access point  */
    short   hitEof;       /* the stream ended before ts was reached          */
} VCGop;

/*
 * Scans around ts and fills out. Returns -1 only when the seek itself fails;
 * a stream too short to answer everything still returns 0, with the fields it
 * could not determine left at AV_NOPTS_VALUE and hitEof set.
 * Leaves the demuxer positioned arbitrarily - seek before reading on.
 */
int vcGopLocate(struct StreamInfo *info, int64_t ts, VCGop *out);

int64_t ptsFromTime(double_t ts, AVRational time_base);

/* GOP borders around the stop point. borders->end carries the codec specific
 * tail rule (vc1 / h264-and-av1 outside TS / full GOP). */
int seekTailGOP(struct StreamInfo *info, int64_t ts, CutData *borders);

/* GOP borders around the start point. The fast cut may advance to the nearer
 * keyframe - that is what makes it inexact; the other modes always keep the
 * keyframe at or before the cut so the decoder has the whole leading GOP. */
int seekHeadGOP(struct StreamInfo *info, int64_t ts, CutData *borders);

/* dts of the first keyframe in the file, used as the seek correction. */
int64_t seekPrimaryOffset(struct StreamInfo *info);

#endif
