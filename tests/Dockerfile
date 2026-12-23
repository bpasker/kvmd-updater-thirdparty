FROM ubuntu:24.04
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends systemd systemd-sysv dbus nginx-light python3 pacman-package-manager libarchive-tools makepkg xz-utils zstd openssl ca-certificates curl >/dev/null
COPY . /t
RUN bash /t/setup.sh
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
