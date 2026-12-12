"""The legacy OpenCV player must still decode, seek and screenshot.

CvPlayer is the fallback backend (videocut -p cv) and nothing exercised it, so a
removed OpenCV API would only have surfaced on a user's machine. The compat
layer for OpenCV 2 is gone - cv2.cv died with OpenCV 3 - and the floor is now
4.6, compared as a tuple because "4.10" has to count as newer than "4.6".

Everything here runs headless: VideoPlayerCV talks to cv2.VideoCapture and needs
no widget, so the Qt import is enough and no display is required. The clip is
generated with ffmpeg, so the test carries its own fixture.

Skips itself when cv2 or ffmpeg is missing - a machine on the mpv backend only
stays green:

    cd /home/matze/git/VideoCut && python3 -m unittest discover -s tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

FPS = 25
SECONDS = 6
FRAMES = FPS * SECONDS
WIDTH, HEIGHT = 640, 360


def _missing():
    """what this test needs, in the order a user would install it"""
    if shutil.which('ffmpeg') is None:
        return 'ffmpeg not installed'
    try:
        import cv2  # noqa: F401
    except ImportError:
        return 'opencv (cv2) not installed - mpv backend only'
    return None


@unittest.skipIf(_missing(), _missing() or '')
class CvPlayerTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='cvplayer')
        cls.clip = os.path.join(cls.tmp, 'clip.mp4')
        cmd = ['ffmpeg', '-hide_banner', '-v', 'error', '-y',
               '-f', 'lavfi', '-i', 'testsrc2=s=%dx%d:r=%d:d=%d' % (WIDTH, HEIGHT, FPS, SECONDS),
               '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', cls.clip]
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError('could not build the clip:\n%s' % res.stdout + res.stderr)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def player(self):
        from FFMPEGTools import FFStreamProbe
        import CvPlayer
        player = CvPlayer.VideoPlayerCV(self.clip, FFStreamProbe(self.clip), 0)
        self.addCleanup(player.close)
        return player

    def test_theFloorIsFourSix(self):
        """a tuple comparison, or 4.10 would be rejected as older than 4.6"""
        import CvPlayer
        self.assertIsInstance(CvPlayer.CV_VERSION, tuple)
        self.assertGreaterEqual(CvPlayer.CV_VERSION, (4, 6),
                                'CvPlayer requires OpenCV 4.6 or newer')
        self.assertFalse(hasattr(CvPlayer, 'cvmode'),
                         'the OpenCV 2/3 compat switch is gone')

    def test_theCompatLayerIsGone(self):
        """cv2.cv vanished with OpenCV 3 - no code may reach for it any more"""
        import CvPlayer
        self.assertFalse(hasattr(CvPlayer, 'OpenCV2'))
        self.assertFalse(hasattr(CvPlayer, 'OpenCV3'))
        self.assertEqual('OpenCV', type(CvPlayer.OPENCV).__name__)

    def test_openReportsTheStreamsGeometry(self):
        player = self.player()
        self.assertTrue(player.isValid(), 'the clip did not open')
        self.assertEqual(WIDTH, int(player.frameWidth))
        self.assertEqual(HEIGHT, int(player.frameHeight))
        self.assertEqual(FPS, round(player.fps))
        #OpenCV counts from the container index, which may be one off
        self.assertAlmostEqual(FRAMES, player.framecount, delta=2)

    def test_firstFrameDecodes(self):
        player = self.player()
        frame = player.getNextFrame()
        self.assertIsNotNone(frame, 'no frame came back')
        self.assertEqual((HEIGHT, WIDTH, 3), frame.shape)

    def test_seekLandsOnTheRequestedFrame(self):
        player = self.player()
        for target in (10, 100, 42):
            with self.subTest(frame=target):
                frame = player.getFrameAt(target)
                self.assertIsNotNone(frame, 'no frame at %d' % target)
                self.assertEqual((HEIGHT, WIDTH, 3), frame.shape)
                self.assertEqual(target, round(player.getCurrentFrameNumber()))

    def test_screenshotIsWritten(self):
        player = self.player()
        player.getFrameAt(50)
        shot = os.path.join(self.tmp, 'shot.png')
        player.takeScreenShot(shot)
        self.assertTrue(os.path.isfile(shot), 'no screenshot written')
        self.assertGreater(os.path.getsize(shot), 1000, 'screenshot is empty')

    def test_buildInfoIsParsed(self):
        """the settings dialog reads cvInfo - it must carry the real version"""
        import cv2
        import CvPlayer
        self.assertEqual(cv2.__version__, CvPlayer.cvInfo['CV_Version'])


if __name__ == '__main__':
    unittest.main()
