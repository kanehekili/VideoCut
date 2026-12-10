# copyright (c) 2026 kanehekili (kanehekili.media@gmail.com)
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License,
# as published by the Free Software Foundation, either version 2 of the License, or (at your option) any
# later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the  GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# this program; if not, see <https://www.gnu.org/licenses/>.

'''
Created on Oct 4, 2014
FFMPEG Wrapper - AVCONV will not be supported - ever.
@author: kanehekili
'''

import os,sys
import subprocess
from subprocess import Popen
import re
import inspect
from shutil import which,move
import logging
from logging.handlers import RotatingFileHandler
from itertools import tee
import configparser
import glob
import gzip

BIN = "ffmpeg"


def setupRotatingLogger(logName,logConsole,logFolder=None):
    logSize=5*1024*1024 #5MB
    #the app's folder, not ours - see OSTools.getWorkingDirectory
    scriptDir = OSTools().getWorkingDirectory()
    if os.access(scriptDir, os.W_OK):
        folder = scriptDir
    else:
        folder= OSTools().joinPathes(OSTools().getHomeDirectory(),".config",logFolder or logName)
        OSTools().ensureDirectory(folder)
    logPath = OSTools().joinPathes(folder,logName+".log")
    fh= RotatingFileHandler(logPath,maxBytes=logSize,backupCount=5)
    fh.rotator=OSTools().compressor
    fh.namer=OSTools().namer
    logHandlers=[]
    logHandlers.append(fh)
    if logConsole:
        logHandlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        handlers=logHandlers,
        #level=logging.INFO
        level=logging.DEBUG,
        format='%(asctime)s %(levelname)s : %(message)s'
    )
    #console - only if needed
    '''
    if logConsole:
        cons = logging.StreamHandler(sys.stdout)
        logger.addHandler(cons)
    '''
def setLogLevel(levelString):
    if levelString == "Debug":
        Log.setLevel(logging.DEBUG)
    elif levelString == "Info":
        Log.setLevel(logging.INFO)
    elif levelString == "Warning":
        Log.setLevel(logging.WARNING)
    elif levelString == "Error":
        Log.setLevel(logging.ERROR)


class OSTools():
    __instance=None

    QT_DESKTOPS = ["kde","plasma","lxqtt","trinity desktop","lumina","lomiri","cutefish","ukui","thedesk","razor","deepin","dde"]

    def __new__(cls):
        if OSTools.__instance is None:
            OSTools.__instance=object.__new__(cls)
        return OSTools.__instance

    def touch(self,fname, times=None):
        with open(fname, 'a'):
            os.utime(fname, times)

    def getPathWithoutExtension(self, aPath):
        if aPath:
            # rawPath = os.path.splitext(str(aPath))[0]
            rawPath = os.path.splitext(aPath)[0]
        else:
            rawPath = ""
        return rawPath

    def getExtension(self,path,withDot=True):
        comp = os.path.splitext(path)
        if len(comp)>1:
            if withDot:
                return comp[1]
            else:
                return comp[1][1:]
        return comp[0]

    def getDirectory(self,aPath):
        return os.path.dirname(aPath)

    '''
    Where is the app that asks? The directory of the python file that called
    this - never this file's own. Both are the same once a package is built,
    because FFMPEGTools is copied next to the main script; while developing
    they are not, since the other projects read it from VideoCut. Asking for
    __file__ in here would answer "VideoCut/src" for every one of them.
    Frames of this module are skipped, so our own functions can ask on behalf
    of their caller.
    '''

    def getWorkingDirectory(self):
        here = os.path.abspath(__file__)
        frame = inspect.currentframe().f_back
        while frame and os.path.abspath(frame.f_code.co_filename) == here:
            frame = frame.f_back
        if frame is None:
            return os.path.dirname(here)
        return self.getLocalPath(frame.f_code.co_filename)

    def setMainWorkDir(self,dirpath):
        os.chdir(dirpath)  #changes the "active directory"

    #location of "cwd", i.e where is bash..
    def getActiveDirectory(self):
        return os.getcwd()

    '''
    __file__ is the pathname of the file from which the module was loaded
    This is the only way to ensure the correct working dir, as this module may be
    located not in the same path as the main module.
    Therefore fileInstance is expected to be __file__ (but not compulsary)
    ! Fix: If called by link, abspath(__file__) is the cwd of the link ...
    '''
    def getLocalPath(self,fileInstance):
        return os.path.dirname(os.path.realpath(fileInstance))

    #check if filename only or the complete path
    def isAbsolute(self,path):
        return os.path.isabs(path)

    def absolutePath(self,path):
        return os.path.abspath(path)

    #The users home directory - not where the code lies
    def getHomeDirectory(self):
        return os.path.expanduser("~")

    def getFileNameOnly(self, path):
        return os.path.basename(path)

    def fileExists(self, path):
        return os.path.isfile(path)

    def removeFile(self, path):
        if self.fileExists(path):
            os.remove(path)

    #os.replace is atomic and overwrites, but refuses to cross devices - which
    #a home or a /tmp on its own mount would. Then it has to be copy & delete.
    def moveFile(self, source, dest):
        try:
            os.replace(source, dest)
        except OSError:
            move(source, dest)

    def canWriteToFolder(self,path):
        return os.access(path,os.W_OK)

    def canReadFromFolder(self,path):
        return os.access(path,os.R_OK)

    def setEnv(self, key, value):
        os.environ[key] = value

    def isDirectory(self, path):
        return os.path.isdir(path)

    #the path relative to rootDir, or None if it lies outside rootDir
    def relativePath(self, path, rootDir):
        if rootDir and path.startswith(rootDir.rstrip(os.sep) + os.sep):
            return os.path.relpath(path, rootDir)
        return None

    #file managers sort case-insensitively and treat numbers as numbers - match them
    @staticmethod
    def _naturalSortKey(name):
        return [(0, int(part)) if part.isdigit() else (1, part.casefold())
                for part in re.split(r'(\d+)', name) if part]

    #all files below aDir matching the extensions (lowercase, with dot), sorted
    #like a file manager, hidden folders skipped. maxFiles caps runaway trees.
    def collectFiles(self, aDir, extensions, maxFiles=5000):
        found = []
        for dirpath, dirnames, filenames in os.walk(aDir):
            dirnames[:] = sorted((d for d in dirnames if not d.startswith('.')),
                                 key=self._naturalSortKey)
            for name in sorted(filenames, key=self._naturalSortKey):
                if self.getExtension(name).lower() in extensions:
                    found.append(os.path.join(dirpath, name))
                    if len(found) >= maxFiles:
                        Log.info("Directory scan capped at %d files", maxFiles)
                        return found
        return found

    #all files below aDir whose name contains fragment, same ordering rules as
    #collectFiles. For finding a file again when only part of its name is known.
    def findFiles(self, aDir, fragment, maxFiles=5000):
        found = []
        for dirpath, dirnames, filenames in os.walk(aDir):
            dirnames[:] = sorted((d for d in dirnames if not d.startswith('.')),
                                 key=self._naturalSortKey)
            for name in sorted(filenames, key=self._naturalSortKey):
                if fragment in name:
                    found.append(os.path.join(dirpath, name))
                    if len(found) >= maxFiles:
                        Log.info("Directory scan capped at %d files", maxFiles)
                        return found
        return found

    def ensureDirectory(self, path, tail=None):
        # make sure the target dir is present
        if tail is not None:
            path = os.path.join(path, tail)
        if not os.access(path, os.F_OK):
            try:
                os.makedirs(path)
                os.chmod(path, 0o777)
            except OSError as osError:
                logging.log(logging.ERROR, "target not created:" + path)
                logging.log(logging.ERROR, "Error: " + str(osError.strerror))

    def ensureFile(self, path, tail):
        fn = os.path.join(path, tail)
        self.ensureDirectory(path, None)
        with open(fn, 'a'):
            os.utime(fn, None)
        return fn

    def joinPathes(self,*pathes):
        res=pathes[0]
        for __,tail in self.__pairwise(pathes):
        #for a, b in tee(pathes):
            res = os.path.join(res, tail)
        return res

    def __pairwise(self,iterable):
        a, b = tee(iterable)
        next(b, None)
        return list(zip(a, b))

    def isRoot(self):
        return os.geteuid()==0

    def countFiles(self,aPath,searchString):
        log_dir=os.path.dirname(aPath)
        cnt=0
        for f in os.listdir(log_dir):
            if searchString is None or searchString in f:
                cnt+=1
        return cnt

    #logging rotation & compression
    def compressor(self,source, dest):
        with open(source,'rb') as srcFile:
            data=srcFile.read()
            bindata = bytearray(data)
            with gzip.open(dest,'wb') as gz:
                gz.write(bindata)
        os.remove(source)

    def namer(self,name):
        return name+".gz"

    def currentDesktop(self):
        return os.environ.get("XDG_CURRENT_DESKTOP", "").lower()

    def setEnvironment(self, key, value):
        os.environ[key] = value

    def setGTKEnvironment(self):
        #won't work on cinn 22.2 / numbat: needs qt6ct
        #os.environ["QT_QPA_PLATFORMTHEME"] = "@qtplatform@"
        os.environ['QT_QPA_PLATFORM'] = 'xcb'

