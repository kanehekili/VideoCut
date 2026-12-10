#include "vctypes.h"

/* per segment state the transcode's frame handling carries along */
typedef struct {
    short fcnt;        //packets written, for the first-keyframe flag
    int encodeFails;   //consecutive rejected frames
    int64_t lastPts;   //last timestamp handed to the encoder
    int ptsFixups;     //frames whose timestamp had to be nudged
} TcState;

/*
 * libx264 refuses a timestamp that does not advance, and a source carrying
 * pts == dts on a reordered stream hands out decode order - 210 of 423 frames
 * went backwards on one hevc mp4. The hardware encoders ignore the disorder, so
 * the timestamp is nudged rather than the frame dropped: same pictures either
 * way, and write_packet rebuilds the output timestamps.
 */
static void _ensureRisingPts(AVFrame *frame, TcState *st){
    if (st->lastPts != AV_NOPTS_VALUE && frame->pts <= st->lastPts){
        frame->pts = st->lastPts + 1;
        st->ptsFixups++;
    }
    st->lastPts = frame->pts;
}

int mux1(CutData head,CutData tail){
    struct StreamInfo *streamInfo;
    struct StreamInfo *audioref = getAudioRef();
    struct StreamInfo *videoStream = getVideoRef();
    int fcnt =0;
    context.audioRef=0;
    AVPacket *pkt = av_packet_alloc();
    if (context.muteAudio)
    	av_log(NULL, AV_LOG_INFO,"Mux without audio \n");

    int64_t audioTail = audioref->inStream? av_rescale_q(tail.end,videoStream->inStream->time_base, audioref->inStream->time_base):0;
    av_log(NULL,AV_LOG_VERBOSE,">>> Audio tail: %ld tail.end: %ld\n",audioTail,tail.end);
    short audioAtEnd = audioTail==0;
    short videoAtEnd = 0;
    short dropLeadB = 0;
    int64_t headKeyPts = AV_NOPTS_VALUE;
    while (av_read_frame(context.ifmt_ctx, pkt)>=0) {
        streamInfo = getStream(pkt->stream_index);
        if (!streamInfo){
            av_packet_unref(pkt);
            continue; //No usable packet.
        }
        int isVideo = streamInfo->type==TYPE_VIDEO;
        int isAudio = streamInfo->type==TYPE_AUDIO;
        if (isVideo){
            int64_t secureTS=pkt->dts==AV_NOPTS_VALUE?pkt->pts:pkt->dts;
            char frm='v';
            if ((pkt->flags & AV_PKT_FLAG_KEY) && pkt->dts >=head.start){
                fcnt++;
                frm='I';
                if (fcnt==1){
                	updateRefTime(pkt->dts,videoStream);
                	dropLeadB=1;//open GOP: pictures after the head I reference dropped content
                	headKeyPts=pkt->pts;
                }
            }
            //ignore leading and trailing video packets.
            if (fcnt==0 ){
                av_log(NULL,AV_LOG_VERBOSE,"Skip head video packet %ld\n",pkt->dts);
                av_packet_unref(pkt);
                continue;
            }
            if (dropLeadB && !(pkt->flags & AV_PKT_FLAG_KEY)){
                if (isLeadingPicture(streamInfo,pkt,headKeyPts)){
                    av_log(NULL,AV_LOG_VERBOSE,"Drop leading picture %ld\n",pkt->dts);
                    av_packet_unref(pkt);
                    continue;
                }
                dropLeadB=0;//first non-leading packet closes the window
            }
            if (secureTS >tail.end){
              if (audioAtEnd){
            	  av_log(NULL,AV_LOG_VERBOSE,"Stop V packet %ld [*]\n",pkt->dts);
                 break;
              }
               else {
              	av_log(NULL,AV_LOG_VERBOSE,"Skip tail video packet %ld [%c]\n",pkt->dts,frm);
             	av_packet_unref(pkt);
                videoAtEnd=1;
                continue;
               }
            }

        } else {
            //run audio until it reaches tail.end as well
        	//int64_t refTime= av_rescale_q(context.refTime,videoStream->inStream->time_base,streamInfo->inStream->time_base);
        	int64_t refTime= av_rescale_q(context.audio_sync_dts,audioref->inStream->time_base,streamInfo->inStream->time_base);
        	if (pkt->dts<refTime){//independent of any flagkey!
        		av_log(NULL,AV_LOG_VERBOSE,"Skip head A/S packet %ld [*]\n",pkt->dts);
        		  av_packet_unref(pkt);
        		  continue;
        	}
        	else if (!fcnt) {
        		av_log(NULL,AV_LOG_VERBOSE,"Audio ahead package %ld [*]\n",pkt->dts);
        	}
        	else if (pkt->dts >= audioTail){
            	if (videoAtEnd){
            		av_log(NULL,AV_LOG_VERBOSE,"Stop audio packet %ld [*] index %d\n",pkt->dts,pkt->stream_index);
            		break;
            	}

                else {
                	av_log(NULL,AV_LOG_VERBOSE,"Skip tail packet %ld [*] index %d\n",pkt->dts,pkt->stream_index);
                	av_packet_unref(pkt);
                	audioAtEnd=1;
                	continue;
              }
		    }
			if (isAudio)
				updateAudioRef(pkt->dts,streamInfo);
        }

        write_packet(streamInfo,pkt);
    }
    av_packet_unref(pkt);
    av_packet_free(&pkt);
    //av_interleaved_write_frame(context.ofmt_ctx, NULL);//flushing
    return 1;
}

