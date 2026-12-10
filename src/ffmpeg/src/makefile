CFLAGS += -O2 -Wall -Wextra -Wno-unused-parameter
LDLIBS += -lavcodec -lavformat -lavutil

# remux5 stays a single translation unit on make's implicit %: %.c rule.
# remux6 is split into modules and is linked from objects.
REMUX6_SRC = remux6.c vcmux.c vcmode.c vcgop.c vccodec.c vcsmart.c vchw.c
REMUX6_OBJ = $(REMUX6_SRC:.c=.o)
REMUX6_HDR = vctypes.h vcmux.h vcmode.h vcgop.h vccodec.h vcsmart.h vchw.h

# all builds remux6 only - remux5 is kept for reference and built on demand
all: ./../bin/remux6

./../bin/remux5: remux5
	mkdir -p ./../bin
	cp $< $@

./../bin/remux6: remux6
	mkdir -p ./../bin
	cp $< $@

remux6: $(REMUX6_OBJ)
	$(CC) $(CFLAGS) -o $@ $^ $(LDLIBS)

# every object depends on every header - the set is small and this keeps a
# header edit from leaving a stale object behind
$(REMUX6_OBJ): $(REMUX6_HDR)

dev: CFLAGS += -g -fanalyzer
dev: all

.PHONY: all dev clean

clean:
	rm -f *.o remux5 remux6
