# VideoCut
Version 4.1.0

[Download](https://github.com/kanehekili/VideoCut/releases/download/4.1.0/videocut4.1.0.tar)

MP2/MP4 Cutter for Linux on base of mpv and ffmpeg. Cutting is lossless, the target file will not be reencoded. 

It can be used for cutting out certain parts of the film. Has been written in conjunction with the MDVB Recorder for removing ads. Handles avi,mkv,webm,vc1,mp2,mp4 (PS or TS). Other formats not tested but possible.

Lossless cutting implies not to reencode (decode/encode) the frames. So cutting can only be done at "I-Frames". The library searches for the closest Frame at the given cutting point.

Reencoding is possible for exact cutting as well as converting to different containers and codecs. 

:book: [What VideoCut can cut](https://kanehekili.de/tech/videocut-what-it-can-cut/) - which cut mode works on which codec, what you can save to, and where the graphics card is used.

VideoCut supports the cutting of subtitles when "Show subtitles"  in the settings dialog is enabled. This flag will display the "first" subtitles stream and will cut all subtitles that have been defined in the "language" dialog.

The current version is written in python3 and uses the qt6 widget kit.  

### Prerequisites
Supported are Arch/Manjaro and Ubuntu 24.04 (noble) upwards with its derivatives. Older releases do not carry an ffmpeg 6 and are served by a 3.x release of VideoCut.
* Arch: python3, python-pillow and mpv
* Debian/Mint/Ubuntu: python3 python3-pil libmpv2 (no-recommends) 
* Ubuntu 26.04 needs additionally qt6-svg-plugins
* Fedora: python3-pillow-qt and mpv-libs.x86_64 (untested)
* ffmpeg 6.0 and up
* python3-pyqt6
* optional:(legacy) OpenCV 4.6 and up (must be build with ffmpeg - with all its dependencies)

#### Set GTK Theme for this QT application
If you are running a DE with GTK/Gnome (as opposed to LXQT or KDE)  you might set QT_QPA_PLATFORMTHEME:
* Depending on the distro and version this variable may be defined with one of:
* gtk2, qt6ct, fusion, gtk3
* VideoCut will enforce "QT_QPA_PLATFORM=xcb" on Wayland for SSD decorations.
* On Ubuntu 26.04 you need to install qt6-gtk-platformtheme. This will get your GTK theme into any QT6 app. 
* On Ubuntu(with libadwaita) use /etc/environment to add GTK_THEME=yourTheme to enforce a third party theme. (Hack)

### Features
Cuts an mpg file into parts and joins them afterwards. All commands can be reached via the toolbar.

![Screenshot](https://github.com/kanehekili/VideoCut/blob/master/Videocut2.2.png)

The cutout parts will be joined without beeing recoded - the quality stays the same

The frame type (IBP) will be shown at the upper left corner. Subtitles can be displayed (Settings)

Instead of using the ffmpeg command line, Videocut offers its own muxer, which is based on the libavcodec libs. It provides better cuttings results and less artifacts than  ffmpeg.  This is set by default, but can be changed to the ffmpeg command line interface via the "Settings" dialog. 

Videocut supports subtitle cut. Subtitles survive the exact cut (reencode) as well: VC1 films are reencoded into a mkv container, keeping the image subtitles (PGS). The first subtitle track is flagged as "default", so players show it without selecting it manually. Disabling "Show subtitles" in the settings dialog removes the subtitles from the target file. 

Wayland is supported. For old hardware, the openGL feature may be disabled in the "Settings" dialog.
The audio track can be omitted from the target file. (Video only) 

### Limitations
Using ffmpeg as cutting/joining tool some of the older versions of ffmpeg seem to have problems with syncing audio on avchd (mp4 TS) streams. (see Videocut muxer)

:boom: Only ffmpeg and libavformat versions >=6.0 are supported. Older ffmpeg (3.4 up to 5.x) is served by the 3.x releases. 

:boom: Be aware that this tool does not cut exact on frame - except you reencode the whole film.

:boom: Subtitles come in differents flavours: Image and text. A conversion from image subs to text subs is not supported.

:boom: hevc is cut by copying (fast) or by reencoding the whole span (exact, on the graphics card where one is available). The smart cut is not available for hevc: the splice between a reencoded GOP and the copied run stays visible at any quality setting, so a smart cut falls back to the fast cut. 

:boom: Image subtitles (PGS) are copied as-is. A PGS subtitle stays visible until its "clear" event arrives as a separate packet - if a cut ends while a subtitle is displayed, that clear event is cut off and the subtitle lingers into the next scene until the next subtitle appears. (ffmpeg stream copy behaves the same way.)

### Virtualenv or conda 
The fast remux binary doesn't run in a virtual environment, since the ffmpeg libraries used are not available. The ffmpeg blob could be used, if it would be on the /usr/bin path on the host system. Cross OS binary calls tend be a lot slower that in the native environment - so this software is limited to Linux (native or virtualized)

### Subtitles
Not all containers (e.g. mp4) accept subtitles. A AVCH (h264 TS) Stream with DVB_SUB codec cannot be converted into mp4, so your miles may vary if you change the output container (defined by the file extension)

The exact cut (reencode) keeps image subtitles (PGS): VC1 sources are reencoded into a mkv container instead of mp4. The subtitle tracks are selected by the languages defined in the "language" dialog (one track per language, the first matching track wins). The first subtitle track in the target is flagged as "default".

For DVB transport stream you should keep the ".m2t" ending, mkv containers shouldn't be changed either. See [here](https://en.wikipedia.org/wiki/Comparison_of_video_container_formats) for a overview of containers.

### Audio Monitoring
MPV supports audio streams while playing. Unfortunately it relies on the audio stream while seeking (precise) thus rendering exact seeking sometimes difficult due to problems decoding it. So audio is turned of (not just muted) while seeking. The "auto" mode has been replaced with the first valid audio stream and seems to work better for listening while cutting. 

### Support for Qemu and old hardware:
* Virtual machines are detected automatically - software rendering and software decoding are switched on without any option.
* -v enforces that mode on any machine (videocut -v). Last resort, should the detection be wrong.

### Settings
The cog icon at the toolbar will open the settings dialog, providing the following settings:

![Screenshot](https://github.com/kanehekili/VideoCut/blob/master/Settings.png)

* Reencode: Precise, frame exact cut. This option might take hours. Default is off
* VideoCut Muxer: Toggle between the internal Muxer or the ffmpeg command line. Default is on.
* Audio Mute: Mute all audio streams and extract video only. Default is off (no mute)
* Quick Search: Makes seeking faster, but only on I frames. The jog dial stays precise
* Show Subtitles: Show subtitles in the preview window (mpv backend only). If disabled, no subtitles are written into the cut file
* Use GL Widgets (mpv backend only). Needed for wayland. Default is on (works with X11 as well)

Pressing one of the lightgreen "buttons" toggles the settings directly. 


### User interface language
The menus, tooltips and messages follow the language of your desktop. To pin them to a
different one, add a `language` key to `~/.config/VideoCut/vc.ini`:

```
[videocut]
language = de
```

German (`de`) and Ukrainian (`uk`) are translated. `fr` and `es` are prepared but still empty,
so they show English until someone fills them in - as does any language without a catalog.
The key is read at startup, so restart VideoCut after changing it.


### Contributing a translation
Translations live in `src/i18n` as Qt catalogs. Only the `.ts` sources are in git,
the build compiles them. To add a language:

1. Generate the template from the two translatable sources, `<code>` being the
   language code (`pl`, `pt`, ...). `pylupdate6` comes with PyQt6:

       cd src && pylupdate6 VideoCut.py Cutter.py --ts i18n/VideoCut_<code>.ts

   A regional variant (`pt_BR`) is only worth its own file if it differs from the
   base language - `VideoCut_pt.qm` already serves a `pt_BR` desktop.
2. Fill in the `<translation>` elements. Qt Linguist (`linguist6` from `qt6-tools`)
   is the comfortable way, a text editor does as well. Leave a translation empty
   rather than guessing - empty falls back to the English source.
3. Keep the `&` accelerators and the `%1` placeholders. A dropped placeholder
   breaks the message at runtime.
4. `gradle make_i18n` compiles every `.ts` into a `.qm` beside it.
5. Test with `language = <code>` in `~/.config/VideoCut/vc.ini`, then open a pull
   request with the `.ts` file.


### Languages
The flag icon opens the language dialog:

![Screenshot](https://github.com/kanehekili/VideoCut/blob/master/Language.png)

Select up to 3 languages for extraction. The tracks can be moved in order with the green arrows on the right side. 
Note that this selection is ignored if audio is muted. 


##Install

#### Install via ppa on Linux Mint or Ubuntu (Ubuntu 24.04 and newer, Mint 22 and newer)
> 📦 **Debian/Ubuntu/Mint Users:** This release is also available via PPA — see install instructions below. If VideoCut helps your workflow, consider starring the repo on GitHub!

```
sudo add-apt-repository ppa:jentiger-moratai/mediatools
sudo apt update
sudo apt install --no-install-recommends videocut
```
(--no-install-recommends will install only what is required)
Select video and open it with "Open with ->VideoCut", oder via terminal "VideoCut"

Remove with:
`sudo apt remove videocut`

#### Install VideoCut via AUR (Arch Linux /Manjaro only)
> 📦 **Arch Linux Users:** This release is available on the [AUR here](https://aur.archlinux.org/packages/videocut). If this tool helps your workflow, please drop a vote on the AUR page to help it graduate to the official extra repositories!

* Use pamac or other GUI tools, search for "videocut" in AUR, click install
* Manually :
    * Download [PKGBUILD ](https://aur.archlinux.org/cgit/aur.git/snapshot/videocut.tar.gz)
    * unpack it and go into the "videocut" folder
    * execute `makepkg -s`
    * execute `sudo pacman -U videocut-4.x.x-1-x86_64.pkg.tar.zst` 
    * uninstall via `sudo pacman -Rs videocut`

Select video and open it with "Open with ->VideoCut", oder via terminal "VideoCut"


#### Install dependencies manually on Linux Mint or Ubuntu (24.04 and newer)
```
sudo apt –no-install-recommends install python3-pyqt6 ffmpeg python3-pil libmpv2
```
Ubuntu before 24.04 carries an ffmpeg below 6.0 and cannot run this release - use a 3.x release of VideoCut there.

#### Install dependencies on Fedora (untested)
```
sudo dnf python3-qt6 ffmpeg python3-pillow-qt mpv-libs.x86_64
```

### How to install with a terminal
* Install dependencies (see prerequisites)
* Download the videocut*.tar from the download link (see above)
* Extract it to a location that suits you.
* The tar ships sources only - install.sh compiles the muxer. That needs make, gcc and the ffmpeg headers (Debian/Ubuntu: libavcodec-dev libavformat-dev libavutil-dev, Arch: base-devel ffmpeg)
* Open a terminal to execute the install.sh file inside the folder with sudo like `sudo ./install.sh`
* (if you are in the download directory - just an example)
* The app will be installed in /opt/videocut with a link to /usr/bin. 
* The app should be appear in a menu or "Actvities"
* Can be openend by selecting a video file & Open with...
* In the terminal can be started via `videocut`
* python qt6, mpv and ffmpeg are required
* you may now remove that download directory.
* logs can be found in the user home ".config/VideoCut" folder

### Running a clone from the sources
No binary is shipped or committed, so a fresh clone has none. The muxer (remux6) has to be compiled once:

```
git clone https://github.com/kanehekili/VideoCut
cd VideoCut
make -C src/ffmpeg/src
```
That puts the binary into `src/ffmpeg/bin/remux6`, which is where VideoCut looks for it - no install needed, start the app with `python3 src/VideoCut.py` or from your IDE. Needs make, gcc and the ffmpeg headers (Debian/Ubuntu: libavcodec-dev libavformat-dev libavutil-dev, Arch: base-devel ffmpeg). Without it the app still runs, but the "VideoCut Muxer" switch stays off and ffmpeg does the cutting.

### How to remove
* Open a terminal
* execute `sudo /opt/videocut/uninstall.sh`

### Still on my list:
* Multi language support
* Subtitles: Synthesize a PGS clear display set at the segment tail on each cut. (Not trivial)
* Smart cut for hevc. The fast and the exact cut both work on hevc with remux6; the smart cut is switched off, because the splice between a reencoded GOP and the copied run stays visible at any quality setting.

### Using ffmpeg instead of Videocut muxer
remux6 is a c binary based on the libavcodec library, but uses an integrated approach to cut and join videos. It seems to be more precise than the ffmpeg API. It supports reencoding - in software or on the graphics card - as well as the smart cut. It is activated by default and runs on all threads available. To activate FFMPEG, use the "coggs" icon (or click on the green labels) and deselect "VideoCut Muxer".

remux6 requires ffmpeg 6.0 or newer. Its predecessor remux5 covered ffmpeg 3.4 up to 5.x and is retired with release 4.0.0: the source stays in the repository for reference, but it is no longer built or shipped. If you need it, use a 3.x release.

### Exact frame cut for one GOP only?
Available since release 4.0.0 as the "smart cut": remux6 reencodes the GOP holding the cut-in and the GOP holding the stop, and copies everything in between. The first frame of the output is the frame at the cut point, even when that is not an I-frame. Where ffmpeg cannot encode the codec at all (vc1, wmv3, vp6), or an encoder refuses the stream's configuration, the smart cut falls back to the fast cut. It is switched off for hevc (see "Still on my list"). 

### Legacy Opencv
Since Videocut ran with OpenCV for many years it is still available as a fallback backend. It needs OpenCV 4.6 or newer - the compatibility layer for OpenCV 2 and 3 was removed in release 4.0.0. If needed it has to be downloaded
* python3-opencv
* hdf5 (Arch only)

Copy the .desktop file and change the exec line to "Exec= python3 .../VideoCut.py -p cv %f"

Opencv will not be displaying subtitles nor frametypes, and it is less precise than mpv.

### Changes 
21.12.2026
* Supports multi language support. 

12.12.2026 (4.0.1)
* ffmpeg 6.0 or newer is required. For older ffmpeg use a 3.x release.
* remux6 is the only muxer: smart cut, free choice of the target codec and a hardware transcode (vaapi, qsv, nvenc, amf) for the exact cut.
* remux5 is retired. Its source stays in the repository for reference, but it is no longer built, shipped or used.
* The delivery tar contains no binaries any more - the muxer is compiled from the sources in ffmpeg/src.
* The legacy OpenCV backend needs OpenCV 4.6 or newer: the compatibility layer for OpenCV 2 and 3 is gone.

05.11.2026
* Videoplayer has been retired. Use the EasyPlayer project.
* Video decoder detection detached from MPV probe

19.09.2026
* Ctrl + arrow left/right jumps from I-frame to I-frame

08.08.2026
* Fixed the video frame staying blank until the first resize when GL widgets are active, removed the ffmpeg upper version limit (ffmpeg 9 and newer)

13.07.2026
* Fixed VC-1 keyframe detection in remux5 (vc1Check): keyframes prefixed with sequence/entry-point headers are now accepted as random access points. Cuts on VC-1 mkv sources (e.g. MakeMKV rips) no longer start seconds before the selected frame.
* Cut marks are now stored in container time: if a file's first packet decodes to no frame, mpv's timeline runs one frame ahead of the container timestamps - the offset is measured at load and compensated when a mark is set. Removed the legacy restore path for ancient XML cut lists without thumbnails.
* remux5 drops orphaned leading B-frames at VC-1 segment starts (open GOP) and no longer extends VC-1 segment ends to the next keyframe: no more pixelated flash or single frames of the discarded scene at cut seams.
* Same treatment for h264 DVB streams (which broadcast without IDR frames): leading pictures that display before the cut-in keyframe are dropped - removes the pixelated frames at cut seams of .m2t recordings.

21.03.2026
* Support weak/virtual devices via Settings

14.03.2026
* renamed the player to VideoPlay

03.03.2026
* Hardened interlacing recognition, fixed interprocess communication

24.02.2026
* Refined seeking, nvidia tweaks

16.01.2026
* Support virtual machines - hardening vc.ini  

03.01.2026
* Refines GTK compatiblity, introduces "videoplay" video/audio player.

21.11.25
* support ffmpeg V8 + PKGBUILD cleanup - (Courtesy of Corubba - very much appreciated!)

26.07.25
* Adapt to the new reality that GTK2 will not render QT6 widgets anymore. Upgraded to mpv 1.0.8

13.01.25
* Display wait time on remote files. Changed slider behavior according to [tex](https://github.com/tex) - Thank you.

22.09.24
* mpv 0.39 fps property switch (Corubba again. Thanks a lot)

13.07.24
* mpv bindings 1.0.7
* support ffmpeg V7 (Courtesy of Corubba)

12.05.2024
* Adapt to pythons new regex escapes
* Some GUI for GTK improvements

07.05.2024
* Switch to pyqt6. 
* Adaption to mpv 0.38

28.03.2023
* Fix for target extension based on the codecs
* Added audio mute - idea by user ![RedFraction](https://github.com/RedFraction)

20.03.2023
* Dynamic ffmpeg build for Arch and debian
* Changed cutter

20.12.2022
* Fixed dialog handling on import and version errors 
* Refactored tools

28.11.2022
* Adapt to new mpv lib. Rel2: Fixed another mpv audio fluke
* No audio streams working again.

17.11.2022
* Audio fix vor very short cuts (< 1 min)
* Audio monitoring via mpv improved

04.05.2022
* Fixed ffmpeg3 build for older distros
* revamped logging

05.04.2022
* Support for wayland (OpenGL Widget)
* Tune MPV settings for older mpv versions

25.03.2022
* Improved seeking of mpeg2(ts) streams
* VC1 codec IDR frame recognition
* AV1 codec enhancements

06.03.2022
* adapted remux5 for ffmpeg version 5.0

03.03.2022
* remux fix for A/V offset. MPV VC1 support

05.02.2022
* Fixed failures on files recognition & analysis on NFS/Samba drives 

21.01.2022
* Replaced OpenCV with mpv for visualizing
* Show frame info and subtitles (inspired by @ https://github.com/lxs602)
* Reworked the ffmpeg API & improved some more subtitle features

25.11.2021
* ISO Code refactoring
* Bugfixing UI/Errorhandling

28.05.2021
* Improve installation
* change VC.log location to /.config/VideoCut
* change vc.ini to the same location 
* prepare for PKGBUILD

02.05.2021
* Fix for webm container audio (parser based containers)
* changed rules for target file names and extensions
* update on roation informaton & handling OPENCV 4.5 +
* fix for slider crash on next file
* missing timestamp compensation (TS & VP8 streams)

25.04.2021
* Fix for mpegts target extensions (merci @ https://github.com/moebius1)
* DVB_SUBTITLE + eac3 audio support for m2t container 

23.04.2021
* Fixed unknown language codes
* Supports subtitles (ffmpeg & remux - remux only in "fast" mode) 
* Reworked remux5: better audio sync, more formats.
* Better support for mkv (only meager using the ffmpeg option)

13.02.2021
* Made clear what "Start" and "Stop" means (Tooltip)
* Increased precision for h264 (non TS) codecs. (remux)

10.06.2020
* Added install script.
* Introduced a "screen shot"
* Some internal polishment

19.12.2019
* Added multi audio tracks. Support for vc1,vp8 and vp9 codecs. Handles AOMediaVideo (av1) on fast cut, but not on transcode. 
* Finalized cutting mpeg2 and h246 codecs.

29.09.2019
* Changed remux5: Fine tuning for exact cut. Works now for webm, VC1/mkv and the standard mpeg sources (mp2 and mp4)
* Next steps: Select audio streams -  support ffmpeg cmd for transcoding/remuxing into other formats. Joining files

15.08.2019
* refined remux5 - exact cut now possible on most codecs.
* no transcoding/remuxing with remux5 on mkv -> use ffmpeg switch

27.07.2019
* Changed remux5:. Exact PTS/DTS calculation for video. Rewrote transcoding. Supports multi threading.
* Allows mkv/VC1 codec, audio sync not good on source that has no PTS when decoding/muxing

03.03.2019
* Introduced a stop button while processing. Fixed some audio time calculation issues

22.12.2018
* Bug fix in remux5(native C ffmpeg lib) by correcting the time offset calculation on delayed/discarded frames

10.11.2018 
* Increased the VBV Buffer for mpeg2 remuxing

27.10.2018
* Minor changes on the UI
* Stabilized remux5 (native C ffmpeg lib). Better cut point recognition, transcoding fully implemented
* Currently transcoding is precise, but far too slow. Remuxing is faster than ffmpeg native 

16.09.2018
* Redesign of the frontend: Using python 3 and qt5.
* Introduction of a native C ffmpeg layer, which can convert the videos much faster than the default interface. (Beta!)

09.2018
* The final QT4 version has been committed. 

05.2017
* Added logging, some minor bugfixes/optimizations

30.11.2016 V 0.9.0
* Added filters for h264 and mpegts. 
* Fixed some minor UI issues
* Honored the "new" feature, that absolute paths in concat are not accepted
* Added support for OpenCV 3
* Cutting MOV,MP4,MPEG-TS, FLV and some more 

08.07.2016
* Added "Exact cut" feature. Ensures that the cut of the mp4 is exact (Frame exact). Takes longer, since the video has to be reencoded. 


