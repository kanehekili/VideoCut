#include "vctypes.h"

static int seekAndMux(double_t timeslots[],int seekCount){
	struct StreamInfo *audioStream = getAudioRef();
	struct StreamInfo *videoStream = getVideoRef();
    AVRational time_base = videoStream->inStream->time_base;
    //not in_codec_ctx->framerate: it is 0/1 for av1 in matroska/webm, and a
    //zero fps makes deltaDTS infinite - every transcoded packet then got dts 0
    AVRational framerate = vcSmartFrameRate(videoStream);
    int64_t vStreamOffset = 0;
    int64_t aStreamOffset = 0;
    double_t aStreamStartTime =0.0;
    if (audioStream->inStream){
    	aStreamOffset= audioStream->inStream->start_time;
        vStreamOffset = videoStream->inStream->start_time;
        aStreamStartTime = av_q2d(audioStream->inStream->time_base)*aStreamOffset;
    }
    int64_t startOffset = vStreamOffset - aStreamOffset; //if we don't need it kick it out
    int64_t mainOffset = (vStreamOffset<aStreamOffset)?vStreamOffset:aStreamOffset; //it should be the earlier stream!
    double_t streamOffsetTime = av_q2d(time_base)*startOffset;
    double_t vStreamStartTime = av_q2d(time_base)*vStreamOffset;
    double_t mainOffsetTime = av_q2d(time_base)*mainOffset;
    int64_t duration = videoStream->inStream->duration;
    int res =0;

    context.deltaTotal=0; //cascading rounding for VAR FPS
    double_t fps = (double_t)framerate.num/framerate.den;//same as get_fps
    videoStream->deltaDTS = (videoStream->outStream->time_base.den/fps);
    //objective is to get an audio frame earlier
    //int64_t audioDelta =audioStream->inStream?av_rescale_q(videoStream->deltaDTS, videoStream->outStream->time_base,audioStream->inStream->time_base):0L;
    int64_t videoDelta = av_rescale_q(videoStream->deltaDTS, videoStream->outStream->time_base,videoStream->inStream->time_base);
    
    CutData headBorders={0};
    CutData tailBorders={0};
    
    //Correction for seeking
    int64_t first_dts = max(seekPrimaryOffset(videoStream),0);
    int audioInDen=0;
    int audioOutDen=0;
	if (audioStream->inStream){
		audioInDen = audioStream->inStream->time_base.den;
		audioOutDen = audioStream->outStream->time_base.den;
	}
    av_log(NULL, AV_LOG_INFO,"Mux video - Offset: %ld (%.3f) fps: %.3f audio -offset %ld (%.3f) delta:%ld (%.3f)\n",vStreamOffset,vStreamStartTime,fps,aStreamOffset,aStreamStartTime,startOffset,streamOffsetTime);
    av_log(NULL, AV_LOG_INFO,"First IFrame DTS found: %ld, mainOffset: %ld (%.5f) voutDelta:%.3f\n",first_dts,mainOffset,mainOffsetTime,videoStream->deltaDTS);
    av_log(NULL, AV_LOG_INFO,"Video tbi: %d tbo: %d ; Audio tbi: %d tbo: %d \n",time_base.den,videoStream->outStream->time_base.den,audioInDen,audioOutDen);
    av_log(NULL, AV_LOG_INFO,"Video IN: %s long:%s\n",context.ifmt_ctx->iformat->name,context.ifmt_ctx->iformat->long_name);
    if (context.ofmt_ctx)
        av_log(NULL, AV_LOG_INFO,"Video OUT: %s long:%s\n",context.ofmt_ctx->oformat->name,context.ofmt_ctx->oformat->long_name);

    audioStream->frame_nbr=0;
    videoStream->frame_nbr=0;
    context.refTime=0;

    if (context.muxMode == MODE_SPLIT){//Pure testing
        int64_t ptsStart = ptsFromTime(timeslots[0]+mainOffsetTime,time_base);
        int64_t ptsEnd = ptsFromTime(timeslots[1]+mainOffsetTime,time_base);
        res = split(ptsStart,ptsEnd);
        return res;
    }
    
    //named explicitly: a ">= MODE_DUMP" test here silently swallowed MODE_SMART
    //and dumped the whole file instead of cutting it
    if (context.muxMode == MODE_DUMP || context.muxMode == MODE_DUMPFRAMES){
        res = dumpDecodingData();
        return res;
    }

    int64_t lookback = 5*videoDelta;
    //mpv anchors its timeline at the container start - use the same anchor for the incoming seconds
    double_t containerStart = 0.0;
    if (context.ifmt_ctx->start_time != AV_NOPTS_VALUE)
        containerStart = (double_t)context.ifmt_ctx->start_time/AV_TIME_BASE;
    int i;
    for (i = 0; i < (seekCount); ++i){
        double_t startSecs = timeslots[i];
        double_t endSecs = timeslots[++i];
        if (endSecs < startSecs)
            endSecs=startSecs+duration;

        int64_t ptsStart = ptsFromTime(startSecs+containerStart,time_base);
        int64_t ptsEnd = ptsFromTime(endSecs+containerStart,time_base);
        av_log(NULL, AV_LOG_VERBOSE,"************************\nSearch from %.3f to %.3f pts: %ld - %ld lookback: %ld\n",startSecs,endSecs,ptsStart,ptsEnd,lookback);
        seekHeadGOP(videoStream,ptsStart,&headBorders);//Header GOP
        seekTailGOP(videoStream,ptsEnd,&tailBorders); //TAIL GOP
        
        if (headBorders.start == headBorders.end || tailBorders.start==tailBorders.end){
            av_log(NULL, AV_LOG_ERROR,"Err: Seek times out of range. Aborted\n");
            return -1;
        }
        //OR: AVSEEK_FLAG_BACKWARD / AVSEEK_FLAG_ANY
         if(av_seek_frame(context.ifmt_ctx, videoStream->srcIndex, headBorders.start-lookback,AVSEEK_FLAG_BACKWARD ) < 0){
            av_log(NULL, AV_LOG_ERROR,"Err: av_seek_frame failed.\n");
            return -1;
        }
        avcodec_flush_buffers(videoStream->in_codec_ctx);

        /*
         * audio sync - when transcoding we'll have a pts-dts offset: audiosync must go back (earlier)
         * On no PTS codes like vp9 we calculate it.
         */
        if (context.muxMode == MODE_TRANSCODE){
        	int64_t audioSync=headBorders.pts - headBorders.dts;
        	if (audioStream->inStream){
        		if (videoDelta == 0 && headBorders.pts != AV_NOPTS_VALUE)
        			audioSync = headBorders.pts - headBorders.dts;
        		else
        			audioSync = videoDelta;
        		int64_t secure= headBorders.pts != AV_NOPTS_VALUE?headBorders.pts:headBorders.dts;
        		secure = max(secure - audioSync,0);
        		context.audio_sync_dts= av_rescale_q( secure,videoStream->inStream->time_base, audioStream->inStream->time_base);
        		av_log(NULL, AV_LOG_VERBOSE,"Audio sync @ %ld offset:%ld \n",context.audio_sync_dts,audioSync);
        	}
            res = transcode(headBorders.dts,tailBorders.dts);
        }
        else if (context.muxMode == MODE_SMART){
        	//video starts at the requested frame now, not at the GOP's keyframe,
        	//so the audio window follows the exact border
        	if (audioStream->inStream){
        		int64_t secure = headBorders.pts != AV_NOPTS_VALUE?headBorders.pts:headBorders.dts;
        		secure = max(secure-videoDelta,0);
            	context.audio_sync_dts= av_rescale_q(secure,videoStream->inStream->time_base, audioStream->inStream->time_base);
            	av_log(NULL, AV_LOG_VERBOSE,"Audio sync @ %ld \n",context.audio_sync_dts);
        	}
            res = muxSmart(headBorders,tailBorders);
        }
        else {
        	if (audioStream->inStream){//-1xaudio
            	context.audio_sync_dts= av_rescale_q( headBorders.start-videoDelta,videoStream->inStream->time_base, audioStream->inStream->time_base);
            	av_log(NULL, AV_LOG_VERBOSE,"Audio sync @ %ld \n",context.audio_sync_dts);
        	}
            res = mux1(headBorders,tailBorders);
        }
        if ( res < 0){
            av_log(NULL, AV_LOG_ERROR,"Err: muxing/transcode failed\n");
            return -1;
        }
    }
    return 1;    
}

