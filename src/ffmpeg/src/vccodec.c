#include "vctypes.h"

/**************** bitstream probes ***********************/
//SPS Example: https://gist.github.com/annidy/3f0f1d790f01b9bd8acccc2e8381e6e3
static inline int vc1Check(const uint8_t * const data){
	if (data[0]==0x00 && data[1]==0x00 && data[2]==0x01){
		if (data[3]==0x0F || data[3]==0x0E) //sequence or entry-point header: always a random access point
			return 1;
		if (data[3]==0x0D) //bare frame start code: I-frame check
			return data[4]==0xC0;
	}
	return data[4]==0xC0; //legacy fallback for packets without start code alignment
}

/**************** random access ***********************/
static int _keyByFlag(struct StreamInfo *info, const AVPacket *pkt){
	return (pkt->flags & AV_PKT_FLAG_KEY) != 0;
}

//vc1 sets the flag on pictures that are not random access points, so the
//bitstream decides. mkv lacing leaves keyframes without a pts, which rules out
//the pts based test used for h264.
static int _keyVC1(struct StreamInfo *info, const AVPacket *pkt){
	if (!(pkt->flags & AV_PKT_FLAG_KEY))
		return 0;
	if (pkt->data && pkt->size >= 5)
		return vc1Check(pkt->data);
	return 1;
}

/**************** leading pictures ***********************/
static int _noLeading(struct StreamInfo *info, const AVPacket *pkt, int64_t headKeyPts){
	return 0;
}

//B frames right after a cut-in keyframe reference frames outside the segment
//(open GOP) and decode as garbage.
static int _leadingVC1(struct StreamInfo *info, const AVPacket *pkt, int64_t headKeyPts){
	if (pkt->data && pkt->size >= 5 && pkt->data[0]==0x00 && pkt->data[1]==0x00
			&& pkt->data[2]==0x01 && pkt->data[3]==0x0D)
		return (pkt->data[4] & 0xC0) == 0x80; //PTYPE '10' = B frame
	return 0;
}

//broadcast h264 has no IDR frames, so the pts tells which pictures display
//before the head keyframe. AVCHD carries four of them per keyframe.
static int _leadingH264(struct StreamInfo *info, const AVPacket *pkt, int64_t headKeyPts){
	if (!info->isTransportStream)
		return 0;
	if (pkt->pts == AV_NOPTS_VALUE || headKeyPts == AV_NOPTS_VALUE)
		return 0;
	return pkt->pts < headKeyPts;
}

/**************** splice points ***********************/
/*
 * hevc: only an IDR may start the copied run. A CRA is a perfectly good random
 * access point but leaves the picture order count running, so the copied
 * pictures reference POCs the freshly encoded head never produced - the decoder
 * then reports "Error constructing the frame RPS" / "Could not find ref with
 * POC n". Measured: 6 such errors on a CRA junction where source, fast and
 * exact all decode clean.
 *
 * IDR_W_RADL is 19, IDR_N_LP 20, CRA 21, and an IRAP is anything from 16 to 23.
 */
//1 spliceable, 0 not, -1 not an IRAP - keep walking
static int _hevcSplicePoint(int type){
	if (type == 19 || type == 20)
		return 1;
	if (type >= 16 && type <= 23)
		return 0;
	return -1;
}

/*
 * h264 follows the same rule for the same reason: only an IDR clears the
 * reference lists and resets the picture order count, so only an IDR may start
 * the copied run. A broadcast transport stream has I pictures but not one IDR
 * among them - checked on two DVB rips, every slice is type 1 and the only SEI
 * payloads are buffering_period and pic_timing, so there is no recovery point
 * either. The packet flag still calls those I pictures keyframes, and splicing
 * on one left the copied run referencing pictures the new head never produced
 * ("co located POCs unavailable"), silently dropping part of the segment: half
 * the cut points tried lost up to 123 frames of 300. Finding no splice point
 * re-encodes the span instead, which is slower and correct.
 *
 * A non-IDR slice is 1, an IDR 5, and the data partitions 2 to 4 carry one too.
 */
static int _h264SplicePoint(int type){
	if (type == 5)
		return 1;
	if (type >= 1 && type <= 4)
		return 0;
	return -1;
}

