#include "vctypes.h"

/*** globals - declared extern in vctypes.h ****/
    struct StreamInfo *allStreams;
    SourceContext context;
    char* lang[LANG_COUNT] = { "deu", "eng", "fra" };//-l may replace these
    static char* langGer = "ger";//only getLanguageIndex needs it

struct StreamInfo* getAudioRef(){
	return &allStreams[context.refAudioIndex];
}

struct StreamInfo* getVideoRef(){
	return &allStreams[context.videoIndex];
}

struct StreamInfo* getStream(int stream_index){
	int indx = context.stream_mapping[stream_index];
	if (indx<0)
		return NULL;
	return &allStreams[indx];
}

static int getLanguageIndex(char *aLang){
	int i;
	for (i = 0; i < 3; i++) {
		if (strcmp(aLang,lang[i])==0)
			return i;
	}
	if (strcmp(aLang,langGer)==0)
		return 0;
	return -1;
}
static int findBestVideoStream(){//enum AVMediaType type
	struct StreamInfo *info = &allStreams[0];
    int srcIndex = av_find_best_stream(context.ifmt_ctx,AVMEDIA_TYPE_VIDEO,-1,-1,NULL,0);
    if (srcIndex < 0){
    	return -1;
    }
    info->inStream=context.ifmt_ctx->streams[srcIndex];
    (&context)->stream_mapping[srcIndex]=0;
    info->srcIndex =srcIndex;
    info->type=TYPE_VIDEO;
    info->frame_nbr=0;
    context.videoIndex=0;

    const char* MPEG_TS_ID = "mpegts";
    const char* tsName = context.ifmt_ctx->iformat->name;
    info->isTransportStream = strcmp(tsName,MPEG_TS_ID) == 0 ;

    return info->srcIndex;
}

/*
 * Last resort when no subtitle matched a wanted language: fill the slots from
 * whatever the file has, untagged streams first.
 *
 * Audio already had this safety net - when no language matched,
 * av_find_best_stream picks one regardless. Subtitles had none, so a stream
 * carrying no "language" tag was dropped without a word: an AVCHD recording
 * loses all 560 of its PGS packets that way.
 *
 * Only reached when nothing matched, exactly like the audio fallback. Filling
 * leftover slots whenever they happen to be free would override the request:
 * "-l deu" on a disc rip with 18 tracks then returned deu plus two English
 * ones, because two slots were still open.
 */
static int _collectRemainingSubtitles(void){
	AVFormatContext *ifmt_ctx = context.ifmt_ctx;
	int slot = SUBTEXT_IDX;
	int mapped = 0;

	for (int pass = 0; pass < 2; pass++){//0: no language tag, 1: any language
		for (unsigned int i = 0; i < ifmt_ctx->nb_streams; i++){
			if (ifmt_ctx->streams[i]->codecpar->codec_type != AVMEDIA_TYPE_SUBTITLE)
				continue;
			if (context.stream_mapping[i] >= 0)
				continue;//a wanted language already claimed it
			AVDictionaryEntry *lng = av_dict_get(ifmt_ctx->streams[i]->metadata,"language",NULL,0);
			if (pass == 0 && lng)
				continue;
			while (slot < SUBTEXT_IDX+LANG_COUNT && allStreams[slot].inStream)
				slot++;
			if (slot >= SUBTEXT_IDX+LANG_COUNT)
				return mapped;//no room left

			struct StreamInfo *info = &allStreams[slot];
			info->srcIndex=i;
			info->inStream=ifmt_ctx->streams[i];
			info->type=TYPE_SUBTITLE;
			info->lang= lng?lng->value:NULL;
			info->frame_nbr=0;
			context.stream_mapping[i]=slot;
			av_log(NULL, AV_LOG_INFO,"Subtitle %d mapped to %d [%s]\n",
			       i,slot,lng?lng->value:"no language tag");
			mapped++;
		}
	}
	return mapped;
}

