/*
 * The smart cut: frame exact without re-encoding the whole scene.
 *
 * Only the GOP holding the cut-in and the GOP holding the stop are decoded and
 * encoded again; everything between them is copied. Its single purpose is
 * precision - the first output frame must be the frame at the cut point, even
 * when that is not a keyframe, which the fast cut cannot do because it snaps to
 * the nearest one. Being quicker than a full transcode is a side effect and
 * never evidence that it works.
 */
#ifndef VCSMART_H
#define VCSMART_H
#include "vctypes.h"

/*
 * Whether this source can be smart cut at all, decided before the output
 * streams are created: the output format has to be known and the annex-B
 * filter has to exist before avformat_write_header. Sets up that filter as a
 * side effect. Returns 0 when the caller should fall back to MODE_FAST.
 */
int vcSmartPrepare(struct StreamInfo *info);

/* Cut one segment. head/tail come from seekHeadGOP/seekTailGOP. */
int muxSmart(CutData head, CutData tail);

/* release the annex-B filter */
void vcSmartClose(void);

#endif
