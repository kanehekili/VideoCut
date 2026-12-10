"""What the save dialog offers, and that asking it never throws.

Saving an HEVC cut died with KeyError: 'm4a'. Two reasons, both pinned here:

ffprobe reports the video codec as "hevc", the container tables spell it
"h265", so no container matched and the extension list came out empty. The
"nothing fits - offer the source format" fallback then indexed the extension
table with the format names ffprobe hands out (mov,mp4,m4a,3gp,3g2,mj2), and
only some of those are muxers. m4a is not.

The codec name is normalised through encodableCodecs now - the same table
getPreferredTargetCodec already used - and the fallback skips names it does
not know. The regression rows below are the formats that worked before and
have to keep answering exactly what they answered.

Extension lists are compared as sets: getDialogFileExtensionsFor joins a set,
so the order of the wildcards changes with the interpreter's hash seed.

    cd /home/matze/git/VideoCut && python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from FFMPEGTools import FORMATS  # noqa: E402

# what ffprobe reports for a file muxed by the mov/mp4 family - m4a, 3g2 and
# mj2 are format names, not muxers, and that is what broke the fallback
MP4_FORMATS = ['mov', 'mp4', 'm4a', '3gp', '3g2', 'mj2']
MKV_FORMATS = ['matroska', 'webm']
TS_FORMATS = ['mpegts']


#every case the tests below check an order for - also fed to the stability test
CASES = [
    ('hevc', None, MP4_FORMATS, None),
    ('hevc', 'aac', MKV_FORMATS, 'subrip'),
    ('h264', 'aac', MP4_FORMATS, None),
    ('h264', 'mp2', TS_FORMATS, 'dvbsub'),
    ('mpeg2video', 'ac3', TS_FORMATS, None),
    ('theora', 'vorbis', ['ogg'], None),
    ('vc1', None, MKV_FORMATS, None),
    ('fakecodec', 'fakeaudio', ['nosuchformat'], None),
]


def extensions(vCodec, aCodec, formats, sCodec=None):
    return set(FORMATS.getDialogFileExtensionsFor(vCodec, aCodec, formats, sCodec).split())


def wildcards(vCodec, aCodec, formats, sCodec=None):
    """the list as the dialog gets it - order included"""
    return FORMATS.getDialogFileExtensionsFor(vCodec, aCodec, formats, sCodec).split()


class HevcSourceTest(unittest.TestCase):
    """the file that failed: hevc, no audio stream, mp4 container"""

    def test_dialogOffersMp4(self):
        self.assertIn('*.mp4', extensions('hevc', None, MP4_FORMATS))

    def test_targetIsMp4(self):
        self.assertEqual(FORMATS.getPreferredTargetExtension('hevc', None, MP4_FORMATS), 'mp4')

    def test_withAudioToo(self):
        self.assertIn('*.mp4', extensions('hevc', 'aac', MP4_FORMATS))

    def test_matroskaSourceKeepsMatroska(self):
        offered = extensions('hevc', 'aac', MKV_FORMATS, 'subrip')

        self.assertIn('*.mkv', offered)
        self.assertEqual(FORMATS.getPreferredTargetExtension('hevc', 'aac', MKV_FORMATS, 'subrip'),
                         'mkv')

    def test_webmIsNotOfferedForHevc(self):
        # webm holds neither hevc nor aac - it was offered only because the
        # empty list fell through to "offer the source formats"
        self.assertNotIn('*.webm', extensions('hevc', 'aac', MKV_FORMATS, 'subrip'))

    def test_bothSpellingsAnswerTheSame(self):
        self.assertEqual(extensions('hevc', 'aac', MP4_FORMATS),
                         extensions('h265', 'aac', MP4_FORMATS))

    def test_dialogAndTargetCodecAgree(self):
        # getPreferredTargetCodec keeps hevc as hevc for an mp4 target, so the
        # dialog has to offer mp4 for an hevc source - one table, one answer
        self.assertEqual(FORMATS.getPreferredTargetCodec('hevc', '/tmp/out.mp4'), 'hevc')
        self.assertIn('*.mp4', extensions('hevc', None, MP4_FORMATS))


class TableCodecTest(unittest.TestCase):

    def test_hevcIsH265(self):
        self.assertEqual(FORMATS.tableCodec('hevc'), 'h265')

    def test_namesTheTablesAlreadyUseStay(self):
        for codec in ('h264', 'mpeg2video', 'vp9', 'av1'):
            with self.subTest(codec=codec):
                self.assertEqual(FORMATS.tableCodec(codec), codec)

    def test_unknownCodecPassesThrough(self):
        # vc1 and wmv3 have no encoder, so they are not in encodableCodecs -
        # they still have to reach the container tables under their own name
        self.assertEqual(FORMATS.tableCodec('vc1'), 'vc1')
        self.assertEqual(FORMATS.tableCodec('fakecodec'), 'fakecodec')


class NoAudioTest(unittest.TestCase):
    """a source without an audio stream fits every container"""

    def test_verifyAudioAcceptsNone(self):
        self.assertTrue(FORMATS._verifyAudio('matroska', None))
        self.assertTrue(FORMATS._verifyAudio('webm', None))

    def test_verifyAudioStillChecksARealCodec(self):
        self.assertTrue(FORMATS._verifyAudio('matroska', 'aac'))
        self.assertFalse(FORMATS._verifyAudio('webm', 'ac3'))

    def test_videoOnlyMatroskaKeepsMatroska(self):
        # vc1 without audio was offered *.mp4 only, because the audio check
        # rejected every container before the video check ran
        offered = extensions('vc1', None, MKV_FORMATS)

        self.assertIn('*.mkv', offered)
        self.assertEqual(FORMATS.getPreferredTargetExtension('vc1', None, MKV_FORMATS), 'mkv')


class FallbackTest(unittest.TestCase):
    """asking for extensions must answer, whatever the source is"""

    def test_formatAliasesDoNotRaise(self):
        # m4a, 3g2 and mj2 are ffprobe format names without a muxer entry
        offered = extensions('fakecodec', 'fakeaudio', MP4_FORMATS)

        self.assertTrue(offered)

    def test_unknownEverythingStillOffersMatroska(self):
        offered = extensions('fakecodec', 'fakeaudio', ['nosuchformat'])

        self.assertEqual(offered, {'*.mkv'})

    def test_unknownFormatHasAWholeExtensionAsTarget(self):
        # the default of extensions.get was the string "matroska", so [0]
        # returned the letter "m" instead of an extension
        self.assertEqual(FORMATS.getPreferredTargetExtension('fakecodec', None, ['nosuchformat']),
                         'mkv')

    def test_everyEntryIsAWildcard(self):
        for case in (('hevc', None, MP4_FORMATS, None),
                     ('h264', 'mp2', TS_FORMATS, 'dvbsub'),
                     ('fakecodec', None, ['nosuchformat'], None)):
            with self.subTest(case=case):
                for entry in extensions(*case):
                    self.assertTrue(entry.startswith('*.'), entry)

    def test_transportStreamIsTheLastResortOnly(self):
        # a TS is a recording format, not a target - but when nothing else
        # fits, the source's own extension is better than nothing
        self.assertEqual(extensions('fakecodec', 'fakeaudio', TS_FORMATS), {'*.m2t'})


class OrderTest(unittest.TestCase):
    """the wildcard order is an answer, not an accident.

    The list used to be a set joined with spaces, so it came out in a
    different order on every start - and the dialog shows the first wildcard
    first. Now the preferred target leads and the rest follow the muxer
    tables.
    """

    def test_orderIsTheSameEveryTime(self):
        # the set iteration order depends on the hash seed, so the same seed
        # cannot prove this - two interpreters with different seeds can
        import subprocess
        script = ('import sys; sys.path.insert(0,%r);'
                  'from FFMPEGTools import FORMATS;'
                  'print("|".join(FORMATS.getDialogFileExtensionsFor(*c) for c in %r))'
                  % (SRC, [(v, a, f, s) for v, a, f, s in CASES]))
        runs = set()
        for seed in ('0', '1', '12345'):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            out = subprocess.run([sys.executable, '-c', script], env=env,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            runs.add(out.stdout.strip().splitlines()[-1])

        self.assertEqual(len(runs), 1, 'order depends on the hash seed: %s' % runs)

    def test_preferredTargetLeads(self):
        # the pre-filled file name uses getPreferredTargetExtension, so the
        # dialog's first wildcard has to be the same container
        for case in CASES:
            with self.subTest(case=case):
                preferred = FORMATS.getPreferredTargetExtension(*case)

                self.assertEqual(wildcards(*case)[0], '*.' + preferred)

    def test_theRestFollowsTheMuxerTables(self):
        # mp4 before its m4p/m4v aliases, and the mp4 family before the
        # matroska one, exactly as the muxer list reads
        self.assertEqual(wildcards('h264', 'aac', MP4_FORMATS),
                         ['*.mp4', '*.m4p', '*.m4v'])
        self.assertEqual(wildcards('h264', 'mp2', TS_FORMATS, 'dvbsub'),
                         ['*.mkv', '*.mp4', '*.m4p', '*.m4v'])

    def test_nothingIsLostByOrdering(self):
        for case in CASES:
            with self.subTest(case=case):
                ordered = wildcards(*case)

                self.assertEqual(sorted(ordered), sorted(set(ordered)), 'duplicate wildcard')
                self.assertEqual(set(ordered), extensions(*case))


class RegressionTest(unittest.TestCase):
    """formats that worked before the fix and must answer unchanged"""

    def test_h264Mp4(self):
        self.assertEqual(extensions('h264', 'aac', MP4_FORMATS),
                         {'*.mp4', '*.m4p', '*.m4v'})
        self.assertEqual(FORMATS.getPreferredTargetExtension('h264', 'aac', MP4_FORMATS), 'mp4')

    def test_h264RecordingWithDvbSubtitles(self):
        offered = extensions('h264', 'mp2', TS_FORMATS, 'dvbsub')

        self.assertEqual(offered, {'*.mp4', '*.m4p', '*.m4v', '*.mkv'})
        self.assertEqual(FORMATS.getPreferredTargetExtension('h264', 'mp2', TS_FORMATS, 'dvbsub'),
                         'mkv')

    def test_mpeg2RecordingGoesToProgramStream(self):
        self.assertEqual(extensions('mpeg2video', 'ac3', TS_FORMATS), {'*.mpg'})
        self.assertEqual(FORMATS.getPreferredTargetExtension('mpeg2video', 'ac3', TS_FORMATS),
                         'mpg')

    def test_theoraOgg(self):
        self.assertIn('*.ogg', extensions('theora', 'vorbis', ['ogg']))
        self.assertEqual(FORMATS.getPreferredTargetExtension('theora', 'vorbis', ['ogg']), 'ogg')

    def test_noTransportStreamTargetWhenSomethingElseFits(self):
        for codec, audio in (('h264', 'mp2'), ('mpeg2video', 'ac3')):
            with self.subTest(codec=codec):
                offered = extensions(codec, audio, TS_FORMATS)

                self.assertFalse(offered & {'*.m2t', '*.ts', '*.m2ts', '*.mts'}, offered)


if __name__ == '__main__':
    unittest.main()