static int _collectAllStreams(){
	AVFormatContext *ifmt_ctx = context.ifmt_ctx;
	AVDictionaryEntry *currLang;
	int audioData[]={0,0,0};
	int audioCount=1;
	int subtitleCount=0;//subtitles claimed by a wanted language
	int videoCount=0;
	int bestAudio=0;
	context.refAudioIndex=1;
	int ret;
	for (unsigned int i = 0; i < ifmt_ctx->nb_streams; i++){
    	AVStream *stream = ifmt_ctx->streams[i];
    	context.stream_mapping[i]=-1;
    	AVCodecParameters *in_codecpar = stream->codecpar;
    	if (in_codecpar->codec_type == AVMEDIA_TYPE_VIDEO && !videoCount){
    		videoCount++;
    	    if ((ret = findBestVideoStream()) < 0) {
    	        av_log(NULL, AV_LOG_ERROR,"Err: No video stream found \n");
    	        return -1;
    	    }
    	}else if (in_codecpar->codec_type == AVMEDIA_TYPE_AUDIO){
           int channels = in_codecpar->ch_layout.nb_channels;
            int sr = in_codecpar->sample_rate;
        	currLang = av_dict_get(ifmt_ctx->streams[i]->metadata, "language", NULL,0);
        	int audioIndex= currLang!=NULL?getLanguageIndex(currLang->value):-1;
        	if (audioIndex != -1 && channels && sr && !audioData[audioIndex]){
        		int targetStreamIndex=audioIndex+1;
        		struct StreamInfo *info = &allStreams[targetStreamIndex];
        		info->srcIndex=i;
        		info->inStream=ifmt_ctx->streams[i];
        		info->type=TYPE_AUDIO;
        		info->lang=currLang->value;
        		info->frame_nbr=0;
        	    audioData[audioIndex]=channels*100000+sr;
        	    if (bestAudio < audioData[audioIndex]){
        	    	bestAudio = audioData[audioIndex];
        	    	context.refAudioIndex=targetStreamIndex;
        	    }
        	    (&context)->stream_mapping[i]=targetStreamIndex;
        	    av_log(NULL, AV_LOG_INFO,"map audio from %d [%s] to %d\n",i,currLang->value,targetStreamIndex);
            	audioCount++;
        	}
        }
    	else if(in_codecpar->codec_type == AVMEDIA_TYPE_SUBTITLE){
    		//This may be a subtitle??
    		currLang = av_dict_get(ifmt_ctx->streams[i]->metadata, "language", NULL,0);
    		int titleIndex= currLang!=NULL?getLanguageIndex(currLang->value):-1;
    		if (titleIndex !=-1) {
    			/*so index is v+3xa+index - but how to append it right after it?*/
    			titleIndex=SUBTEXT_IDX+titleIndex;
    			struct StreamInfo *info = &allStreams[titleIndex];
    			if (info->inStream)
    				continue; //has been taken
        		info->srcIndex=i;
        		info->inStream=ifmt_ctx->streams[i];
        		info->type=TYPE_SUBTITLE;
        		info->lang=currLang->value;
        		info->frame_nbr=0;
        		context.stream_mapping[i]=titleIndex;
        		subtitleCount++;
        		av_log(NULL, AV_LOG_INFO,"Potential Subtitle @:%d\n",i);
    		}

    	}
	}
	if (audioCount==1){
		struct StreamInfo *info = &allStreams[1];
		info->srcIndex = av_find_best_stream(context.ifmt_ctx,AVMEDIA_TYPE_AUDIO,-1,-1,NULL,0);
		if (AVERROR_STREAM_NOT_FOUND == info->srcIndex){
			av_log(NULL, AV_LOG_INFO,"No audio stream found \n");
			return -1;
		}
		currLang = av_dict_get(ifmt_ctx->streams[info->srcIndex]->metadata, "language", NULL,0);
		info->inStream=context.ifmt_ctx->streams[info->srcIndex];
		info->dstIndex=1;
		info->type=TYPE_AUDIO;
		if (currLang)
			info->lang=currLang->value;
		context.stream_mapping[info->srcIndex]=1;
	}
	//no wanted language matched - keep what is there rather than nothing
	if (!subtitleCount)
		_collectRemainingSubtitles();
	return 1;
}

/*
 * The muxer to write with, and any format flag the codec needs. Both come from
 * the codec's entry: mpeg1/2 steer to a program stream, vp8/9 to webm when
 * re-encoded, vc1 asks for AVFMT_NOTIMESTAMPS.
 *
 * No mp4 forcing for vc1 in MODE_TRANSCODE any more. The old mkv failure
 * ("libavcodec doesn't support mkv") was really missing h264 extradata at
 * write_header time - solved by the encoder pre-init in _initOutputContext.
 * mkv keeps the PGS subtitles.
 */
static const AVOutputFormat* checkVideoFormat(struct StreamInfo *info,char *out_filename){
	const VCCodecOps *ops = vcOpsFor(info->inStream->codecpar->codec_id);
	context.fmtFlags |= ops->fmtFlags;
	return ops->pickMuxer(info,out_filename);
}

/* what the transcode writes: -e when given, else the container's default */
static enum AVCodecID _targetVideoCodec(void){
	/*
	 * An -e codec this ffmpeg has no encoder for would abort the cut in
	 * _initEncoder, so it falls back to the container's codec the way a missing
	 * hardware encoder does. Resolved on first use, before the output stream
	 * declares a codec.
	 */
	if (context.targetCodec != AV_CODEC_ID_NONE && context.muxMode == MODE_TRANSCODE
			&& !avcodec_find_encoder(context.targetCodec)){
		av_log(NULL, AV_LOG_INFO,"No encoder for %s - writing the container's codec\n",
		       avcodec_get_name(context.targetCodec));
		context.targetCodec = AV_CODEC_ID_NONE;
	}
	return context.targetCodec != AV_CODEC_ID_NONE ?
			context.targetCodec : context.ofmt_ctx->oformat->video_codec;
}

static void setupOutputParamters(struct StreamInfo *info, AVStream *outStream){
	AVCodecParameters *inCodecParm = info->inStream->codecpar;
	AVCodecParameters *outCodecParm = outStream->codecpar;

	//works with vc-1 to h264, but not with vp8/av1 to h264...
	outCodecParm->codec_type=inCodecParm->codec_type;
	outCodecParm->codec_id = _targetVideoCodec();
	outCodecParm->codec_tag =0;
	outCodecParm->width=inCodecParm->width;
	outCodecParm->height=inCodecParm->height;
	outCodecParm->field_order = inCodecParm->field_order;
	outCodecParm->color_primaries = inCodecParm->color_primaries;
	outCodecParm->color_range= inCodecParm->color_range;
	outCodecParm->color_space = inCodecParm->color_space;
	outCodecParm->color_trc = inCodecParm->color_trc;
	outCodecParm->bit_rate = context.ifmt_ctx->bit_rate;
	outCodecParm->bits_per_coded_sample = inCodecParm->bits_per_coded_sample;

	/*meta data test
	 AVDictionaryEntry *tag = NULL;
	while ((tag = av_dict_get(context.ifmt_ctx->metadata, "", tag, AV_DICT_IGNORE_SUFFIX)))
		printf("in: %s=%s\n", tag->key, tag->value);

	while ((tag = av_dict_get(context.ofmt_ctx->metadata, "", tag, AV_DICT_IGNORE_SUFFIX)))
		printf("out: %s=%s\n", tag->key, tag->value);
	 */
	//missing?
//	outCodecParm->format = 0; //pix_fmt AVPixelFormat pix_fmt = video_dec_ctx->pix_fmt;
//	outCodecParm->video_delay = 0;// codec->has_b_frames;
//	outCodecParm->bits_per_raw_sample=0;
//	outCodecParm->profile=0;
	//breaks mkv to h264: outCodecParm->level=inCodecParm->level;
	//missing and important!
	outCodecParm->format = info->in_codec_ctx->pix_fmt;
}

