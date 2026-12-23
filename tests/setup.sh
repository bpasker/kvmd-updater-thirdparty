#!/bin/bash
# Runs during the image build: makes a system that looks like PiKVM OS for the add-on
set -eE -o pipefail

mk() { # Directory, name, version, "sleep" or "", .PKGINFO lines ...
	local tmp; tmp=`mktemp -d`; local dir=$1 name=$2 ver=$3 slow=$4; shift 4
	{ printf 'pkgname = %s\npkgbase = %s\npkgver = %s\npkgdesc = test\narch = any\nsize = 1\n' "$name" "$name" "$ver"; printf '%s\n' "$@"; } > $tmp/.PKGINFO
	local files=.PKGINFO
	if [ -n "$slow" ]; then echo 'post_upgrade() { [ ! -e /tmp/slow ] || sleep 1; }' > $tmp/.INSTALL; files="$files .INSTALL"; fi
	mkdir -p $dir; tar -C $tmp -czf "$dir/$name-${ver//:/_}-any.pkg.tar.gz" $files; rm -r $tmp
}

for own in "pikvm-os-updater 0.45-1" "raspberrypi-utils 1-1" "linux-firmware-pikvm 20251021-1" "pacman 7.1.0-1" "python 3.14.0-1"; do
	mk /repo/installed $own ""; mk /repo/good/pikvm $own ""
done
while read -r repo name old new; do
	mk /repo/installed $name $old ""
	mk /repo/good/$repo $name $new slow
	mk /repo/broken/$repo $name $new ""
done < /t/packages.txt
# The case from pikvm/pikvm#1628: the distro has a new Python, but KVMD doesn't support it yet
rm /repo/installed/kvmd-4*; mk /repo/installed kvmd 4.242-1 "" "depend = python<3.15"
rm /repo/broken/pikvm/kvmd-4*; mk /repo/broken/pikvm kvmd 4.242-1 "" "depend = python<3.15"; mk /repo/broken/core python 3.15.0-1 ""
mkdir -p /repo/same/{core,extra,pikvm}
cp /repo/installed/* /repo/same/pikvm/; cp /repo/installed/vim* /repo/same/extra/; cp /repo/installed/pam* /repo/same/core/
for db in /repo/{good,broken,same}/{core,extra,pikvm}; do repo-add -q $db/`basename $db`.db.tar.gz $db/*.pkg.tar.gz >/dev/null 2>&1; done
for set in good broken same; do for db in core extra pikvm; do printf '[%s]\nServer = file:///repo/%s/%s\n' $db $set $db; done > /repo/$set.conf; done
printf '[core]\nServer = http://127.0.0.1:9/\n' > /repo/offline.conf
printf '[options]\nArchitecture = any\nSigLevel = Never\nLocalFileSigLevel = Optional\nInclude = /run/repo.conf\n' > /etc/pacman.conf
cp /repo/same.conf /run/repo.conf
mkdir -p /var/lib/pacman; pacman -U --noconfirm /repo/installed/* >/dev/null

groupadd -r kvmd; groupadd -r kvmd-pst
useradd -r -g kvmd kvmd; useradd -r -G kvmd kvmd-nginx; useradd -r -g kvmd-pst kvmd-pst
mkdir -p /etc/kvmd /usr/share/kvmd /var/lib/kvmd/pst/data
cp -r /t/kvmd/configs/nginx /etc/kvmd/nginx; cp -r /t/kvmd/web /usr/share/kvmd/web; touch /etc/kvmd/web.css
cat > /etc/nginx/nginx.conf <<-'END'
	user kvmd-nginx; worker_processes 1; pid /run/nginx.pid; error_log stderr;
	events {}
	http {
		include /etc/nginx/mime.types; access_log off; client_max_body_size 4k;
		client_body_temp_path /run/ngx1; proxy_temp_path /run/ngx2; fastcgi_temp_path /run/ngx3; uwsgi_temp_path /run/ngx4; scgi_temp_path /run/ngx5;
		include /etc/kvmd/nginx/kvmd.ctx-http.conf;
		server { listen 8080; include /etc/kvmd/nginx/kvmd.ctx-server.conf; include /usr/share/kvmd/extras/*/nginx.ctx-server.conf; }
	}
END
printf '#!/bin/sh\nmount -o remount,rw /\n' > /usr/local/bin/rw
printf '#!/bin/sh\nmount -o remount,ro /\n' > /usr/local/bin/ro
printf '#!/bin/sh\n[ ! -e /tmp/kvmd-broken ]\n' > /usr/local/bin/kvmd
printf '#!/bin/sh\nshift\nmount -o remount,bind,rw /var/lib/kvmd/pst && "$@"; code=$?\nmount -o remount,bind,ro /var/lib/kvmd/pst; exit $code\n' > /usr/local/bin/kvmd-pstrun
printf '#!/bin/sh\nexit 0\n' > /usr/local/bin/kvmd-nginx-mkconf
printf '#!/bin/sh\nexit 0\n' > /usr/local/bin/locale-gen
cp /t/pikvm-update.sh /usr/local/bin/pikvm-update; chmod +x /usr/local/bin/*
[ -e /etc/locale.gen ] || touch /etc/locale.gen

unit() { cat > /etc/systemd/system/$1; systemctl enable $1 2>/dev/null; }
# A container has the same boot_id after a restart, so make a new one. Also do what PiKVM's fstab does.
# Another early service may have a file open for a moment, so try to remount the filesystem several times.
unit test-boot.service <<-'END'
	[Unit]
	DefaultDependencies=no
	Before=sysinit.target systemd-tmpfiles-setup.service
	[Service]
	Type=oneshot
	RemainAfterExit=yes
	ExecStart=/bin/sh -c 'cat /proc/sys/kernel/random/uuid > /run/boot_id; mount --bind /run/boot_id /proc/sys/kernel/random/boot_id; cp /repo/same.conf /run/repo.conf; mount -o remount,bind,ro /var/lib/kvmd/pst; for i in $(seq 100); do mount -o remount,ro / && exit 0; sleep 0.1; done; exit 1'
	[Install]
	WantedBy=sysinit.target
END
unit kvmd.service <<-'END'
	[Service]
	User=kvmd
	RuntimeDirectory=kvmd
	ExecStart=/usr/bin/python3 /t/fake-kvmd.py
	Restart=always
	[Install]
	WantedBy=multi-user.target
END
unit kvmd-nginx.service <<-'END'
	[Service]
	ExecStart=/usr/sbin/nginx -g 'daemon off;'
	ExecReload=/bin/kill -HUP $MAINPID
	[Install]
	WantedBy=multi-user.target
END
systemctl disable nginx 2>/dev/null || true

# The container resolves api.pushover.net to itself
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=api.pushover.net -addext subjectAltName=DNS:api.pushover.net \
	-keyout /etc/pushover.key -out /usr/local/share/ca-certificates/pushover.crt 2>/dev/null
update-ca-certificates >/dev/null 2>&1
unit fake-pushover.service <<-'END'
	[Service]
	ExecStart=/usr/bin/python3 /t/fake-pushover.py
	Restart=always
	[Install]
	WantedBy=multi-user.target
END
systemctl mask getty.target console-getty.service systemd-logind.service 2>/dev/null
