"""remux6 must build on every supported ffmpeg and still cut exactly like remux5.

remux6 raised the floor to ffmpeg 6 (libavcodec 60) and deleted the macros that
used to hide the old field names, so it now names three fields directly:
ch_layout.nb_channels, AVFrame.duration and AVCodecContext.frame_num. Those have
to exist on every toolchain a V6..V9 binary is built on, and only the machine
doing the build can prove it - hence a test that compiles rather than one that
reads the source.

The -x smart cut is not implemented yet and falls back to the fast cut, so
remux6 output must still match remux5 for every flag that existed before.

mkv is compared with framemd5, never byte-wise: matroska stamps a random
SegmentUID, so two runs of the *same* binary already differ at byte 221.

Stdlib only, no wheels. Skips itself when gcc, the libav headers or ffmpeg are
missing, so a guest without build tools stays green:

    cd /home/matze/git/VideoCut && python3 -m unittest discover -s tests
Tests on guests:
  mkdir test && cd test
  # copy these four over:
  #   remux5.c  remux6.c  makefile  test_remux6.py
  python3 -B -m unittest -v test_remux6
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def sourceDir():
    """Normally the repo layout. Falls back to the test's own directory so the
    sources can be checked on a bare guest by copying four files into one
    folder: remux5.c, remux6.c, makefile and this test."""
    for cand in (os.path.join(os.path.dirname(HERE), 'src', 'ffmpeg', 'src'), HERE):
        if os.path.isfile(os.path.join(cand, 'remux6.c')):
            return cand
    return os.path.join(os.path.dirname(HERE), 'src', 'ffmpeg', 'src')


SRCDIR = sourceDir()

#the cut flags that existed in remux5. -x is deliberately absent: remux5 rejects it.
LEGACY_FLAGS = [
    ('h264 TS  -> mkv', 'h264.ts', 'mkv', ['-s', '1.0,5.0']),
    ('h264 TS  -> mkv 2 segments', 'h264.ts', 'mkv', ['-s', '0.5,2.0,3.0,5.5']),
    ('h264 TS  -> mp4', 'h264.ts', 'mp4', ['-s', '1.0,5.0']),
    ('h264 TS  -> mkv -m', 'h264.ts', 'mkv', ['-s', '1.0,5.0', '-m']),
    ('h264 TS  -> mkv -n', 'h264.ts', 'mkv', ['-s', '1.0,5.0', '-n']),
    ('h264 TS  -> mkv -l', 'h264.ts', 'mkv', ['-s', '1.0,5.0', '-l', 'deu,eng']),
    ('h264 TS  -> mkv -z', 'h264.ts', 'mkv', ['-s', '1.0,5.0', '-z']),
    ('mpeg2 TS -> mkv', 'mpeg2.ts', 'mkv', ['-s', '1.0,5.0']),
    ('mpeg2 TS -> mpg', 'mpeg2.ts', 'mpg', ['-s', '1.0,5.0']),
    ('h264 mp4 -> mkv', 'h264.mp4', 'mkv', ['-s', '1.0,5.0']),
    ('h264 mp4 -> mp4', 'h264.mp4', 'mp4', ['-s', '1.0,5.0']),
    ('h264 TS  -> mkv -r', 'h264.ts', 'mkv', ['-s', '1.0,3.0', '-r']),
    ('mpeg2 TS -> mkv -r', 'mpeg2.ts', 'mkv', ['-s', '1.0,3.0', '-r']),
    ('h264 mp4 -> mp4 -r', 'h264.mp4', 'mp4', ['-s', '1.0,3.0', '-r']),
]

#8 seconds at 320x240 keeps the whole suite in the low seconds while still
#giving every clip several complete GOPs to cut across
CLIP_SECONDS = 8
CLIP_SIZE = '320x240'
GOP = '12'


def run(cmd, cwd=None):
    """stdin is always /dev/null: ffmpeg reads the terminal for its interactive
    keys, and cc reads the program itself when asked for stdin - either one
    blocks forever on a tty. The timeout turns a wedged child into a failed
    test instead of a suite that never returns."""
    return subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=300)


def haveHeaders():
    """a compiler alone is not enough - the libav dev headers must be there too"""
    probe = '#include <libavcodec/version.h>\nint main(void){return 0;}\n'
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, 'p.c')
        with open(src, 'w') as f:
            f.write(probe)
        return run(['cc', '-fsyntax-only', src]).returncode == 0


def missingBuildTool():
    """what the compile checks need. No ffmpeg binary among it on purpose: the
    whole point of running this on an older toolchain is to compile there, and a
    guest without the ffmpeg CLI must still answer that question."""
    for tool in ('cc', 'make'):
        if shutil.which(tool) is None:
            return tool
    #remux5.c and the makefile are needed too: the test builds both binaries
    #with the project's own CFLAGS and compares one against the other.
    #remux6 is split into modules, so all of its sources have to be present.
    for name in ('remux5.c', 'makefile', 'remux6.c', 'vctypes.h',
                 'vcmux.c', 'vcmux.h', 'vcmode.c', 'vcmode.h',
                 'vcgop.c', 'vcgop.h', 'vccodec.c', 'vccodec.h'):
        if not os.path.isfile(os.path.join(SRCDIR, name)):
            return '%s in %s' % (name, SRCDIR)
    if not haveHeaders():
        return 'libavcodec headers (apt: libavcodec-dev libavformat-dev libavutil-dev)'
    return None


def missingMediaTool():
    """only the behaviour comparison needs the ffmpeg CLI - it generates the
    clips and computes the framemd5"""
    for tool in ('ffmpeg', 'ffprobe'):
        if shutil.which(tool) is None:
            return '%s (apt: ffmpeg)' % tool
    return None


MISSING_BUILD = missingBuildTool()
MISSING_MEDIA = missingMediaTool()

_BUILD = None


def buildOnce():
    """Both classes need the binaries; build them a single time per run.

    The project's own makefile, so the real CFLAGS are what gets verified. The
    bare targets build in place (both gitignored) and never run the cp into
    ffmpeg/bin, so a committed V* binary cannot be clobbered.
    """
    global _BUILD
    if _BUILD is None:
        r5 = os.path.join(SRCDIR, 'remux5')
        r6 = os.path.join(SRCDIR, 'remux6')
        #a binary that was already there was built by hand - leave it behind
        ours = [p for p in (r5, r6) if not os.path.isfile(p)]
        _BUILD = (run(['make', 'remux5', 'remux6'], cwd=SRCDIR), r5, r6, ours)
    return _BUILD


def tearDownModule():
    if _BUILD is None:
        return
    for binary in _BUILD[3]:
        if os.path.isfile(binary):
            os.remove(binary)


def libavcodecMajor():
    """the major the headers on this box declare, straight from the macro.
    Preprocesses a real file - never stdin, which would block on a tty."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, 'v.c')
        with open(src, 'w') as f:
            f.write('#include <libavcodec/version.h>\n')
        out = run(['cc', '-E', '-dM', src]).stdout
    m = re.search(r'^#define LIBAVCODEC_VERSION_MAJOR\s+(\d+)', out, re.M)
    return int(m.group(1)) if m else None