class GPUTools():
    """GPU detection and the mpv decoder options that follow from it. Static -
    none of it has state, and OSTools has no business knowing about GPUs."""
    MESA_GPUS = ("0x8086", "0x1002")  #intel, amd
    #emulated display adapters: virtio, qxl, vmware, bochs, xen. Nothing here
    #offers accelerated GL, no matter what the guest's mesa pretends.
    VIRTUAL_GPUS = ("0x1af4", "0x1b36", "0x15ad", "0x1234", "0x5853")
    #exists exactly while the kernel module is loaded - which is what libcuda and
    #nvdec need. nvidia-smi is a separate package and its lspci fallback only
    #proves a card is present, not that the driver can be talked to.
    NVIDIA_PROC = "/proc/driver/nvidia/version"
    #h264 hardware encoder recipes. nvenc takes frames straight out of system
    #memory, vaapi insists on its own surfaces - hence the upload filter. The qp
    #values are deliberately plain: "-rc constqp" exists on every nvenc
    #generation, unlike the p1..p7 presets a Kepler card would reject.
    HW_NVENC_ARGS = ["-c:v", "h264_nvenc", "-rc", "constqp", "-qp", "23"]
    HW_VAAPI_ARGS = ["-c:v", "h264_vaapi", "-qp", "24"]
    HW_VAAPI_FILTER = "format=nv12,hwupload"
    RENDER_NODE_GLOB = "/dev/dri/renderD*"
    PROBE_FRAMES = "3"
    #recipe dict or None once probed - "unprobed" means no attempt was made yet
    _h264Encoder = "unprobed"

    @staticmethod
    def hasNvidiaDriver():
        return os.path.isfile(GPUTools.NVIDIA_PROC)

    @staticmethod
    def is_intel_gpu_active():
        """Intel graphics - discrete (Arc/DG2) or integrated. Only the display
        controller line counts: 'Intel' appears all over lspci on any Intel
        board, so matching the whole output would hit AMD/NVIDIA boxes too."""
        try:
            result = subprocess.run(["lspci"], stdout=subprocess.PIPE, text=True)
            for line in result.stdout.splitlines():
                if "Intel" not in line:
                    continue
                if ("VGA compatible controller" in line
                        or "Display controller" in line
                        or "3D controller" in line):
                    return True
            return False
        except Exception:
            return False

    @staticmethod
    def gpuVendorIds():
        """PCI vendor id of every real DRM card. Connector dirs (card1-HDMI-A-1)
        carry no vendor file, so they drop out of the glob by themselves."""
        ids = []
        for path in glob.glob("/sys/class/drm/card*/device/vendor"):
            try:
                with open(path) as f:
                    ids.append(f.read().strip())
            except OSError:
                pass
        return ids

    @staticmethod
    def hasMesaGpu():
        return any(v in GPUTools.MESA_GPUS for v in GPUTools.gpuVendorIds())

    @staticmethod
    def isVirtualGpu():
        """No card at all, or nothing but emulated ones - there is no accelerated
        GL to be had, so mpv's gpu VO and the GL widget both need software mode."""
        ids = GPUTools.gpuVendorIds()
        return not ids or all(v in GPUTools.VIRTUAL_GPUS for v in ids)

    #mpv decoder options for the GPU we run on. Explicit candidate lists on purpose:
    #"auto-safe" probes nvdec, and the failed dlopen of libcuda.so.1 arrives as an
    #mpv error on every box without the nvidia driver. Software rendering is used
    #when asked for (-v) or when the only cards present are emulated ones.
    #gpu-hwdec-interop is just as explicit: on vo=libmpv its "auto" means "all", so
    #mpv loads every interop context (cuda included) when the render context is
    #created - no matter what hwdec says. "no" blocks that, which is right wherever
    #we decode in software or copy back: those frames live in system memory anyway.
    @staticmethod
    def gpuArgs(isVirtual=False, nvdecCopy=True):
        if isVirtual or GPUTools.isVirtualGpu():
            Log.info("Virtual GPU - software rendering, no hwdec")
            return {"hwdec":"no", "gpu-dumb-mode":'yes', "vd-lavc-dr":'no',
                    "gpu-hwdec-interop":"no"}
        if GPUTools.hasNvidiaDriver():
            Log.info("Nvidia detected - nvdec")
            if nvdecCopy:
                return {"hwdec":"nvdec_copy", "gpu-hwdec-interop":"no"}
            #plain nvdec renders straight from cuda memory - this one needs it
            return {"hwdec":"nvdec", "gpu-hwdec-interop":"cuda"}
        if GPUTools.hasMesaGpu():
            #vaapi renders from the dmabuf - needs an EGL context, see QT_XCB_GL_INTEGRATION
            Log.info("Intel/AMD detected - vaapi")
            return {"hwdec":"vaapi,no", "gpu-hwdec-interop":"vaapi"}
        Log.info("No known GPU - software decoding")
        return {"hwdec":"no", "gpu-hwdec-interop":"no"}

    #whether gpuArgs will pick vaapi, whose dmabuf interop needs an EGL GL context.
    #Same branch order as gpuArgs - a hybrid box resolves to nvdec, not vaapi.
    @staticmethod
    def needsEglContext(isVirtual=False):
        if isVirtual or GPUTools.isVirtualGpu():
            return False
        if GPUTools.hasNvidiaDriver():
            return False
        return GPUTools.hasMesaGpu()

    #first DRM render node, or None - the fd vaapi's drm route needs
    @staticmethod
    def renderNode():
        nodes = sorted(glob.glob(GPUTools.RENDER_NODE_GLOB))
        return nodes[0] if nodes else None

    '''
    The ffmpeg arguments that encode h264 on this machine's GPU, or None if
    nothing here can. Shape:
      {"encoder":[...], "device":[...], "filter":"..."|None}
    "device" goes in front of the inputs, "filter" is the chain a software frame
    has to pass before it reaches the encoder. Probed once per process.
    '''
    @staticmethod
    def h264HardwareEncoder():
        if GPUTools._h264Encoder != "unprobed":
            return GPUTools._h264Encoder
        GPUTools._h264Encoder = GPUTools._probeH264Encoder()
        return GPUTools._h264Encoder

    #A listed encoder proves nothing: ffmpeg advertises h264_qsv on an Arc that
    #has no oneVPL runtime. A vendor match proves even less - a Kepler card on
    #nouveau has no nvenc at all. So every candidate is run before it is trusted.
    @staticmethod
    def _probeH264Encoder():
        if GPUTools.isVirtualGpu():
            Log.info("Virtual GPU - no hardware encoding")
            return None
        candidates = []
        if GPUTools.hasNvidiaDriver():
            candidates.append({"encoder":GPUTools.HW_NVENC_ARGS, "device":[], "filter":None})
        if GPUTools.hasMesaGpu():
            for node in sorted(glob.glob(GPUTools.RENDER_NODE_GLOB)):
                candidates.append({"encoder":GPUTools.HW_VAAPI_ARGS,
                                   "device":["-vaapi_device", node],
                                   "filter":GPUTools.HW_VAAPI_FILTER})
        for recipe in candidates:
            if GPUTools._encoderWorks(recipe):
                Log.info("Hardware h264 encoder: %s", " ".join(recipe["encoder"]))
                return recipe
        Log.info("No usable hardware h264 encoder - software encoding")
        return None

    #runs the real argument vector: options an old encoder rejects must disable
    #the hardware path here, not fail a conversion halfway through
    @staticmethod
    def _encoderWorks(recipe):
        cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-y"] + recipe["device"]
        cmd += ["-f", "lavfi", "-i", "color=c=black:s=320x240:r=25",
                "-frames:v", GPUTools.PROBE_FRAMES]
        if recipe["filter"]:
            cmd += ["-vf", recipe["filter"]]
        cmd += recipe["encoder"] + ["-f", "null", "-"]
        Log.info("probe: %s", " ".join(cmd))
        try:
            proc = Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            __, err = proc.communicate(timeout=30)
            if proc.returncode == 0:
                return True
            Log.info("%s unusable: %s", recipe["encoder"][1],
                     err.decode("utf-8", "replace").strip()[:200])
        except Exception:
            Log.exception("Encoder probe:")
        return False