static int createOutputStream(struct StreamInfo *info){
    AVStream *out_stream;
    AVCodecParameters *pCodecParm = info->inStream->codecpar;

    out_stream = avformat_new_stream(context.ofmt_ctx, NULL);
    if (!out_stream) {
        av_log(NULL, AV_LOG_ERROR,"Err: Failed allocating output stream\n");
        return AVERROR_UNKNOWN;
    }

    /**
     * If the video codecs change (VC1 to h264), then parameter copy will not work (extradata must be updated)
     */
    short sameCodec = (info->inStream->codecpar->codec_id == _targetVideoCodec());
    if (!sameCodec && pCodecParm->codec_type==AVMEDIA_TYPE_VIDEO && context.muxMode==MODE_TRANSCODE){
    	av_log(NULL, AV_LOG_INFO,"Set output params manually\n");
    	setupOutputParamters(info,out_stream);
    }else {
		//Copy of stream params in case of same codec. With the annexb filter in
		//play the video stream must declare what the filter produces, not what
		//the source held, or its extradata disagrees with every packet written.
		if (context.annexbBsf && pCodecParm->codec_type==AVMEDIA_TYPE_VIDEO){
			pCodecParm = context.annexbBsf->par_out;
			av_log(NULL, AV_LOG_INFO,"Video params taken from the annexb filter\n");
		}
		int ret = avcodec_parameters_copy(out_stream->codecpar, pCodecParm);
		if (ret < 0) {
			av_log(NULL, AV_LOG_ERROR,"Err: Failed to copy codec parameters\n");
			return ret;
		}
		//copy the stream metadata
    	av_dict_copy(&out_stream->metadata,info->inStream->metadata, 0);
		out_stream->codecpar->codec_tag = 0;//if not m2t to mp4 fails

    }
    out_stream->start_time=AV_NOPTS_VALUE;
    out_stream->duration=0;
    out_stream->avg_frame_rate = info->inStream->avg_frame_rate;
    
    if (pCodecParm->codec_type==AVMEDIA_TYPE_AUDIO){
        out_stream->codecpar->frame_size = av_get_audio_frame_duration2(pCodecParm,0);
    }
    info->outStream=out_stream;
    return 1;
}

/*
 * Copies the sidedata - currently the rotation information
 */
static int _copySidedata(struct StreamInfo *info){
    uint8_t *data = NULL;
    size_t size = 0;
#ifdef AVSTREAM_SIDEDATA
	data = av_stream_get_side_data(info->inStream,AV_PKT_DATA_DISPLAYMATRIX, &size);
#else
    const AVPacketSideData *sd = av_packet_side_data_get(info->inStream->codecpar->coded_side_data,
                                                         info->inStream->codecpar->nb_coded_side_data,
                                                         AV_PKT_DATA_DISPLAYMATRIX);
    if (sd) {
        data = sd->data;
        size = sd->size;
    }
#endif
	if (data && size >= 9 * sizeof(int32_t)) {
       av_log(NULL, AV_LOG_VERBOSE,"displaymatrix copied \n");
#ifdef AVSTREAM_SIDEDATA
       av_stream_add_side_data(info->outStream,AV_PKT_DATA_DISPLAYMATRIX,data,size);
#else
       av_packet_side_data_add(&info->outStream->codecpar->coded_side_data,
                               &info->outStream->codecpar->nb_coded_side_data,
                               AV_PKT_DATA_DISPLAYMATRIX,
                               data, size, 0);
#endif
	}
    return 1;
}

void _createOutputForSubTitles(int destIndx){
    int ret;
    int subDefaultSet=0;

    if (context.noSubtitles){
        //unmap the collected subtitle streams - a mapped stream without an
        //output stream crashes write_packet on the first subtitle packet
        for (int i = 0; i < LANG_COUNT; ++i) {
            struct StreamInfo *subTitleStream = &allStreams[i+SUBTEXT_IDX];
            if (subTitleStream->inStream){
                context.stream_mapping[subTitleStream->srcIndex]=-1;
                subTitleStream->inStream=NULL;
            }
        }
        return;
    }

    for (int i = 0; i < LANG_COUNT; ++i) {
    	struct StreamInfo *subTitleStream = &allStreams[i+SUBTEXT_IDX];
		if (!subTitleStream->inStream)
			continue;

		int codec= subTitleStream->inStream->codecpar->codec_id;
		int subTitle = avformat_query_codec(context.ofmt_ctx->oformat,codec,1);

		if (!subTitle){
			av_log(NULL, AV_LOG_INFO,"Can't translate subtitle track %d -will be removed\n",subTitleStream->srcIndex);
			subTitleStream->inStream=NULL;
			context.stream_mapping[subTitleStream->srcIndex]=-1;

			continue;
		}
        if ((ret = createOutputStream(subTitleStream))< 0){
            av_log(NULL, AV_LOG_ERROR,"Err: Could not create subtitle output \n");
            subTitleStream->inStream=NULL;
            return;
        }

		_copySidedata(subTitleStream);

        subTitleStream->dstIndex = destIndx++;
        if (!subDefaultSet){//flag the first subtitle track, so players show it by default
            subTitleStream->outStream->disposition |= AV_DISPOSITION_DEFAULT;
            subDefaultSet=1;
        }
        if (subTitleStream->lang){
			AVDictionary *meta = NULL;
			av_dict_set(&meta,"language",subTitleStream->lang,0);
			subTitleStream->outStream->metadata = meta;
        }
        //why twice ? _copySidedata(subTitleStream);
    }
}

