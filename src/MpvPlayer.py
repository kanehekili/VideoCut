'''
Created on Dec 20, 2021

@author: Kanehekili
The code is based on 
https://github.com/jaseg/python-mpv
under the
GNU Affero General Public License v3.0
'''
     
from PyQt6.QtCore import Qt,pyqtSlot,pyqtSignal, QByteArray
from PyQt6 import QtCore,QtWidgets
from PyQt6 import QtGui
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
try:
    from PyQt6.QtOpenGL import QOpenGLFramebufferObject
except ImportError:
    QOpenGLFramebufferObject = None  #no offscreen render - the other sources remain

from threading import Condition
import FFMPEGTools,Cutter
from FFMPEGTools import GPUTools
import time,re
import locale

from lib.mpv import (MPV,MpvGlGetProcAddressFn,MpvRenderContext)

Log=FFMPEGTools.Log

BANNER_PATH = FFMPEGTools.OSTools().joinPathes(FFMPEGTools.OSTools().getWorkingDirectory(), "icons", "film-clapper.png")

def get_proc_addr(_, name):
    glctx = QtGui.QOpenGLContext.currentContext()
    if glctx is None:
        return 0
    qb = QByteArray(name)
    addr = int(glctx.getProcAddress(qb))
    return addr

class VideoWidget(QtWidgets.QFrame):
    """ Sized frame for mpv """
    posChanged = pyqtSignal(float,float,float)
    
    def __init__(self, parent):
        QtWidgets.QFrame.__init__(self, parent)
        self._defaultHeight = 518 #ratio 16:9
        self._defaultWidth = 921
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        self.setFrameStyle(QtWidgets.QFrame.Shape.Panel | QtWidgets.QFrame.Shadow.Sunken)
        self.setLineWidth(1)

    def sizeHint(self):
        return QtCore.QSize(self._defaultWidth, self._defaultHeight)

    def updateUI(self,frameNumber,framecount,timeinfo):
        self.posChanged.emit(frameNumber,framecount,timeinfo)

    def setQuiet(self, quiet):
        pass #mpv renders into the window - nothing we can suppress

    def cleanup(self):
        pass #nothing to clean

class VideoGLWidget(QOpenGLWidget):
    posChanged = pyqtSignal(float,float,float)
    onMVPGLUpdate = pyqtSignal()
    def __init__(self, parent,mpv):
        QOpenGLWidget.__init__(self,parent)
        self.mpv=mpv
        self.ctx = None
        self._renderNode = None
        self._defaultHeight = 518  #ratio 16:9
        self._defaultWidth = 921 
        self.onMVPGLUpdate.connect(self.__update)
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.PartialUpdate)
        self._opengl_fbo = None
        self._quiet = False

    
    #called implicitly on creation    
    def initializeGL(self):
        if self.mpv is None:
            return
        addr_c = MpvGlGetProcAddressFn(get_proc_addr)
        self.makeCurrent()        
        kwArgs = {'opengl_init_params': {'get_proc_address': addr_c}}
        hwdec = self.mpv.hwdec
        if isinstance(hwdec, (list, tuple)):
            hwdec = ",".join(hwdec)
        #the render API has no VA display - vaapi's drm route takes the render node fd
        if hwdec.startswith('vaapi'):
            try:
                self._renderNode = open(GPUTools.renderNode(), 'rb+', buffering=0)
                kwArgs['drm_display_v2'] = {'crtc_id':-1, 'connector_id':-1,
                    'atomic_request_ptr':None, 'render_fd':self._renderNode.fileno()}
            except (OSError, TypeError):
                Log.info("no readable render node - vaapi-copy instead")
                self.mpv.hwdec = "vaapi-copy,no"
        self.ctx = MpvRenderContext(self.mpv, 'opengl', **kwArgs)
        self.ctx.update_cb = self.on_update

    def shutdown(self):
        if self.ctx is not None:
            self.ctx.free()
            self.ctx = None
        if self._renderNode:
            self._renderNode.close()
            self._renderNode = None

    def resizeGL(self, w, h):
        self._opengl_fbo = True

    def paintGL(self):
        if self.ctx and self._opengl_fbo:
            sc = self.devicePixelRatio()
            fbo = {'w': int(self.width() * sc), 'h': int(self.height() * sc),
                   'fbo': self.defaultFramebufferObject()}
            self.ctx.render(flip_y=True, opengl_fbo=fbo)

    #runs func with the OSD text and the subtitles out of the picture
    def _withoutOverlays(self, func):
        subtitles = self.mpv.sub_visibility
        self.mpv.sub_visibility = False
        self.mpv.command('show-text', '', 0)  #drops the picture type letter
        try:
            return func()
        finally:
            self.mpv.sub_visibility = subtitles

    #the current frame as a QImage, rendered offscreen at the given size
    def grabFrame(self, width, height):
        if self.ctx is None or QOpenGLFramebufferObject is None:
            return None
        if width < 1 or height < 1:
            return None
        return self._withoutOverlays(lambda: self._renderToFbo(width, height))

    def _renderToFbo(self, width, height):
        self.makeCurrent()
        fbo = QOpenGLFramebufferObject(QtCore.QSize(width, height))
        try:
            self.ctx.render(flip_y=True,
                            opengl_fbo={'w': width, 'h': height, 'fbo': fbo.handle()})
            return fbo.toImage()
        finally:
            del fbo
            self.doneCurrent()

    #what the widget shows right now, at widget size - needs no FBO of our own
    def grabDisplayedFrame(self):
        if self.ctx is None:
            return None
        return self._withoutOverlays(self.grabFramebuffer)

    @pyqtSlot()
    def __update(self):
        if self._quiet:
            return #keyframe search running - don't paint what it passes over
        if self.window().isMinimized():
            self.makeCurrent()
            self.paintGL()
            self.context().swapBuffers(self.context().surface())
            self.doneCurrent()
        else:
            self.update()

    def on_update(self, ctx=None):
        # __update method should run on the thread that creates the
        # OpenGLContext, which in general is the main thread.
        self.onMVPGLUpdate.emit()

    #called from the keyframe thread
    def setQuiet(self, quiet):
        self._quiet = quiet
        if not quiet:
            self.onMVPGLUpdate.emit() #paint where we ended up
    
    def sizeHint(self):
        return QtCore.QSize(self._defaultWidth, self._defaultHeight)

    #Called by MpvPlayer#_onTimePos
    def updateUI(self,frameNumber,framecount,timeinfo):
        self.posChanged.emit(frameNumber,framecount,timeinfo)

    def cleanup(self):
        """Manual cleanup method"""
        if self.ctx is not None:
            self.makeCurrent()
            try:
                self.ctx.free()
            except Exception as e:
                Log.error(f"Error freeing context: {e}")
            self.ctx = None
       
    