class ConfigAccessor():
    __SECTION = "default"
    homeDir = OSTools().getHomeDirectory()

    def __init__(self, folder,filePath,section="default"):
        self.__SECTION=section
        self._path = OSTools().joinPathes(self.homeDir,".config",folder,filePath)
        #store() would raise IOError and lose the settings while that folder is
        #missing - setupRotatingLogger only creates it on its fallback path, so
        #a run from the sources would never have one.
        OSTools().ensureDirectory(OSTools().getDirectory(self._path))
        self.parser = configparser.ConfigParser()
        self.parser.add_section(self.__SECTION)

    def read(self):
        self.parser.read(self._path)

    def set(self, key, value):
        self.parser.set(self.__SECTION, key, value)

    def get(self, key,default=None):
        if self.parser.has_option(self.__SECTION, key):
            return self.parser.get(self.__SECTION, key)
        return default

    def getBoolean(self, key,default=None):
        if self.parser.has_option(self.__SECTION, key):
            return self.parser.getboolean(self.__SECTION, key)
        return default

    def getInt(self, key,default=None):
        if self.parser.has_option(self.__SECTION, key):
            return self.parser.getint(self.__SECTION, key)
        return default

    def getFloat(self, key,default=None):
        if self.parser.has_option(self.__SECTION, key):
            return self.parser.getfloat(self.__SECTION, key)
        return default


    def store(self):
        try:
            with open(self._path, 'w') as aFile:
                self.parser.write(aFile)
        except IOError:
            return False
        return True



Log=logging.getLogger("Main")

def parseCVInfos(cvtext):
    lines = cvtext.splitlines(False)
    cvDict = {}
    for line in lines:
        match = re.search(r"(?<=OpenCV)\s*(\d\S*[a-z]*)+", line)
        if match:
            cvDict["OpenCV"] = match.group(1)
            continue

        match = re.search(r'(?<=Baseline:)\s*([ \w]+)+', line)
        if match:
            cvDict["BaseLine"] = match.group(1)
            continue
        match = re.search(r"(?<=GTK\+:)\s*(\w+[(\w+ ]*[\d.]+[)]*)+", line)
        if match:
            cvDict["GTK+"] = match.group(1)
            continue
        match = re.search(r"(?<=FFMPEG:)\s*(\w+)", line)
        if match:
            cvDict["FFMPEG"] = match.group(1)
            continue
        match = re.search(r"(?<=avcodec:)\s*(\w+[(\w+ ]*[\d.]+[)]*)+", line)
        if match:
            cvDict["AVCODEC"] = match.group(1)
            continue
    return cvDict



    # execs an command, yielding the lines to caller. Throws exception on error
def executeAsync(cmd, commander):
    popen = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    commander.setProcess(popen)
    for stdout_line in iter(popen.stdout.readline, ""):
        yield stdout_line
    popen.stdout.close()
    return_code = popen.wait()
    if return_code:
        raise subprocess.CalledProcessError(return_code, cmd)


def executeCmd(cmd):
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT).communicate()


'''
Probes packets.
if count = -1 no partial seeking takes place
time to seek to
count: number of packets to read
currently only pts,dts,dts_time&flags are read
Available:
[PACKET]
codec_type=video
stream_index=0
pts=1868670
pts_time=20.763000
dts=1866870
dts_time=20.743000
duration=1800
duration_time=0.020000
convergence_duration=N/A
convergence_duration_time=N/A
size=2397
pos=19111259
flags=__
[/PACKET]
'''


class FFPacketProbe():

    def __init__(self, video_file, seekTo, count=None):
        self.path = video_file
        self.packetList = []
        self._readData(seekTo, count)

    def _readData(self, seekTo, count):
        cmd = ["ffprobe", "-hide_banner"]
        if count is not None:
            cmd = cmd + ["-read_intervals", seekTo + "%+#" + str(count)]
        cmd.extend(("-show_packets", "-select_streams", "v:0", "-show_entries", "packet=pts,pts_time,dts,dts_time,flags", "-of", "csv" , self.path, "-v", "quiet"))
        Log.debug("FFPacket:%s", cmd)
        result = Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        if len(result[0]) == 0:
            raise IOError('No such media file ' + self.path)
        lines = result[0].decode("utf-8").split('\n')
        for index, text in enumerate(lines):
            if len(text) > 0:
                raw = text.split(',')
                pack = PacketInfo(index)
                pack.pts = raw[1];
                pack.pts_time = raw[2]
                pack.dts = raw[3];
                pack.dts_time = raw[4]
                pack.isKeyFrame = ('K' in raw[5])
                self.packetList.append(pack)

        self.printP()

    def printP(self):
        for pack in self.packetList:
            print (">>", pack.asString())


class PacketInfo():

    def __init__(self, index):
        self.pts = 0
        self.dts = 0
        self.pts_time = 0
        self.dts_time = 0
        self.index = index
        self.isKeyFrame = 0

    def asString(self):
        return str(self.index) + ") P:" + self.pts + " D:" + self.dts + " pt:" + self.pts_time + " dt:" + self.dts_time + " k:" + str(self.isKeyFrame)


class FormatMap():
    def __init__(self, fmt, vcList, acList, extensions,targetExt,fmtlib):
        self.format = fmt
        self.videoCodecs = vcList
        self.audioCodecs = acList;
        self.extensions = extensions
        self.targetExt=targetExt
        self.formatLib = fmtlib

    '''
    @return if vCodec and aCodec are contained in this format
    '''

    def containsCodecs(self, vCodec, aCodec):
        if aCodec is None:
            return vCodec in self.videoCodecs;

        return vCodec in self.videoCodecs and aCodec in self.audioCodecs

    def hasExtension(self,fileExt):
        return fileExt in self.extensions

    def defaultVideoCodec(self):
        return self.videoCodecs[0]

    #Those formats are used for c:v xxx or -f options
    def defaultFormats(self):
        return self.formatLib

    def videoFormat(self):
        return self.formatLib[0]

    def audioFormat(self):
        return self.formatLib[1]

    def subtitleFormat(self):
        return self.formatLib[2]