int _initEncoder(struct StreamInfo *info, AVFrame *frame);

int _initOutputContext(const AVOutputFormat *pre_ofmt, char *out_filename){
	struct StreamInfo *videoInfo = getVideoRef();
    AVFormatContext *ofmt_ctx = NULL; 
    const AVOutputFormat *ofmt = NULL;
    int destIndx=0;
    int ret;
    
    ret= avformat_alloc_output_context2(&ofmt_ctx, pre_ofmt, NULL, out_filename);
    if (!ofmt_ctx || ret < 0) {
        av_log(NULL, AV_LOG_ERROR,"Err: Could not create output context\n");
        return -1;
    }
 
    context.ofmt_ctx = ofmt_ctx;
    ofmt = ofmt_ctx->oformat;

    /*
     * Decided here, not later: the eligibility test needs the output format,
     * and its annex-B filter must exist before createOutputStream so the video
     * stream can declare the filter's parameters - after write_header it is far
     * too late to change them.
     */
    if (context.muxMode == MODE_SMART && !vcSmartPrepare(videoInfo))
        context.muxMode = MODE_FAST;

    if ((ret = createOutputStream(videoInfo))< 0){
        av_log(NULL, AV_LOG_ERROR,"Err: Could not create video output \n");
        return -1;
    }
    videoInfo->dstIndex = destIndx++;
    int64_t bitrate = context.ifmt_ctx->bit_rate;
    av_log(NULL, AV_LOG_INFO,"Video bitrate: %ld \n",bitrate);
    ofmt_ctx->bit_rate = bitrate;//avg bitrate,just an indicator..

    /* The VBV Buffer warning is removed: */
    AVCPBProperties *props;
#ifdef AVSTREAM_SIDEDATA
    props = (AVCPBProperties*) av_stream_new_side_data(videoInfo->outStream, AV_PKT_DATA_CPB_PROPERTIES, sizeof(*props));
#else
    const AVPacketSideData *sd = av_packet_side_data_new(&videoInfo->outStream->codecpar->coded_side_data,
                                                         &videoInfo->outStream->codecpar->nb_coded_side_data,
                                                         AV_PKT_DATA_CPB_PROPERTIES, sizeof(*props), 0);
    if (!sd) {
        av_log(NULL, AV_LOG_ERROR,"Err: Could not create sidedata\n");
        return -1;
    } else {
        props = (AVCPBProperties*) sd->data;
    }
#endif

    props->buffer_size = 2024 *1024;
    props->max_bitrate = 15*bitrate;//Lower means buffer underflow & pixelation during cut
    props->min_bitrate = (2*bitrate)/3;
    props->avg_bitrate = bitrate;
    props->vbv_delay = UINT64_MAX;


    for (int i = 0; i < LANG_COUNT; ++i) {
		struct StreamInfo *audioStream = &allStreams[i+1];
		if (!audioStream->inStream)
			continue;
        if ((ret = createOutputStream(audioStream))< 0){
            av_log(NULL, AV_LOG_ERROR,"Err: Could not create video output \n");
            return -1;
        }
        audioStream->dstIndex = destIndx++;
        if (audioStream->lang){
			AVDictionary *meta = NULL;
			ret = av_dict_set(&meta,"language",audioStream->lang,0);
	        audioStream->outStream->metadata = meta;
        }
		int sampleRate = audioStream->inStream->codecpar->sample_rate;
		bitrate = audioStream->inStream->codecpar->bit_rate;
		av_log(NULL, AV_LOG_INFO,"Audio: sample rate: %d bitrate: %ld\n",sampleRate,bitrate);
     }

    _createOutputForSubTitles(destIndx);

    _copySidedata(videoInfo);

    if (context.muxMode == MODE_TRANSCODE){
        //matroska needs the h264 extradata (CodecPrivate) at header time - open the encoder now
        AVFrame *tmpFrame = av_frame_alloc();
        ret = _initEncoder(videoInfo,tmpFrame);
        av_frame_free(&tmpFrame);
        if (ret < 0)
            return -1;
    }

    av_dump_format(ofmt_ctx, 0, out_filename, 1);

    if (!(ofmt->flags & AVFMT_NOFILE)) {
        ret = avio_open(&ofmt_ctx->pb, out_filename, AVIO_FLAG_WRITE);
        if (ret < 0) {
            av_log(NULL, AV_LOG_ERROR,"Err: Could not open output file '%s'\n", out_filename);
            return -1;
        }
     }

    //timebase will be set AFTER this call,av1 codec will fail (and some more mkv codecs)
    ret = avformat_write_header(ofmt_ctx, NULL);
    if (ret < 0) {
        av_log(NULL, AV_LOG_ERROR,"Err: Write header: %s\n", av_err2str(ret));
        return -1;
    }
    //breaks: videoStream->outStream->time_base= av_guess_frame_rate(context.ofmt_ctx,videoStream->inStream,NULL);
    return 1;
}