static int decode(AVCodecContext *dec_ctx,AVPacket *pkt,AVFrame *frame){
   
    int ret = avcodec_send_packet(dec_ctx, pkt);
    if (ret < 0) {
        //EAGAIN is not a failure: the decoder wants its output drained first
        if (ret == AVERROR(EAGAIN))
            av_log(NULL, AV_LOG_VERBOSE,"decode: input full, frames pending\n");
        else
            av_log(NULL, AV_LOG_ERROR,"Err: Error sending a packet for decoding: %s\n",av_err2str(ret));
        return ret;
    }
    ret = avcodec_receive_frame(dec_ctx, frame);
    if (ret == AVERROR(EAGAIN)){ //Output not available - send a new input
        return -1;
    }
    if (ret == AVERROR_EOF){
        av_log(NULL, AV_LOG_ERROR,"Err: Error receiving a decoded frame\n");
        return -2;
    }
    return ret;
    
}

//seekPrimaryOffset lives in vcgop.c - the GOP scans belong together

/* what the packet loop does once a decoded frame has been handled */
#define FRM_CONTINUE 0
#define FRM_STOP     1
#define FRM_DEAD    (-1)

static int handleFrame(struct StreamInfo *info, AVFrame *frame, int pktFlags,
                       int64_t tcStart, int64_t tcStop, TcState *st);

/*
 * Drain whatever the decoder still holds at the end of a segment, through
 * handleFrame like every other frame.
 *
 * It used to encode those frames inline, which skipped the one thing
 * handleFrame does first: the cut window. Every buffered frame was written
 * regardless of the stop mark, so a decoder that holds a lot handed over a
 * whole GOP too much - a 75 frame theora cut came out with 91, mpeg4 with 88,
 * while wmv2, whose decoder buffers nothing, was exact. The counts matched the
 * flush exactly: theora fed 76 frames and flushed 15.
 */
static int flushFrames(struct StreamInfo *info, AVFrame *frame,
                       int64_t tcStart, int64_t tcStop, TcState *st){
    int ret;
    if((ret = avcodec_send_packet(info->in_codec_ctx, NULL))>=0){
        while (ret >=0){
            ret = avcodec_receive_frame(info->in_codec_ctx,frame);
            if (ret != 0)
                break;
            if (frame->flags & AV_FRAME_FLAG_DISCARD){
                av_log(NULL,AV_LOG_INFO,"frame will be discarded: %ld\n",frame->pts);
                continue;
            }
            int action = handleFrame(info,frame,0,tcStart,tcStop,st);
            if (action == FRM_STOP || action == FRM_DEAD)
                break;
        }
    }
    return 1;
}

/* an encoder holds a handful of pictures, never this many */
#define FLUSH_TAIL_MAX 64