class FormatMapGenerator():
    '''
    Image-based sub-title codecs in ffmpeg
        dvbsub ok
        dvdsub ok
        pgssub -not an encode
        xsub   -not an encoder

    Text-based subtitle codecs in ffmpeg
        ssa,ass  ok
        webvtt   ok
        jacosub  no
        microdvd no
        mov_text ok
        mpl2     no
        pjs      no
        realtext no
        sami     no
        stl      no
        subrip   ok
        subviewer no
        subviewer1 no
        text      ok
        vplayer   ?
        webvtt    ok
    '''
    SUB_IMG=["dvb_subtitle","dvbsub","hdmv_pgs_subtitle","hdmv_pgs_subtitle*","pgssub","pgssub*","xsub","xsub*"]
    SUB_TEXT=["ssa","ass","webvtt","mov_text","subrip","srt","text","webvtt"]

    #supported muxers
    muxers = ["mpegts","mpeg", "vob", "dvd", "mp4", "mov", "matroska", "webm", "3gp", "avi", "flv", "ogg"]
    videoCodecs = {}
    audioCodecs = {}
    subtitleCodecs = {} #what a container carries on a copy - see below
    extensions = {}
    targetExt ={}
    formats={} #the -f switch ..

    videoCodecs["mpegts"] = ["mpeg2video","mpeg1video" ]#critical!
    videoCodecs["mpeg"] = ["mpeg2video","mpeg1video"]
    videoCodecs["vob"] = ["mpeg2video","mpeg1video"]
    videoCodecs["dvd"] = ["mpeg2video","mpeg1video"]
    videoCodecs["mp4"] = ["mp4","mpeg1video", "mpeg2video", "wmv?", "vc1", "theora", "h264", "h265", "vp8", "vp9"]
    videoCodecs["mov"] = ["h264","mpeg1video", "mpeg2video", "wmv?", "vc1", "theora", "mp4", "h265", "vp8", "vp9"]
    videoCodecs["matroska"] = ["h264","mpeg1video", "mpeg2video", "wmv?", "vc1", "theora", "mp4", "h265", "vp8", "vp9", "av1"]
    videoCodecs["webm"] = ["vp8", "vp9"]
    videoCodecs["3gp"] = ["mp4", "h263", "vc1"]
    videoCodecs["avi"] = ["h264","mpeg1video", "mpeg2video", "wmv?", "vc1", "theora", "mp4", "h265", "vp8", "vp9"]
    videoCodecs["flv"] = ["h264","mp4", "vp6"]
    videoCodecs["ogg"] = ["theora"]

    # ac3 belongs here: a program stream carries it (every DVD does), and
    # leaving it out sent an mpeg2+ac3 recording to mp4 instead of the .mpg a
    # mpeg1/2 source should get. Verified by copying mpeg2+ac3 into mpg, vob and
    # dvd - 150 video / 188 audio packets each. dts is deliberately absent: not
    # measured here, so not claimed.
    audioCodecs["mpegts"] = ["mp1", "mp2", "mp3", "ac3"]
    audioCodecs["mpeg"] = ["mp1", "mp2", "mp3", "ac3"]
    audioCodecs["vob"] = ["mp2", "ac3"]
    audioCodecs["dvd"] = ["mp1", "mp2", "mp3", "ac3"]
    # opus in MP4 support is experimental, add '-strict -2' if you want to use it.
    audioCodecs["mp4"] = ["mp1", "mp2", "mp3", "aac", "ac3", "dts", "alac", "vorbis"]
    audioCodecs["mov"] = ["mp1", "mp2", "mp3", "aac", "ac3", "dts", "alac", "vorbis"]
    audioCodecs["matroska"] = ["mp1", "mp2", "mp3", "aac", "ac3", "vorbis", "opus", "flac"]
    audioCodecs["webm"] = ["opus", "vorbis"]
    audioCodecs["3gp"] = ["aac"]
    audioCodecs["avi"] = ["mp1", "mp2", "mp3", "aac", "ac3"]
    audioCodecs["flv"] = ["mp3", "aac"]
    audioCodecs["ogg"] = ["vorbis", "opus", "flac"]

    # What each container can CARRY on a stream copy - not what it would encode.
    # Measured, because the tables above would otherwise send a subtitled source
    # to mp4 and lose it silently: subrip and ass survive only in matroska,
    # mov_text only in mp4/mov, and PGS only in matroska. A blu-ray rip with 18
    # PGS tracks offered *.mp4 in the save dialog and dropped all of them.
    subtitleCodecs["mpegts"] = ["dvb_subtitle", "dvbsub"]
    subtitleCodecs["mpeg"] = ["dvd_subtitle", "dvdsub"]
    subtitleCodecs["vob"] = ["dvd_subtitle", "dvdsub"]
    subtitleCodecs["dvd"] = ["dvd_subtitle", "dvdsub"]
    subtitleCodecs["mp4"] = ["mov_text"]
    subtitleCodecs["mov"] = ["mov_text"]
    subtitleCodecs["matroska"] = ["hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub",
                                  "dvb_subtitle", "dvbsub", "subrip", "srt", "ass", "ssa",
                                  "text", "webvtt", "mov_text"]
    subtitleCodecs["webm"] = ["webvtt"]
    subtitleCodecs["3gp"] = []
    subtitleCodecs["avi"] = []
    subtitleCodecs["flv"] = []
    subtitleCodecs["ogg"] = []

    # the ffmpeg view of extensions
    extensions["mpegts"] = ["m2t", "ts", "m2ts", "mts"]
    extensions["mpeg"] = ["mpg", "mpeg"]
    extensions["vob"] = ["vob"]
    extensions["dvd"] = ["dvd"]
    extensions["mp4"] = ["mp4", "m4p", "m4v"]
    extensions["mov"] = ["mov", "mp4", "m4a", "3gp", "3g2", "mj2"]
    extensions["matroska"] = ["mkv", "mk3d", "mka", "mks"]
    extensions["webm"] = ["webm"]
    extensions["3gp"] = ["3gp"]
    extensions["avi"] = ["avi"]
    extensions["flv"] = ["flv"]
    extensions["ogg"] = ["ogg"]

    targetExt["mpegts"] = "mpg"
    targetExt["mpeg"] = "mpg"
    targetExt["vob"] = "mpg"
    targetExt["dvd"] = "mpg"
    targetExt["mp4"] = "mp4"
    targetExt["mov"] = "mp4"
    targetExt["matroska"] = "mkv"
    targetExt["webm"] = "webm"
    targetExt["3gp"] = "3gp"
    targetExt["avi"] = "avi"
    targetExt["flv"] = "flv"
    targetExt["ogg"] = "ogg"

    #formats name for encoding and codec ->ffmpeg -h muxer=matroska and -encoders
    #video, audio,subtitle
    formats["mpegts"] = ["mpegts","mp2",None]
    formats["mpeg"] = ["mpeg2video","mp2",None]
    formats["vob"] = ["mpeg2video","mp2","dvdsub"]
    formats["dvd"] = ["mpeg2video","mp2","dvdsub"]
    formats["mp4"] = ["libx264","aac","mov_text"]
    formats["mov"] = ["libx264","aac","mov_text"]
    formats["matroska"] = ["libx264","libvorbis","srt"]
    formats["webm"] = ["libvpx-vp9","libvorbis","webvtt"]
    formats["3gp"] = ["h263_v4l2m2m","libopencore_amrnb",None]
    formats["avi"] = ["libx264","libmp3lame",None]
    formats["flv"] = ["flv","libmp3lame",None]
    formats["ogg"] = ["libtheora","libvorbis",None]

    #what ffmpeg can re-encode, keyed by the codec ffprobe reports: the short
    #name a transcoder is asked for, then the name the tables above use. vc1,
    #wmv3 and vp6 decode but have no encoder, so they are deliberately absent.
    #Whether the card can encode it is decided by opening the encoder, not here
    encodableCodecs = {}
    encodableCodecs["h264"] = ("h264", "h264")
    encodableCodecs["hevc"] = ("hevc", "h265")
    encodableCodecs["av1"] = ("av1", "av1")
    encodableCodecs["vp9"] = ("vp9", "vp9")
    encodableCodecs["vp8"] = ("vp8", "vp8")
    encodableCodecs["mpeg2video"] = ("mpeg2", "mpeg2video")
    encodableCodecs["mpeg1video"] = ("mpeg1", "mpeg1video")


    def __init__(self):
        self.setup()

    def setup(self):
        self.table = {}
        for fi in self.muxers:
            fmt = FormatMap(fi, self.videoCodecs[fi], self.audioCodecs[fi], self.extensions[fi],self.targetExt[fi],self.formats[fi])
            self.table[fi] = fmt

    '''
    need to reflect our internal changes, such as m2t to mpg or mp4.

    The tables alone answer "which container suits this video and audio", which
    is not enough: a transport stream carrying h264 and mp2 maps to mp4, and an
    mp4 cannot hold the PGS or dvb subtitles such a recording often has. So when
    the source has subtitles, a container that would drop them is passed over -
    in practice that means matroska. sCodec is optional so older callers keep
    working; they simply get the previous answer.
    '''
    def getPreferredTargetExtension(self,vCodec,aCodec,currFormats,sCodec=None):
        vCodec = self.tableCodec(vCodec)

        #mpegts: depends if h264 or mp2....
        fmap = self._findFmtTargetMap(vCodec, aCodec)

        for vInfo in currFormats:
            if vInfo=="mpegts":
                continue
            res = self.targetExt.get(vInfo,None)
            if res and self._verifyAudio(vInfo,aCodec) and self._verifySubtitle(vInfo,sCodec):
                    return res;

        #IF not found ...
        if fmap and self._verifySubtitle(fmap.format,sCodec):
            return fmap.targetExt

        #a subtitle the table's choice can't carry - take the container that can
        if sCodec:
            for fmt in self.muxers:
                if (self._verifyAudio(fmt,aCodec) and self._verifySubtitle(fmt,sCodec)
                        and vCodec in self.videoCodecs.get(fmt,[])):
                    Log.info("Target %s chosen for subtitle codec %s",self.targetExt[fmt],sCodec)
                    return self.targetExt[fmt]
            Log.info("No container carries %s together with %s/%s",sCodec,vCodec,aCodec)

        if fmap:
            return fmap.targetExt

        #fallback
        extList = self.extensions.get(currFormats[0],self.extensions["matroska"]) #mkv should never be wrong
        return extList[0]



    '''
    The codec a re-encode should write for this source and this target file:
    the source's own where ffmpeg has an encoder and the container can hold it,
    else None - the caller then leaves the choice to the container, which means
    h264 for mp4 and mkv. Keeps an hevc or av1 source from being re-encoded to
    h264 behind the user's back. The same tables decide which extensions the
    save dialog offers, so the two answers can never contradict each other.
    '''
    def getPreferredTargetCodec(self, vCodec, outFile):
        entry = self.encodableCodecs.get(vCodec)
        if entry is None:
            return None
        codecName, tableName = entry
        fmtMap = self.fromFilename(outFile)
        if fmtMap is None or tableName not in fmtMap.videoCodecs:
            return None
        return codecName

    #ffprobe calls it hevc, the container tables call it h265 - same codec
    def tableCodec(self, vCodec):
        entry = self.encodableCodecs.get(vCodec)
        return entry[1] if entry else vCodec

    '''
    The wildcards offered in the save dialog. An extension whose container
    cannot carry the source's subtitle codec is left out: offering *.mp4 for a
    blu-ray rip means the user can pick it and lose all 18 subtitle tracks
    without being told. Nothing is filtered when the source has no subtitles.
    '''
    def getDialogFileExtensionsFor(self, vCodec, aCodec,currFormats,sCodec=None):
        vCodec = self.tableCodec(vCodec)
        extList = set() #Set
        for vInfo in currFormats:
            #a transport stream is a recording format, not a target: a cut goes
            #to a program stream for mpeg1/2 or to mp4/mkv otherwise. Offering
            #*.m2t here invited the user to write another TS. Re-added at the
            #end only if nothing else can be offered at all.
            if vInfo=="mpegts":
                continue

            ext = self.targetExt.get(vInfo,None)
            #and only if the codecs actually fit it. An mkv source reports
            #["matroska","webm"], so webm was offered for a vc1+ac3 rip that it
            #can hold neither half of.
            if ext and vCodec in self.videoCodecs.get(vInfo,[]) and self._verifyAudio(vInfo,aCodec):
                extList.add("*." +ext)
        fmap = self._findFmtTargetMap(vCodec, aCodec)
        if fmap:
            extList.add("*." + fmap.targetExt)
            #its alternative extensions too - except for a transport stream,
            #whose targetExt is already .mpg; adding m2t/ts/m2ts/mts back here
            #is what still offered a TS target for an mpeg2 recording.
            if fmap.format != "mpegts":
                for ext in fmap.extensions:
                    wc = "*." + ext
                    #if not wc in extList:
                    extList.add(wc)
        if sCodec:
            #add what can carry the subtitle - the tables alone never propose mkv
            #for an mpegts source, so a PGS recording would be left with mp4
            #only. Nothing is removed: choosing mp4 for an mkv stays the user's
            #call, they are only told what it costs (see carriesSubtitle).
            extList |= self._extensionsCarrying(vCodec, aCodec, sCodec)
        if not extList:
            #the exception to "no transport stream out": nothing else fits.
            #ffprobe names aliases too (mov,mp4,m4a,3gp..) - only muxers map
            for vInfo in currFormats:
                known = self.extensions.get(vInfo)
                if known:
                    extList.add("*." + known[0])
            if not extList:
                extList.add("*." + self.extensions["matroska"][0])
            Log.info("Only the source format fits %s/%s - offering it",vCodec,aCodec)
        preferred = self.getPreferredTargetExtension(vCodec,aCodec,currFormats,sCodec)
        return " ".join(self._orderedExtensions(extList,preferred))

    #the dialog shows the first wildcard first, so the preferred target leads
    #and the rest follow the muxer tables - a set reorders on every start
    def _orderedExtensions(self, wildcards, preferred):
        known = []
        for fmt in self.muxers:
            for ext in [self.targetExt[fmt]] + self.extensions[fmt]:
                if ext not in known:
                    known.append(ext)

        def rank(wildcard):
            ext = wildcard[2:]
            return known.index(ext) if ext in known else len(known)

        lead = "*." + preferred if preferred else None
        rest = sorted((wc for wc in wildcards if wc != lead), key=lambda wc:(rank(wc),wc))
        if lead in wildcards:
            return [lead] + rest
        return rest

    #target extensions of every container holding all three codecs
    def _extensionsCarrying(self, vCodec, aCodec, sCodec):
        found = set()
        for fmt in self.muxers:
            if (vCodec in self.videoCodecs.get(fmt,[]) and self._verifyAudio(fmt,aCodec)
                    and self._verifySubtitle(fmt,sCodec)):
                found.add("*." + self.targetExt[fmt])
        return found

    '''
    Whether a target extension keeps a subtitle codec. False means the cut will
    drop the subtitles - worth telling the user, not worth forbidding. True when
    there is no subtitle to lose.
    '''
    def carriesSubtitle(self, ext, sCodec):
        if not sCodec:
            return True
        ext = ext.lstrip("*.").lower()
        for fmt in self.muxers:
            if ext in self.extensions.get(fmt,[]) or ext == self.targetExt.get(fmt):
                if self._verifySubtitle(fmt, sCodec):
                    return True
        return False

    #This is target map only!
    def _findFmtTargetMap(self,vCodec, aCodec):
        for __, fmtMap in self.table.items():
            if fmtMap.containsCodecs(vCodec, aCodec):
                return fmtMap
        return None

    #redunant audio check
    def _verifyAudio(self,foundVCodec, aCodec):
        if aCodec is None:
            return True  #a source without audio has nothing to carry
        codecs = self.audioCodecs.get(foundVCodec,None)
        if not codecs:
            return False
        return aCodec in codecs

    #no subtitle in the source means nothing to lose, so every container passes
    def _verifySubtitle(self,fmt, sCodec):
        if not sCodec:
            return True
        return sCodec in self.subtitleCodecs.get(fmt,[])

    def fromFormatList(self,fmtList):
        formats=[]
        for item in fmtList:
            fmt= self.table.get(item,None)
            if fmt:
                formats.append(fmt)
        return formats

    #takes the extension and get the most likely format.
    def fromFilename(self,path):
        ext = OSTools().getExtension(path,withDot=False)
        for __, fmtMap in self.table.items():
            if ext in fmtMap.extensions:
                return fmtMap

        return None

    def sameSubGroup(self,codec1,codec2):
        return codec1 in self.SUB_TEXT and codec2 in self.SUB_TEXT or codec1 in self.SUB_IMG and codec2 in self.SUB_IMG