static int _initDecoder(struct StreamInfo *info){
    const AVCodec *dec = NULL;
    AVCodecContext *dec_ctx = NULL;
    AVDictionary *opts = NULL;
    
    int ret;
    dec = avcodec_find_decoder(info->inStream->codecpar->codec_id);
    if (!dec) {
        av_log(NULL, AV_LOG_ERROR,"Err: Failed to find %s codec\n",av_get_media_type_string(AVMEDIA_TYPE_VIDEO));
        return -1;
    } 
    
    /* Allocate a codec context for the decoder */
    dec_ctx = avcodec_alloc_context3(dec);
    if (dec_ctx == NULL){
       av_log(NULL, AV_LOG_ERROR,"Err: Failed to alloc codec context\n");
       return -1;
    }
    avcodec_parameters_to_context(dec_ctx, info->inStream->codecpar);
    dec_ctx->framerate = av_guess_frame_rate(context.ifmt_ctx, info->inStream, NULL);
    //configure multi threading
    dec_ctx->thread_count=context.nprocs;
    dec_ctx->thread_type = FF_THREAD_FRAME | FF_THREAD_SLICE;
    //dec_ctx->thread_type = FF_THREAD_SLICE;
    av_log(NULL,AV_LOG_INFO,"Registered %d decoding threads \n",dec_ctx->thread_count);
    /*
     * Must happen before open2: the device, the surface pool and the get_format
     * callback are all read while the decoder is being opened. Does nothing
     * unless -a asked for hardware and the mode is the full transcode.
     */
    /*
     * Frame threading plus the hand-built surface pool crashes libavcodec once
     * the hwaccel fails to initialise - mpeg4 and vp8 advertise a vaapi decoder
     * this card refuses, and av_buffer_unref then walks a context the threads
     * no longer agree on. The GPU does the decoding in this mode, so one thread
     * costs nothing: a vc1 cut, which sets the hwaccel up and only then falls
     * back to software, takes the same 43s and comes out byte-identical.
     */
    if (vcHwOpenDecoder(info,dec,dec_ctx) > 0){
        dec_ctx->thread_count = 1;
        dec_ctx->thread_type = FF_THREAD_SLICE;
    }
    if ((ret=avcodec_open2(dec_ctx,dec,&opts))<0){
       av_log(NULL, AV_LOG_ERROR,"Err: Failed to open codec context\n");
       return -1;
    }
    info->in_codec_ctx=dec_ctx;
    info->out_codec_ctx=NULL;
    return 1;
}