/*
 * Drain the encoder at the end of a segment.
 *
 * The queue comes out in coded order while stop is a display order bound, so
 * the decision cannot be made one packet at a time. A packet whose pts is past
 * the stop can still be the reference that a B frame before the stop needs, so
 * skipping it mid-queue left a file whose pts order the muxer rejected
 * ("non monotonically increasing dts ... 72 >= 71"), and stopping at the first
 * one - what this did, and what remux5 still does - threw the whole tail away:
 * an mpeg2 exact cut of 75 frames came out with 71.
 *
 * So the tail is collected first and then cut after the LAST packet that
 * belongs inside the segment, keeping whatever sits in front of it. Writing
 * them in the order the encoder produced them is what write_packet needs: it
 * synthesises a monotonic dts per call and derives each pts from that packet's
 * own pts-dts lead, which only reproduces the reorder pattern in coded order.
 */
static int flushPackets(struct StreamInfo *info,int64_t stop){
    int ret;
    if (!info->out_codec_ctx)
        return 1;
    AVPacket *tail[FLUSH_TAIL_MAX];
    int count = 0;  //packets drained
    int keep = 0;   //how many of them the segment needs
    av_log(NULL, AV_LOG_VERBOSE,"Flush packets\n");
    if((ret = avcodec_send_frame(info->out_codec_ctx, NULL))>=0){
        while (count < FLUSH_TAIL_MAX){
            AVPacket *pkt = av_packet_alloc();
            if (!pkt)
                break;
            ret = avcodec_receive_packet(info->out_codec_ctx,pkt);
            if (ret != 0){
                av_packet_free(&pkt);
                if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF)
                    av_log(NULL, AV_LOG_VERBOSE,"Flush packet-Queue empty\n");
                else
                    av_log(NULL, AV_LOG_ERROR,"Err: Flush packet-receive error:%d\n",ret);
                break;
            }
            pkt->stream_index=info->inStream->index;//compatibility
            //no timestamp to judge by, so nothing behind it can be placed
            //either - observed on vc1
            if (pkt->pts==AV_NOPTS_VALUE && (context.fmtFlags & AVFMT_NOTIMESTAMPS)){
                av_log(NULL,AV_LOG_VERBOSE,"Flush pkt END: %ld\n",pkt->dts);
                av_packet_free(&pkt);
                break;
            }
            int64_t probe = pkt->pts==AV_NOPTS_VALUE?pkt->dts:pkt->pts;
            tail[count++] = pkt;
            if (probe < stop)
                keep = count;//this one is inside, so everything before it stays
        }
    }
    if (count >= FLUSH_TAIL_MAX)
        av_log(NULL, AV_LOG_INFO,"Flush: encoder held more than %d packets\n",FLUSH_TAIL_MAX);
    for (int i = 0; i < count; i++){
        if (i < keep){
            av_log(NULL, AV_LOG_VERBOSE,"p->");
            writeTranscoded(info,tail[i],0);//unrefs the data
        }
        av_packet_free(&tail[i]);
    }
    if (count)
        av_log(NULL, AV_LOG_VERBOSE,"Flush wrote %d of %d tail packets\n",keep,count);

    avcodec_free_context(&info->out_codec_ctx);
    return 1;
}
/**
 * After frames have been transcoded write remaining audio frames - if there are any
 */
static int pushTailAudio(){
    struct StreamInfo *audioRef = getAudioRef();
    struct StreamInfo *videoRef = getVideoRef();
    if (!audioRef->inStream || context.muteAudio)
    	return 1;
    int64_t audioTail = av_rescale_q(context.video_trail_dts,videoRef->outStream->time_base, audioRef->outStream->time_base);
    AVPacket *pkt = av_packet_alloc();

    while (av_read_frame(context.ifmt_ctx, pkt)>=0) {
    	struct StreamInfo *info = getStream(pkt->stream_index);
    	if (!info ){
        	av_packet_unref(pkt);
        	continue;
    	}
        //int isAudio = info->type==TYPE_AUDIO;
        //if (!isAudio){
    	int isVideo = info->type==TYPE_VIDEO;
    	if (isVideo){
        	av_packet_unref(pkt);
        	continue;
        }
        //ffmgpeg 5: int64_t counter = info->outStream->cur_dts;
    	int64_t counter = info->outDTS;
        counter+=av_rescale_q(pkt->duration,info->inStream->time_base,info->outStream->time_base);
        if (counter >= audioTail){
      		av_log(NULL,AV_LOG_VERBOSE,"Audio tail (P:%ld) %ld of:%ld\n", pkt->pts,counter,audioTail);
   			av_packet_unref(pkt);
   			break;
        }
        double_t outtime= av_q2d(info->outStream->time_base)*(pkt->dts);
        double_t intime= av_q2d(info->inStream->time_base)*(pkt->dts);
        av_log(NULL,AV_LOG_VERBOSE,"**Audio Tail P/D:%ld in:%.3f out:%.3f cnt:%ld\n",pkt->dts,intime,outtime,counter);
        write_packet(info,pkt);//unreffed there
    }
    av_packet_free(&pkt);
    return 1;
}