class MpvPlayer():
    ERR_IDS=["No video or audio streams selected.","Failed to recognize file format."]
    def __init__(self):
        self.mediaPlayer =None
        self.seekLock=Condition()
        self._frameInfoFunc = None
        self._renderWidget = None
        self._resetState()
    
    def initPlayer(self,container,isVirtual=False):
        kwArgs=self.__baseMpvArgs()
        kwArgs["wid"]=str(int(container.winId()))
        gpuArgs=GPUTools.gpuArgs(isVirtual)
        kwArgs.update(gpuArgs)
        #the vo list is a fallback chain - mpv takes the first one that initializes.
        #gpu-next leads on nvidia only, where it is proven. In software mode the gpu
        #VO is no option at all: it probes egl, then drm - which wants DRM master,
        #is refused and takes the process down instead of raising - and then vulkan.
        #xv and x11 need no GL, which keeps us alive on VMs without DRI3.
        if gpuArgs["hwdec"] == "nvdec_copy":
            kwArgs["vo"] = "gpu-next,gpu,xv,x11"
        elif "gpu-dumb-mode" in gpuArgs:
            kwArgs["vo"] = "xv,x11"
        else:
            kwArgs["vo"] = "gpu,xv,x11"
        try:
            self.mediaPlayer = MPV(**kwArgs)
        except Exception:
            Log.exception("mpv init failed with vo=%s - falling back to software VO"%kwArgs["vo"])
            kwArgs["vo"] = "x11"
            self.mediaPlayer = MPV(**kwArgs)
        self._hookEvents()
        return self.mediaPlayer
    
    def initGLPlayer(self,isVirtual=False):
        #stripes when using file explorer (initial call without file)
        kwArgs=self.__baseMpvArgs()
        kwArgs.update(GPUTools.gpuArgs(isVirtual))
        try:
            self.mediaPlayer = MPV(**kwArgs)
        except Exception:
            #vo has to stay libmpv here - the render context only gets frames from
            #that VO - so unlike initPlayer there is no vo chain to fall back on.
            #Retry with the software rendering options gpuArgs sets when virtual.
            Log.exception("mpv init failed - retrying with software rendering")
            kwArgs["gpu-dumb-mode"] = 'yes'
            kwArgs["vd-lavc-dr"] = 'no'
            self.mediaPlayer = MPV(**kwArgs)
        self._hookEvents()
        return self.mediaPlayer

    '''
    Profile low-latency: 
     audio-buffer=0
     vd-lavc-threads=1
     cache-pause=no
     demuxer-lavf-o-add=fflags=+nobuffer
     demuxer-lavf-probe-info=nostreams
     demuxer-lavf-analyzeduration=0.1
     video-sync=audio
     interpolation=no
     video-latency-hacks=yes
     stream-buffer-size=4k

    Performance:
    The higher the demuxeroffset, the better the "step" seek, but the worse the fast slider seek.
    Offset should be 0.1 for fast seek and 1.5 to 2.5 for slow seek (especially mpgts)
    '''    
    def __baseMpvArgs(self):
        return {"hwdec":"no", #_gpuArgs decides - never "auto-safe", that probes nvdec
            "vo":"libmpv", #depends on backend - see below
            #video_sync="display-desync", #no effect on mkv/vc1
            "log_handler":self._passLog,
            "loglevel" : 'error',
            "input_vo_keyboard" : False,  #We'll take the qt events
            "pause" : True,
            "mute" : 'yes',
            "video_latency_hacks" : "yes", #no avail sbtx
            "audio" : "no", #this improves seeking
            "video_sync" : "desync", #improves seeking instead of audio = off
            #"initial_audio_sync" : "no", check this as an alternative
            "keep_open" : "always",
            #"rebase_start_time" : 'yes',  #default, no will show the real time
            #"hr_seek_framedrop" : 'no',  #yes=default, no=no effect on seek on mts
            #"stream_buffer_size" : '256MiB',#Works for uhd (dimensions>1920xx)
            #"deinterlace" : "yes",        #needed for m2t if interlaced...
            #"index" : "recreate",         #test for m2t
            #"demuxer_lavf_probescore" : 100, #not working with mpg
            "demuxer_lavf_analyzeduration" : 100.0,
            #"demuxer_backward_playback_step" : 1024, #no help
            #"video_sync" : "display-desync", #no help
            #"demuxer_lavf_probesize" : 1000, #won't load any mpg2 stream
            #"demuxer_lavf_probe_info" : 'yes',#not working on m2ts either
            "hr_seek" : 'yes',            #yes for slider search
            "hr_seek_demuxer_offset" : self._demuxOffset, #offset too large (2.1) will slow everything down, only if hr_seek is true
            #video_aspect_override" : "16:9, #works,but not necessary
            #demuxer_lavf_hacks" : 'yes', #test for m2t -no won't help 
            #the follwing entries enable mts back seeking: (https://github.com/mpv-player/mpv/issues/4019#issuecomment-747853186)
            "cache" : 'yes',
            "demuxer_seekable_cache" : 'yes',
            #no valid for libmpv < 0.30:
            "demuxer_max_back_bytes" : '500MiB',
            #"demuxer_cache_wait" : 'no', #if yes remote files take too long...
            "demuxer_max_bytes" : '500MiB',
            "video_reversal_buffer": "500MiB",
            #"demuxer_backward_playback_step" : 180,
            "volume" : 100,
            #"gpu_context":'x11egl',  # Or explicitly specify 'egl', 'x11', etc.
            "opengl_early_flush":'yes'
            }
    
    def _resetState(self):
        self.framecount=0
        self.fps=25.0
        self.duration=0.0
        self._timePos=0.0
        self._demuxOffset=0.1
        self.isReadable=False
        self.play_func=None
        self._lastDispatch=0.0
        self.lastError=""
        self._readyMsgCount=0
        self._frameOffset=0
        self._ptsShift=0.0
        self._audioIndex="auto"
        self._fastSearch=False
        self._keyFrameGop=0.0
        self._isTransportStream=False
        self._hwdecReported=None
    
    def _hookEvents(self):
        ver = self.mpvVersion()
        res= re.findall(r'\d+',ver)
        nbr = 100*int(res[0])+int(res[1])
        if nbr>30:
            self.mediaPlayer.demuxer_max_back_bytes='150M'
            self.mediaPlayer.demuxer_max_bytes = '150M'
            self.mediaPlayer.demuxer_cache_wait='no'
            Log.info("applied demuxer settings for mpv > 3.x")
        
        observe=[]#"seeking","time-pos"...
        #ignore=["mouse-pos",""]
        #observe = [p for p in self.mediaPlayer.property_list if p not in ignore]
        for prop in observe:
            self.mediaPlayer.observe_property(prop, self._onPropertyChange)
            
        self.mediaPlayer.observe_property("time-pos",self._onTimePos) #messes up timing!
        self.mediaPlayer.observe_property("eof-reached",self._onPlayEnd)
        #mostly wrong: self.mediaPlayer.observe_property("estimated-frame-count",self._onFramecount)
        self.mediaPlayer.observe_property("video-frame-info",self._onFrameInfo)
        self.mediaPlayer.observe_property("hwdec-current",self._onHwdecChanged)

    def _onHwdecChanged(self,_name,value):
        """the decoder actually in use - mpv falls back on its own, silently"""
        if not value or value == self._hwdecReported: # None on load and teardown, twice per file
            return
        self._hwdecReported = value
        if value == 'no':
            requested = self.mediaPlayer.hwdec
            if isinstance(requested, (list, tuple)):
                requested = ",".join(requested)
            Log.info("Decoder: software (%s requested)", requested)
        else:
            Log.info("Decoder: %s", value)
        
  
    def open(self,filePath):
        try:     
            #Very verbose: self.mediaPlayer.register_event_callback(self._oncallback)
            self._resetState()
            self.mediaPlayer.loadfile(filePath)
            self._getReady()
        except Exception as __:
            Log.exception("Open mpv file")

    #Test, not activated    
    def _oncallback(self,callback):
        print("callback:",callback)#.event_id,">",callback.event.level)
        print(callback["event"])
        
    def close(self):
        if self.mediaPlayer:
            self.mediaPlayer.quit()
            
    def changeSettings(self,key,value):
        if self.mediaPlayer:
            if key=="subtitle":
                Log.info("Setting mpv.sid = %d", int(value))
                self.mediaPlayer.sid=int(value)
                
    def getCurrentFrameNumber(self):
        return int(round(self.timePos()*self.fps,0))
        
    def validate(self):
        pass #ffmpeg can read it ..

    def calcPosition(self,frameNumber):
        return frameNumber/self.fps
  
    #the per stream lookback, 0.1 unless tweakTansportStreamSettings or tweakMPG
    #raised it. Forcing 0.1 here left mpegts seeking with the value the tweak
    #exists to avoid: the frame step then does not move at all on long GOPs.
    def __demuxFast(self):
        self.mediaPlayer.hr_seek_demuxer_offset=self._demuxOffset
    
    def __demuxReset(self):
        self.mediaPlayer.hr_seek_demuxer_offset=self._demuxOffset
        
    #performance tweak: fastseek should have a low demuxer seek offset: tune if fast seek.
    #exact=True ignores Quick Search: a keyframe only seek lands anywhere in the
    #GOP, so "goto frame n" would snap back and a one frame step never moves
    def seek(self,frameNumber,exact=False):
        if self.mediaPlayer.seeking is None:
            Log.error("No seek! Aborting")
            return

        secs = self.calcPosition(frameNumber)#hack
        #ts =self._timeAsString(secs)
        #print("§<<<<seek secs: %.3f %d >%s"%(secs,frameNumber,ts))
        self.__demuxFast()
        
        '''
        #Video editor should be precise - don't compromise speed for accuracy"
         '''
        mode = "absolute" if self._fastSearch and not exact else "absolute+exact"

        self._seekAndWait(secs,mode)

    #using dialStep with relative leads to different timestamps... 
    def seekStep(self,dialStep,dialMode=False):
        if self.mediaPlayer.seeking:
            # MPV is busy - ignore
            return
        step=int(dialStep)
        self.__demuxFast()
        if step == 1:
            self.mediaPlayer.frame_step()
            return self.__demuxReset()
        if step == -1:
            self.mediaPlayer.frame_back_step()
            return self.__demuxReset()
        if dialMode:
            fix=0.4*dialStep*dialStep
            nxt=(dialStep/self.fps)*fix
        else:
            nxt=(dialStep/self.fps)
            
        if step > 0:
            if self.timePos()+nxt>self.duration:
                return self.__demuxReset()
        else:
            if self.timePos()>self.duration:
                nxt=-1/self.fps*1.8
                
        self.mediaPlayer.seek(nxt,"relative+exact")
        self.__demuxReset()
        #print("seek dial %d step1 %f time:%f dur:%f"%(dialStep,nxt,self.timePos(),self.duration))

    #mpv finishes a seek asynchronously. _waitSeekDone starts observing "seeking" only
    #after the seek was issued, and mpv answers with the current value - so it can return
    #before the seek even started, and the next seek swallows it. Listening for
    #playback-restart before the command is issued has no such race.
    def _seekAndWait(self, *args):
        try:
            with self.mediaPlayer.prepare_and_wait_for_event("playback-restart", timeout=3):
                self.mediaPlayer.seek(*args)
        except Exception:
            Log.warning("Seek did not complete: %s", str(args))

    #ctrl+left/right: jump to the next/previous I frame
    KEYFRAME_NUDGE = 0.01       #enough to make mpv skip to the adjacent keyframe
    KEYFRAME_GOP_NUDGE = 0.5    #fraction of the learned gop, mpegts ignores smaller ones
    KEYFRAME_GOP_LIMIT = 1.25   #a bigger jump means we skipped a keyframe
    KEYFRAME_JUMP_MIN = 2.0     #mpv ignores shorter backwards seeks on mpegts (~1.5s)
    KEYFRAME_JUMP_GOPS = 3.0
    KEYFRAME_WINDOW = 2.0       #jump back that far if the cheap seeks refuse to move
    KEYFRAME_WINDOW_MIN = 0.5
    KEYFRAME_WINDOW_MAX = 32.0

    #runs in the KeyFrameThread - seeking in the main thread blocks mpv's render
    #callback (VideoGLWidget) and wedges the player: backwards seeks stop working
    def seekKeyFrame(self, forward):
        if self.mediaPlayer.seeking:
            # MPV is still busy - wait for it instead of dropping the key
            self._waitSeekDone()
        if forward:
            self._seekAndWait(self.KEYFRAME_NUDGE, "relative+keyframes")
        else:
            self._seekPreviousKeyFrame()

    #mpv has no "previous keyframe" seek. Every container but mpegts lands on the keyframe
    #before a tiny nudge, so that is all the others ever need. Transport streams ignore a
    #nudge that small and their demuxer refuses short backwards seeks outside its cache,
    #so they get two more tries first: both use keyframe seeks only, each of which decodes
    #a single frame. Only when those fail do we fall through to the walk - it seeks
    #exactly, and on mpegts one exact seek decodes 1.5s of video (hr_seek_demuxer_offset)
    #and stalls weak machines, so it stays the last resort.
    def _seekPreviousKeyFrame(self):
        start = self.mediaPlayer.time_pos
        if start is None or start <= self.KEYFRAME_NUDGE:
            return  # we are at the start of the video
        #a tiny nudge is correct by construction: mpv lands on the keyframe before it
        if self._keyFrameStep(start, self.KEYFRAME_NUDGE, "absolute+keyframes"):
            return
        if self._isTransportStream:
            #the gop we measured. Keyframe seeks that fail do not move, so they cost
            #nothing on screen - but only try it while the target is still cached
            if self._keyFrameGop > 0 and self._isCached(start - self._keyFrameGop):
                if self._keyFrameStep(start, self.KEYFRAME_GOP_NUDGE * self._keyFrameGop,
                                      "absolute+keyframes", True):
                    return
            if self._cheapWalkToPreviousKeyFrame(start):
                return
        self._walkToPreviousKeyFrame(start)

    #jump back with a cheap keyframe seek - far enough that mpv really seeks - and step
    #forward to the last keyframe before start. Every seek here decodes a single frame
    def _cheapWalkToPreviousKeyFrame(self, start):
        jump = self.KEYFRAME_JUMP_MIN
        if self._keyFrameGop > 0:
            jump = max(jump, self.KEYFRAME_JUMP_GOPS * self._keyFrameGop)
        self._seekAndWait(max(0, start - jump), "absolute")
        prev = self.mediaPlayer.time_pos
        if prev is None or prev >= start - self.KEYFRAME_NUDGE or not self._isKeyFrame():
            return False
        while True:
            self._seekAndWait(self.KEYFRAME_NUDGE, "relative+keyframes")
            pos = self.mediaPlayer.time_pos
            if pos is None or pos >= start - self.KEYFRAME_NUDGE:
                break
            prev = pos
        pos = self.mediaPlayer.time_pos
        if pos is not None and abs(pos - prev) > self.KEYFRAME_NUDGE:
            #we stepped past start - snap back onto the keyframe before it
            self._seekAndWait((prev + pos) / 2.0, "absolute")
        return self._acceptKeyFrame(start, True)

    #step back and accept it only if we really landed on an I frame
    def _keyFrameStep(self, start, delta, mode, limit=False):
        self._seekAndWait(max(0, start - delta), mode)
        return self._acceptKeyFrame(start, limit)

    def _acceptKeyFrame(self, start, limit=False):
        pos = self.mediaPlayer.time_pos
        if pos is None or pos >= start - self.KEYFRAME_NUDGE or not self._isKeyFrame():
            return False
        if limit and self._keyFrameGop > 0 and (start - pos) > self.KEYFRAME_GOP_LIMIT * self._keyFrameGop:
            return False  # we jumped over a keyframe
        self._keyFrameGop = start - pos
        return True

    def _isKeyFrame(self):
        info = self.mediaPlayer.video_frame_info
        if not info or "picture-type" not in info:
            return True  # mpv can not tell us - trust the seek
        return info["picture-type"] == "I"

    #the demuxer caches only what it has read, and it reads forward only
    def _isCached(self, timePos):
        state = self.mediaPlayer.demuxer_cache_state
        if not state:
            return True  # no cache info - just try
        for span in state.get("seekable-ranges") or []:
            begin = span.get("start")
            end = span.get("end")
            if begin is not None and end is not None and begin <= timePos <= end:
                return True
        return False

    def _walkToPreviousKeyFrame(self, start):
        window = self.KEYFRAME_WINDOW
        if self._keyFrameGop > 0:
            window = max(self.KEYFRAME_WINDOW_MIN, 2.0 * self._keyFrameGop)
        while window <= self.KEYFRAME_WINDOW_MAX:
            prev = self._lastKeyFrameBefore(start, window)
            if prev is not None:
                self._seekAndWait(prev, "absolute+exact")
                #remember the gop - it drives the cheap seek and keeps the walk short
                self._keyFrameGop = start - self.mediaPlayer.time_pos
                return
            if window >= start:
                #we jumped to the very beginning: the first frame of a playable file is
                #a keyframe, so that is our target
                self._seekAndWait(0, "absolute+exact")
                return
            window *= 4

    #jump back one window and step forward through the keyframes: the last one before
    #start is our target. None means the window was too small - we landed inside our own
    #gop and never passed a keyframe, so prev would not be a keyframe at all.
    def _lastKeyFrameBefore(self, start, window):
        self._seekAndWait(max(0, start - window), "absolute+exact")
        pos = self.mediaPlayer.time_pos
        if pos is None or pos >= start - self.KEYFRAME_NUDGE:
            return None
        found = None
        while True:
            self._seekAndWait(self.KEYFRAME_NUDGE, "relative+keyframes")
            pos = self.mediaPlayer.time_pos
            if pos is None or pos >= start - self.KEYFRAME_NUDGE:
                return found
            found = pos

    #the GL widget renders our frames - libswscale cannot read a vaapi surface
    def setRenderWidget(self,widget):
        self._renderWidget=widget

    #display size of the decoded frame, (0,0) until the first one arrives
    def videoSize(self):
        params = self.mediaPlayer.video_out_params or {}
        return params.get("dw") or 0, params.get("dh") or 0

    #frames the decoder leaves in GPU memory - every copy mode lands in RAM
    def _isHardwareFrame(self):
        current = self.mediaPlayer.hwdec_current
        if not current or current == "no":
            return False
        return "copy" not in current

    #every way we have to get pixels, best first. mpv leads wherever it can
    #deliver: that is the path 15 years of screenshots were taken with
    def _imageSources(self):
        if self._renderWidget is None:
            return [self._mpvScreenshot]
        fromGL = [lambda: self._renderWidget.grabFrame(*self.videoSize()),
                  self._renderWidget.grabDisplayedFrame]
        if self._isHardwareFrame():
            return fromGL + [self._mpvScreenshot]  #libswscale cannot read the surface
        return [self._mpvScreenshot] + fromGL

    def screenshotImage(self):
        flat = None
        for source in self._imageSources():
            try:
                image = source()
            except Exception:
                Log.exception("screenshot source failed - taking the next one")
                continue
            if image is None or image.isNull():
                continue
            if not self._isFlatImage(image):
                return image
            if flat is None:
                flat = image  #a black frame is a frame - keep it, but keep looking
        if flat is None:
            raise Exception("no screenshot source delivered a picture")
        return flat

    #a single color all over means the source rendered nothing we can use
    def _isFlatImage(self, image):
        stepX = max(1, image.width() // 8)
        stepY = max(1, image.height() // 8)
        colors = {image.pixel(x, y)
                  for x in range(0, image.width(), stepX)
                  for y in range(0, image.height(), stepY)}
        return len(colors) < 2

    def _mpvScreenshot(self):
        im=self.mediaPlayer.screenshot_raw(includes="video")
        temp = im.convert('RGBA')
        return QtGui.QImage(
        temp.tobytes('raw', "RGBA"),
        temp.size[0],
        temp.size[1],
        QtGui.QImage.Format.Format_RGBA8888)

    def takeScreenShot(self,path):
        return self.screenshotImage().save(path)
        
    def _onPropertyChange(self,name,pos):
        pass
    
    def _onDuration(self,name,val):
        if val is not None:
            self.duration=val
            Log.info("durance detected:%.3f"%(val))
        
    def _onFrameInfo(self,name,val):
        if val is not None:
            #video-frame-info : {'picture-type': 'I', 'interlaced': False, 'tff': False, 'repeat': False}
            self.mediaPlayer.show_text(val['picture-type'],'0x7FFFFFFF') #32bit max
    
    def setFPS(self,newFPS):
        self.fps=newFPS
        self.framecount=self.duration*newFPS #framecount prop not reliable
        #often a difference between the mpv fps and the fmmpeg fps
        property_name='container-fps-override' if self.mediaPlayer.mpv_version_tuple >= (0,39,0) else 'fps'
        self.mediaPlayer[property_name]=newFPS
    
    '''            
    def _onFps(self,name,val):
        if val is not None:
            Log.info("fps detected: %.5f"%(val))
            self.mediaPlayer.unobserve_property("estimated-vf-fps",self._onFps)
            self.setFPS(val)
    '''
    
    def _onTimePos(self, name, val):
        if val is None:
            return
        
        self._timePos=val
        if not self._frameInfoFunc:
            return

                # More aggressive throttling during seeking
        if self.mediaPlayer.seeking:
            # Limit updates to 15 FPS during seeks
            min_interval = 1.0 / 15.0
        elif not self.mediaPlayer.pause:
            # Normal throttling during playback
            min_interval = 1.0 / self.fps
        else:
            # No throttling when paused
            min_interval = 0
        
        if min_interval > 0:
            now=time.monotonic()
            if now-self._lastDispatch < (1/self.fps):
                return
            self._lastDispatch=now
        frameNumber=self.getCurrentFrameNumber()
        
        #ts =self._timeAsString(val)
        #print("§>>>TS:",val," fn:",frameNumber," real time:",ts," calc:",self.timePos())
        self._frameInfoFunc(frameNumber,self.framecount,self.cutTimePos()*1000) #display container time - consistent with the cut list
    
    #pure debug info
    def _timeAsString(self,val):
        s = int(val*1000/1000)
        ms = int(val*1000 % 1000)
        return '{:02}:{:02}:{:02}.{:03}'.format(s // 3600, s % 3600 // 60, s % 60, ms)   
    
    def _onPlayEnd(self,name,val):
        if val == True and self.play_func:
            self.play_func(False)

    def _onSeek(self,__name,val):
        if val==False:
            with self.seekLock:
                self._seekFlag = True
                self.seekLock.notify()
            self.mediaPlayer.unobserve_property("seeking",self._onSeek)
   
    def _waitSeekDone(self):
        with self.seekLock:  
            self._seekFlag = False
            self.mediaPlayer.observe_property("seeking",self._onSeek)
            self.seekLock.wait(timeout=3)
            #self.seekLock.wait_for(lambda: self._seekFlag, timeout=3)
    
    def _getReady(self):
        self.mediaPlayer.observe_property("estimated-vf-fps", self._onReadyWait)
        self.mediaPlayer.observe_property("duration", self._onReadyWait)
        self.seekLock=Condition()
        with self.seekLock:
            res = self.seekLock.wait(timeout=15.0)#networking=15
            broken = len(self.lastError)>0
            #print("ready: %d, broken:%s"%(res,self.lastError))
            self.isReadable=res and not broken 

    def _onReadyWait(self,name,val):
        if val is not None:
            with self.seekLock:
                    self.mediaPlayer.unobserve_property(name,self._onReadyWait)
                    if name == "estimated-vf-fps":
                        self.setFPS(val)
                    else:
                        self._onDuration(name, val)
                    self._readyMsgCount+=1
                    if self._readyMsgCount == 2:
                        self._readyMsgCount=0;
                        self.seekLock.notify()
    
    def _passLog(self,__loglevel, component, message):
        msg='{}: {}'.format(component, message)
        Log.error(">%s",msg)
        with self.seekLock:
            if message in self.ERR_IDS:
                self.lastError=message
                self.seekLock.notifyAll()
                    
    def timePos(self):
        return self._timePos-self._frameOffset/self.fps #mpg mpv bug workaround
        #return self._timePos

    #container timestamp of the displayed frame - use this for cut marks.
    #mpv's timeline runs ahead of the container if the first packet yields no frame
    def cutTimePos(self):
        return self.timePos()+self._ptsShift
       
    def isValid(self):
        return self.mediaPlayer.seekable
    
    def connectTo(self,func):
        self._frameInfoFunc=func
    
    #tweak for transport streams
    def tweakTansportStreamSettings(self,isInterlaced):
        Log.info("Transport stream. Setting seek offset to high and interlacing: %d"%(isInterlaced))
        self._demuxOffset=1.5#Solution for mpegts seek
        self._isTransportStream=True #its seeking needs extras - see _seekPreviousKeyFrame

    #set for every file: in GL mode one mpv serves the whole session, so a
    #property left on the previous file stays on
    def setDeinterlace(self,isInterlaced):
        self.mediaPlayer.deinterlace="yes" if isInterlaced else "no"

    def tweakUHD(self):
        Log.info("UHD, set stream size")
        self.mediaPlayer.stream_buffer_size='255MiB'

    def resetStreamBuffer(self):
        self.mediaPlayer.stream_buffer_size='128KiB'#mpv default
 
    def tweakVC1(self):
        Log.info("Set VC1 codec in MPV explictly")
        self.mediaPlayer.hwdec_codecs="vc1" 
        
    def resetCodecs(self):
        #self.mediaPlayer.hwdec_codecs = "h264,hevc,vp8,vp9,av1,mpeg2video,mpeg4,vc1"
        self.mediaPlayer.hwdec_codecs ="all"
 
    def tweakMPG(self):
        Log.info("MP2: Setting frame offset in mpg (mpv bug) and seek offset to high")
        self._frameOffset=1
        self._demuxOffset=1.5 #mpeg step seek

    #correction for files whose first packet decodes to nothing (e.g. VC1 MakeMKV rips)
    def tweakDecodeShift(self,shift):
        if shift > 0.0:
            Log.info("Cut timestamps will be corrected by %.3fs (mpv timeline runs ahead of container)"%(shift))
        self._ptsShift=shift
    
    def setAudioIndex(self,intIndex):
        self._audioIndex=str(intIndex)
     
    def setFastSliderSearch(self,fastSearching):
        self._fastSearch = fastSearching
        
    def togglePlay(self):
        if self.mediaPlayer is None:
            return False
        if self.mediaPlayer.eof_reached:
            return False
        
        playing = self.mediaPlayer.pause #property
        if playing:
            #self.mediaPlayer.audio="auto" #TODO: Doesnt work, get first valid stream!
            self.mediaPlayer.audio=self._audioIndex
            self.mediaPlayer["mute"]="no" #option
        else:
            self.mediaPlayer["mute"]="yes"
            self.mediaPlayer.audio="no"
        self.mediaPlayer.pause=not playing
        return playing        
 
    def mpvVersion(self):
        return self.mediaPlayer.mpv_version
 
    #relevant if we reach end while playing
    def syncPlay(self,func):
        self.play_func=func
        
    def syncToStart(self):
        self.seek(0)
        self._onTimePos("timepos", self.timePos())

class MpvPlugin():
    def __init__(self,iconSize):
        self.mpvWidget=None
        self.player=None
        self.iconSize=iconSize
        self.controller=None #VCControl
        self.sliderThread=SliderThread(self.onSeek)
        self.keyFrameThread=KeyFrameThread(self.onKeyFrame)
        self.audioLanguages=[]
        self.audioMapping={}
        self.virtualGPU=False
        
    def initPlayer(self,filePath, streamData):
        locale.setlocale(locale.LC_NUMERIC, 'C')
        self.__setupPlayer()

        self.player.open(filePath)
        if not self.player.isReadable:
            raise Exception(self.player.lastError)
        #check stream data for exact one video stream
        self._tweakStream(streamData)  
        self._sanityCheck(streamData)
        self.player.syncPlay(self.markStopPlay)
        return self.player

    def gpuMode(self,isVirtualGPU):
        self.virtualGPU=isVirtualGPU

    def validate(self):
        if self.player:
            return self.player.validate()
        raise Exception('Invalid file')       
    
    def closePlayer(self):
        pass
        
    def shutDown(self):
        self.sliderThread.stop()
        self.keyFrameThread.stop()
        self.mpvWidget.cleanup()
    
    def createWidget(self,showGL,parent):
        self.showGL=showGL;
        if showGL:
            Log.info("create GL Widget")
            return self._createGLWidget(parent)
        Log.info("create X11 Widget")
        return self._createPlainwidget(parent)
    
    def _createPlainwidget(self,parent):
        self.mpvWidget=VideoWidget(parent)
        self.mpvWidget.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.mpvWidget.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        return self.mpvWidget        
    
    def _createGLWidget(self,parent):
        self.player= MpvPlayer()
        mpv=self.player.initGLPlayer(self.virtualGPU)
        self.mpvWidget=VideoGLWidget(parent,mpv)
        self.player.setRenderWidget(self.mpvWidget)
        self.player.connectTo(self.mpvWidget.updateUI) #GL connect
        return self.mpvWidget
    
    def __setupPlayer(self):
        if self.showGL:
            return #already happened - GPUTools.gpuArgs ran at initGLPlayer time
        if self.player: #Non GL connect
            self.player.close()
        self.player= MpvPlayer()
        self.player.initPlayer(self.mpvWidget,self.virtualGPU)
        self.player.connectTo(self.mpvWidget.updateUI)
    
    def setCutEntry(self,cutEntry):
        pilImage = self.player.screenshotImage()
        cutEntry.timePosMS=self.player.cutTimePos()*1000 #container time of the displayed frame
        cutEntry.pix = self._makeThumbnail(pilImage)
    
    def info(self):
        data={}
        if self.player is not None:
            data["Mpv version"] = self.player.mpvVersion()
            data["Mpv dur"]=str(self.player.duration)
        return data
    
    def _makeThumbnail(self,qImage):
        pix = QtGui.QPixmap.fromImage(qImage)
        pix = pix.scaledToWidth(self.iconSize, mode=Qt.TransformationMode.SmoothTransformation)
        return pix       

    def _tweakStream(self,streamData):
        if streamData is None:
            return
        #Transport stream handling:
        videoInfo = streamData.getVideoStream() 
        isUHD = float(videoInfo.getWidth())>3000.0
        interlaced = streamData.interlaced
        self.player.setDeinterlace(interlaced)
        if streamData.isTransportStream() or interlaced:
            self.player.tweakTansportStreamSettings(interlaced)
        if isUHD:
            self.player.tweakUHD()
        else:
            self.player.resetStreamBuffer()
        if streamData.isVC1Codec():
            self.player.tweakVC1()
            #only VC1 misassociates timestamps when the first packet yields no frame
            self.player.tweakDecodeShift(streamData.decodeStartShift())
        else:
            self.player.resetCodecs()
            self.player.tweakDecodeShift(0.0)
        if streamData.isMPEG2Codec():
            self.player.tweakMPG()

    def _sanityCheck(self,streamData):
        if streamData is None:
            return
        duration = streamData.formatInfo.getDuration()
        videoInfo = streamData.getVideoStream()   
        audioInfo = streamData.getAudioStream()
        if audioInfo:
            self.player.setAudioIndex(audioInfo.slot)        
        ff_fps= videoInfo.frameRateMultiple()
        ff_FrameCount = round(ff_fps*duration)
        
        frameCount= self.player.framecount
        if not frameCount:
            frameCount=0
        fps=self.player.fps
        if not fps:
            fps=1.0
        #rot = streamData.getRotation()
        #ratio = streamData.getAspectRatio()
        Log.info("Analyze MPV frameCount:%d fps:%.3f /FFMPEG frameCount:%d fps:%.3f"%(frameCount,fps,ff_FrameCount,ff_fps))   
        
        fps_check= abs(self._secureDiv(self.player.fps,ff_fps)-1)
        #if fps_check >0.1:
        Log.info("Setting FPS into MPV, ratio: %.3f setting fps %.3f"%(fps_check,ff_fps))
        self.player.setFPS(ff_fps)
            
        fcCheck= self._secureDiv(self.player.framecount,ff_FrameCount)
        if fcCheck < 0.9 or fcCheck > 1.1:
            Log.info("Irregular count, ratio: %.3f, setting framecount %d"%(fcCheck,ff_FrameCount))
            self.player.framecount=max(1,ff_FrameCount)    
            
            
        #audio:                     
        self.audioLanguages = streamData.getLanguages()
        self.audioMapping = streamData.getLanguageMapping()

    def _secureDiv(self,nominator,denominator):
        return nominator / denominator if denominator else 0

    def showBanner(self):
        self.initPlayer(BANNER_PATH,None)
        
    def showFirstFrame(self):
        self.player.syncToStart()

    #slider    
    def enqueueFrame(self,frameNumber): #Slider stuff
        self.sliderThread.seekTo(frameNumber)

    #spinbutton +cutEntry - absolute and always exact, in the slider thread.
    #A relative step derived from the current position repeats its own error:
    #the first goto after opening an mpegts landed ~50 frames off and the next
    #one, starting close by, corrected it. Quick Search must not apply here: it
    #seeks to keyframes, so every frame of a GOP lands on the same picture and a
    #one frame step never moves. Seeking must not run in the main thread either -
    #it blocks mpv's render callback.
    def setFrameDirect(self,frameNumber):
        self.sliderThread.seekTo(frameNumber,True)
        
    #dial
    def onDial(self,pos):
        self.player.seekStep(pos,True)

    #ctrl + arrow keys - hand it over to the worker, a held key collapses into one step
    def seekKeyFrame(self,forward):
        if self.player:
            self.keyFrameThread.step(forward)

    #executed in the keyframe thread, not in the main thread
    def onKeyFrame(self,forward):
        if self.player is None:
            return
        if forward:
            self.player.seekKeyFrame(True) #one seek - nothing to hide
            return
        self.mpvWidget.setQuiet(True)
        try:
            self.player.seekKeyFrame(False)
        finally:
            self.mpvWidget.setQuiet(False)

    def onSeek(self,frameNumber,exact=False):
        if self.player:
            self.player.seek(frameNumber,exact)


    def toggleVideoPlay(self):
        if self.player is None:
            return False
        return self.player.togglePlay()
    
    def changeSettings(self,settings):
        if self.player is not None:
            Log.info("Setting subtitle id to %d", settings.showSubid)
            self.player.changeSettings("subtitle",settings.showSubid)
            lang = settings.getPreferedLanguageCodes()
            self.player.setAudioIndex(self.__findAudioIndex(lang))
            self.player.setFastSliderSearch(settings.quickSearch)
    
    def __findAudioIndex(self,codes):
        if len(codes)==0:
            return 1;
        '''
        for lang in self.audioLanguages:
            print("Lang avail:",lang)
        for code in codes:
            print("Lang prev:",code)
        
        for isoCode,idxTuple in self.audioMapping.items():
            print("map:",isoCode, " to:",idxTuple[0])
        '''    
        iso = Cutter.IsoMap().codeForCountry(codes[0],self.audioLanguages)
        idxList = self.audioMapping.get(iso,[-1,-1])
        Log.info("Found audiostream %d for lang:%s [%s]",idxList[0],iso,codes[0])
        if idxList[0]>0:
            return idxList[0]

        return 1
    
    def markStopPlay(self,boolval):
        #MPVEventHandlerThread-pass it over to the main thread.
        #correct: self.mpvWidget.triggerPlayerControls(boolval)
        self.controller.syncVideoPlayerControls(boolval)
        
    def hasVideoOffset(self):
        return False #hook for remux5 zeroTime

#takes the requests and only sends the actual framenumber to the player - makes the slider faster and the queue lighter        
class SliderThread(QtCore.QThread):
    def __init__(self,func):
        QtCore.QThread.__init__(self)
        self.delay=0
        self.condition = QtCore.QWaitCondition()
        self.mutex = QtCore.QMutex()
        self.func=func #function will be executed here, not in main thread
        self.pos=0
        self.exact=False #the spinbox and the cut list ask for a frame, not a GOP
        #self.current=0
        self.__running=True
        self.start()
        
    def run(self):
        while self.__running:
            curr=-1
            while self.pos != curr:
                curr=self.pos
                self.func(self.pos,self.exact)
            self.__wait() #wait until needed
    
    def __wait(self):
        self.mutex.lock()
        self.condition.wait(self.mutex)
        self.mutex.unlock()
    
    def stop(self):
        self.__running=False
        self.condition.wakeOne()
    
    def seekTo(self,fn,exact=False):
        self.exact = exact
        self.pos = fn
        self.condition.wakeOne()#wake up the long wait


#ctrl+arrow steps from I frame to I frame. Seeking must not happen in the main thread:
#it blocks mpv's render callback and the player stops seeking backwards at all.
#Only one request is kept - holding the key down steps on, but never queues up.
class KeyFrameThread(QtCore.QThread):
    def __init__(self,func):
        QtCore.QThread.__init__(self)
        self.condition = QtCore.QWaitCondition()
        self.mutex = QtCore.QMutex()
        self.func=func #function will be executed here, not in main thread
        self.request=0 #1 = forward, -1 = backwards, 0 = nothing to do
        self.__running=True
        self.start()

    def run(self):
        while self.__running:
            #the request is checked under the mutex - a key pressed while we are on our
            #way into the wait must not be lost, or it takes a second press to move
            self.mutex.lock()
            while self.request == 0 and self.__running:
                self.condition.wait(self.mutex)
            request = self.request
            self.request = 0
            self.mutex.unlock()
            if request != 0 and self.__running:
                self.func(request > 0) #Pro: no queue build up

    def stop(self):
        self.mutex.lock()
        self.__running=False
        self.request=0
        self.mutex.unlock()
        self.condition.wakeOne()

    def step(self,forward):
        self.mutex.lock()
        self.request = 1 if forward else -1
        self.mutex.unlock()
        self.condition.wakeOne()#wake up the long wait

