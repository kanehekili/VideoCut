# Builds and installs VideoCut from a delivery tree (tarball, AUR srcdir, deb
# source package). Relocate with DESTDIR, PREFIX and APPDIR:
#   make install DESTDIR=/tmp/pkg                       package staging
#   make install PREFIX=/usr/local APPDIR=/usr/local/lib/videocut
PREFIX ?= /usr
APPDIR ?= /opt/videocut

DESTAPP = $(DESTDIR)$(APPDIR)

all:
	$(MAKE) -C ffmpeg/src

clean:
	$(MAKE) -C ffmpeg/src clean

install: all
	install -d $(DESTAPP)
	install -m 644 *.py $(DESTAPP)
	install -m 755 VideoCut.py $(DESTAPP)
	cp -r icons data lib i18n $(DESTAPP)
	find $(DESTAPP)/icons $(DESTAPP)/data $(DESTAPP)/lib $(DESTAPP)/i18n -type d -exec chmod 755 {} +
	find $(DESTAPP)/icons $(DESTAPP)/data $(DESTAPP)/lib $(DESTAPP)/i18n -type f -exec chmod 644 {} +
	install -D -m 755 ffmpeg/bin/remux6 $(DESTAPP)/ffmpeg/bin/remux6
	install -D -m 644 VideoCut.desktop $(DESTDIR)$(PREFIX)/share/applications/VideoCut.desktop
	install -d $(DESTDIR)$(PREFIX)/bin
	ln -sf $(APPDIR)/VideoCut.py $(DESTDIR)$(PREFIX)/bin/videocut

uninstall:
	rm -rf $(DESTAPP)
	rm -f $(DESTDIR)$(PREFIX)/share/applications/VideoCut.desktop
	rm -f $(DESTDIR)$(PREFIX)/bin/videocut

.PHONY: all clean install uninstall