int _initEncoder(struct StreamInfo *info, AVFrame *frame){
    const AVCodec *encoder = NULL;
    AVCodecContext *enc_ctx = NULL;
    AVCodecContext *dec_ctx = NULL;
    AVDictionary *opts = NULL;
    int ret;
    /*
     * -c picks what to encode to; without it the container's default decides,
     * which is h264 for mp4 and mkv. That default is why an av1 source came out
     * as h264 and why this machine's AV1 encoder was unreachable from -r.
     */
    enum AVCodecID targetId = _targetVideoCodec();

    /*
     * Hardware first when asked for. It is a separate encoder with its own
     * surface handling, so it returns fully opened and this function is done;
     * anything that does not work falls through to the software path below.
     */
    if (context.hwMode != HW_NONE){
        AVCodecContext *hwEnc = NULL;
        if (vcHwOpenEncoder(targetId,info,&hwEnc) > 0){
            if ((ret = avcodec_parameters_from_context(info->outStream->codecpar, hwEnc)) < 0){
                av_log(NULL, AV_LOG_ERROR,"Err: hardware encoder parameters\n");
                return ret;
            }
            info->outStream->codecpar->codec_tag = 0;
            frame->format = info->in_codec_ctx->pix_fmt;
            frame->width = info->in_codec_ctx->width;
            frame->height = info->in_codec_ctx->height;
            info->out_codec_ctx = hwEnc;
            return 1;
        }
    }

    encoder=vcEncoderFor(targetId);
    if (!encoder) {
        av_log(NULL, AV_LOG_ERROR,"Err: Failed to find %s out en-codec\n",av_get_media_type_string(AVMEDIA_TYPE_VIDEO));
        return -1;
    }

    dec_ctx = info->in_codec_ctx;

    /* Allocate a codec context for the encoder - the dta should come from stream, not dec_ctx*/
    enc_ctx = avcodec_alloc_context3(encoder);
    if (enc_ctx == NULL){
       av_log(NULL, AV_LOG_ERROR,"Err: Failed to alloc out en-codec context\n");
       return -1;
    }
    //Most of the parameters should not be changed... No effect or even distortion.
    avcodec_parameters_to_context(enc_ctx,info->outStream->codecpar);
    //    enc_ctx->height = dec_ctx->height;
    //    enc_ctx->width = dec_ctx->width;
    //    enc_ctx->bit_rate = context.ifmt_ctx->bit_rate;
    enc_ctx->sample_aspect_ratio = dec_ctx->sample_aspect_ratio;

	// take first format from list of supported formats
#ifdef AVCODECCONTEXT_PIXFMTS
	if (encoder->pix_fmts)
		enc_ctx->pix_fmt = encoder->pix_fmts[0];
	else
		enc_ctx->pix_fmt = dec_ctx->pix_fmt;
#else
	/*
	 * The ENCODER's formats, not the decoder's. Asking dec_ctx was harmless
	 * while everything was software - both ends spoke yuv420p - but once the
	 * decoder runs on the GPU its first format is AV_PIX_FMT_VAAPI, and a
	 * software encoder opened on that crashes the moment a real frame arrives.
	 * The <= 61 branch above already asks the encoder.
	 */
	const enum AVPixelFormat *pix_fmts = NULL;
	ret = avcodec_get_supported_config(NULL, encoder, AV_CODEC_CONFIG_PIX_FORMAT, 0, (const void**)&pix_fmts, NULL);
	enc_ctx->pix_fmt = (ret >= 0 && pix_fmts) ? pix_fmts[0] : dec_ctx->pix_fmt;
	//last resort must not be a surface format either
	const AVPixFmtDescriptor *pd = av_pix_fmt_desc_get(enc_ctx->pix_fmt);
	if (pd && (pd->flags & AV_PIX_FMT_FLAG_HWACCEL)){
		av_log(NULL, AV_LOG_INFO,"Software encoder cannot take %s - using yuv420p\n",
		       av_get_pix_fmt_name(enc_ctx->pix_fmt));
		enc_ctx->pix_fmt = AV_PIX_FMT_YUV420P;
	}
#endif
	// video time_base can be set to whatever is handy and supported by encoder !MUST!
	/*Setting of TB alters the bitrate:
	 * 1/framerate: 39 mb
	 * framerate 1001/24000
	 * 1:90000 -> 1200 kb
	 * 1:1000 ->3000 kb
	 */

	/*
	 * Not dec_ctx->framerate directly: av_guess_frame_rate leaves it at zero
	 * for av1 in matroska/webm, and av_inv_q(0/1) is an invalid timebase that
	 * libx264 rejects outright ("The encoder timebase is not set"). The exact
	 * cut of an av1 webm therefore produced no file at all. vcSmartFrameRate
	 * falls back to the stream's avg_frame_rate and then r_frame_rate; where
	 * the decoder already knows the rate - every other codec tested - it
	 * returns exactly what this used to.
	 */
	AVRational encFps = vcSmartFrameRate(info);
	enc_ctx->time_base = av_inv_q(encFps);
	enc_ctx->framerate = encFps;
	enc_ctx->max_b_frames = 4;
	/*
	 * The knobs that differ per codec live in vccodec.c, keyed on the codec
	 * being written - not the one being read. The one place the source codec
	 * still matters is h264's rate control, where a vc1 input needs its own
	 * qmin/qmax because the vc1 decoder's rate information is unreliable.
	 */
	vcOpsFor(encoder->id)->tuneEncoder(enc_ctx,info);
	//In case of experimental encoder
	//av_dict_set(&opts, "strict", "experimental", 0);
    //configure multi threading
    enc_ctx->thread_count=context.nprocs;
    enc_ctx->thread_type = FF_THREAD_FRAME | FF_THREAD_SLICE;
    //both said once - the encoder is freed and reopened for every cut
    static short encSetupReported;
    if (!encSetupReported)
        av_log(NULL,AV_LOG_INFO,"Registered %d encoding threads \n",enc_ctx->thread_count);
    if (context.ofmt_ctx->oformat->flags & AVFMT_GLOBALHEADER){
        if (!encSetupReported)
            av_log(NULL, AV_LOG_INFO,"Using GLOBAL encode headers\n");
        enc_ctx->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
    }
    encSetupReported = 1;

    if ((ret=avcodec_open2(enc_ctx,encoder,&opts))<0){
       av_log(NULL, AV_LOG_ERROR,"Err: Failed to open en-codec context\n");
       return -1;
    }

    //copy AFTER open2: the encoder generates its extradata (SPS/PPS) there
    ret = avcodec_parameters_from_context(info->outStream->codecpar, enc_ctx);
    if (ret < 0) {
        av_log(NULL, AV_LOG_ERROR,"Err: Failed to copy encoder parameters to output stream \n");
        return ret;
    }

    frame->format = info->in_codec_ctx->pix_fmt;
    frame->width = info->in_codec_ctx->width;
    frame->height = info->in_codec_ctx->height;

    info->out_codec_ctx=enc_ctx;
    return 1;
}

int _setupStreams(SourceContext *sctx ){
    int ret;
    AVFormatContext *ifmt_ctx = NULL;
    char *in_filename = sctx->sourceFile;
    char *out_filename = sctx->targetFile;


    #ifdef FFMPEG_REGISTER
        av_register_all();
    #endif

    if ((ret = avformat_open_input(&ifmt_ctx, in_filename, 0, 0)) < 0) {
        av_log(NULL, AV_LOG_ERROR,"Err: Could not open input file '%s'\n", in_filename);
        return -1;
    }

    if ((ret = avformat_find_stream_info(ifmt_ctx,NULL)) < 0) {
        av_log(NULL, AV_LOG_ERROR,"Err: Failed to retrieve input stream information\n");
        return -1;
    }

    av_dump_format(ifmt_ctx, 0, in_filename, 0);

    context.ifmt_ctx = ifmt_ctx;
    //context.ifmt_ctx->flags |= AVFMT_FLAG_GENPTS;//BREAKS PTS
    int stream_mapping_size = ifmt_ctx->nb_streams;
    //context.stream_mapping = av_mallocz_array(stream_mapping_size, sizeof(context.stream_mapping));
    context.stream_mapping = av_calloc(stream_mapping_size, sizeof(context.stream_mapping));

    //Later we take all audio streams.

    if ((ret = _collectAllStreams()) < 0)
      av_log(NULL, AV_LOG_INFO,"Streams missing\n");


    if (getVideoRef()->srcIndex>=0){
    	_initDecoder(getVideoRef());
    	const AVOutputFormat *preFormat = checkVideoFormat(getVideoRef(),out_filename);
    	return _initOutputContext(preFormat,out_filename);
    }
    return -1;
}