FORMATS = FormatMapGenerator()

#ffprobe -read_intervals "%+#3" -select_streams v -i self.path -show_entries "frame=interlaced_frame"

class FFStreamProbe():
    #codecs that must be unwrapped from length prefixed NALs for mpegts
    TS_BITSTREAM_FILTER = {"h264":"h264_mp4toannexb", "hevc":"hevc_mp4toannexb"}
    #largest start offset that can't accumulate into a noticeable drift, in frames
    START_TOLERANCE_FRAMES = 1.0

    def __init__(self, video_file):
        # self._setupConversionTable()
        self.path = video_file
        self._readData()
        self.interlaced = self._probeInterlacedData()
        self.sanityCheck()

    def _probeInterlacedData(self):
        vs = self.getVideoStream()
        if vs is None:
            return False
        res = vs.isInterlaced()
        if res is not None:
            return res

        cmd = ["ffprobe", "-read_intervals","5%+#10", "-select_streams","v","-i", self.path, '-show_entries',"frame=interlaced_frame","-v", "quiet"]
        #cmd = ["ffprobe", "-select_streams","v", self.path, '-show_entries','"frame=interlaced_frame"',"-v", "quiet"]

        Log.info("ffprobe:%s",cmd)
        result = Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        if len(result[0]) == 0:
            return False
        lines = result[0].decode("utf-8").split('\n')
        for a in lines:
            if re.match(r'interlaced_frame',a):
                return  "1" in a
        return False

    #Offset between container start and the first decodable video frame.
    #Some rips (e.g. VC1 from MakeMKV) start with a packet that yields no frame:
    #mpv's timeline then runs one frame ahead of the container timestamps.
    def decodeStartShift(self):
        vs = self.getVideoStream()
        if vs is None:
            return 0.0
        cmd = ["ffprobe", "-read_intervals","0%+1", "-select_streams","v:0","-i", self.path, "-show_entries","frame=best_effort_timestamp_time:stream=start_time","-of","csv","-v", "quiet"]
        Log.info("ffprobe:%s",cmd)
        result = Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        if len(result[0]) == 0:
            return 0.0
        firstFrame = None
        start = None
        lines = result[0].decode("utf-8").split('\n')
        for a in lines:
            raw = a.split(',')
            try:
                if firstFrame is None and raw[0] == "frame":
                    firstFrame = float(raw[1])
                elif start is None and raw[0] == "stream":
                    start = float(raw[1])
            except (ValueError, IndexError):
                continue
        if firstFrame is None or start is None:
            return 0.0
        return max(0.0, firstFrame - start)


    def _readData(self):
        cmd = ["ffprobe", "-show_format", "-show_streams", self.path, "-v", "quiet"]
        Log.info("ffprobe:%s",cmd)
        result = Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        if len(result[0]) == 0:
            raise IOError('Not a media file ' + self.path)
        self.streams = []
        datalines = []
        self.video = []
        self.audio = []
        self.subtitle=[]
        self.formatInfo = None

        lines = result[0].decode("utf-8").split('\n')
        for a in lines:
            if re.match(r'\[STREAM\]', a):
                datalines = []
            elif re.match(r'\[\/STREAM\]', a):
                self.streams.append(VideoStreamInfo(datalines))
                datalines = []

            elif re.match(r'\[FORMAT\]', a):
                datalines = []
            elif re.match(r'\[\/FORMAT\]', a):
                self.formatInfo = VideoFormatInfo(datalines)
                datalines = []
            else:
                datalines.append(a)
        for a in self.streams:
            if a.isAudio():
                self.audio.append(a) #save invalid audios for sake of the slot
                a.slot=len(self.audio)
            elif a.isVideo():
                self.video.append(a)
                a.slot=len(self.video)
            elif a.isSubTitle():
                self.subtitle.append(a)
                a.slot=len(self.subtitle)
                Log.info("Found subtitle slot %d: codec=%s lang=%s", a.slot, a.getCodec(), a.getLanguage())

    def sanityCheck(self):
        if logging.root.level!=logging.DEBUG:
            return

        Log.debug("-------- Video -------------")
        s = self.getVideoStream()
        if s:
            Log.debug("Index: %d", s.getStreamIndex())
            Log.debug("Slot: %d", s.slot)
            Log.debug("codec %s", s.getCodec())
            Log.debug("getCodecTimeBase: %s", s.getCodecTimeBase())
            Log.debug("getTimeBase: %s", s.getTimeBase())
            Log.debug("getAspect %s", s.getAspectRatio())
            Log.debug("getFrameRate_r: %.3f", s.frameRateMultiple())
            Log.debug("getAVGFrameRate: %3.f", s.frameRateAvg())  # Common denominator
            Log.debug("getDuration: %.3f", s.duration())
            Log.debug("getWidth: %s", s.getWidth())
            Log.debug("getHeight: %s", s.getHeight())
            Log.debug("isAudio: %r", s.isAudio())
            Log.debug("isVideo: %r", s.isVideo())
            Log.debug("interlaced: %r",self.interlaced)

        Log.debug("-------- Audio -------------")
        s = self.getAudioStream()
        if s:
            Log.debug("Index:%d", s.getStreamIndex())
            Log.debug("Slot: %d", s.slot)
            Log.debug("getCodec:%s", s.getCodec())
            Log.debug("bitrate(kb) %d", s.getBitRate())
            Log.debug("getCodecTimeBase: %s", s.getCodecTimeBase())
            Log.debug("getTimeBase: %s", s.getTimeBase())
            Log.debug("getDuration: %.3f", s.duration())
            Log.debug("isAudio: %r", s.isAudio())
            Log.debug("isVideo: %r", s.isVideo())
            Log.debug("-----------Formats-----------")

        f=self.formatInfo
        Log.debug("Fmt Names:%s",f.formatNames())
        Log.debug("Fmt bitrate;%d",f.getBitRate())
        Log.debug("Fmt dur: %.3f",f.getDuration())
        Log.debug("Fmt size %.3f",f.getSizeKB())
        Log.debug("-----------EOF---------------")

    def getVideoStream(self):
        if len(self.video) == 0:
            return None
        return self.video[0]

    def hasEmbeddedCover(self):
        """Return True if any stream is an attached picture (embedded cover art)."""
        return any(s._picAttached() for s in self.streams)

    def getAudioStream(self):
        for stream in self.audio:
            # if stream.getBitRate()>0:
            if stream.isValidAudio():
                return stream
        return None

    def getPrimaryAudioCodec(self):
        for stream in self.audio:
            # if stream.getBitRate()>0:
            if stream.getCodec() != VideoStreamInfo.NA:
                return stream.getCodec()

        return None;

    def allAudioStreams(self):
        return self.audio

    def getDialogFileExtensions(self):
        vcodec = self.getVideoStream().getCodec()
        acodec = self.getPrimaryAudioCodec()
        #the subtitle codec decides too - mp4 cannot hold PGS or dvb subtitles
        return FORMATS.getDialogFileExtensionsFor(vcodec, acodec,self.getFormatNames(),self.subtitleCodec())

    #single extension
    def getSourceExtension(self):
        fmt = self.getFormatNames()[0]
        fmtMap = FORMATS.table[fmt];
        return fmtMap.extensions[0]

    #Single extension.
    def getTargetExtension(self):
        if not self.getVideoStream():
            return None
        vcodec = self.getVideoStream().getCodec()
        acodec = self.getPrimaryAudioCodec()
        return FORMATS.getPreferredTargetExtension(vcodec, acodec,self.getFormatNames(),self.subtitleCodec())


    def getAspectRatio(self):
        if not self.getVideoStream():
            return 1.0
        ratio = self.getVideoStream().getAspectRatio()
        if ratio == 1.0 and int(self.getVideoStream().getHeight())>0:
            ratio = float(self.getVideoStream().getWidth()) / float(self.getVideoStream().getHeight())
        return ratio

    '''
    This filter is required for copying an AAC stream from
    a raw ADTS AAC or an MPEG-TS container to MP4A-LATM.
    '''
    def needsAudioADTSFilter(self):
        if self.getAudioStream() is None:
            return False
        return self.getAudioStream().getCodec() == "aac" and (self.isH264Codec() or self.isMP4Container())

    '''
    check if needs the h264_mp4toannexb filter-
     Use on: MP4 file(container) containing an H.264 stream to mpegts format
    '''
    def needsH264Filter(self):
        if self.isTransportStream():
            return False;
        return self.isH264Codec() #also works work mkv

    # VideoFormat is format info....
    def getFormatNames(self):
        return self.formatInfo.formatNames()

    def getRotation(self):
        if self.getVideoStream():
            return self.getVideoStream().getRotation()
        return 0

    def getLanguages(self):
        lang = []
        for audio in self.audio:
            res = audio.getLanguage()
            if res != VideoFormatInfo.NA and res not in lang:
                lang.append(res)
        return lang

    # tuple with stream index and the language -for FFmpegCutter
    def getLanguageMapping(self):
        lang={} #key code, value: tuple(audio index, subtitle index)
        for stream in self.streams:
            if stream.isVideo():
                continue
            key = stream.getLanguage()
            if key == VideoFormatInfo.NA:
                continue
            if key not in lang:
                lang[key]=[-1,-1]

            if stream.isValidAudio():
                if lang[key][0]==-1:
                    lang[key][0]=stream.slot #MPV specific, might not be the stream number..

            elif lang[key][1]==-1:
                lang[key][1]=stream.slot
        return lang

    def hasFormat(self, formatName):
        return formatName in self.getFormatNames()

    def isKnownVideoFormat(self):
        fmt = self.getFormatNames()
        for container in fmt:
            if container in FORMATS.table:
                return True
        return False

    def isTransportStream(self):
        return self.hasFormat("mpegts")

    '''
    is MP4? Since its a formatcheck it can't be mp4-TS
    '''

    def isMP4Container(self):
        return self.hasFormat("mp4")

    '''
    The bitstream filter required to push this video stream into an mpegts
    container, or None if none is needed. MP4 style containers (and mkv) carry
    h264/hevc as length prefixed NALs - mpegts wants AnnexB. A transport stream
    is AnnexB already, so it needs no filter.
    Broader than needsH264Filter(), which only answers for h264.
    '''

    def tsBitstreamFilter(self):
        if self.isTransportStream():
            return None
        vs = self.getVideoStream()
        if vs is None:
            return None
        return self.TS_BITSTREAM_FILTER.get(vs.getCodec())

    '''
    True if every stream starts where the container starts, and the first video
    frame decodes there too. Non zero start offsets - mp4 edit lists, audio
    priming - are dropped when segments are concatenated by stream copy, so they
    accumulate into an audio/video drift over a list of files. Only a clean start
    may be concat-copied; anything else needs the mpegts detour.
    Subtitles are ignored: they carry no sync a viewer would notice.
    '''

    def hasCleanStart(self):
        vs = self.getVideoStream()
        if vs is None:
            return False
        fps = vs.saneFPS()
        if fps <= 0:
            return False
        tolerance = self.START_TOLERANCE_FRAMES / fps
        for stream in self.streams:
            if stream.isSubTitle():
                continue
            raw = stream.dataDict.get("start_time")
            if raw is None:
                continue  #nothing declared, nothing that could drift
            try:
                if abs(float(raw)) > tolerance:
                    return False
            except ValueError:
                continue
        return self.decodeStartShift() <= tolerance

    def isMPEG2Codec(self):
        if self.getVideoStream():
            return "mpeg" in self.getVideoStream().getCodec()
        return False

    def isH264Codec(self):
        if self.getVideoStream():
            return "h264" == self.getVideoStream().getCodec()
        return False

    def isVC1Codec(self):
        if self.getVideoStream():
            return "vc1" == self.getVideoStream().getCodec()
        return False


    '''
    subtitles
    tested: subrip and move_text
    '''
    def hasSubtitles(self):
        return len(self.subtitle) > 0

    def subtitleCodec(self):
        if self.hasSubtitles():
            return self.subtitle[0].getCodec()

        return None

    def firstSubtitleStream(self):
        if self.hasSubtitles():
            return self.subtitle[0]
        return None

    #True if a cut into this target keeps the subtitles. Sources without any
    #subtitle always answer True - there is nothing to lose.
    def subtitlesSurviveIn(self, ext):
        return FORMATS.carriesSubtitle(ext, self.subtitleCodec())


    def printCodecInfo(self):
        print ("-------- Video -------------")
        s = self.getVideoStream()
        print ("Index:", s.getStreamIndex())
        print ("codec", s.getCodec())
        print ("getCodecTimeBase: ", s.getCodecTimeBase())
        print ("getTimeBase: ", s.getTimeBase())
        print ("getAspect ", s.getAspectRatio())
        print ("getFrameRate_r: ", s.frameRateMultiple())
        print ("getAVGFrameRate: ", s.frameRateAvg())  # Common denominator
        print ("getDuration: ", s.duration())
        print ("getWidth: ", s.getWidth())
        print ("getHeight: ", s.getHeight())
        print ("isAudio: ", s.isAudio())
        print ("isVideo: ", s.isVideo())

        print ("-------- Audio -------------")
        s = self.getAudioStream()
        if not s:
            print ("No audio")
            return
        print ("Index:", s.getStreamIndex())
        print ("getCodec:", s.getCodec())
        print ("bitrate(kb)", s.getBitRate())
        print ("getCodecTimeBase: ", s.getCodecTimeBase())
        print ("getTimeBase: ", s.getTimeBase())
        print ("getDuration: ", s.duration())
        print ("isAudio: ", s.isAudio())
        print ("isVideo: ", s.isVideo())
        print ("-----------Formats-----------")
        f=self.formatInfo
        print("Fmt Names:",f.formatNames())
        print("Fmt bitrate;",f.getBitRate())
        print("Fmt dur;",f.getDuration())
        print("Fmt size;",f.getSizeKB())
        print ("-----------EOF---------------")

    '''
[FORMAT]
filename=../Path/test.mp4
nb_streams=2
nb_programs=0
format_name=mov,mp4,m4a,3gp,3g2,mj2
format_long_name=QuickTime / MOV
start_time=0.000000
duration=62.484000
size=136068832
bit_rate=17421270
probe_score=100
TAG:major_brand=mp42
TAG:minor_version=0
TAG:compatible_brands=isommp42
TAG:creation_time=2016-08-29 09:55:41
TAG:com.android.version=6.0.1
[/FORMAT]

    '''