/* the NAL type decoded from a NAL header, then classified per codec. hevc's
 * header is two bytes, but the type sits in the first one for both. */
typedef int (*VCNalClass)(const uint8_t *nal);

static int _nalHEVC(const uint8_t *nal){ return _hevcSplicePoint((nal[0] >> 1) & 0x3f); }
static int _nalH264(const uint8_t *nal){ return _h264SplicePoint(nal[0] & 0x1f); }

static int _spliceableAnnexb(const AVPacket *pkt, VCNalClass cls){
	for (int i = 0; i + 3 < pkt->size; i++){
		if (pkt->data[i]==0x00 && pkt->data[i+1]==0x00 && pkt->data[i+2]==0x01){
			int res = cls(pkt->data+i+3);
			if (res >= 0)
				return res;
		}
	}
	return 0;
}

//-1 when the chain does not parse - the data is not length prefixed after all
static int _spliceablePrefixed(const AVPacket *pkt, int lenSize, VCNalClass cls){
	int64_t i = 0;
	while (i + lenSize < pkt->size){
		int64_t len = 0;
		for (int b = 0; b < lenSize; b++)
			len = (len << 8) | pkt->data[i+b];
		if (len <= 0 || i + lenSize + len > pkt->size)
			return -1;
		int res = cls(pkt->data+i+lenSize);
		if (res >= 0)
			return res;
		i += lenSize + len;
	}
	return -1;
}

/*
 * The slice is never the packet's first NAL: AUD, VPS, SPS, PPS and SEI sit in
 * front of it. Reading only the first one called every IDR of an mp4 recording
 * a CRA, so the head never found a splice point and re-encoded to the end of
 * the file. Both layouts are walked to the first slice instead - the length
 * prefixed form by its prefixes, annex-B by its start codes. lenAt is the
 * extradata byte whose low two bits hold the length size: 4 in avcC, 21 in hvcC.
 */
static int _spliceableNal(struct StreamInfo *info, const AVPacket *pkt,
                          int lenAt, VCNalClass cls){
	AVCodecParameters *parm = info->inStream->codecpar;
	if (!(pkt->flags & AV_PKT_FLAG_KEY) || !pkt->data || pkt->size < 6)
		return 0;
	if (parm->extradata_size > lenAt && parm->extradata[0] == 1){
		int res = _spliceablePrefixed(pkt,(parm->extradata[lenAt] & 3) + 1,cls);
		if (res >= 0)
			return res;
	}
	return _spliceableAnnexb(pkt,cls);
}

static int _spliceableHEVC(struct StreamInfo *info, const AVPacket *pkt){
	return _spliceableNal(info,pkt,21,_nalHEVC);
}

static int _spliceableH264(struct StreamInfo *info, const AVPacket *pkt){
	return _spliceableNal(info,pkt,4,_nalH264);
}

int vcIsSpliceable(struct StreamInfo *info, const AVPacket *pkt){
	const VCCodecOps *ops = vcOpsFor(info->in_codec_ctx->codec_id);
	if (ops->isSpliceable)
		return ops->isSpliceable(info,pkt);
	return ops->isRandomAccess(info,pkt);
}

/**************** tail border ***********************/
/*
 * Where the last copied packet of a cut sits. afterStop is the keyframe past
 * the stop, so returning it keeps the GOP holding the stop frame whole.
 */
static int64_t _tailDefault(struct StreamInfo *info, const struct VCGop *g, int64_t afterStop){
	//mpeg2, vp8/9, theora, mpeg4: end on the stop packet inside a transport
	//stream, keep the whole GOP in anything else
	return info->isTransportStream ? g->ceilDts : afterStop;
}

//h264 and av1 are the other way round: the GOP is kept inside a transport
//stream, and cut at the stop packet in mp4 or mkv
static int64_t _tailH264(struct StreamInfo *info, const struct VCGop *g, int64_t afterStop){
	return info->isTransportStream ? afterStop : g->ceilDts;
}

/*
 * vc1 omits the trailing reference I: no frame of the next scene is shown, but
 * the last B frames lose their forward anchor and may decode degraded. A
 * keyframe sitting exactly at the stop displays after it, so it is never part
 * of the tail.
 */