def framemd5(path):
    """per packet hash plus timestamps - survives matroska's random SegmentUID"""
    res = run(['ffmpeg', '-hide_banner', '-v', 'error', '-i', path,
               '-map', '0', '-c', 'copy', '-f', 'framemd5', '-'])
    return [ln for ln in res.stdout.splitlines() if not ln.startswith('#')]


def frametiming(path):
    """framemd5 without the payload: stream, dts, pts and duration per packet.

    What a re-encode may legitimately differ in, and what it may not. remux6 is
    no longer byte-identical to remux5 on a transcode - flushFrames hands the
    decoder's remaining frames to handleFrame now, so they are normalised like
    every other frame (pict_type left to the encoder) instead of being encoded
    with whatever type they were decoded as. The tail's bytes change; its count
    and timing must not.
    """
    return [','.join(ln.split(',')[:4]) for ln in framemd5(path)]


def span(path):
    """seconds from the first to the last video pts - how much of the timeline
    the cut really covers, independent of how many packets carry it.
    pts_time, not pts: mkv counts in 1/1000 and mp4 in 1/90000."""
    out = run(['ffprobe', '-v', 'fatal', '-select_streams', 'v:0',
               '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', path]).stdout
    v = []
    for tok in out.replace(',', ' ').split():
        try:
            v.append(float(tok))
        except ValueError:
            pass
    if len(v) < 2:
        return 0.0
    v.sort()
    return v[-1]-v[0]


def decodeErrors(path):
    return len(run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'null', '-']).stdout.splitlines())