class VideoFormatInfo():
    NA = "N/A"
    TAG = "TAG:"

    def __init__(self, dataArray):
        self.dataDict = {}
        self.tagDict = {}
        self._parse(dataArray)

    def _parse(self, dataArray):
        for entry in dataArray:
            #section markers, and the display matrix rows of a rotated stream,
            #carry no "key=value" - expected content, not errors
            if entry.startswith('[') or '=' not in entry:
                continue
            (key, val) = entry.strip().split('=', 1)  #a tag value may contain '='
            if self.NA != val:
                if self.TAG in key:
                    key = key.split(':')[1]
                    self.tagDict[key] = val
                else:
                    self.dataDict[key] = val

    def _print(self):
        print ("***format data***")
        for key, value in self.dataDict.items():
            print (key, "->", value)

        print ("***tag data***")
        for key, value in self.tagDict.items():
            print (key, "->", value)

    def getDuration(self):
        if "duration" in self.dataDict:
            return float(self.dataDict['duration'])
        return 0.0

    def getBitRate(self):
        if "bit_rate" in self.dataDict:
            kbit = int(self.dataDict["bit_rate"]) / float(1024)
            return round(kbit)
        return 0

    def formatNames(self):
        if "format_name" in self.dataDict:
            values = self.dataDict['format_name']
            return values.split(',')
        return [self.NA]

    def getSizeKB(self):
        if "size" in self.dataDict:
            kbyte = int(self.dataDict["size"]) / float(1024)
            return round(kbyte)
        return 0.0