static int64_t _tailVC1(struct StreamInfo *info, const struct VCGop *g, int64_t afterStop){
	return g->ceilIsKey ? g->ceilDts-1 : g->ceilDts;
}

/**************** muxer choice ***********************/
static const AVOutputFormat* _muxerByName(struct StreamInfo *info, char *outFile){
	return av_guess_format(NULL,outFile,NULL);
}

//mpeg1/2 belongs in a program stream. When the extension would give a muxer
//that defaults to mpeg1 video, the dvd muxer is taken instead - it is the PS
//variant that writes mpeg2.
static const AVOutputFormat* _muxerMpeg(struct StreamInfo *info, char *outFile){
	const AVOutputFormat *ofmt = av_guess_format(NULL,outFile,NULL);
	if (ofmt && ofmt->video_codec == AV_CODEC_ID_MPEG1VIDEO){
		av_log(NULL, AV_LOG_INFO,"MPEG2 set to PS-stream\n");
		return av_guess_format("dvd", NULL, NULL);
	}
	return ofmt;
}

//vp8/vp9 re-encoded land in webm, which is usually vp9 even when vp8 was asked
static const AVOutputFormat* _muxerVpx(struct StreamInfo *info, char *outFile){
	if (context.muxMode == MODE_TRANSCODE)
		return av_guess_format("webm", NULL, NULL);
	return av_guess_format(NULL,outFile,NULL);
}

/**************** encoder tuning ***********************/
static void _tuneNone(AVCodecContext *enc, struct StreamInfo *src){
}

/*
 * crf has little impact on avc to avc, but raises the bitrate from mp2 to mp4.
 * qmin/qmax spend more bits for the same quality the tighter they are - lower
 * means more bitrate. Kept as remux5 had them.
 */
static void _tuneH264(AVCodecContext *enc, struct StreamInfo *src){
#ifdef AVCODECCONTEXT_TICKSPERFRAME
	enc->ticks_per_frame = src->in_codec_ctx->ticks_per_frame;//should be 2
#endif
	av_opt_set(enc->priv_data, "crf","18",0);
	av_opt_set(enc->priv_data, "profile", "main", 0);//more devices
	av_opt_set(enc->priv_data, "preset", "medium", 0);
	if (src->in_codec_ctx->codec_id != AV_CODEC_ID_VC1){
		enc->qmin = 12;
		enc->qmax = 18;
	} else {
		//the vc1 decoder is broken on rate control, so the buffer is pinned
		enc->rc_buffer_size = (int)(enc->rc_max_rate);
		enc->qmin = 20;
		enc->qmax = 23;
	}
}

#ifndef AV_LEVEL_UNKNOWN
#define AV_LEVEL_UNKNOWN FF_LEVEL_UNKNOWN
#endif

/*
 * The level an av1 source reports is a seq_level_idx - 8 for level 4.0 - while
 * libsvtav1 counts levels its own way and reads that 8 as "0.8", then refuses
 * to open at all. No cut needs a fixed level: the encoder picks one that fits.
 */
static void _tuneAV1(AVCodecContext *enc, struct StreamInfo *src){
	enc->level = AV_LEVEL_UNKNOWN;
}

static void _tuneMpeg2(AVCodecContext *enc, struct StreamInfo *src){
	enc->bit_rate = context.ifmt_ctx->bit_rate;
#ifdef AVCODECCONTEXT_TICKSPERFRAME
	enc->ticks_per_frame = 2;
#endif
}

/**************** the table ***********************/
/*
 * smartCapable is 0 exactly where ffmpeg has no encoder, checked with
 * "ffmpeg -encoders": vc1, wmv3 and vp6 can be decoded but never written, so
 * they can only ever be copied. Everything else on the list that
 * FormatMapGenerator names has one - mpeg1video, mpeg2video, mpeg4, h263,
 * libx264, libx265, libtheora, libvpx, libvpx-vp9, libaom-av1, wmv1, wmv2.
 *
 * A row states intent; whether this machine's encoder really accepts the
 * configuration is still decided by opening it.
 */
