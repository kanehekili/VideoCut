/*
 * Stream collection, the output context, and the single funnel every written
 * packet passes through.
 */
#ifndef VCMUX_H
#define VCMUX_H
#include "vctypes.h"

/* the three mapped stream lookups */
struct StreamInfo* getAudioRef(void);
struct StreamInfo* getVideoRef(void);
struct StreamInfo* getStream(int stream_index);

/* open the input, collect streams, build the output context and write_header */
int _setupStreams(SourceContext *sctx);

/* the encoder used by the transcode path, opened per segment */
int _initEncoder(struct StreamInfo *info, AVFrame *frame);

/*
 * Writes one packet, computing its output pts/dts. Video takes one of two
 * regimes - the transcode accumulator or the copy offset from context.refTime -
 * and they cannot be mixed inside a segment.
 */
int write_packet(struct StreamInfo *info, AVPacket *pkt);

void updateRefTime(int64_t videoRef, struct StreamInfo *info);
void updateAudioRef(int64_t audioRef, struct StreamInfo *info);
void writeTranscoded(struct StreamInfo *info, AVPacket *enc_pkt, short update);

/* no-op hooks remux5 left in place for timebase experiments */
int64_t _preTransposeScale(int64_t dts, struct StreamInfo *info);
void _preTransposePacket(AVPacket *packet, struct StreamInfo *info);
void _postTransposePacket(AVPacket *packet, struct StreamInfo *info);

#endif
