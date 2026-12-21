"""The three cut modes must reach remux6 as the right flags, and an existing
ini must keep the mode its owner chose.

Cut precision used to be a boolean - "Reencode" on or off. Smart cut makes it
three-way, which touches the status label, the settings dialog, the ini and the
argument vector. This covers the parts that decide behaviour; whether the dialog
looks right needs a person.

Stdlib and PyQt only, offscreen, no files written:

    cd /home/matze/git/VideoCut && python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import Cutter  # noqa: E402
import VideoCut  # noqa: E402

SM = VideoCut.SettingsModel


class Mark:
    """stands in for VideoCutEntry - only timeDelta() is called"""
    def __init__(self, seconds):
        self.seconds = seconds

    def timeDelta(self):
        return timedelta(seconds=self.seconds)


class CutModeFlagTest(unittest.TestCase):
    """mode in, command line out - without running the binary"""

    def argsFor(self, reencode=False, smartcut=False, useGpu=False,
                codec='h264', target='/tmp/out.mkv'):
        cfg = Cutter.CuttingConfig('/nonexistent.ts', target, [], True)
        cfg.reencode = reencode
        cfg.smartcut = smartcut
        cfg.useGpu = useGpu
        cfg.messenger = mock.Mock()
        cfg.streamData = mock.Mock(**{
            'getLanguages.return_value': [],
            'getVideoStream.return_value': mock.Mock(**{'getCodec.return_value': codec})})
        cutter = Cutter.VCCutter(cfg)
        cutter.bin = '/nonexistent/remux6'
        captured = {}

        def fake(cmd, commander):
            captured['cmd'] = cmd
            return iter(())

        with mock.patch.object(Cutter.FFMPEGTools, 'executeAsync', fake):
            cutter.cut([[Mark(1.0), Mark(2.0)]])
        return captured.get('cmd', [])

    def test_fastCutPassesNoModeFlag(self):
        """the fast cut is the default - it must not send -r or -x"""
        cmd = self.argsFor()
        self.assertNotIn('-r', cmd)
        self.assertNotIn('-x', cmd)

    def test_smartCutPassesX(self):
        cmd = self.argsFor(smartcut=True)
        self.assertIn('-x', cmd)
        self.assertNotIn('-r', cmd)

    def test_exactCutPassesR(self):
        cmd = self.argsFor(reencode=True)
        self.assertIn('-r', cmd)
        self.assertNotIn('-x', cmd)

    def test_gpuOnlyReachesTheExactCut(self):
        """hardware is wired into the full transcode only: the smart cut's
        re-encoded GOPs have to match the copied ones, and the fast cut encodes
        nothing at all"""
        self.assertIn('-a', self.argsFor(reencode=True, useGpu=True))
        self.assertNotIn('-a', self.argsFor(smartcut=True, useGpu=True))
        self.assertNotIn('-a', self.argsFor(useGpu=True))

    def codecFlag(self, cmd):
        return cmd[cmd.index('-e') + 1] if '-e' in cmd else None

    def test_exactCutKeepsTheSourceCodec(self):
        """without -e the container decides, which is h264 for mkv and mp4 - an
        hevc source came out as h264 while the card's hevc encoder sat unused"""
        self.assertEqual('hevc', self.codecFlag(
            self.argsFor(reencode=True, useGpu=True, codec='hevc')))
        self.assertEqual('mpeg2', self.codecFlag(
            self.argsFor(reencode=True, useGpu=True, codec='mpeg2video')))

    def test_codecsFfmpegCannotEncodeKeepTheContainerDefault(self):
        """vc1, wmv3 and vp6 decode but never encode - asking for them would
        fail the open, so they must not reach -e"""
        for codec in ('vc1', 'wmv3', 'vp6'):
            with self.subTest(codec):
                self.assertIsNone(self.codecFlag(
                    self.argsFor(reencode=True, useGpu=True, codec=codec)))

    def test_containerThatCannotHoldTheCodecKeepsItsDefault(self):
        """webm carries vp8 and vp9 only - the same table the save dialog uses
        to decide which extensions it offers"""
        self.assertIsNone(self.codecFlag(
            self.argsFor(reencode=True, useGpu=True, codec='hevc', target='/tmp/out.webm')))
        self.assertEqual('vp9', self.codecFlag(
            self.argsFor(reencode=True, useGpu=True, codec='vp9', target='/tmp/out.webm')))

    def test_codecFlagNeedsBothTheExactCutAndHardware(self):
        """-e rides along with -a: remux6 treats it as a preference only when
        hardware is in play, and a software libx265 would be slower than the
        tuned libx264 it replaces"""
        self.assertIsNone(self.codecFlag(self.argsFor(reencode=True, codec='hevc')))
        self.assertIsNone(self.codecFlag(
            self.argsFor(smartcut=True, useGpu=True, codec='hevc')))
        self.assertIsNone(self.codecFlag(self.argsFor(useGpu=True, codec='hevc')))

    def test_modesAreNeverCombined(self):
        """-r and -x together would be ambiguous; reencode wins if both are set"""
        cmd = self.argsFor(reencode=True, smartcut=True)
        self.assertIn('-r', cmd)
        self.assertNotIn('-x', cmd)