/*
 * One decoded frame: dropped when it lies before the cut, encoded when it is
 * inside it, and the end of the segment reported when it is past it. pktFlags
 * only feeds the debug line - with the decoder reordering, the frame coming out
 * is not the packet that went in.
 */
static int handleFrame(struct StreamInfo *info, AVFrame *frame, int pktFlags,
                       int64_t tcStart, int64_t tcStop, TcState *st){
    int ret;
    int64_t pts = frame->pts;

    if (pts == AV_NOPTS_VALUE){
        pts = frame->best_effort_timestamp;//works -not correctly on VC1
        frame->pts = pts;
        av_log(NULL, AV_LOG_VERBOSE,"?");
    }
    if (context.isDebug){
        char ptype = av_get_picture_type_char(frame->pict_type);
        double_t fptime= av_q2d(info->inStream->time_base)*(pts);
        //DTS is always==PTS- since its decoded...
        av_log(NULL, AV_LOG_VERBOSE,"%ld) decode key: %d (%d) type: %c, pts: %ld time: %.3f frm dur %ld",(int64_t)info->in_codec_ctx->frame_num,AVFRAME_KEYFRAME(frame),pktFlags,ptype,pts,fptime,frame->duration);
    }
    if (pts < tcStart){
        av_log(NULL, AV_LOG_VERBOSE,"- Ignore\n");
        return FRM_CONTINUE;
    }
    if (pts > tcStop){
        av_log(NULL, AV_LOG_VERBOSE,"- End of GOP: %ld\n",pts);
        return FRM_STOP;
    }
    /*
     * try to encode. A GPU surface has no pixel buffer to copy, so
     * av_frame_make_writable always fails on one - and treating that as
     * an error threw away 502 of 501 frames, leaving 0.32s of a 10s
     * cut. Only software frames need the call.
     */
    if (!vcHwIsSurface(frame)){
        if ((ret = av_frame_make_writable(frame))<0){
            av_log(NULL, AV_LOG_ERROR,"Err: frame not writable\n");
            return FRM_CONTINUE;
        }
    }
    frame->pict_type = AV_PICTURE_TYPE_NONE;
    _ensureRisingPts(frame,st);
    //a surface based hardware encoder needs the frame uploaded first;
    //in software and on nvenc this hands back the frame unchanged
    AVFrame *toSend = frame;
    if ((ret = vcHwPrepareFrame(frame,info->out_codec_ctx->pix_fmt,&toSend)) < 0){
        av_log(NULL, AV_LOG_ERROR,"Err: hardware upload failed: %s\n",av_err2str(ret));
        return FRM_CONTINUE;
    }
    ret=avcodec_send_frame(info->out_codec_ctx,toSend);
    // Make sure Closed Captions will not be duplicated
    av_frame_remove_side_data(frame, AV_FRAME_DATA_A53_CC);
    if (ret== AVERROR_EOF)
        av_log(NULL, AV_LOG_VERBOSE,"-Error EOF\n");
    else if (ret==AVERROR(EINVAL))
        av_log(NULL, AV_LOG_VERBOSE,"-Error EINVAL\n");
    else if (ret==AVERROR(EAGAIN))
        av_log(NULL, AV_LOG_VERBOSE,"-Error EAGAIN\n");
    else if (ret==0){
        av_log(NULL, AV_LOG_VERBOSE,"+\n");
        AVPacket *enc_pkt = av_packet_alloc();
        while (avcodec_receive_packet(info->out_codec_ctx,enc_pkt)>=0){
            enc_pkt->stream_index=info->inStream->index;//compatibility
            short update = ((enc_pkt->flags & AV_PKT_FLAG_KEY) && !st->fcnt);
            st->fcnt++;
            writeTranscoded(info, enc_pkt,update);//will unref package...
        }
        av_packet_free(&enc_pkt);
        st->encodeFails = 0;//a frame got through
    }
    else {
        av_log(NULL, AV_LOG_ERROR,"Err: -Frame error %d\n",ret);
        /*
         * An encoder that rejects every picture used to be fed until
         * libavcodec's own DPB assertion (nb_dpb_pics < 16) aborted the
         * whole process - which is how vp9_vaapi on an Arc ended in a
         * core dump rather than a message. Give up instead; the caller
         * reports the failure and the file is not silently truncated.
         */
        if (++(st->encodeFails) >= 16){
            av_log(NULL, AV_LOG_ERROR,"Err: encoder rejected %d frames in a row - aborting\n",
                   st->encodeFails);
            return FRM_DEAD;
        }
    }
    return FRM_CONTINUE;
}

