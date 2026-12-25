pkgname=kvmd-updater-thirdparty
pkgver=0.2.2
pkgrel=1
pkgdesc="PiKVM - Check and install updates from the web interface (third-party)"
url="https://github.com/bpasker/kvmd-updater-thirdparty"
license=(GPL-3.0-or-later)
arch=(any)
# Don't limit the Python version here: it would block PiKVM's own updates
depends=(kvmd pikvm-os-updater pacman python)
options=(!strip !debug)  # There is nothing to strip
install=$pkgname.install


package() {
	cd "$startdir"

	install -Dm644 -t "$pkgdir/usr/lib/kvmd-updater" src/jobs.py src/server.py
	install -Dm644 -t "$pkgdir/usr/lib/systemd/system" systemd/*
	install -Dm644 packaging/sysusers.conf "$pkgdir/usr/lib/sysusers.d/kvmd-updater.conf"
	install -Dm644 packaging/tmpfiles.conf "$pkgdir/usr/lib/tmpfiles.d/kvmd-updater.conf"
	install -Dm644 -t "$pkgdir/usr/share/kvmd/web/extras/updater" web/extras/updater/*
	install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"

	install -Dm644 -t "$pkgdir/usr/share/kvmd/extras/updater" extras/updater/nginx.ctx-server.conf
	# The active manifest is in /run, so the main page can show the number of updates
	install -Dm644 -t "$pkgdir/usr/share/kvmd-updater" extras/updater/manifest.yaml
	ln -s /run/kvmd-updater/manifest.yaml "$pkgdir/usr/share/kvmd/extras/updater/manifest.yaml"

	install -dm755 "$pkgdir/var/lib/kvmd-updater"
}