class VideoStreamInfo():
    # int values
    NA = "N/A"
    TAG = "TAG:"
    PIC ="DISPOSITION:attached_pic"
#     keys = ["index","width", "height","avg_frame_rate","duration","sample_rate"]
#     stringKeys =["codec_type","codec_name"]
#     divKeys =["display_aspect_ratio"]

    def __init__(self, dataArray):
        self.dataDict = {}
        self.tagDict = {}
        self._parse(dataArray)
        self.slot=1 #thats the index in its list (mpv uses this) starting with 1


    def _parse(self, dataArray):
        for entry in dataArray:
            #section markers, and the display matrix rows of a rotated stream,
            #carry no "key=value" - expected content, not errors
            if entry.startswith('[') or '=' not in entry:
                continue
            (key, val) = entry.strip().split('=', 1)  #a tag value may contain '='
            if self.NA != val:
                if self.TAG in key:
                    key = key.split(':')[1]
                    self.tagDict[key] = val
                else:
                    self.dataDict[key] = val

    def getStreamIndex(self):
        if 'index' in self.dataDict:
            return int(self.dataDict['index'])

    def getAspectRatio(self):
        if 'display_aspect_ratio' in self.dataDict:
            z, n = self.dataDict['display_aspect_ratio'].split(':')
            if z != '0' and n != '0':
                div = round(float(z + ".0") / float(n + ".0") * 100.0)
                return div / 100.0
        return 1.0

    def getRotation(self):
        result = self.dataDict.get('rotation',None)
        if result:
            return int(result)
        result = self.dataDict.get('TAG:rotate',None)
        if result:
            return int(result)
        result = self.tagDict.get('rotate',None)
        if result:
            return int(result)
        return 0;

    '''
    Smallest framerate in float
    r_frame_rate is NOT the average frame rate, it is the smallest frame rate that can accurately represent all timestamps.
    So no, it is not wrong if it is larger than the average! For example, if you have mixed 25 and 30 fps content,
    then r_frame_rate will be 150 (it is the least common multiple).
    '''
    def frameRateMultiple(self):
        if 'r_frame_rate' in self.dataDict:
            z, n = self.dataDict['r_frame_rate'].split('/')
            if int(n) != 0:
                return float(z) / int(n)
        return 1.0

    '''
    The average framerate might be wrong on webm muxers (vp8 codec) by a thousand.
    It usually is ok when using transportstreams (where r_frame_rate shows the non interlaced frequency...)
    '''
    def frameRateAvg(self):
        if "avg_frame_rate" in self.dataDict:
            (n, z) = self.dataDict["avg_frame_rate"].split("/")
            if int(z) != 0:
                return float(n) / float(z)
        return 1.0

    def saneFPS(self):
        if self.isInterlaced():
            return self.frameRateAvg()
        else:
            return self.frameRateMultiple()

    '''
    ‘tt’ =    Interlaced video, top field coded and displayed first
    ‘bb’=  Interlaced video, bottom field coded and displayed first
    ‘tb’= Interlaced video, top coded first, bottom displayed first
    ‘bt’= Interlaced video, bottom coded first, top displayed first
    '''
    def isInterlaced(self):
        interlacedID=["tb","tt","bt","bb"]
        nonInterlaced = "progressive"
        if "field_order" in self.dataDict:
            fo=self.dataDict["field_order"]
            if fo in interlacedID:
                return True
            if fo == nonInterlaced:
                return False
        return None

    def getCodec(self):
        return self.dataDict.get('codec_name',self.NA)

    def codecTag(self): #sth like avc1 on h264 codec
        return self.dataDict.get('codec_tag_string',self.NA)

    def hasAACCodec(self):
        return self.getCodec() == "aac"

    def getWidth(self):
        return self.dataDict.get('width',self.NA)

    def getHeight(self):
        return self.dataDict.get('height',self.NA)

    def isAVC(self):  # MOV, h264
        if 'is_avc' in self.dataDict:
            return "true" == self.dataDict['is_avc']
        return False

    def getCodecTimeBase(self):
        if 'codec_time_base' in self.dataDict:
            return self.dataDict['codec_time_base']
        return self.NA

    def getTimeBase(self):
        if 'time_base' in self.dataDict:
            return self.dataDict['time_base']
        return self.NA

    '''
    bitrate in kb (int)-Audio only
    '''

    def getBitRate(self):
        if "bit_rate" in self.dataDict:
            kbit = int(self.dataDict["bit_rate"]) / float(1024)
            return round(kbit)
        return 0

    '''
    length in seconds (float)
    '''

    def duration(self):
        if "duration" in self.dataDict:
            return float(self.dataDict["duration"])
        return 0.0

    '''
    some audio stuff
    '''
    def sampleRate(self):
        return int(self.dataDict.get("sample_rate","0"))

    def audioChannels(self):
        return int(self.dataDict.get("channels","0"))

    def isValidAudio(self):
        return self.sampleRate()>0 and self.audioChannels()>0 and self.getCodec()!= VideoStreamInfo.NA

    def getLanguage(self):
        if "language" in self.tagDict:
            val = self.tagDict['language']
            if "und" in val:
                return self.NA
            return val
        return self.NA

    def _picAttached(self):
        return self.dataDict.get(self.PIC,"0")=="1"

    def isAudio(self):
        # Is this stream labeled as an audio stream?
        return str(self.dataDict.get('codec_type',"")) == 'audio'

    def isVideo(self):
        #Is the stream labeled as a video stream.
        return str(self.dataDict.get('codec_type',"")) == 'video' and not self._picAttached()

    def isSubTitle(self):
        # Is this stream labeled as subtitle stream?
        return str(self.dataDict.get('codec_type',"")) == 'subtitle'