/*
 * Every frame the decoder has ready, not just one. Taking a single frame per
 * packet left the backlog in place: on a reordered stream receive_frame hands
 * back an earlier picture while the packet just sent stays buffered, so the
 * next send returns EAGAIN for good. Measured on hevc: 574 of 600 packets
 * refused and discarded, 12 frames written where 300 were asked for. h264
 * never reorders deeply enough to reach that state, which is why it went
 * unnoticed.
 */
static int drainDecoder(struct StreamInfo *info, AVFrame *frame, int pktFlags,
                        int64_t tcStart, int64_t tcStop, TcState *st){
    int action = FRM_CONTINUE;
    while (action == FRM_CONTINUE && avcodec_receive_frame(info->in_codec_ctx,frame) == 0)
        action = handleFrame(info,frame,pktFlags,tcStart,tcStop,st);
    return action;
}

int transcode( int64_t start, int64_t stop){
    int ret;
    AVFrame *frame;
    int64_t audioTail = 0;
    TcState st = { .fcnt=0, .encodeFails=0, .lastPts=AV_NOPTS_VALUE, .ptsFixups=0 };
    short encodeDead=0;//the encoder gave up on everything
    int decodeFails=0;//consecutive refused packets
    short decodeDead=0;//the decoder gave up on everything
    struct StreamInfo *audioref = getAudioRef();
    struct StreamInfo *videoref = getVideoRef();
    context.audioRef=0;

    if (audioref->inStream)
    		audioTail = av_rescale_q(stop,videoref->inStream->time_base,audioref->inStream->time_base);

    frame = av_frame_alloc();
    if (videoref->out_codec_ctx == NULL){//segments after the first: encoder was flushed and freed
        ret = _initEncoder(videoref,frame);
        if (ret <0)
            return -1;
    }else {//first segment reuses the encoder pre-opened in _initOutputContext
        frame->format = videoref->in_codec_ctx->pix_fmt;
        frame->width = videoref->in_codec_ctx->width;
        frame->height = videoref->in_codec_ctx->height;
    }

    AVPacket *pkt = av_packet_alloc();

    int64_t tcStart = _preTransposeScale(start, videoref);
    int64_t tcStop = _preTransposeScale(stop, videoref);
    audioref->writtenDTS=0;//Start marker
    //int64_t tcStart = start;
    //int64_t tcStop = stop;
    av_log(NULL, AV_LOG_VERBOSE,"Video start:%ld tc:%ld Stop: %ld tc:%ld Audio cutoff: %ld\n",start,tcStart,stop,tcStop,audioTail);

    while (av_read_frame(context.ifmt_ctx, pkt)>=0) {
    	if (pkt->dts == AV_NOPTS_VALUE){
    		av_log(NULL, AV_LOG_VERBOSE,"Skip frame-invalid DTS\n");
    		continue; //Not able
    	}
    	struct StreamInfo *info = getStream(pkt->stream_index);
    	if (!info){
            //unusable packet
            av_packet_unref(pkt);
            continue;
    	}

    	int isVideo = info->type==TYPE_VIDEO;
    	int isAudio = info->type==TYPE_AUDIO;
    	//int isSubtitle = info->type==TYPE_SUBTITLE;



        if (!isVideo){
        	int64_t head = av_rescale_q(context.audio_sync_dts,audioref->inStream->time_base,audioref->inStream->time_base);
        	int64_t tail = av_rescale_q(stop,videoref->inStream->time_base,audioref->inStream->time_base);
        	if (pkt->dts>= head && pkt->dts <= tail){
        		if (isAudio)
        			updateAudioRef(pkt->dts,info);
        		write_packet(info,pkt);
        	}
        	else {
        		char frm=isAudio?'A':'S';
        		av_log(NULL, AV_LOG_VERBOSE,"Drop %c packet - dts:%ld\n",frm,pkt->dts);
                av_packet_unref(pkt);
        	}
        	continue;
        }

        double_t dtime= av_q2d(info->inStream->time_base)*(pkt->dts);//Instream time...

        /* prepare packet for muxing*/
     	_preTransposePacket(pkt, info);
        /*
         * EAGAIN says the decoder still holds output and has NOT taken this
         * packet - frames have to come out before it is offered again. The
         * packet is kept and re-sent, never dropped.
         */
        int action = FRM_CONTINUE;
        ret = avcodec_send_packet(info->in_codec_ctx,pkt);
        if (ret == AVERROR(EAGAIN)){
            action = drainDecoder(info,frame,pkt->flags,tcStart,tcStop,&st);
            if (action == FRM_CONTINUE)
                ret = avcodec_send_packet(info->in_codec_ctx,pkt);
        }
        if (action == FRM_CONTINUE && ret < 0){
            av_log(NULL, AV_LOG_VERBOSE,"Buffer pkt: isKey:%d p:%ld d:%ld [%.3f] dur:%ld\n",pkt->flags, pkt->pts,pkt->dts,dtime,pkt->duration);
            /*
             * A single refused packet is survivable - a stream cut at an open
             * GOP opens with pictures whose references were never decoded. A
             * decoder that refuses everything is not, and used to log one line
             * per packet for the whole file and still exit 0.
             */
            if (++decodeFails >= 64){
                av_log(NULL, AV_LOG_ERROR,"Err: decoder refused %d packets in a row: %s\n",
                       decodeFails,av_err2str(ret));
                av_packet_unref(pkt);
                decodeDead = 1;
                break;
            }
        } else if (action == FRM_CONTINUE){
            decodeFails = 0;
            action = drainDecoder(info,frame,pkt->flags,tcStart,tcStop,&st);
        }
        if (action == FRM_STOP){
            av_packet_unref(pkt);
            break;
        }
        if (action == FRM_DEAD){
            av_packet_unref(pkt);
            encodeDead = 1;
            break;
        }

        av_packet_unref(pkt);
    }
    av_packet_unref(pkt);
    av_packet_free(&pkt);
    if (!encodeDead){
        flushFrames(videoref,frame,tcStart,tcStop,&st);
        flushPackets(videoref,tcStop);
    } else if (videoref->out_codec_ctx){
        avcodec_free_context(&videoref->out_codec_ctx);//nothing left to drain
    }
    videoref->out_codec_ctx=NULL;
    avcodec_flush_buffers(videoref->in_codec_ctx);
    av_frame_free(&frame);
    pushTailAudio();
    if (st.ptsFixups)
        av_log(NULL, AV_LOG_INFO,"Timestamps: %d frames carried no usable order - the source is not in display order\n",
               st.ptsFixups);
    //a dead encoder or decoder is a failed cut - say so rather than leaving a
    //short file that looks finished
    return (encodeDead || decodeDead) ? -1 : 1;
}