/**************** NAL SECTION ***********************/
//SPS Example: https://gist.github.com/annidy/3f0f1d790f01b9bd8acccc2e8381e6e3

int write_packet(struct StreamInfo *info,AVPacket *pkt){
        AVStream *in_stream = NULL, *out_stream = NULL;
        struct StreamInfo *audioRef = getAudioRef();
        struct StreamInfo *videoRef = getVideoRef();

        if (context.muteAudio && info->type==TYPE_AUDIO){
        	av_log(NULL, AV_LOG_VERBOSE,"Mute audio pkt: %ld \n",pkt->pts);
        	av_packet_unref(pkt);
        	return 1;
        }


        char frm='*';
        int isVideo = videoRef->srcIndex==pkt->stream_index;
        int isSubTitle = info->type==TYPE_SUBTITLE;

        if (isVideo) {
            //context.frame_number+=1;
            if (pkt->flags & AV_PKT_FLAG_KEY){
              frm='I';
            }
            else
                frm='v';      
        } else if (isSubTitle){
        	frm='s';
        }
        in_stream  = info->inStream;
        out_stream  = info->outStream;

        /**
         * Cutting data is in video time. Convert it from video time to stream time.
        */ 
        //int64_t currentDTS = info->outStream->cur_dts; //out-time
        int64_t currentDTS = info->outDTS;

        /* save original packet dates*/
        int64_t p1 = pkt->pts;
        int64_t d1 = pkt->dts;
        int64_t delta = p1-d1;
        int64_t dur = pkt->duration;

        pkt->stream_index = info->dstIndex;
        pkt->pos=-1;//File pos is unknown if cut..

        //dur=0  always on transcoding. isTimeless: On timeless vc1 codec..
        short isTimeless = context.fmtFlags & AVFMT_NOTIMESTAMPS;
        if (currentDTS == AV_NOPTS_VALUE){
			currentDTS =0;
		}
        int64_t dynDelta=0;

        if (isVideo){
        	if (context.muxMode==MODE_TRANSCODE){
        		double_t fpTotal = info->frame_nbr*info->deltaDTS;
    			dynDelta=round(info->deltaDTS+fpTotal)-context.deltaTotal;
    			context.deltaTotal+=dynDelta;
      			pkt->dts = info->frame_nbr==0?0:currentDTS+dynDelta; //Only way to work on transcode and vc1!
        	} else {
        		//refTime: In some stream jumps have been observed (joined by ffmpeg!)
        		dynDelta =d1-context.refTime; //real offset tbi
        		int64_t dtsx=av_rescale_q(dynDelta,info->inStream->time_base,info->outStream->time_base);
				pkt->dts = dtsx;//remux OK, not transcode;
        	}
        	if (dur!=0) {
        		pkt->duration = av_rescale_q(dur, in_stream->time_base, out_stream->time_base);
        	}
		   context.video_trail_dts=pkt->dts;//needed by trailing audio - outstream timebase
        } else if (isSubTitle){
        	//pkt->dts= refDTS;//works with vc-1 & avc remux, not transcode(far too early)
        	int64_t audioRefTime= d1;
        	if (context.audioRef)
        		audioRefTime= av_rescale_q(context.audioRef,audioRef->inStream->time_base,info->inStream->time_base);
        	/*
        	 * The offset is computed in the input's units and has to be rescaled
        	 * like every other stream's. Without this a DVB subtitle out of an
        	 * m2t (1/90000) was written into matroska (1/1000) unconverted, so
        	 * it landed 90x too late - 471s into a 30s cut. It only looked right
        	 * for mkv sources, where both time bases happen to match.
        	 */
        	pkt->dts = av_rescale_q(d1-audioRefTime, in_stream->time_base, out_stream->time_base);
        	if (dur != 0)
        		pkt->duration = av_rescale_q(dur, in_stream->time_base, out_stream->time_base);
        }else { //Audio
        	//lets try with our dts...
        	int64_t lastTS = info->writtenDTS;
        	int64_t dynDur = pkt->dts-lastTS;
        	double_t relation=dynDur/dur;
        	if (relation <3)//looks like new cut....
       			dynDelta = av_rescale_q(dynDur, in_stream->time_base, out_stream->time_base);
       		else
       			dynDelta = av_rescale_q(dur, in_stream->time_base, out_stream->time_base);

        	/* Noop ffmpeg 5:
        	int64_t secureTS = AV_NOPTS_VALUE;
        	if (in_stream->parser){
        		secureTS = in_stream->parser->dts == AV_NOPTS_VALUE?in_stream->parser->pts:in_stream->parser->dts;
        	}
            if (secureTS != AV_NOPTS_VALUE){
            	int64_t prev= in_stream->parser->last_dts == AV_NOPTS_VALUE?in_stream->parser->last_pts:in_stream->parser->last_dts;
            	dynDelta = av_rescale_q(secureTS-prev, in_stream->time_base, out_stream->time_base);
            }
            */
            //else {
            //	dynDelta = av_rescale_q(dur, in_stream->time_base, out_stream->time_base);
            //}
			//increment the DTS instead of calculating it.
        	pkt->duration = av_rescale_q(dur, in_stream->time_base, out_stream->time_base);
			//pkt->dts = info->frame_nbr==0?0:currentDTS+pkt->duration; //stable. If not in sync, fix video
        	pkt->dts = info->frame_nbr==0?0:currentDTS+dynDelta; //works on slight audio jitter.
        }

        //PTS calculation
        if (isVideo && isTimeless)
        	pkt->pts = pkt->dts; //Not understood.
        else if (p1 != AV_NOPTS_VALUE)
        	pkt->pts = pkt->dts+av_rescale_q(delta,in_stream->time_base,out_stream->time_base);//OK 007 mkv->mp4

        double_t dtsCalcTime = av_q2d(out_stream->time_base)*(pkt->dts);
        int ts = (int)dtsCalcTime;
        int hr = (ts/3600);
        int min =(ts%3600)/60;
        int sec = (ts%60)%60;  
        
        if (isVideo && !context.isDebug){
            double_t progress = (dtsCalcTime/context.videoLen)*100;
            av_log(NULL, AV_LOG_INFO,"%ld D:%.2f %02d:%02d.%02d %.2f%%\n",info->frame_nbr,dtsCalcTime,hr,min,sec,progress);
        }
        //if (context.isDebug && ((pkt->stream_index<2)|| isSubTitle)){
        if (context.isDebug && (pkt->stream_index<2 || isSubTitle)){
            double_t ptsCalcTime = av_q2d(out_stream->time_base)*(pkt->pts);
            double_t orgDTSTime= av_q2d(in_stream->time_base)*(d1-info->inStream->start_time);
            double_t orgPTSTime = av_q2d(in_stream->time_base)*(p1-info->inStream->start_time);
            char other=isVideo?'A':'V';
			AVRational audioInTB = {1,1};
            if (audioRef->inStream){
            	audioInTB=audioRef->inStream->time_base;
            }
            int64_t cv = isVideo? av_rescale_q(d1,info->inStream->time_base,audioInTB):av_rescale_q(d1,info->inStream->time_base,videoRef->inStream->time_base);
            if (p1==AV_NOPTS_VALUE){
            	av_log(NULL, AV_LOG_VERBOSE,"%ld,%c:P:%ld (NONE)", info->frame_nbr,frm,pkt->pts);
            } else{
            	av_log(NULL, AV_LOG_VERBOSE,"%ld,%c:P:%ld (%ld-%.3f)",info->frame_nbr,frm,pkt->pts,p1,orgPTSTime);
            }
        	av_log(NULL, AV_LOG_VERBOSE," D:%ld (%ld %c:%ld T:%.3f) Pt:%.3f Dt:%.3f dur %ld (%ld) delta: %ld dyn:%ld size: %d curr:%ld\n",pkt->dts,d1,other,cv,orgDTSTime,ptsCalcTime,dtsCalcTime,pkt->duration,dur,delta,dynDelta,pkt->size,currentDTS);
        }
        info->writtenDTS=d1;
        info->outDTS=pkt->dts;
        int ret = av_interleaved_write_frame(context.ofmt_ctx, pkt);
        if (ret < 0) {
            av_log(NULL, AV_LOG_ERROR,"Err: Error muxing packet\n");
            return ret;
        }
        info->frame_nbr++;//Only if really written
        av_packet_unref(pkt);
        return 1;
        
}


