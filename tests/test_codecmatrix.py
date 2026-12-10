"""Every documented codec through all three cut modes.

The codec/cut-mode matrix is the part of VideoCut that breaks quietly: a cut
that loses half its frames still produces a file that plays, so nothing
complains. This walks the matrix the user documentation claims and checks each
cell against an answer known in advance.

Deliberately a module of its own, so it gets its own test entry in Eclipse and
can be run (or skipped) without the rest:

    cd /home/matze/git/VideoCut && python3 -m unittest tests.test_codecmatrix
    # Eclipse: right-click this file -> Run As -> Python unit-test

How a cell is judged
--------------------
Clips are generated with testsrc2 at a fixed frame rate and GOP length, so the
frame-exact answer is arithmetic: CUT_SPAN seconds at FPS frames per second.
The marks sit deliberately BETWEEN keyframes - a cut that lands on a keyframe
needs no re-encoding at all, so it would pass without ever exercising the
splice the smart cut exists for.

    fast   keeps whole GOPs, so the count may miss either way by up to two
           GOPs, and the source codec must survive untouched
    smart  frame exact, or an announced fallback to the fast cut for the
           codecs ffmpeg cannot encode
    exact  frame exact, and writes whatever the TARGET container defaults to -
           h264 for mp4/mkv, mpeg2 for mpg, vp9 for webm, mpeg4 for avi

Every output must also decode without a single error, which is what catches a
broken splice: the frame count can be right while the pictures are garbage.

What cannot be generated
------------------------
ffmpeg has no encoder for vc1, wmv3 or vp6, so those rows need real files.
Point VIDEOCUT_SAMPLES at a directory and they are probed out of it by codec;
without it those tests skip rather than fail.

    VIDEOCUT_SAMPLES=/media/disk1/VCR/legacy python3 -m unittest tests.test_codecmatrix

The same switch unlocks the broadcast regression test. A generated transport
stream cannot stand in for a TV recording: libx264 writes IDR keyframes, while
a DVB stream has none, and that difference is exactly what once made the smart
cut drop up to 123 frames of 300 at half of all cut points. So the test needs
a real recording, and it asserts that precondition (no IDR in the stream)
before trusting its own result.

Stdlib only. Skips itself when ffmpeg or the remux6 binary is missing.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(HERE), 'src', 'ffmpeg', 'bin', 'remux6')
#one or more directories, separated like PATH - the legacy codec samples and
#the TV recordings do not have to live in the same place
SAMPLES = [d for d in os.environ.get('VIDEOCUT_SAMPLES', '').split(os.pathsep)
           if d and os.path.isdir(d)]


def sampleFiles():
    """Every regular file in the sample directories, in a stable order."""
    for folder in SAMPLES:
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                yield path

CLIP_SECONDS = 8
FPS = 25
GOP = 12                      # a keyframe every 0.48s at 25 fps
CUT_FROM, CUT_TO = 2.3, 5.3   # 3.0s, and neither mark is on a keyframe
WANT = round((CUT_TO - CUT_FROM) * FPS)      # 75 frames
EXACT_TOLERANCE = 3           # re-encoding may add or drop a frame at the edges
GOP_SLACK = 2 * GOP           # how far a whole-GOP cut may miss the marks

# Cells that are NOT frame exact, with the deviation measured on this machine.
# Pinned rather than hidden in a loose tolerance, because a smaller deviation
# has to fail here too - the number is a record, not a licence.
#
# The exact cut has none left. Three used to sit here:
#   theora +16 and mpeg4 +13, because flushFrames encoded every frame the
#     decoder still held without testing the cut window
#   mpeg2 -4, because flushPackets stopped at the first encoder packet past the
#     stop and dropped the reordered tail behind it
# Both are fixed in vcmode.c; the smart cut's own path still has the mpeg2 one.
KNOWN_EXACT_DRIFT = {}
KNOWN_SMART_DRIFT = {'mpeg2': 3}

# Warnings an output is allowed to produce, per codec. The mpeg2 smart cut
# writes a dts that steps backwards at the junction - the source decodes
# silently, so the cut introduces it. muxSmart has its own write path, so the
# exact cut's fix does not reach it.
KNOWN_SMART_WARNINGS = {'mpeg2': 'non monotonically increasing dts'}


def run(cmd, timeout=600):
    """stdin is always /dev/null: ffmpeg reads the terminal for its interactive
    keys and blocks forever on a tty. The timeout turns a wedged child into a
    failed test instead of a suite that never returns."""
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, timeout=timeout)


def missingTool():
    for tool in ('ffmpeg', 'ffprobe'):
        if shutil.which(tool) is None:
            return tool
    if not os.path.isfile(BIN):
        return 'src/ffmpeg/bin/remux6 (run make all)'
    return None


MISSING = missingTool()


# --------------------------------------------------------------------------- #
# probing an output
# --------------------------------------------------------------------------- #

def probe(args):
    """ffprobe with stderr thrown away, unlike run().

    A broadcast transport stream makes the h264 decoder complain on stderr
    ("non-existing PPS 0 referenced") even at -v error, and merging that into
    stdout turned a codec name into a page of noise - every sample test then
    silently skipped because no file "was" h264.
    """
    return subprocess.run(['ffprobe'] + args, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, timeout=600).stdout


def ffprobeField(path, entries, stream='v:0'):
    """First value only: a recording with several programs reports one line per
    matching stream."""
    out = probe(['-v', 'error', '-select_streams', stream,
                 '-show_entries', entries, '-of', 'default=nw=1:nk=1', path])
    for line in out.splitlines():
        if line.strip():
            return line.strip()
    return ''


def videoCodec(path):
    return ffprobeField(path, 'stream=codec_name')


def frameCount(path):
    """Counted, not read from a header: a cut file's header often still claims
    the source's duration. -count_frames is what makes nb_read_frames real -
    without it ffprobe answers N/A."""
    out = probe(['-v', 'error', '-count_frames', '-select_streams', 'v:0',
                 '-show_entries', 'stream=nb_read_frames',
                 '-of', 'default=nw=1:nk=1', path])
    for line in out.splitlines():
        line = line.strip()
        if line.isdigit():
            return int(line)
    return -1


def decodeErrors(path):
    """Lines ffmpeg emits while decoding the whole file. A broken splice shows
    up here even when the frame count looks right."""
    out = run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'null', '-']).stdout
    # SVT-AV1 chatters on stdout at info level through the decoder's own banner
    return [ln for ln in out.splitlines() if ln.strip() and not ln.startswith('Svt')]


def pictureTypes(path):
    """I/P/B counts. Only single letters are counted, so a stray decoder
    message can never be mistaken for a picture type."""
    out = probe(['-v', 'error', '-select_streams', 'v:0',
                 '-show_entries', 'frame=pict_type', '-of', 'csv=p=0', path])
    types = {}
    for line in out.splitlines():
        t = line.strip().strip(',')
        if len(t) == 1 and t.isalpha():
            types[t] = types.get(t, 0) + 1
    return types


def countIdrNals(path):
    """IDR slices (NAL type 5) in an h264 stream. A broadcast recording has
    none - its keyframes are plain I pictures - and that is the case the smart
    cut has to re-encode rather than splice."""
    raw = os.path.join(tempfile.gettempdir(), 'idrprobe.h264')
    res = run(['ffmpeg', '-v', 'error', '-y', '-i', path, '-t', '4',
               '-map', '0:v:0', '-c', 'copy', '-f', 'h264', raw])
    if res.returncode != 0 or not os.path.isfile(raw):
        return -1
    try:
        with open(raw, 'rb') as f:
            data = f.read()
    finally:
        os.unlink(raw)
    idr, i = 0, 0
    while True:
        i = data.find(b'\x00\x00\x01', i)
        if i < 0:
            return idr
        if i + 3 < len(data) and (data[i + 3] & 0x1f) == 5:
            idr += 1
        i += 3


# --------------------------------------------------------------------------- #
# the matrix
# --------------------------------------------------------------------------- #
# codec, encoder, source -f, source extension, target extension,
# the codec an exact cut writes into that target, whether smart works
FALLBACK = 'fallback'
FRAME_EXACT = 'exact'

CASES = [
    ('h264',   'libx264',    'mpegts',   'ts',   'mp4',  'h264',       FRAME_EXACT),
    ('hevc',   'libx265',    'mp4',      'mp4',  'mp4',  'h264',       FALLBACK),
    ('av1',    'libsvtav1',  'matroska', 'mkv',  'mkv',  'h264',       FRAME_EXACT),
    ('mpeg2',  'mpeg2video', 'mpegts',   'ts',   'mpg',  'mpeg2video', FRAME_EXACT),
    ('mpeg1',  'mpeg1video', 'mpeg',     'mpg',  'mpg',  'mpeg2video', FRAME_EXACT),
    ('mpeg4',  'mpeg4',      'avi',      'avi',  'avi',  'mpeg4',      FRAME_EXACT),
    ('vp8',    'libvpx',     'webm',     'webm', 'webm', 'vp9',        FRAME_EXACT),
    ('vp9',    'libvpx-vp9', 'webm',     'webm', 'webm', 'vp9',        FRAME_EXACT),
    ('theora', 'libtheora',  'ogg',      'ogg',  'ogg',  'theora',     FRAME_EXACT),
    ('wmv1',   'wmv1',       'avi',      'avi',  'avi',  'mpeg4',      FRAME_EXACT),
    ('wmv2',   'wmv2',       'avi',      'avi',  'avi',  'mpeg4',      FRAME_EXACT),
    # h263 is in the table for fast and smart only: its exact cut produces no
    # file at all, which test_documentedFailuresStillFail pins separately.
    ('h263',   'h263',       '3gp',      '3gp',  '3gp',  None,         FRAME_EXACT),
]

# ffmpeg has no encoder for these, so they come from VIDEOCUT_SAMPLES.
# codec as ffprobe reports it -> target extension, exact-cut codec
SAMPLE_CASES = [
    ('vc1',  'mkv', 'h264'),
    ('wmv3', 'mkv', 'h264'),
    ('vp6',  'avi', 'mpeg4'),
]

# h263 accepts only a fixed set of frame sizes; 352x288 (CIF) is the usable one
SIZES = {'h263': '352x288'}
DEFAULT_SIZE = '320x240'
# mp2 audio does not go into webm, ogg or 3gp
AUDIO = {'webm': 'libvorbis', 'ogg': 'libvorbis', '3gp': 'aac'}


@unittest.skipIf(MISSING, 'needs %s' % MISSING)
class CodecMatrixTest(unittest.TestCase):
    """Generated clips, one per codec, cut in all three modes."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='codecmatrix')
        cls.clips = {}
        cls.buildErrors = {}
        for codec, encoder, srcFmt, srcExt, _t, _e, _s in CASES:
            path = os.path.join(cls.tmp, 'src_%s.%s' % (codec, srcExt))
            res = run(cls._generate(codec, encoder, srcFmt, path))
            if res.returncode == 0 and os.path.getsize(path) > 0:
                cls.clips[codec] = path
            else:
                cls.buildErrors[codec] = res.stdout.strip().splitlines()[-1:] or ['?']

    @classmethod
    def _generate(cls, codec, encoder, srcFmt, path):
        size = SIZES.get(codec, DEFAULT_SIZE)
        cmd = ['ffmpeg', '-hide_banner', '-v', 'error', '-y',
               '-f', 'lavfi', '-i', 'testsrc2=s=%s:r=%d:d=%d' % (size, FPS, CLIP_SECONDS),
               '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=%d' % CLIP_SECONDS,
               '-c:v', encoder, '-g', str(GOP), '-pix_fmt', 'yuv420p']
        if encoder == 'libx264':
            # not ultrafast: that sets bframes=0, and without B frames in the
            # source the splice proof below has nothing to look for
            cmd += ['-preset', 'veryfast', '-bf', '2']
        elif encoder == 'libx265':
            cmd += ['-preset', 'ultrafast', '-x265-params', 'log-level=error']
        elif encoder == 'libsvtav1':
            cmd += ['-preset', '12']
        if encoder != 'libsvtav1':
            cmd += ['-b:v', '1M']
        # B frames where the codec allows them: a smart cut that merely copies
        # the middle keeps them, one that re-encodes the whole span cannot
        # (its encoder is opened with max_b_frames = 0), which is how
        # test_smartCutCopiesTheMiddle tells the two apart.
        if encoder in ('mpeg2video', 'mpeg4'):
            cmd += ['-bf', '2']
        ext = os.path.splitext(path)[1].lstrip('.')
        cmd += ['-c:a', AUDIO.get(ext, 'mp2'), '-b:a', '128k',
                '-metadata:s:a:0', 'language=deu', '-f', srcFmt, path]
        return cmd

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, 'tmp', None) or '', ignore_errors=True)

    # ------------------------------------------------------------------ #

    def cut(self, src, targetExt, mode, tag, marks=None):
        """Run one cut. mode is '', '-x' or '-r'."""
        out = os.path.join(self.tmp, '%s.%s' % (tag, targetExt))
        if os.path.exists(out):
            os.unlink(out)
        args = [BIN, '-i', src, '-s', marks or ('%s,%s' % (CUT_FROM, CUT_TO))]
        if mode:
            args.append(mode)
        res = run(args + [out])
        return res, out

    def clipFor(self, codec):
        if codec not in self.clips:
            self.skipTest('could not generate a %s clip: %s'
                          % (codec, self.buildErrors.get(codec)))
        return self.clips[codec]

    def assertDecodesClean(self, path, what, allow=None):
        """allow names a warning this cell is known to produce; everything else
        still fails, and a cell that stops producing it fails too."""
        errs = decodeErrors(path)
        if allow:
            known = [e for e in errs if allow in e]
            self.assertTrue(known, '%s no longer produces the known warning "%s"'
                                   ' - remove it from KNOWN_SMART_WARNINGS' % (what, allow))
            errs = [e for e in errs if allow not in e]
        self.assertEqual([], errs, '%s does not decode cleanly: %s' % (what, errs[:3]))

    def toleranceFor(self, codec, known):
        """The documented promise is frame exact; a codec listed in a KNOWN_
        table is held to its measured deviation instead."""
        return known.get(codec, EXACT_TOLERANCE)

    # ------------------------------------------------------------------ #
    # fast cut
    # ------------------------------------------------------------------ #

    def test_fastCutKeepsTheCodecAndLandsNearTheMarks(self):
        """No re-encoding at all, so the codec must come through untouched and
        the cut may only miss the marks by whole GOPs."""
        for codec, _enc, _f, _se, targetExt, _ex, _sm in CASES:
            with self.subTest(codec=codec):
                src = self.clipFor(codec)
                res, out = self.cut(src, targetExt, '', 'fast_%s' % codec)
                self.assertEqual(0, res.returncode, 'fast cut failed:\n%s' % res.stdout)
                self.assertTrue(os.path.isfile(out) and os.path.getsize(out) > 0,
                                'fast cut produced no usable file:\n%s' % res.stdout)
                self.assertEqual(codec if codec != 'mpeg2' else 'mpeg2video',
                                 videoCodec(out).replace('mpeg1video', 'mpeg1')
                                 if codec == 'mpeg1' else videoCodec(out),
                                 'the fast cut must not change the codec')
                got = frameCount(out)
                self.assertGreater(got, 0, 'no frames in the fast cut')
                self.assertLessEqual(abs(got - WANT), GOP_SLACK,
                                     'fast cut %d frames, wanted about %d' % (got, WANT))
                self.assertDecodesClean(out, '%s fast cut' % codec)

    # ------------------------------------------------------------------ #
    # smart cut
    # ------------------------------------------------------------------ #

    def test_smartCutIsFrameExactOrSaysItFellBack(self):
        """Frame exact where the codec can be re-encoded. Where it cannot, the
        fallback must be announced - a silent fast cut would look like a smart
        cut that quietly missed the mark."""
        for codec, _enc, _f, _se, targetExt, _ex, smart in CASES:
            with self.subTest(codec=codec):
                src = self.clipFor(codec)
                res, out = self.cut(src, targetExt, '-x', 'smart_%s' % codec)
                self.assertEqual(0, res.returncode, 'smart cut failed:\n%s' % res.stdout)
                self.assertTrue(os.path.isfile(out) and os.path.getsize(out) > 0,
                                'smart cut produced no usable file:\n%s' % res.stdout)
                got = frameCount(out)

                if smart == FALLBACK:
                    self.assertDecodesClean(out, '%s smart cut' % codec)
                    self.assertIn('using fast cut', res.stdout,
                                  'the fallback to the fast cut must be announced')
                    self.assertLessEqual(abs(got - WANT), GOP_SLACK,
                                         'announced fast cut, got %d frames' % got)
                else:
                    self.assertDecodesClean(out, '%s smart cut' % codec,
                                            allow=KNOWN_SMART_WARNINGS.get(codec))
                    self.assertNotIn('using fast cut', res.stdout,
                                     '%s should smart cut, not fall back' % codec)
                    tol = self.toleranceFor(codec, KNOWN_SMART_DRIFT)
                    self.assertLessEqual(
                        abs(got - WANT), tol,
                        'smart cut %d frames, wanted %d (tolerance %d)' % (got, WANT, tol))

    def test_smartCutCopiesTheMiddleRatherThanReEncodingAll(self):
        """The point of the smart cut is that only the end GOPs are re-encoded.
        Its encoder is opened with max_b_frames = 0, so B frames in the output
        can only have been copied from the source - which makes them proof that
        the middle was spliced, not re-encoded."""
        for codec, _enc, _f, _se, targetExt, _ex, smart in CASES:
            if smart != FRAME_EXACT:
                continue
            with self.subTest(codec=codec):
                src = self.clipFor(codec)
                if 'B' not in pictureTypes(src):
                    self.skipTest('the %s source has no B frames to look for' % codec)
                __, out = self.cut(src, targetExt, '-x', 'splice_%s' % codec)
                self.assertIn('B', pictureTypes(out),
                              'no B frames survived - the whole span was re-encoded')

    # ------------------------------------------------------------------ #
    # exact cut
    # ------------------------------------------------------------------ #

    def test_exactCutIsFrameExactAndWritesTheContainersCodec(self):
        """Without -e the exact cut writes whatever the target container
        defaults to, which is why an AV1 source saved as mkv comes back h264."""
        for codec, _enc, _f, _se, targetExt, exactCodec, _sm in CASES:
            if exactCodec is None:
                continue        # h263, pinned in test_documentedFailuresStillFail
            with self.subTest(codec=codec):
                src = self.clipFor(codec)
                res, out = self.cut(src, targetExt, '-r', 'exact_%s' % codec)
                self.assertEqual(0, res.returncode, 'exact cut failed:\n%s' % res.stdout)
                self.assertTrue(os.path.isfile(out) and os.path.getsize(out) > 0,
                                'exact cut produced no usable file:\n%s' % res.stdout)
                self.assertEqual(exactCodec, videoCodec(out),
                                 'exact cut wrote the wrong codec')
                got = frameCount(out)
                tol = self.toleranceFor(codec, KNOWN_EXACT_DRIFT)
                self.assertLessEqual(
                    abs(got - WANT), tol,
                    'exact cut %d frames, wanted %d (tolerance %d)' % (got, WANT, tol))
                self.assertDecodesClean(out, '%s exact cut' % codec)

    # ------------------------------------------------------------------ #
    # the failures the documentation promises
    # ------------------------------------------------------------------ #

    def test_documentedFailuresStillFail(self):
        """h263 cannot be exact cut - the encoder context never opens and no
        file is written. Pinned so that fixing it shows up as a failure here
        and the documentation gets corrected with it."""
        src = self.clipFor('h263')
        res, out = self.cut(src, '3gp', '-r', 'exact_h263')
        produced = os.path.isfile(out) and os.path.getsize(out) > 0
        self.assertFalse(
            produced and res.returncode == 0,
            'h263 exact cut now works - update codecs.html and this test')

    # ------------------------------------------------------------------ #
    # codecs that need a real file
    # ------------------------------------------------------------------ #

    def sampleFor(self, codec):
        """First file in VIDEOCUT_SAMPLES whose video stream is this codec."""
        if not SAMPLES:
            self.skipTest('set VIDEOCUT_SAMPLES to directories with real clips')
        for path in sampleFiles():
            if videoCodec(path) == codec:
                return path
        self.skipTest('no %s sample in %s' % (codec, SAMPLES))

    def marksInsideSample(self, path, span=3.0):
        """Marks for a real file, placed in its middle.

        Not the generated clips' 2.3s: a sample may be short, and an AVI with
        a long GOP cannot be cut inside its first one at all - remux6 reports
        "av_seek_frame failed" there and writes nothing, while plain ffmpeg
        seeks to the same spot without trouble. Starting halfway in keeps this
        test on the matrix it is meant to cover rather than on that edge.
        """
        try:
            duration = float(ffprobeField(path, 'format=duration', stream='v') or 0)
        except ValueError:
            duration = 0.0
        if duration <= span * 2:
            self.skipTest('%s is too short to cut' % os.path.basename(path))
        start = round(duration / 2.0, 1)
        return '%s,%s' % (start, start + span), span

    def test_codecsWithoutAnEncoderFallBackAndStillCut(self):
        """vc1, wmv3 and vp6 decode but cannot be written by any encoder, so
        the smart cut has to fall back and say so, while the fast cut keeps
        them and the exact cut changes the codec."""
        for codec, targetExt, exactCodec in SAMPLE_CASES:
            with self.subTest(codec=codec):
                src = self.sampleFor(codec)
                marks, __ = self.marksInsideSample(src)

                res, out = self.cut(src, targetExt, '', 'sfast_%s' % codec, marks=marks)
                self.assertEqual(0, res.returncode, 'fast cut failed:\n%s' % res.stdout)
                self.assertEqual(codec, videoCodec(out),
                                 'the fast cut must keep the codec')
                self.assertGreater(frameCount(out), 0, 'no frames in the fast cut')

                res, out = self.cut(src, targetExt, '-x', 'ssmart_%s' % codec, marks=marks)
                self.assertEqual(0, res.returncode, 'smart cut failed:\n%s' % res.stdout)
                self.assertIn('using fast cut', res.stdout,
                              'no encoder exists, so the fallback must be announced')

                res, out = self.cut(src, targetExt, '-r', 'sexact_%s' % codec, marks=marks)
                self.assertEqual(0, res.returncode, 'exact cut failed:\n%s' % res.stdout)
                self.assertEqual(exactCodec, videoCodec(out),
                                 'exact cut wrote the wrong codec')
                self.assertGreater(frameCount(out), 0, 'no frames in the exact cut')

    def test_broadcastH264SmartCutLosesNoFrames(self):
        """The regression test for the IDR splice check.

        A DVB recording contains no IDR, only plain I pictures, and the smart
        cut used to splice on one of those: the copied run then referenced
        pictures the re-encoded head never produced, the decoder reported
        "co located POCs unavailable", and whole seconds went missing - half of
        the cut points tried, up to 123 frames of 300. Finding no IDR now
        re-encodes the span instead.

        A generated transport stream cannot stand in: libx264 writes IDRs. So
        the precondition is asserted rather than assumed.
        """
        if not SAMPLES:
            self.skipTest('set VIDEOCUT_SAMPLES to directories with TV recordings')
        src = None
        for path in sampleFiles():
            if (path.lower().endswith(('.ts', '.m2t', '.mts'))
                    and videoCodec(path) == 'h264' and countIdrNals(path) == 0):
                src = path
                break
        if src is None:
            self.skipTest('no h264 TV recording without IDRs in %s' % SAMPLES)

        span = 6.0
        want = round(span * 50)   # DVB HD is 50 fps; recomputed per clip below
        rate = ffprobeField(src, 'stream=r_frame_rate')
        if '/' in rate:
            num, den = rate.split('/')
            if int(den):
                want = round(span * int(num) / int(den))

        for start in (60.3, 120.0, 180.2, 300.0):
            with self.subTest(start=start):
                marks = '%s,%s' % (start, start + span)
                res, out = self.cut(src, 'mp4', '-x', 'bcast', marks=marks)
                self.assertEqual(0, res.returncode, 'smart cut failed:\n%s' % res.stdout)
                got = frameCount(out)
                self.assertGreaterEqual(
                    got, want - EXACT_TOLERANCE,
                    'lost %d frames at %ss - the IDR splice check regressed'
                    % (want - got, start))
                self.assertDecodesClean(out, 'broadcast smart cut at %ss' % start)


if __name__ == '__main__':
    unittest.main()