class FFFrameProbe():

    def __init__(self, video_file):
        self.frames = []
        self.path = video_file
        # self._readDataByLines()
        self._readData()

    def _readDataByLines(self):
        p = subprocess.Popen(["ffprobe", "-select_streams", "v:0", "-show_frames", self.path, "-v", "quiet"], stdout=subprocess.PIPE)
        proc = 0;
        while True:
            line = p.stdout.readline()
            if not line:
                break
            if re.match(r'\[\/FRAME\]', line):
                proc += 1

#             dataBucket = self.__processLine(line,dataBucket)
#             if len(dataBucket)==0:
#                 proc+=1
#                 print "p ",proc

    def __processLine(self, aString, dataBucket):
        if re.match(r'\[FRAME\]', aString):
            dataBucket = []
        elif re.match(r'\[\/FRAME\]', aString):
            self.frames.append(VideoFrameInfo(dataBucket))
            dataBucket = []
        else:
            dataBucket.append(aString)
        return dataBucket

    def _readData(self):
        result = Popen(["ffprobe", "-select_streams", "v:0", "-show_frames", self.path, "-v", "quiet"], stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        if len(result[0]) == 0:
            raise IOError('No such media file ' + self.path)
        self.frames = []
        datalines = []

        lines = result[0].decode("utf-8").split('\n')
        for a in lines:
            if re.match(r'\[FRAME\]', a):
                datalines = []
            elif re.match(r'\[\/FRAME\]', a):
                self.frames.append(VideoFrameInfo(datalines))
                datalines = []
            else:
                datalines.append(a)


class VideoFrameInfo():
    '''
    [FRAME]
    media_type=video
    +key_frame=0
    pkt_pts=143730
    +pkt_pts_time=1.597000
    pkt_dts=143730
    pkt_dts_time=1.597000
    best_effort_timestamp=143730
    best_effort_timestamp_time=1.597000
    pkt_duration=1800

    pkt_duration_time=0.020000
    pkt_pos=1787538
    pkt_size=12425
    width=1280
    height=720
    pix_fmt=yuv420p
    sample_aspect_ratio=1:1
    +pict_type=B
    +coded_picture_number=62
    display_picture_number=0
    interlaced_frame=0
    top_field_first=0
    repeat_pict=0
    [/FRAME]
    '''

    NA = "N/A"
    validKeys = ["key_frame", "pkt_pts_time", "pict_type", "coded_picture_number"]

    def __init__(self, dataArray):
        self.dataDict = {}
        self._parse(dataArray)

    def _parse(self, dataArray):
        for entry in dataArray:
            result = entry.strip().split('=')
            if len(result) == 2:
                key = result[0]
                val = result[1]
                if self.NA != val and key in self.validKeys:
                    self.dataDict[key] = val

    '''
    Usually an I-Frame
    '''

    def isKeyFrame(self):
        if self.dataDict["key_frame"]:
            return self.dataDict["key_frame"] == "1"
        return False

    '''
    Frame time in millisconds (float)
    '''

    def frameTime(self):
        if self.dataDict["pkt_pts_time"]:
            return float(self.dataDict["pkt_pts_time"]) * 1000.0
        return 0.0

    '''
    either P, B or I
    '''

    def frameType(self):
        if self.dataDict["pict_type"]:
            return self.dataDict["pict_type"]
        return self.NA

    '''
    Index of frame (int)
    '''

    def frameIndex(self):
        if self.dataDict["coded_picture_number"]:
            return int(self.dataDict["coded_picture_number"])


class FFmpegVersion():

    def __init__(self):
        self.error=None
        self.version = 0.0;

    def confirmFFmpegInstalled(self):
        return which(BIN)

    def figureItOut(self):
        ffmpeg = which(BIN)
        if ffmpeg is None:
            self.error = "ffmpeg not found in PATH"
            return
        try:
            result = subprocess.Popen([ffmpeg, "-version"], stdout=subprocess.PIPE).communicate()
        except Exception as error:
            self.error = str(error)
            return

        if len(result[0]) > 0:
            text = result[0].decode("utf-8")
            m = re.search(r"(\d+)\.(\d+)", text)
            if m is None:
                self.error = "Can't parse ffmpeg version"
                return
            g1 = m.group(0)
            self.version = float(g1)
            Log.info("FFmepg Version:%.3f", float(g1))


class FFmpegPicture():

    def __init__(self, timestamp, somedata):
        self.ts = timestamp

    #decode a single still via ffmpeg for formats Qt has no plugin for (avif, heic...)
    #returns PNG bytes or None
    @staticmethod
    def decodeStill(path):
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
               "-frames:v", "1", "-f", "image2", "-c:v", "png", "-"]
        try:
            out, err = Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()
        except OSError:
            Log.info("ffmpeg not available for %s", path)
            return None
        if not out:
            Log.info("ffmpeg could not decode %s: %s", path, err[:200])
            return None
        return out

    def getPicture(self):
        # big todo - der test stimmt frame genau
        # ffmpeg -ss 00:26:31.131 -i Guardians.of.the.Galaxy.Vol.2UHD.m4v -vframes 1 -filter:v scale=3840:1604 -y gog.png
        return True
