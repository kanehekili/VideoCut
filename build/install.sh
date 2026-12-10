#!/bin/bash
#check if sudo
if [ "$EUID" -ne 0 ] ; then
  echo "Sorry, but you are not root. Use sudo to run"
  exit 1
fi
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
APPDIR="${APPDIR:-/opt/videocut}"

#the makefile holds the whole install layout - packages use the same target
if ! make -C "$DIR" install APPDIR="$APPDIR" ; then
  echo ""
  echo "The install failed. If the muxer (remux6) could not be built, install"
  echo "the build requirements and run install.sh again:"
  echo "    debian/ubuntu/mint: make gcc libavcodec-dev libavformat-dev libavutil-dev"
  echo "    arch & derivates:   base-devel ffmpeg"
  echo ""
  exit 1
fi

#objects are not part of the install
make -C "$DIR" clean
install -m 755 "$DIR/uninstall.sh" "$APPDIR/uninstall.sh"

echo "######################################################################"
echo "#                  Ensure you have installed:                        #"
echo "#    debian/ubuntu/mint: python3-pyqt6 ffmpeg python3-pil libmpv2    #"
echo "#    arch &derivates:    python-pyqt6 ffmpeg python-pillow mpv       #"
echo "######################################################################"

echo "App installed in $APPDIR. Remove it with 'sudo $APPDIR/uninstall.sh'"