void updateRefTime(int64_t videoRef,struct StreamInfo *info){
	if (context.refTime){
		int64_t dx = av_rescale_q(round(info->deltaDTS),info->outStream->time_base,info->inStream->time_base);
		context.refTime+=videoRef-info->writtenDTS-dx; //This is out time!-(int)info->deltaDTS;
		av_log(NULL, AV_LOG_VERBOSE,"****** REF %ld = last: %ld curr: %ld\n",context.refTime,info->writtenDTS,videoRef);
	}else {
		context.refTime=videoRef==0?1:videoRef;
		av_log(NULL, AV_LOG_VERBOSE,"****** REF %ld\n",videoRef);
	}
}

/** Transcode only **/
int64_t _preTransposeScale(int64_t dts,struct StreamInfo *info ){
	//return av_rescale_q(dts,info->inStream->time_base,info->out_codec_ctx->time_base);
	return dts;
}

void _preTransposePacket(AVPacket *packet,struct StreamInfo *info ){
	//av_packet_rescale_ts(packet,info->inStream->time_base,info->out_codec_ctx->time_base);
}

void _postTransposePacket(AVPacket *packet,struct StreamInfo *info ){
	//av_packet_rescale_ts(packet,info->in_codec_ctx->time_base,info->outStream->time_base);
}

//int64_t postTransposeScale(int64_t dts,struct StreamInfo *info ){
//	return av_rescale_q(dts,info->in_codec_ctx->time_base,info->outStream->time_base);
//}

/*prepare and write a transcoded package*/
void writeTranscoded(struct StreamInfo *info,AVPacket *enc_pkt,short update){
	_postTransposePacket(enc_pkt, info);
	if (update)
    	updateRefTime(enc_pkt->dts, info);
	write_packet(info, enc_pkt);
}

/** Transcode only end **/

void updateAudioRef(int64_t audioRef,struct StreamInfo *info){
	/*ffmpeg5
	if (!context.audioRef &&  info->outStream->cur_dts != AV_NOPTS_VALUE){
		int64_t nD1= info->outStream->cur_dts;
		context.audioRef= audioRef - nD1;
	}*/
	if (!context.audioRef &&  info->outDTS != AV_NOPTS_VALUE){
		int64_t nD1= info->outDTS;
		context.audioRef= audioRef - nD1;
	}

}