int calculateVideoLen(double_t timeslots[],int seekCount){
    double_t duration = 0.0;
    int i;
    for (i = 0; i < (seekCount); ++i){
        double_t startSecs = timeslots[i];
        double_t endSecs = timeslots[++i];
        if (endSecs > startSecs)
            duration += (endSecs - startSecs);
        
    }
    av_log(NULL, AV_LOG_INFO,"Video length is about %3.2f seconds\n",duration);
    return duration;
}

/******************** Main helper *************************/
void usage(char *arg){
        printf("usage: %s -i input [options] -s time,time,time,time..... output \n"
               "Remux a media file with libavformat and libavcodec.\n"
               "The output format is guessed according to the file extension.\n"
               "\t-i: the source file\n"
               "\t-s: Set the time in seconds.millis for start & stop of a chunk\n"
        	   //"\t-a: Set the audiostreams indices you'd like to use (e.g -a 1.3.5)"
        	   //"\t-v: Set the videostream you'd like to use (usually not necessary - e.g -v 2)"
        	   //"\t-l: list all streams of the container (use for the -a and -v options)"
        	   "\t-l: Sets up to 3 audio language streams to be used. (e.g -l eng,deu,fra )\n"
               "\t-r: Transcode the parts. Takes some time but is frame exact\n"
               "\t-x: Smart cut. Frame exact like -r, but only the first and last GOP\n"
               "\t    are re-encoded - the rest is copied. Falls back to the fast cut\n"
               "\t    for codecs ffmpeg cannot encode (vc1, wmv3, vp6)\n"
               "\t-e: codec the transcode writes: h264, hevc, av1, vp9, vp8, mpeg2, mpeg1.\n"
               "\t    Without it the container decides, which means h264 for mp4 and mkv\n"
               "\t-a: hardware for the transcode: none (default), auto, vaapi, qsv, nvenc, amf.\n"
               "\t    Falls back to software whenever the card cannot do it\n"
               "\t-m: mute - write no audio at all\n"
               "\t-n: strip subtitles\n"
        	   "\t-z:: Zero audio offset (Opencv hook)\n"
               "\t-d: debug mode\n"
               "\t-tp: decode & list all packets (no cutting)\n"
               "\t-tf: decode & list all packets & frames (no cutting)\n"
               "\n"
               "\tExample:\n"
               "\t./remux5 /home/xxx/Videos/File.m2t -s 386.080,415.760,510.460,529.320 /home/xxx/Videos/Cut.mp4\n"
               "\n"
               "\twill mux the frames between 386 - 415 and 510 - 529 seconds. So the times describe which parts you want in the target. \n"
               "\t Infos @ https://github.com/kanehekili/VideoCut \n", arg);
}

