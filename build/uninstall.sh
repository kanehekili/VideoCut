#!/bin/bash
#check if sudo
if [ "$EUID" -ne 0 ] ; then
  echo "Sorry, but you are not root. Use sudo to run"
  exit 1
fi
APPDIR="${APPDIR:-/opt/videocut}"

rm -f /usr/share/applications/VideoCut.desktop
#leftovers of the retired VideoPlay - gone in current installs, hence -f
rm -f /usr/share/applications/VideoPlay.desktop /usr/bin/videoplay
#lowercase since the rename; the capitalised one survives from old installs
rm -f /usr/bin/videocut /usr/bin/VideoCut
rm -rf "$APPDIR"
echo "App removed."