def maxGlibc(binary):
    out = run(['objdump', '-T', binary]).stdout
    vers = sorted({tuple(int(p) for p in v.split('.')[1:])
                   for v in re.findall(r'GLIBC_[0-9.]+', out)})
    return vers[-1] if vers else None


class InstalledBinaryTest(unittest.TestCase):
    """The binary VideoCut actually launches is ffmpeg/bin/remux6, not the one
    the build leaves next to the sources - only "make all" copies it across.

    A stale one there fails in the ugliest way: Cutter.py sends -x, getopt
    rejects it, remux6 exits 22, and the usage text goes to stdout where only
    "Err:" lines are surfaced - so the user sees a non-zero exit and nothing
    else. That happened, hence this check.
    """

    BIN = os.path.join(os.path.dirname(SRCDIR), 'bin', 'remux6')

    @unittest.skipIf(not os.path.isfile(BIN), 'no installed remux6 - run make all')
    def test_installedBinaryAcceptsEveryFlagCutterSends(self):
        usage = run([self.BIN, '-?']).stdout
        #the flags VCCutter.cut can put on the command line
        for flag in ('-s', '-r', '-x', '-a', '-e', '-l', '-m', '-n', '-z', '-i'):
            with self.subTest(flag):
                self.assertIn(flag + ':', usage,
                              '%s does not document %s - it is probably stale, '
                              'run "make -C src/ffmpeg/src all"' % (self.BIN, flag))

    @unittest.skipIf(not os.path.isfile(BIN), 'no installed remux6 - run make all')
    def test_rejectedOptionSaysWhy(self):
        """exit code alone is not a diagnosis - the reason has to carry the
        "Err:" prefix or Cutter.py drops it"""
        res = run([self.BIN, '-i', '/nonexistent.ts', '-s', '1.0,2.0', '-Q', '/tmp/x.mkv'])
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(any(ln.startswith('Err:') for ln in res.stdout.splitlines()),
                        'nothing with an "Err:" prefix - the caller would report '
                        'only a bare exit status')


@unittest.skipIf(MISSING_BUILD, 'needs %s' % MISSING_BUILD)
class Remux6BuildTest(unittest.TestCase):
    """Compiles remux6 on this toolchain. Needs no ffmpeg binary at all, so a
    bare guest with only the dev packages still answers the version question."""

    @classmethod
    def setUpClass(cls):
        cls.build, cls.r5, cls.r6, __ = buildOnce()
        if cls.build.returncode != 0:
            raise AssertionError('build failed:\n%s' % cls.build.stdout)
        cls.tmp = tempfile.mkdtemp(prefix='remux6build')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, 'tmp', None) or '', ignore_errors=True)

    def test_buildIsWarningFree(self):
        """-Wall -Wextra on the real makefile flags, both binaries"""
        warnings = [ln for ln in self.build.stdout.splitlines() if 'warning:' in ln]
        self.assertEqual(warnings, [], 'compiler warnings:\n%s' % '\n'.join(warnings))

    def test_versionFloorMatchesTheHeaders(self):
        """the #error must accept this toolchain, and the right #if branch taken.

        This is the whole point of running the suite on an ffmpeg 6 box: there
        the legacy branch is compiled, which a libavcodec 62+ machine never sees.
        """
        major = libavcodecMajor()
        self.assertIsNotNone(major, 'could not read LIBAVCODEC_VERSION_MAJOR')
        self.assertGreaterEqual(major, 60, 'remux6 requires ffmpeg 6 - build must have failed')
        legacy = major <= 61
        probe = os.path.join(self.tmp, 'branch.c')
        with open(probe, 'w') as f:
            f.write('#include <libavcodec/version.h>\n'
                    '#if (LIBAVCODEC_VERSION_MAJOR < 60)\n'
                    '  #error "Ffmpeg 6.0 or newer is required"\n'
                    '#endif\n'
                    '#if (LIBAVCODEC_VERSION_MAJOR <= 61)\n'
                    'int legacy = 1;\n#else\nint legacy = 0;\n#endif\n'
                    '#include <stdio.h>\n'
                    'int main(void){ printf("%d\\n", legacy); return 0; }\n')
        exe = os.path.join(self.tmp, 'branch')
        self.assertEqual(run(['cc', '-o', exe, probe]).returncode, 0)
        self.assertEqual(run([exe]).stdout.strip(), '1' if legacy else '0',
                         'libavcodec %d took the wrong branch' % major)

    def test_modernFieldNamesExistOnThisToolchain(self):
        """ch_layout.nb_channels, AVFrame.duration and frame_num are used
        unconditionally now, so a toolchain lacking any of them must not build
        remux6 silently - it would fail here first."""
        probe = os.path.join(self.tmp, 'fields.c')
        with open(probe, 'w') as f:
            f.write('#include <libavcodec/avcodec.h>\n'
                    'int main(void){\n'
                    '  AVCodecParameters p; AVFrame f; AVCodecContext c;\n'
                    '  (void)p.ch_layout.nb_channels; (void)f.duration; (void)c.frame_num;\n'
                    '  return 0;\n}\n')
        res = run(['cc', '-fsyntax-only', probe])
        self.assertEqual(res.returncode, 0,
                         'a field remux6 relies on is missing:\n%s' % res.stdout)

    @unittest.skipIf(shutil.which('objdump') is None, 'needs objdump')
    def test_glibcFloorUnchangedByTheFork(self):
        """both built by the same compiler in the same run, so a difference here
        is the fork's doing and would raise the floor for the shipped binaries"""
        self.assertEqual(maxGlibc(self.r6), maxGlibc(self.r5))