int parseArgs(int argc, char *argv[],double_t array[]) {
  int c,i, count;
  opterr = 0;
  count=0;
  char *tmp;
  while ((c = getopt (argc, argv, "l:s:dmrxzt:i:a:e:cn?")) != -1){
        switch (c){
          case 's':
              i = 0;
              tmp = strtok(optarg,",");
              while (tmp != NULL) {
                array[i++]= atof(tmp);
                tmp = strtok(NULL,","); 
              }
              count=i;
              break;
          case 'd':
            av_log_set_level(AV_LOG_VERBOSE);//DEBUG IS TOO verbose
            context.isDebug=1;
            break;
          case 'm':
        	  context.muteAudio=1;
        	  break;
          case 'n':
        	  context.noSubtitles=1;
        	  break;
          case 'r':
            context.muxMode=MODE_TRANSCODE;
            break;
          case 'x':
            context.muxMode=MODE_SMART;
            break;
          case 'a':
            context.hwMode = vcHwParseMode(strtok(optarg,""));
            if (context.hwMode < 0){
                av_log(NULL, AV_LOG_ERROR,"Err: -a wants none, auto, vaapi, qsv, nvenc or amf\n");
                return -1;
            }
            break;
          case 'e':
            context.targetCodec = vcParseTargetCodec(strtok(optarg,""));
            if (context.targetCodec == AV_CODEC_ID_NONE){
                av_log(NULL, AV_LOG_ERROR,"Err: -e wants h264, hevc, av1, vp9, vp8, mpeg2 or mpeg1\n");
                return -1;
            }
            break;
          case 't':
            tmp = strtok(optarg,"");
            if (!tmp) {
                // argument is required
                usage(argv[0]);
                return -1;
            }
            if (tmp[0]=='f')
                context.muxMode=MODE_DUMPFRAMES;
            else if (tmp[0]=='p')
            	context.muxMode=MODE_DUMP;
            else
                optind--;    
            break;
          case 'i':
            context.sourceFile=strtok(optarg,"");
            break;
          case 'z':
        	 context.calcZeroTime=1;
        	 break;
          case 'l':
              i = 0;
        	  tmp = strtok(optarg,",");
        	  while (tmp != NULL) {
        		  if (i<LANG_COUNT)
        			  lang[i++]= tmp;
        		  tmp = strtok(NULL,",");
        	  }
        	  while (i < LANG_COUNT){
        		  tmp = "nix";
        		  lang[i++]=tmp;
        	  }
        	  break;
          case 'c':
        	  context.muxMode=MODE_SPLIT;
        	  break;
          case '?':
            /*
             * "Err:" on purpose: the caller only surfaces lines carrying that
             * prefix, so a rejected option used to end as exit 22 with nothing
             * in the log to say why - the usage text went to stdout and was
             * swallowed. optopt names the character getopt choked on.
             */
            if (optopt)
                av_log(NULL, AV_LOG_ERROR,"Err: unknown or incomplete option -%c\n",optopt);
            else
                av_log(NULL, AV_LOG_ERROR,"Err: unknown option\n");
            usage(argv[0]);
            return -1;
          default:
            av_log(NULL, AV_LOG_ERROR,"Err: option -%c not understood\n",c);
            return -1;
         }
    }
  
    if (optind < argc){
        context.targetFile = argv[optind];
    }
    return count; 
}
static int shutDown(int ret){
    const AVOutputFormat *ofmt = NULL;
    AVFormatContext *ofmt_ctx = NULL;
    ofmt_ctx = context.ofmt_ctx;
    if (ofmt_ctx == NULL) {
        return ret;
    }

    av_freep(&allStreams);
    av_freep(&context.stream_mapping);
    vcSmartClose();
    vcHwClose();

    ofmt = ofmt_ctx->oformat;
     /* close input */
    avformat_close_input(&context.ifmt_ctx);
     /* close output */
    if (ofmt_ctx && !(ofmt->flags & AVFMT_NOFILE))
        avio_closep(&ofmt_ctx->pb);
    avformat_free_context(ofmt_ctx);
    if (ret != 0 && ret != AVERROR_EOF) {
        av_log(NULL, AV_LOG_ERROR,"Exit with error\n");
        return 1;
    }
    av_log(NULL, AV_LOG_INFO,"*Done*\n");
    return 0;
}


