ffmpeg:
remux6 copies packets from an input stream into an output stream without reencoding.
Fast, but cuts are only exact to the nearest I-frame. Frame-exact cutting is
available via -r, which re-encodes the affected frames, or via -x, which
re-encodes only the GOPs at the cut points. -e and -a control that transcode.

    -x  smart cut. Frame exact like -r, but only the GOP holding the cut-in and
        the GOP holding the stop are re-encoded - everything between them is
        copied. The whole point is precision: the first frame of the output is
        the frame at the cut point even when that is not an I-frame, which the
        fast cut cannot do because it snaps to the nearest one.
        Falls back to the fast cut for codecs ffmpeg cannot encode (vc1, wmv3,
        vp6) and whenever an encoder refuses the stream's configuration.

    -e  the codec the transcode writes: h264, hevc, av1, vp9, vp8, mpeg2, mpeg1.
        Without it the output container decides, which means h264 for mp4 and
        mkv - so an av1 source used to come back as h264.

    -a  hardware for the transcode: none (default), auto, vaapi, qsv, nvenc, amf.
        Decode and encode both, sharing one surface pool so frames never leave
        the card. Only -r uses it; the smart cut stays in software because its
        re-encoded GOPs have to match the copied ones.

        Candidates are not trusted because they are listed, nor because they
        open - they have to encode a frame first. vp9_vaapi on an Arc opens
        happily and then fails every picture.

        Decode only moves to the GPU when the encode half can go with it:
        hardware decode feeding a software encoder measured 26.0 s against
        0.73 s for all-software, because each frame must be copied back to
        system memory. Anything that cannot run on the card falls back to
        software with a note in the log.

remux6 requires ffmpeg 6.0 or newer (libavcodec major 60 and higher), so it is
built for V6..V9 only.

remux5 is the predecessor: the same fast cut and the same -r, without -x, -e and
-a. It supports ffmpeg 3.4 and up (libavcodec major version 57 and higher) and
remains the fallback wherever ffmpeg is older than 6.0. It is frozen -
development goes into remux6. VideoCut uses remux6 wherever it is installed.

Tested on Arch Linux, Ubuntu Noble/Questing/Resolute and derivatives.

Measured on an Intel Arc A380 (VAAPI), 10 second cuts:
    DVB h264 recording -> h264
        -r                   2.96 s   software
        -r -a auto           0.62 s   h264_vaapi, zero copy
    DVB h264 -> other codecs, all zero copy
        -r -a auto -e hevc   0.65 s   hevc_vaapi
        -r -a auto -e av1    0.69 s   av1_vaapi
    mpeg2 1080p source -> h264
        -r                   4.97 s   software
        -r -a auto           0.60 s   h264_vaapi, zero copy
That card has no mpeg2 or vp9 encode entrypoint, so -e mpeg2 and -e vp9 stay in
software end to end.

Is active by setting the "VideoCut Muxer" switch to on (Toolbar -> Cogs icon).


Building
--------
The src directory contains a makefile. Run:

    make          - release build (-O2, no debug symbols)
    make dev      - development build (-O2 -g -fanalyzer)
    make clean    - remove build artifacts

make builds remux6 and copies it into ffmpeg/bin. remux5 is kept for reference
and is not part of "all" - build it explicitly if ever needed:

    make ../bin/remux5

On Debian/Ubuntu the following packages are required:

    sudo apt-get install make gcc libavcodec-dev libavformat-dev libavutil-dev

On Arch Linux all headers are included in the ffmpeg package, no extra steps needed.


Standalone usage
----------------
remux6 can be used without VideoCut:

    remux6 -i inputFile -s ts1,ts2,ts3,ts4 outputFile

    -s  timestamps in seconds (decimals allowed). Always pairs: ts1=start1, ts2=stop1, ts3=start2, etc.
    -r  re-encode cut points for frame-exact cuts (slower)
    -x  smart cut, re-encodes only the GOPs at the cut points
    -e  codec the transcode writes, e.g. -e hevc
    -a  hardware for the transcode, e.g. -a auto
    -l  select audio languages, e.g. -l eng,deu,fra
    -m  mute audio
    -n  strip subtitles
    -d  verbose/debug output
    -tp list all packets (no cutting)
    -tf list all packets and frames (no cutting)

Example:
    remux6 -i /home/user/Videos/film.m2t -s 386.080,415.760,510.460,529.320 /home/user/Videos/cut.mp4

remux5 takes the same arguments except -x, -e and -a.

Tested with mp2, mp4, mkv, vp8, vp9, av1, vc1 and TS streams.
