/*
 * The cut modes. Each one consumes GOP borders and writes through vcmux.
 *
 *   mux1      copies whole GOPs - fast, and inexact by up to a GOP because the
 *             cut snaps to the nearest keyframe
 *   transcode decodes and re-encodes everything in the span - frame exact, slow
 *   split     test only
 *   dump      lists packets, or packets and frames, without cutting
 *
 * The smart cut, which re-encodes only the first and last GOP to get the exact
 * frame at a non-keyframe cut point, lands in vcsmart alongside these.
 */
#ifndef VCMODE_H
#define VCMODE_H
#include "vctypes.h"

/* copy every packet between the GOP borders */
int mux1(CutData head, CutData tail);

/* decode and re-encode the whole span between two dts bounds. The frame window
 * is tested on frame pts against these dts values - a decoded AVFrame has no
 * dts of its own, and the dts ramp is uniform while pts jumps around it. */
int transcode(int64_t start, int64_t stop);

int split(int64_t start, int64_t stop);
int dumpDecodingData(void);

#endif
