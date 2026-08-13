PREFIX ?= /usr/local
BINDIR ?= $(PREFIX)/bin

.PHONY: all check install uninstall lint

all:
	@echo "targets: check, lint, install, uninstall"

check:
	@sh tests/run.sh

lint:
	@command -v shellcheck >/dev/null 2>&1 && shellcheck -s sh jlast tests/run.sh tests/bin/* || \
		echo "shellcheck not installed, skipping"
	@sh -n jlast && echo "sh -n: ok"

install:
	install -d $(DESTDIR)$(BINDIR)
	install -m 0755 jlast $(DESTDIR)$(BINDIR)/jlast

uninstall:
	rm -f $(DESTDIR)$(BINDIR)/jlast