int split(int64_t start, int64_t stop){
	AVPacket pkt;
	struct StreamInfo *audioStream = getAudioRef();
	struct StreamInfo *videoStream = getVideoRef();
	//struct StreamInfo *streamInfo;
	int64_t check;
	int64_t zeroVDTS=0;
	int64_t zeroADTS=0;
	short flag =0;
	int64_t cnt=0;

	while (av_read_frame(context.ifmt_ctx, &pkt)>=0) {
		int isVideo = videoStream->srcIndex==pkt.stream_index;
		int isAudio = audioStream->srcIndex==pkt.stream_index;

		if (isVideo){
			 //streamInfo = videoStream;
			 check = pkt.dts;
			 if ((pkt.flags & AV_PKT_FLAG_KEY) && flag==0){
				 flag=1;
			 }
		}else if (isAudio) {
			 //streamInfo = audioStream;
			 check = av_rescale_q(pkt.dts,audioStream->inStream->time_base,videoStream->inStream->time_base);
		}
		else {
			av_packet_unref(&pkt);
			continue;
		}

		if (check < start || !flag){
			av_packet_unref(&pkt);
			continue;
		}
		if (check >stop){
			av_packet_unref(&pkt);
			break;
		 }
		int64_t p1 = pkt.pts;
        int64_t d1 = pkt.dts;
        if (isVideo){
        	//d1=zeroVDTS;
        	zeroVDTS=(int64_t)(cnt*videoStream->deltaDTS);
        	cnt++;
        }else if (isAudio){
        	//d1=zeroADTS;
        	zeroADTS+=pkt.duration;
        	//p1=d1;
        }
    	pkt.dts=d1;
    	pkt.pts=p1;
	    int64_t delta = p1-d1;
	    int64_t dur = pkt.duration;
	    int64_t calcDTS = isVideo?zeroVDTS-pkt.duration:zeroADTS-pkt.duration;
	    int64_t diff = d1-calcDTS;
        char type = isVideo?'V':'A';
		av_log(NULL, AV_LOG_VERBOSE,"%c) P:%ld, D:%ld(%ld),diff:%ld delta: %ld, dur:%ld\n",type,p1,d1,calcDTS,diff,delta,dur);
       int ret = av_interleaved_write_frame(context.ofmt_ctx, &pkt);
       if (ret < 0) {
           av_log(NULL, AV_LOG_ERROR,"Err: Error muxing packet\n");
          return ret;
	   }

	}
	return 1;
}

