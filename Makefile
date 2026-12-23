# Builds the package in a temporary container, so it works on any computer with Docker

package:
	docker run --rm --volume "$(CURDIR):/src:ro" --volume "$(CURDIR)/dist:/dist" alpine:latest sh -euc ' \
		apk add --no-cache pacman pacman-makepkg bash fakeroot coreutils zstd xz >/dev/null 2>&1 \
			|| apk add --no-cache pacman bash fakeroot coreutils zstd xz >/dev/null; \
		adduser -D build; cp -r /src /build; rm -rf /build/dist /build/.git; chown -R build /build; \
		su build -c "cd /build && PKGEXT=.pkg.tar.xz makepkg --nodeps --clean"; \
		cp /build/*.pkg.tar.xz /dist/'
	@ ls -1 dist

test:
	./tests/run.sh

clean:
	rm -rf dist

.PHONY: package test clean