@unittest.skipIf(MISSING_BUILD or MISSING_MEDIA,
                 'needs %s' % (MISSING_BUILD or MISSING_MEDIA))
class Remux6CutTest(unittest.TestCase):
    """Cuts generated clips with both binaries and compares the results."""

    @classmethod
    def setUpClass(cls):
        build, cls.r5, cls.r6, __ = buildOnce()
        if build.returncode != 0:
            raise AssertionError('build failed:\n%s' % build.stdout)

        cls.tmp = tempfile.mkdtemp(prefix='remux6cut')
        cls.clips = {}
        for name, vcodec, fmt in (('h264.ts', 'libx264', 'mpegts'),
                                  ('mpeg2.ts', 'mpeg2video', 'mpegts'),
                                  ('h264.mp4', 'libx264', 'mp4')):
            path = os.path.join(cls.tmp, name)
            cmd = ['ffmpeg', '-hide_banner', '-v', 'error', '-y',
                   '-f', 'lavfi', '-i', 'testsrc2=s=%s:r=25:d=%d' % (CLIP_SIZE, CLIP_SECONDS),
                   '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=%d' % CLIP_SECONDS,
                   '-c:v', vcodec, '-g', GOP, '-b:v', '1M']
            if vcodec == 'libx264':
                cmd += ['-preset', 'ultrafast']
            cmd += ['-c:a', 'mp2', '-b:a', '128k',
                    '-metadata:s:a:0', 'language=deu', '-f', fmt, path]
            res = run(cmd)
            if res.returncode != 0:
                raise AssertionError('could not build %s:\n%s' % (name, res.stdout))
            cls.clips[name] = path
        cls._buildSubtitleClips()

    #Two mkv clips with subtitles: one whose subtitle carries no language tag -
    #broadcast and camera material frequently has none, and such a stream used
    #to be dropped without a word - and one tagged deu+eng to prove an explicit
    #-l request is not widened by the fallback.
    @classmethod
    def _buildSubtitleClips(cls):
        srt = os.path.join(cls.tmp, 'cues.srt')
        with open(srt, 'w') as f:
            for n, (a, b) in enumerate(((1, 2), (3, 4), (5, 6)), start=1):
                f.write('%d\n00:00:0%d,000 --> 00:00:0%d,000\ncue %d\n\n' % (n, a, b, n))
        base = ['ffmpeg', '-hide_banner', '-v', 'error', '-y',
                '-f', 'lavfi', '-i', 'testsrc2=s=%s:r=25:d=%d' % (CLIP_SIZE, CLIP_SECONDS),
                '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=%d' % CLIP_SECONDS,
                '-i', srt]
        enc = ['-c:v', 'libx264', '-preset', 'ultrafast', '-g', GOP,
               '-c:a', 'mp2', '-b:a', '128k', '-c:s', 'copy']

        untagged = os.path.join(cls.tmp, 'subs_untagged.mkv')
        res = run(base + ['-map', '0:v', '-map', '1:a', '-map', '2:s'] + enc + [untagged])
        if res.returncode == 0:
            cls.clips['subs_untagged.mkv'] = untagged

        tagged = os.path.join(cls.tmp, 'subs_tagged.mkv')
        res = run(base + ['-i', srt,
                          '-map', '0:v', '-map', '1:a', '-map', '2:s', '-map', '3:s'] + enc +
                  ['-metadata:s:s:0', 'language=deu', '-metadata:s:s:1', 'language=eng', tagged])
        if res.returncode == 0:
            cls.clips['subs_tagged.mkv'] = tagged

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(getattr(cls, 'tmp', None) or '', ignore_errors=True)

    def subtitleLanguages(self, path):
        """languages of the subtitle streams that survived, '' when untagged"""
        out = run(['ffprobe', '-v', 'fatal', '-select_streams', 's',
                   '-show_entries', 'stream_tags=language', '-of', 'csv=p=0', path]).stdout
        return [ln.strip() for ln in out.splitlines() if ln.strip() != '']

    def subtitleStreamCount(self, path):
        out = run(['ffprobe', '-v', 'fatal', '-select_streams', 's',
                   '-show_entries', 'stream=index', '-of', 'csv=p=0', path]).stdout
        return len([ln for ln in out.splitlines() if ln.strip()])

    def subtitlePacketCount(self, path):
        out = run(['ffprobe', '-v', 'fatal', '-select_streams', 's',
                   '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', path]).stdout
        return len([ln for ln in out.splitlines() if ln.strip()])

    def cut(self, binary, clip, ext, args, tag):
        out = os.path.join(self.tmp, '%s.%s' % (tag, ext))
        res = run([binary, '-i', self.clips[clip]] + args + [out])
        return res, out

    def requireSmartCut(self):
        """The rebuild starts from remux5's code, so -x only exists once the
        smart cut is ported. Skip rather than fail while it is being staged -
        a failure here would be read as a regression in the modes that work."""
        res, __ = self.cut(self.r6, 'h264.ts', 'mkv', ['-s', '1.0,2.0', '-x'], 'probe')
        if res.returncode != 0 and 'usage:' in res.stdout:
            self.skipTest('-x not implemented yet in this build')

    def test_untaggedSubtitleIsKeptAndCut(self):
        """a subtitle stream with no language tag must survive the cut. It used
        to be dropped silently: an AVCHD recording lost all 560 PGS packets,
        because only languages matching the wanted list were ever mapped."""
        if 'subs_untagged.mkv' not in self.clips:
            self.skipTest('could not build the untagged subtitle clip')
        res, out = self.cut(self.r6, 'subs_untagged.mkv', 'mkv', ['-s', '0.5,6.5'], 'su')
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(self.subtitleStreamCount(out), 1, 'the subtitle stream was dropped')
        self.assertGreater(self.subtitlePacketCount(out), 0, 'no subtitle packets were written')

    def test_explicitLanguageIsNotWidenedByTheFallback(self):
        """-l deu means German. The fallback for untagged streams must not fill
        the leftover slots with other languages - that returned deu plus two
        English tracks on a disc rip with 18 of them."""
        if 'subs_tagged.mkv' not in self.clips:
            self.skipTest('could not build the tagged subtitle clip')
        res, out = self.cut(self.r6, 'subs_tagged.mkv', 'mkv', ['-s', '0.5,6.5', '-l', 'deu'], 'sl')
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(self.subtitleLanguages(out), ['deu'])

    def test_subtitlesStrippedWhenAsked(self):
        """-n removes them whether they were tagged or not"""
        for clip in ('subs_tagged.mkv', 'subs_untagged.mkv'):
            if clip not in self.clips:
                continue
            with self.subTest(clip):
                res, out = self.cut(self.r6, clip, 'mkv', ['-s', '0.5,6.5', '-n'], 'sn')
                self.assertEqual(res.returncode, 0, res.stdout)
                self.assertEqual(self.subtitleStreamCount(out), 0)

    def test_subtitleDropIsLoggedWhenTheTargetCannotHoldIt(self):
        """mp4 takes no copied srt, so the stream goes - but it must be said,
        not done quietly. The message exists in _createOutputForSubTitles and
        only started firing once untagged streams were mapped at all."""
        if 'subs_untagged.mkv' not in self.clips:
            self.skipTest('could not build the untagged subtitle clip')
        res, out = self.cut(self.r6, 'subs_untagged.mkv', 'mp4', ['-s', '0.5,6.5'], 'sm')
        self.assertEqual(res.returncode, 0, res.stdout)
        if self.subtitleStreamCount(out) == 0:
            self.assertIn('removed', res.stdout,
                          'the subtitle was dropped without saying so')

    def videoCodec(self, path):
        #csv=p=0 still appends the field separator, hence the strip
        return run(['ffprobe', '-v', 'fatal', '-select_streams', 'v:0',
                    '-show_entries', 'stream=codec_name',
                    '-of', 'csv=p=0', path]).stdout.strip().strip(',')

    def test_targetCodecFlagChangesTheEncodedCodec(self):
        """-e names what the transcode writes. Without it the container decides,
        which is h264 for mp4 and mkv - that default is why an av1 source came
        out as h264 and why a card's av1 encoder was unreachable from -r."""
        res, out = self.cut(self.r6, 'h264.ts', 'mkv', ['-s', '1.0,3.0', '-r'], 'tc0')
        if res.returncode != 0:
            self.skipTest('-r unavailable here: %s' % res.stdout[-200:])
        self.assertEqual(self.videoCodec(out), 'h264', 'the container default should be h264')

        res, out = self.cut(self.r6, 'h264.ts', 'mkv',
                            ['-s', '1.0,3.0', '-r', '-e', 'mpeg2'], 'tc1')
        if res.returncode != 0:
            self.skipTest('mpeg2 encoding unavailable here')
        self.assertEqual(self.videoCodec(out), 'mpeg2video')

    def test_targetCodecIsOnlyAPreferenceWithHardware(self):
        """-e alone demands the codec; with -a it is what the app asks for to
        keep the source codec, so a card that cannot encode it must write the
        container's codec instead of dropping both halves to software. Which
        branch runs depends on the card, so both are accepted - but the log and
        the output codec have to agree."""
        res, out = self.cut(self.r6, 'h264.ts', 'mkv',
                            ['-s', '1.0,3.0', '-r', '-a', 'auto', '-e', 'mpeg2'], 'pref')
        if res.returncode != 0:
            self.skipTest('-r unavailable here')
        fellBack = "writing the container's codec" in res.stdout
        self.assertEqual(self.videoCodec(out), 'h264' if fellBack else 'mpeg2video',
                         'the log and the written codec disagree:\n%s' % res.stdout[-400:])
        self.assertGreater(len(framemd5(out)), 1)

    def test_hardwareNoneIsExactlyTheSoftwarePath(self):
        """-a none is the default, so it must not change a single byte"""
        r1, plain = self.cut(self.r6, 'h264.ts', 'mkv', ['-s', '1.0,3.0', '-r'], 'hw0')
        r2, none = self.cut(self.r6, 'h264.ts', 'mkv', ['-s', '1.0,3.0', '-r', '-a', 'none'], 'hw1')
        if r1.returncode != 0 or r2.returncode != 0:
            self.skipTest('-r unavailable here')
        self.assertEqual(framemd5(plain), framemd5(none))

    def test_hardwareAutoAlwaysProducesAValidCut(self):
        """Whether this machine has a usable encoder is not the point: -a auto
        must either use one or say it is falling back, and the cut has to come
        out valid either way. A hardware path that fails mid-cut is the failure
        mode this guards against."""
        res, out = self.cut(self.r6, 'h264.ts', 'mkv',
                            ['-s', '1.0,3.0', '-r', '-a', 'auto'], 'hwa')
        if res.returncode != 0:
            self.skipTest('-r unavailable here')
        self.assertGreater(len(framemd5(out)), 1, '-a auto produced no packets')
        self.assertIn('Pipeline: ', res.stdout,
                      'the run did not report what it used')
        #whichever path ran, the result must decode
        self.assertLessEqual(decodeErrors(out), decodeErrors(self.cut(
            self.r6, 'h264.ts', 'mkv', ['-s', '1.0,3.0', '-r'], 'hwb')[1]) + 2)

    def test_hardwareDecodeNeverRunsWithoutHardwareEncode(self):
        """Measured on an Intel Arc: hardware decode feeding a SOFTWARE encoder
        took 26.0s where all-software took 0.73s, because every frame has to be
        copied back out of the GPU. So the two halves move together or not at
        all - a log that claims hardware decode while falling back on the
        encoder means that pairing came back."""
        res, out = self.cut(self.r6, 'h264.ts', 'mkv',
                            ['-s', '1.0,3.0', '-r', '-a', 'auto'], 'hwc')
        if res.returncode != 0:
            self.skipTest('-r unavailable here')
        #one line names both halves, software included - so it is always there
        hw = [ln for ln in res.stdout.splitlines() if 'Pipeline: ' in ln]
        self.assertEqual(len(hw), 1, 'expected one Pipeline line: %s' % res.stdout)
        self.assertIn('decode', hw[0], '-r must report a decode half: %s' % hw[0])
        decodeOnGpu = 'decode software' not in hw[0]
        encodeOnGpu = 'encode software' not in hw[0]
        self.assertFalse(decodeOnGpu and not encodeOnGpu,
                         'hardware decode with a software encoder is slower than '
                         'all-software and must not be chosen: %s' % (hw or res.stdout))
        self.assertGreater(len(framemd5(out)), 1)

    def test_hardwareIsReportedOncePerRun(self):
        """The transcode frees its encoder after every cut and opens a new one,
        which used to reprobe and relog the whole hardware setup per segment -
        five lines per cut on the console. The decision is one per run, so the
        log must be too, however many cuts there are."""
        cuts = ['-s', '1.0,2.0,3.0,4.0,5.0,6.0', '-r']
        #both paths: -a auto takes the encoder this machine has, -a none is the
        #software encoder everywhere, and each has its own setup lines
        for tag, args in (('hwr', cuts + ['-a', 'auto']), ('swr', cuts)):
            res, out = self.cut(self.r6, 'h264.ts', 'mkv', args, tag)
            if res.returncode != 0:
                self.skipTest('-r unavailable here')
            lines = res.stdout.splitlines()
            #one line per run naming what was used; it reports the software
            #case too, so it must be there exactly once, not "at most once"
            pipeline = [ln for ln in lines if 'Pipeline:' in ln]
            self.assertEqual(len(pipeline), 1,
                             '%s: expected one Pipeline line, got %r' % (tag, pipeline))
            if tag == 'swr':
                self.assertIn('decode software, encode software', pipeline[0])
            for text in ('Pipeline: ', 'Probing hardware', 'Hardware encoder',
                         'No hardware encoder', 'encoding threads',
                         'Using GLOBAL encode headers'):
                with self.subTest(tag=tag, line=text):
                    self.assertLessEqual(len([ln for ln in lines if text in ln]), 1,
                                         '%r logged more than once for a three part cut' % text)
            self.assertGreater(len(framemd5(out)), 1)

    def test_pipelineNamesTheStreamCopy(self):
        """The fast cut and the split decode nothing, so they never reach the
        frame loop where the hardware decision is recorded. They still have to
        say what they did - a silent run used to be indistinguishable from a
        run that quietly dropped to software."""
        for tag, args in (('pipefast', ['-s', '1.0,3.0']),
                          ('pipesplit', ['-s', '1.0,3.0', '-c'])):
            res, __ = self.cut(self.r6, 'h264.ts', 'mkv', args, tag)
            with self.subTest(tag=tag):
                self.assertEqual(res.returncode, 0, res.stdout)
                self.assertIn('Pipeline: stream copy', res.stdout)

    def test_badHardwareArgumentIsRejected(self):
        """a typo must not silently mean "no hardware" - that would hide it"""
        res, __ = self.cut(self.r6, 'h264.ts', 'mkv',
                           ['-s', '1.0,3.0', '-r', '-a', 'nosuchthing'], 'hwx')
        self.assertNotEqual(res.returncode, 0)

    def test_matchesRemux5ForEveryLegacyFlag(self):
        """A copied cut must still come out byte for byte as remux5 made it.

        A transcode (-r) is not compared against remux5 any more. remux5 is the
        legacy engine and keeps two faults remux6 has fixed: it encodes the
        frames its decoder still holds without testing the cut window, and it
        abandons the encoder's reordered tail at the first packet past the stop.
        remux6 therefore writes a different - longer, more correct - transcode
        on purpose, and holding it to remux5's output would pin the new engine
        to the old engine's bugs.

        What remains checkable here is that remux6 never writes LESS than the
        legacy engine and that both files decode. Frame exactness itself is
        covered properly in test_codecmatrix, against an answer known in
        advance rather than against remux5.
        """
        for desc, clip, ext, args in LEGACY_FLAGS:
            with self.subTest(desc):
                r5, out5 = self.cut(self.r5, clip, ext, args, 'o5')
                r6, out6 = self.cut(self.r6, clip, ext, args, 'o6')
                self.assertEqual(r5.returncode, r6.returncode,
                                 'exit differs\nremux5:\n%s\nremux6:\n%s' % (r5.stdout, r6.stdout))
                if '-r' in args:
                    sig5 = frametiming(out5)
                    sig6 = frametiming(out6)
                    self.assertGreater(len(sig5), 1, 'remux5 produced no packets')
                    self.assertGreaterEqual(len(sig6), len(sig5),
                                            'remux6 wrote fewer packets than remux5')
                    self.assertEqual(0, decodeErrors(out6),
                                     'remux6 output does not decode cleanly')
                else:
                    sig5 = framemd5(out5)
                    self.assertGreater(len(sig5), 1, 'remux5 produced no packets')
                    self.assertEqual(sig5, framemd5(out6), 'framemd5 differs')

    def test_smartFlagIsNewInRemux6(self):
        """-x must be unknown to remux5, otherwise the comparison above is moot"""
        res, _ = self.cut(self.r5, 'h264.ts', 'mkv', ['-s', '1.0,5.0', '-x'], 'x5')
        self.assertNotEqual(res.returncode, 0, 'remux5 unexpectedly accepted -x')

    #the clips are built with -g 12 at 25fps, so keyframes land every 0.48s.
    #0.70 sits mid GOP between 0.48 and 0.96 - the only case where smart cut can
    #differ from fast, since fast snaps to the nearer keyframe. 2.40 is 5 GOPs
    #exactly, so the stop is on a keyframe and only the start varies.
    MID_GOP = ['-s', '0.70,2.40']
    MID_GOP_WANTED = 2.40 - 0.70

    def test_smartCutLandsCloserToTheCutPointThanFast(self):
        """the whole point of smart cut: a mid GOP cut in must not snap back"""
        self.requireSmartCut()
        for clip, ext in (('h264.ts', 'mkv'), ('mpeg2.ts', 'mkv')):
            with self.subTest(clip):
                rs, smart = self.cut(self.r6, clip, ext, self.MID_GOP + ['-x'], 'sm')
                self.assertEqual(rs.returncode, 0, rs.stdout)
                if 'smart cut enabled' not in rs.stdout.lower():
                    self.skipTest('smart cut not available for %s here' % clip)
                __, fast = self.cut(self.r6, clip, ext, self.MID_GOP, 'ft')
                sErr = abs(span(smart) - self.MID_GOP_WANTED)
                fErr = abs(span(fast) - self.MID_GOP_WANTED)
                self.assertLess(sErr, fErr,
                                'smart %.3fs off, fast %.3fs off - no improvement' % (sErr, fErr))

    def test_smartCutOutputStaysDecodable(self):
        """the junctions splice two encoders' output into one stream - it has to
        decode without errors the plain copy does not also produce"""
        self.requireSmartCut()
        for clip, ext in (('h264.ts', 'mkv'), ('mpeg2.ts', 'mkv')):
            with self.subTest(clip):
                rs, smart = self.cut(self.r6, clip, ext, self.MID_GOP + ['-x'], 'sd')
                self.assertEqual(rs.returncode, 0, rs.stdout)
                self.assertNotIn('Err: Error muxing', rs.stdout,
                                 'the muxer rejected packets - dts is not monotonic')
                __, fast = self.cut(self.r6, clip, ext, self.MID_GOP, 'fd')
                self.assertGreater(len(framemd5(smart)), 1, 'smart cut wrote no packets')
                base = decodeErrors(fast)
                self.assertLessEqual(decodeErrors(smart), base + 4,
                                     'smart cut adds decode errors over the copy (%d vs %d)'
                                     % (decodeErrors(smart), base))

    def test_ineligibleSourceFallsBackAndStillCuts(self):
        """an AVCC mp4 source cannot be spliced yet, so -x must quietly become a
        fast cut rather than fail or write a header-only file"""
        self.requireSmartCut()
        rs, out = self.cut(self.r6, 'h264.mp4', 'mp4', self.MID_GOP + ['-x'], 'fb')
        self.assertEqual(rs.returncode, 0, rs.stdout)
        self.assertIn('smart cut', rs.stdout.lower(), 'the decision must be logged')
        self.assertGreater(len(framemd5(out)), 1, 'fallback produced no packets')


if __name__ == '__main__':
    unittest.main()