static const VCCodecOps OPS[] = {
    { .id=AV_CODEC_ID_H264,       .annexbFilter="h264_mp4toannexb",
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_leadingH264,
      .tailBorder=_tailH264,   .isSpliceable=_spliceableH264,
      .smartCapable=1, .tuneEncoder=_tuneH264 },

    /*
     * No smart cut for hevc. The re-encoded GOPs are visibly broken wherever
     * they meet the copied run, at every quality setting measured: crf 20, 23
     * and 26 all jitter, ABR at the source bitrate is worse still. A smart cut
     * falls back to the fast cut, -r gives a frame exact one. isSpliceable is
     * kept: it is correct, and tells the next attempt what the rule was.
     */
    { .id=AV_CODEC_ID_HEVC,       .annexbFilter="hevc_mp4toannexb",
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .isSpliceable=_spliceableHEVC,
      .smartCapable=0, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_AV1,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailH264,   .smartCapable=1, .preferredEncoder="libsvtav1",
      .tuneEncoder=_tuneAV1 },

    /* no encoder exists - copy only, and its keyframes need the bitstream */
    { .id=AV_CODEC_ID_VC1,        .fmtFlags=AVFMT_NOTIMESTAMPS,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyVC1,    .isLeadingPicture=_leadingVC1,
      .tailBorder=_tailVC1,    .smartCapable=0, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_MPEG2VIDEO,
      .pickMuxer=_muxerMpeg,   .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneMpeg2 },

    { .id=AV_CODEC_ID_MPEG1VIDEO,
      .pickMuxer=_muxerMpeg,   .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_MPEG4,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_VP8,
      .pickMuxer=_muxerVpx,    .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_VP9,
      .pickMuxer=_muxerVpx,    .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_THEORA,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_H263,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_WMV1,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_WMV2,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone },

    /* decode only, like vc1 */
    { .id=AV_CODEC_ID_WMV3,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=0, .tuneEncoder=_tuneNone },

    { .id=AV_CODEC_ID_VP6,
      .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
      .tailBorder=_tailDefault, .smartCapable=0, .tuneEncoder=_tuneNone },
};

/* anything not listed: packet flag, no leading pictures, whole GOP, guessed
 * muxer, and a re-encode is attempted because an encoder may well exist */
static const VCCodecOps DEFAULT_OPS = {
    .id=AV_CODEC_ID_NONE,
    .pickMuxer=_muxerByName, .isRandomAccess=_keyByFlag, .isLeadingPicture=_noLeading,
    .tailBorder=_tailDefault, .smartCapable=1, .tuneEncoder=_tuneNone
};

const VCCodecOps* vcOpsFor(enum AVCodecID id){
	for (unsigned i = 0; i < sizeof(OPS)/sizeof(OPS[0]); i++){
		if (OPS[i].id == id)
			return &OPS[i];
	}
	return &DEFAULT_OPS;
}

/**************** the smart cut's encoder ***********************/
AVRational vcSmartFrameRate(struct StreamInfo *info){
	AVRational fr = info->in_codec_ctx->framerate;
	if (fr.num <= 0 || fr.den <= 0)
		fr = info->inStream->avg_frame_rate;
	if (fr.num <= 0 || fr.den <= 0)
		fr = info->inStream->r_frame_rate;
	return fr;
}

/*
 * The pixel format the encoder will take. Keeping the decoder's avoids a
 * conversion, but not every encoder accepts every format - theora and the vpx
 * encoders are 4:2:0 only, while a source may well be 4:2:2.
 */
static enum AVPixelFormat _smartPixFmt(const AVCodec *encoder, AVCodecContext *dec_ctx){
	const enum AVPixelFormat *fmts = NULL;
#ifdef AVCODECCONTEXT_PIXFMTS
	fmts = encoder->pix_fmts;
#else
	if (avcodec_get_supported_config(NULL, encoder, AV_CODEC_CONFIG_PIX_FORMAT,
	                                 0, (const void**)&fmts, NULL) < 0)
		fmts = NULL;
#endif
	if (!fmts)
		return dec_ctx->pix_fmt;
	for (int i = 0; fmts[i] != AV_PIX_FMT_NONE; i++){
		if (fmts[i] == dec_ctx->pix_fmt)
			return dec_ctx->pix_fmt;
	}
	av_log(NULL, AV_LOG_INFO,"Smart cut: %s not taken by the encoder, using %s\n",
	       av_get_pix_fmt_name(dec_ctx->pix_fmt), av_get_pix_fmt_name(fmts[0]));
	return fmts[0];
}