/****************** MAIN **************************/
int main(int argc, char **argv)
{
    double_t timeslots[255];
    int seekCount;
    int ret;

    //allStreams = av_mallocz_array(MAX_STREAM_SIZE,sizeof(*allStreams));
    allStreams = av_calloc(MAX_STREAM_SIZE,sizeof(*allStreams));
    context.isDebug=0;
    context.muteAudio=0;
    context.noSubtitles=0;
    context.calcZeroTime=0;
    context.muxMode = MODE_FAST;
    context.hwMode = HW_NONE;//hardware is opt in, like -x
    context.targetCodec = AV_CODEC_ID_NONE;//the container decides
    context.sourceFile = NULL;
    context.targetFile = NULL;

    
    if (argc < 3) {
        usage(argv[0]);
        return 1;
    }

    context.nprocs = get_nprocs();
    //The seeks slots...
    seekCount = parseArgs(argc,argv,timeslots);
    if (seekCount <0)
        return shutDown(EINVAL);

    if (context.sourceFile == NULL || context.targetFile == NULL){
        av_log(NULL, AV_LOG_ERROR,"Err: No file given!\n");
        return shutDown(ENOENT); 
    }

    printf("Args: %s -> %s \n",context.sourceFile,context.targetFile);

    if ((ret=_setupStreams(&context))<0)
        return shutDown(1);

    /** ENTER MUX **/
    context.videoLen = calculateVideoLen(timeslots,seekCount);
    ret=seekAndMux(timeslots,seekCount);

    if (ret)
        av_write_trailer(context.ofmt_ctx);
    vcHwReportPipeline();
    return shutDown(0);
} 