/** decode the input stream, display its data **/
int dumpDecodingData(void){
    struct StreamInfo *streamInfo;
    struct StreamInfo *audioStream = getAudioRef();
    struct StreamInfo *videoStream = getVideoRef();
	char frm;
    AVFrame *frame;
    AVPacket *pkt = av_packet_alloc();
    frame = av_frame_alloc();

    while (av_read_frame(context.ifmt_ctx, pkt)>=0) {

        int isVideo = videoStream->srcIndex==pkt->stream_index;
        if (isVideo) {
            streamInfo = videoStream;
            if (pkt->flags & AV_PKT_FLAG_KEY)
                frm='I';
            else
                frm='v';
        }else {//Audio
            frm='*';
            streamInfo = audioStream;
        }
        int64_t streamOffset = streamInfo->inStream->start_time;
        double_t dtsCalcTime = av_q2d(streamInfo->outStream->time_base)*pkt->dts;
        double_t ptsCalcTime = av_q2d(streamInfo->outStream->time_base)*pkt->pts;
        double_t xxx = av_q2d(streamInfo->inStream->time_base)*(pkt->dts-streamOffset);

        av_log(NULL, AV_LOG_INFO,"%ld [%c] P:%ld  D:%ld Pt:%.3f Dt:%.3f Time:%.3f size:%d dur:%ld flags:%d\n",streamInfo->outStream->nb_frames,frm,pkt->pts,pkt->dts,ptsCalcTime,dtsCalcTime,xxx,pkt->size,pkt->duration,pkt->flags);

        if (isVideo && context.muxMode==MODE_DUMPFRAMES) {
            int ret;
            if ((ret = decode(streamInfo->in_codec_ctx,pkt,frame)) == 0) {
                char ptype = av_get_picture_type_char(frame->pict_type);
                double_t fptime= av_q2d(streamInfo->outStream->time_base)*(frame->pts - streamInfo->inStream->start_time);
                //DTS is always==PTS- since its decoded...
                av_log(NULL, AV_LOG_INFO,"%ld)FRM key: %d(%d) type:%c,pts:%ld time:%.3f\n",(int64_t)streamInfo->in_codec_ctx->frame_num,AVFRAME_KEYFRAME(frame),pkt->flags,ptype,frame->pts,fptime);
            }else {
                double_t dtime= av_q2d(streamInfo->outStream->time_base)*(pkt->dts - streamInfo->inStream->start_time);
                av_log(NULL, AV_LOG_INFO,"Buffer pkt: isKey:%d p:%ld d:%ld [%.3f]\n",pkt->flags, pkt->pts,pkt->dts,dtime);
            }
        }

        av_packet_unref(pkt);
    }
    av_packet_free(&pkt);
    av_frame_free(&frame);
    return 1;
}