//the encoder for this codec: the one the ops name, else whatever the id gives
const AVCodec *vcEncoderFor(enum AVCodecID id){
	const char *name = vcOpsFor(id)->preferredEncoder;
	const AVCodec *encoder = name ? avcodec_find_encoder_by_name(name) : NULL;
	return encoder ? encoder : avcodec_find_encoder(id);
}

int vcSmartOpenEncoder(struct StreamInfo *info, AVFrame *frame){
	AVCodecContext *dec_ctx = info->in_codec_ctx;
	AVCodecParameters *inParm = info->inStream->codecpar;
	AVDictionary *opts = NULL;
	int ret;

	const AVCodec *encoder = vcEncoderFor(inParm->codec_id);
	if (!encoder)
		return -1;
	AVCodecContext *enc = avcodec_alloc_context3(encoder);
	if (!enc)
		return -1;

	enc->width = dec_ctx->width;
	enc->height = dec_ctx->height;
	enc->pix_fmt = _smartPixFmt(encoder,dec_ctx);
	enc->sample_aspect_ratio = dec_ctx->sample_aspect_ratio;
	enc->color_primaries = inParm->color_primaries;
	enc->color_range = inParm->color_range;
	enc->color_trc = inParm->color_trc;
	enc->colorspace = inParm->color_space;
	AVRational fr = vcSmartFrameRate(info);
	enc->framerate = fr;
	/*
	 * mpeg2 accepts only the standard frame rates, so a stream's 1/90000 is
	 * rejected outright ("invalid frame_pred_frame_dct"). Frames go in numbered
	 * in this base and the source pts is restored from a FIFO on the way out,
	 * which also avoids rescale drift - at 24000/1001 a frame is 3753.75 ticks.
	 */
	enc->time_base = av_inv_q(fr);
	//one packet per frame, in display order, so the FIFO order holds
	enc->max_b_frames = 0;
	//never more than a GOP is encoded, and a fresh encoder opens with a keyframe
	enc->gop_size = 12;
	//no interlaced flags and no field_order: an interlaced m2t becomes a
	//progressive target, which is what the exact cut has always produced
	enc->bit_rate = inParm->bit_rate ? inParm->bit_rate : context.ifmt_ctx->bit_rate;
	if (inParm->profile > 0)
		enc->profile = inParm->profile;
	if (inParm->level > 0)
		enc->level = inParm->level;
	enc->thread_count = context.nprocs;
	enc->thread_type = FF_THREAD_FRAME | FF_THREAD_SLICE;
	//the codec's own knobs. Keyed on what is written, which here is the source
	//codec, because a smart cut never changes codec.
	vcOpsFor(inParm->codec_id)->tuneEncoder(enc,info);
	/*
	 * Deliberately no AV_CODEC_FLAG_GLOBAL_HEADER: the head and tail encoders
	 * are separate instances whose parameter sets differ from the copied run's,
	 * so each needs them in band at its own keyframe.
	 */
	if ((ret=avcodec_open2(enc,encoder,&opts))<0){
		av_log(NULL, AV_LOG_INFO,"Smart cut: %s encoder refused: %s\n",
		       encoder->name,av_err2str(ret));
		avcodec_free_context(&enc);
		return -1;
	}

	frame->format = enc->pix_fmt;
	frame->width = dec_ctx->width;
	frame->height = dec_ctx->height;

	//each phase gets its own encoder, so the frame numbering restarts with it
	context.smartEncIndex = 0;
	info->out_codec_ctx = enc;
	return 1;
}

/**************** call sites keep their old shape ***********************/
int isRealIFrame(struct StreamInfo *info, const AVPacket* pkt){
	return vcOpsFor(info->in_codec_ctx->codec_id)->isRandomAccess(info,pkt);
}

int isLeadingPicture(struct StreamInfo *info, const AVPacket* pkt, int64_t headKeyPts){
	return vcOpsFor(info->in_codec_ctx->codec_id)->isLeadingPicture(info,pkt,headKeyPts);
}
