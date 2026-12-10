"""A screenshot must come back. On every machine, from whichever source works.

Zero-copy vaapi leaves the decoded frame as a VA surface in GPU memory. mpv's
own screenshot converts to packed RGB with libswscale, which has no vaapi input
format, so under vo=libmpv it fails with MPV_ERROR_COMMAND - and setting a cut
mark died with it, because the mark takes a thumbnail first.

So there are three sources now, and MpvPlayer tries them in turn:

  1. the GL widget rendering the frame into an offscreen FBO, at native size
  2. the GL widget handing over what is on screen, at widget size
  3. mpv's own screenshot, which needs the frame in system memory

Order depends on where the frame lives. With a hardware surface mpv cannot
deliver, so the GL sources lead. Everywhere else - software decoding on the
ThinkPad, nvdec_copy on the GTX 760, any -copy mode - mpv leads, because that
is the path every screenshot of the last 15 years was taken with.

The mocked tests guard that order and the fallbacks. They cannot see the bug
itself: a MagicMock frame is neither a VA surface nor a software one. Only
LiveScreenshotTest can, and it needs a GPU, a display and a sample file:

    VC_SAMPLE=/media/disk1/VCR/HEVC/TSU_1920x1080.mp4 python3 -m unittest \
        tests.test_screenshot

Plain unittest, offscreen Qt, nothing installed beyond what VideoCut needs:

    cd /home/matze/git/VideoCut && python3 -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

# the mocked tests need no display at all, the live one needs the real GL stack
if not os.environ.get('VC_SAMPLE'):
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
else:
    os.environ['QT_XCB_GL_INTEGRATION'] = 'xcb_egl'

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PyQt6 import QtGui, QtWidgets  # noqa: E402

import MpvPlayer  # noqa: E402

# one QApplication for the whole module - a second one aborts the process
APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def anImage(w=64, h=48, color='red'):
    """a picture with detail in it.

    Two colors on purpose: screenshotImage treats a single-colored image as a
    source that rendered nothing, so a flat test image would look like failure
    and send the code to the next source.
    """
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_RGBA8888)
    img.fill(QtGui.QColor(color))
    painter = QtGui.QPainter(img)
    painter.fillRect(0, 0, w // 2, h // 2, QtGui.QColor('white'))
    painter.end()
    return img


def aFlatImage(w=64, h=48):
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_RGBA8888)
    img.fill(QtGui.QColor('black'))
    return img


DEFAULT = object()  # lets a test say "this source returns None" explicitly


def aWidget(frame=DEFAULT, displayed=DEFAULT):
    """stands in for VideoGLWidget: the two GL sources, nothing else"""
    widget = mock.Mock(spec=['grabFrame', 'grabDisplayedFrame'])
    widget.grabFrame.return_value = anImage() if frame is DEFAULT else frame
    widget.grabDisplayedFrame.return_value = anImage() if displayed is DEFAULT else displayed
    return widget


def aPlayer(renderWidget=None, hwdec='vaapi', videoSize=(1920, 1080), mpvImage=True):
    """an MpvPlayer whose mpv handle is a mock.

    hwdec is what hwdec-current reports and decides the source order.
    screenshot_raw stands in for the libswscale path: it returns something
    PIL-shaped enough for the QImage conversion to run, or raises the way mpv
    raises on a vaapi surface.
    """
    player = MpvPlayer.MpvPlayer()
    handle = mock.MagicMock()
    handle.hwdec_current = hwdec
    handle.video_out_params = {'dw': videoSize[0], 'dh': videoSize[1]}
    if mpvImage:
        pil = mock.MagicMock()
        pil.convert.return_value = pil
        pil.size = (8, 8)
        # a diagonal of white pixels on black - detail, so it is not "flat"
        pixels = bytearray(8 * 8 * 4)
        for i in range(8):
            offset = (i * 8 + i) * 4
            pixels[offset:offset + 4] = b'\xff\xff\xff\xff'
        pil.tobytes.return_value = bytes(pixels)
        handle.screenshot_raw.return_value = pil
    else:
        handle.screenshot_raw.side_effect = SystemError('Error running mpv command', -12)
    player.mediaPlayer = handle
    player.setRenderWidget(renderWidget)
    return player


class SourceOrderTest(unittest.TestCase):
    """which source is asked first on which machine"""

    def test_hardwareSurfaceNeverAsksMpv(self):
        # the regression itself: with the frame in GPU memory, the mpv command
        # that cannot read a vaapi surface must not be issued at all
        widget = aWidget()
        player = aPlayer(widget, hwdec='vaapi')

        player.screenshotImage()

        player.mediaPlayer.screenshot_raw.assert_not_called()
        widget.grabFrame.assert_called_once_with(1920, 1080)

    def test_cudaIsAHardwareSurfaceToo(self):
        widget = aWidget()
        player = aPlayer(widget, hwdec='cuda')

        player.screenshotImage()

        player.mediaPlayer.screenshot_raw.assert_not_called()

    def test_softwareDecodingKeepsTheOldPath(self):
        # the ThinkPad: vaapi cannot decode there, mpv falls back to software
        # and its own screenshot has always worked - nothing new runs
        widget = aWidget()
        player = aPlayer(widget, hwdec='no')

        player.screenshotImage()

        player.mediaPlayer.screenshot_raw.assert_called_once()
        widget.grabFrame.assert_not_called()
        widget.grabDisplayedFrame.assert_not_called()

    def test_copyModesKeepTheOldPath(self):
        # the GTX 760 (nvdec_copy) and any vaapi-copy box: the frame is in
        # system memory, so mpv can convert it and stays in front
        for hwdec in ('nvdec_copy', 'nvdec-copy', 'vaapi-copy', 'dxva2-copy'):
            with self.subTest(hwdec=hwdec):
                widget = aWidget()
                player = aPlayer(widget, hwdec=hwdec)

                player.screenshotImage()

                player.mediaPlayer.screenshot_raw.assert_called_once()
                widget.grabFrame.assert_not_called()

    def test_hwdecUnknownYetCountsAsSoftware(self):
        # before the first frame hwdec-current is None - mpv leads, as always
        widget = aWidget()
        player = aPlayer(widget, hwdec=None)

        player.screenshotImage()

        player.mediaPlayer.screenshot_raw.assert_called_once()

    def test_widPathHasOnlyMpv(self):
        player = aPlayer(None, hwdec='vaapi')

        self.assertFalse(player.screenshotImage().isNull())
        player.mediaPlayer.screenshot_raw.assert_called_once()


class FallbackTest(unittest.TestCase):
    """no source may be the last word - a screenshot has to come back"""

    def test_offscreenRenderUnavailableUsesTheDisplayedFrame(self):
        displayed = anImage(480, 270, 'blue')
        widget = aWidget(frame=None, displayed=displayed)
        player = aPlayer(widget, hwdec='vaapi')

        self.assertIs(player.screenshotImage(), displayed)

    def test_offscreenRenderRaisingUsesTheDisplayedFrame(self):
        displayed = anImage(480, 270, 'blue')
        widget = aWidget(displayed=displayed)
        widget.grabFrame.side_effect = RuntimeError('no current context')
        player = aPlayer(widget, hwdec='vaapi')

        self.assertIs(player.screenshotImage(), displayed)

    def test_bothGLSourcesDeadStillAsksMpv(self):
        widget = aWidget(frame=None, displayed=None)
        player = aPlayer(widget, hwdec='vaapi')

        self.assertFalse(player.screenshotImage().isNull())
        player.mediaPlayer.screenshot_raw.assert_called_once()

    def test_mpvFailingOnSoftwareFallsThroughToGL(self):
        # the reverse direction: whatever breaks mpv's screenshot, the GL
        # widget still has the picture
        expected = anImage()
        widget = aWidget(frame=expected)
        player = aPlayer(widget, hwdec='no', mpvImage=False)

        self.assertIs(player.screenshotImage(), expected)

    def test_flatImageIsNotAcceptedWhileAnythingElseIsLeft(self):
        # an old GL stack can render black without raising - that must not
        # end up as the thumbnail while another source still has detail
        detailed = anImage(480, 270, 'blue')
        widget = aWidget(frame=aFlatImage(), displayed=detailed)
        player = aPlayer(widget, hwdec='vaapi')

        self.assertIs(player.screenshotImage(), detailed)

    def test_aGenuinelyBlackFrameIsStillReturned(self):
        # a fade to black is flat everywhere - we must not reject the picture
        # just because the video has no detail at this position
        black = aFlatImage()
        widget = aWidget(frame=black, displayed=aFlatImage())
        player = aPlayer(widget, hwdec='vaapi', mpvImage=False)

        self.assertIs(player.screenshotImage(), black)

    def test_nullImagesAreSkipped(self):
        expected = anImage()
        widget = aWidget(frame=QtGui.QImage(), displayed=expected)
        player = aPlayer(widget, hwdec='vaapi')

        self.assertIs(player.screenshotImage(), expected)

    def test_everySourceDeadIsAnError(self):
        # unreachable in practice - it means no GL and no mpv screenshot
        widget = aWidget(frame=None, displayed=None)
        player = aPlayer(widget, hwdec='vaapi', mpvImage=False)

        with self.assertRaises(Exception):
            player.screenshotImage()

    def test_takeScreenShotWritesTheFile(self):
        widget = aWidget(frame=anImage(32, 32, 'blue'))
        player = aPlayer(widget, hwdec='vaapi')
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'shot.jpg')

            self.assertTrue(player.takeScreenShot(path))

            self.assertTrue(os.path.isfile(path))
            self.assertGreater(os.path.getsize(path), 0)
        player.mediaPlayer.screenshot_to_file.assert_not_called()


class VideoSizeTest(unittest.TestCase):

    def test_sizeComesFromTheDecodedFrame(self):
        self.assertEqual(aPlayer(videoSize=(1280, 720)).videoSize(), (1280, 720))

    def test_noFrameYetIsZero(self):
        player = aPlayer()
        player.mediaPlayer.video_out_params = None

        self.assertEqual(player.videoSize(), (0, 0))


class GrabFrameTest(unittest.TestCase):
    """VideoGLWidget's two sources, with GL and the FBO stubbed out.

    The widget is never shown, so initializeGL never runs and ctx stays None
    until we put a mock there. makeCurrent/doneCurrent and the FBO class are
    patched away - offscreen Qt has no GL context to make current.
    """

    class FakeMpv:
        """records what the grab did to the player while it had it.

        A MagicMock cannot answer "was sub_visibility False at render time" -
        assigning to a mock attribute leaves no trace. This one keeps the
        value seen by every call made during the grab.
        """

        def __init__(self):
            self.sub_visibility = True
            self.commands = []
            self.subsWhenCommanded = None

        def command(self, *args):
            self.commands.append(args)
            self.subsWhenCommanded = self.sub_visibility

    def setUp(self):
        self.mpv = self.FakeMpv()
        self.widget = MpvPlayer.VideoGLWidget(None, self.mpv)
        self.widget.ctx = mock.Mock()
        self.subsWhenRendered = []
        self.widget.ctx.render.side_effect = \
            lambda **kw: self.subsWhenRendered.append(self.mpv.sub_visibility)
        for name in ('makeCurrent', 'doneCurrent'):
            patcher = mock.patch.object(MpvPlayer.VideoGLWidget, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fbo = mock.MagicMock()
        self.fbo.toImage.return_value = anImage()
        patcher = mock.patch.object(MpvPlayer, 'QOpenGLFramebufferObject',
                                    return_value=self.fbo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_noContextNoImage(self):
        self.widget.ctx = None

        self.assertIsNone(self.widget.grabFrame(1920, 1080))
        self.assertIsNone(self.widget.grabDisplayedFrame())

    def test_noFboClassNoOffscreenRender(self):
        # an old PyQt6 without QtOpenGL: the import is guarded, the widget
        # says it cannot render offscreen, and the displayed frame remains
        with mock.patch.object(MpvPlayer, 'QOpenGLFramebufferObject', None):
            self.assertIsNone(self.widget.grabFrame(1920, 1080))

    def test_zeroSizeIsRefused(self):
        # before the first frame there is nothing to render into an FBO
        self.assertIsNone(self.widget.grabFrame(0, 0))

        self.widget.ctx.render.assert_not_called()

    def test_rendersAtTheRequestedSize(self):
        self.widget.grabFrame(1920, 1080)

        params = self.widget.ctx.render.call_args.kwargs
        self.assertEqual(params['opengl_fbo']['w'], 1920)
        self.assertEqual(params['opengl_fbo']['h'], 1080)
        self.assertTrue(params['flip_y'])

    def test_osdTextIsClearedBeforeRendering(self):
        # the picture type letter show_text puts on the OSD is drawn into
        # whatever we render - a thumbnail with a "B" in the corner is wrong
        self.widget.grabFrame(640, 480)

        self.assertEqual(self.mpv.commands, [('show-text', '', 0)])

    def test_subtitlesAreOffWhileTheFrameIsRendered(self):
        self.widget.grabFrame(640, 480)

        self.assertEqual(self.subsWhenRendered, [False])
        self.assertIs(self.mpv.subsWhenCommanded, False)

    def test_subtitlesAreGivenBack(self):
        self.widget.grabFrame(640, 480)

        self.assertTrue(self.mpv.sub_visibility)

    def test_subtitlesAreGivenBackWhenRenderingFails(self):
        self.widget.ctx.render.side_effect = RuntimeError('render failed')

        with self.assertRaises(RuntimeError):
            self.widget.grabFrame(640, 480)

        self.assertTrue(self.mpv.sub_visibility)

    def test_displayedFrameAlsoHidesTheOverlays(self):
        with mock.patch.object(MpvPlayer.VideoGLWidget, 'grabFramebuffer',
                               return_value=anImage()) as grab:
            self.widget.grabDisplayedFrame()

            grab.assert_called_once()
        self.assertEqual(self.mpv.commands, [('show-text', '', 0)])
        self.assertTrue(self.mpv.sub_visibility)


@unittest.skipUnless(os.environ.get('VC_SAMPLE') and os.environ.get('DISPLAY'),
                     'needs VC_SAMPLE=<video>, a GPU and a display')
class LiveScreenshotTest(unittest.TestCase):
    """the real thing: real mpv, real GL widget, real decoder.

    This is the only test here that can fail the way the bug failed. It opens
    the sample through the same initGLPlayer the application uses, waits for a
    frame, and grabs it. The mocked tests above pass with the broken code.
    """

    def setUp(self):
        import locale
        locale.setlocale(locale.LC_NUMERIC, 'C')
        self.player = MpvPlayer.MpvPlayer()
        mpv = self.player.initGLPlayer(False)
        self.widget = MpvPlayer.VideoGLWidget(None, mpv)
        self.player.setRenderWidget(self.widget)
        self.widget.resize(480, 270)
        self.widget.show()
        self.spin(1.0)
        mpv.play(os.environ['VC_SAMPLE'])
        self.spin(3.0)
        self.mpv = mpv

    def tearDown(self):
        self.widget.shutdown()
        self.mpv.terminate()

    def spin(self, seconds):
        import time
        end = time.time() + seconds
        while time.time() < end:
            APP.processEvents()
            time.sleep(0.02)

    def assertIsAPicture(self, image, width, height):
        self.assertFalse(image.isNull())
        self.assertEqual((image.width(), image.height()), (width, height))
        self.assertFalse(self.player._isFlatImage(image), 'picture is a flat color')

    def test_offscreenRenderGivesTheFrameAtNativeSize(self):
        width, height = self.player.videoSize()
        self.assertGreater(width, 0, 'no frame decoded')

        self.assertIsAPicture(self.widget.grabFrame(width, height), width, height)

    def test_displayedFrameGivesTheFrameAtWidgetSize(self):
        ratio = self.widget.devicePixelRatio()
        image = self.widget.grabDisplayedFrame()

        self.assertIsAPicture(image, int(480 * ratio), int(270 * ratio))

    def test_screenshotImagePicksASourceThatWorks(self):
        width, height = self.player.videoSize()

        image = self.player.screenshotImage()

        self.assertFalse(image.isNull())
        self.assertFalse(self.player._isFlatImage(image))
        if self.player._isHardwareFrame():
            # mpv cannot convert the surface - the frame must come from GL
            self.assertEqual((image.width(), image.height()), (width, height))

    def test_screenshotSurvivesEveryGLSourceFailing(self):
        # software decoding would make this moot, so only assert where it bites
        if not self.player._isHardwareFrame():
            self.skipTest('frame is in system memory - mpv handles it anyway')
        with mock.patch.object(MpvPlayer.VideoGLWidget, 'grabFrame', return_value=None), \
             mock.patch.object(MpvPlayer.VideoGLWidget, 'grabDisplayedFrame',
                               return_value=None):
            with self.assertRaises(Exception):
                self.player.screenshotImage()  # mpv is the only one left and it cannot


if __name__ == '__main__':
    unittest.main()