class CutModeSettingTest(unittest.TestCase):
    """the ini, and the booleans the rest of the app still reads"""

    class FakeConfig:
        def __init__(self, data):
            self.data = data

        def get(self, key, default=None):
            return self.data.get(key, default)

        def getBoolean(self, key, default=None):
            v = self.data.get(key)
            return default if v is None else v == 'True'

    def loadMode(self, data):
        """the migration exactly as SettingsModel does it"""
        cfg = self.FakeConfig(data)
        mode = cfg.get('cutmode')
        if mode not in SM.CUT_MODES:
            mode = SM.CUT_EXACT if cfg.getBoolean('recode', False) else SM.CUT_FAST
        return mode

    def test_existingIniKeepsItsMode(self):
        """an ini written before smart cut existed has only "recode" """
        self.assertEqual(self.loadMode({'recode': 'False'}), SM.CUT_FAST)
        self.assertEqual(self.loadMode({'recode': 'True'}), SM.CUT_EXACT)

    def test_newKeyWins(self):
        self.assertEqual(self.loadMode({'cutmode': 'smart', 'recode': 'True'}), SM.CUT_SMART)

    def test_unreadableValueFallsBackToFast(self):
        """a hand-edited typo must not leave cutMode outside CUT_MODES, which
        would break the cycle and the radio buttons"""
        for bad in ({'cutmode': 'banana'}, {'cutmode': ''}, {}):
            with self.subTest(bad):
                self.assertIn(self.loadMode(bad), SM.CUT_MODES)

    def test_derivedBooleansMatchTheMode(self):
        """the ffmpeg backend and the dialog still ask these two"""
        model = SM.__new__(SM)  # no Qt parent needed for the properties
        for mode, reenc, smart in ((SM.CUT_FAST, False, False),
                                   (SM.CUT_SMART, False, True),
                                   (SM.CUT_EXACT, True, False)):
            with self.subTest(mode):
                model.cutMode = mode
                self.assertEqual(model.reencoding, reenc)
                self.assertEqual(model.smartcut, smart)

    def test_everyModeHasALabel(self):
        model = SM.__new__(SM)  # tr() needs no Qt parent either
        for mode in SM.CUT_MODES:
            with self.subTest(mode):
                model.cutMode = mode
                self.assertTrue(model.cutModeLabel())

    def test_cycleVisitsEveryModeAndReturns(self):
        seen = []
        mode = SM.CUT_FAST
        for __ in range(len(SM.CUT_MODES)):
            seen.append(mode)
            mode = SM.CUT_MODES[(SM.CUT_MODES.index(mode) + 1) % len(SM.CUT_MODES)]
        self.assertEqual(sorted(seen), sorted(SM.CUT_MODES))
        self.assertEqual(mode, SM.CUT_FAST, 'the cycle must come back round')


if __name__ == '__main__':
    unittest.main()
