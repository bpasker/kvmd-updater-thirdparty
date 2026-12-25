#!/bin/bash
# Tests the built package in a container that looks like PiKVM OS: real systemd, Nginx with
# KVMD's configs, pacman and pikvm-update, and a read-only filesystem. Needs Docker, git and curl.
# Usage: make package test

set -eE -o pipefail
cd "$(dirname "$0")"

image=kvmd-updater-test
name=kvmd-updater-test-run
ctx=$(mktemp -d)
trap 'docker rm -f -v $name >/dev/null 2>&1 || true; rm -rf "$ctx"' EXIT

git clone -q --depth 1 https://github.com/pikvm/kvmd.git "$ctx/clone"
mkdir -p "$ctx/kvmd/configs"
mv "$ctx/clone/configs/nginx" "$ctx/kvmd/configs/"; mv "$ctx/clone/web" "$ctx/kvmd/"; rm -rf "$ctx/clone"
curl -fsS -o "$ctx/pikvm-update.sh" https://raw.githubusercontent.com/pikvm/packages/master/packages/pikvm-os-updater/pikvm-update.sh
cp Dockerfile setup.sh packages.txt fake-kvmd.py fake-pushover.py ../dist/*.pkg.tar.xz "$ctx/"
docker build -q -t $image "$ctx" >/dev/null
docker run --rm --network none -v "$PWD/..:/src:ro" --entrypoint python3 $image -I /src/tests/schedule.py

passed=0
failed=0
x() { docker exec $name bash -c "exec 2>&1; $1" 2>&1 | grep -v "database file for" || true; }
ok() { # Description, expected regex, actual
	if grep -qE -- "$2" <<< "$3"; then passed=$((passed + 1)); echo "  ok    $1"
	else failed=$((failed + 1)); printf '  FAIL  %s\n        expected: %s\n        actual:   %s\n' "$1" "$2" "$(head -c 600 <<< "$3")"; fi
}
fresh() {
	docker rm -f -v $name >/dev/null 2>&1 || true
	docker run -d --name $name --privileged --cgroupns=private --add-host api.pushover.net:127.0.0.1 --tmpfs /run --tmpfs /tmp:mode=1777 -v /var/lib/kvmd/pst $image >/dev/null
	wait_boot
	x 'rw; pacman -U --noconfirm /t/kvmd-updater-thirdparty-*.pkg.tar.xz >/dev/null 2>&1; ro' >/dev/null
	sleep 2  # For a moment after the reload, the old Nginx workers can still answer with 404
	wait_api
}
wait_api() { for _ in $(seq 60); do [ "$(x "curl -s -o /dev/null -w '%{http_code}' -H 'Cookie: auth_token=good' localhost:8080/extras/updater/api/state")" = 200 ] && return; sleep 0.5; done; echo "No API"; exit 1; }
wait_boot() { for _ in $(seq 60); do [ "$(docker exec $name curl -s -o /dev/null -w '%{http_code}' localhost:8080/login/ 2>/dev/null)" = 200 ] && { [ -z "${1:-}" ] || wait_api; return; }; sleep 0.5; done; echo "No boot"; exit 1; }
wait_reboot() { for _ in $(seq 120); do [ "$(docker inspect -f '{{.State.Running}}' $name)" = false ] && { docker start $name >/dev/null; wait_boot api; return; }; sleep 0.5; done; echo "  FAIL  no reboot"; failed=$((failed + 1)); }
get() { x "curl -s -H 'Cookie: auth_token=good' localhost:8080/extras/updater/api/$1"; }
post() { x "curl -s -w ' code=%{http_code}' -H 'Cookie: auth_token=good' -H 'Content-Type: application/json' -d '$2' localhost:8080/extras/updater/api/$1"; }
field() { get state | python3 -c "import json, sys; d = json.load(sys.stdin)['result']; print($1)"; }
until_field() { for _ in $(seq 60); do [ "$(field "$1")" = "$2" ] && return; sleep 0.5; done; }
repo() { x "cp /repo/$1.conf /run/repo.conf"; }
check() { before=$(field 'd["check"].get("ts")'); post check '{}' >/dev/null; for _ in $(seq 60); do [ "$(field 'd["check"].get("ts")')" != "$before" ] && return; sleep 0.5; done; }
old_settings() { x "sed -i 's/\"ts\": [0-9.]*/\"ts\": 1/' /run/kvmd-updater/settings.json" >/dev/null; }
login='"user": "admin", "passwd": "secret"'
u30=$(printf 'u%.0s' $(seq 30)); a30=$(printf 'a%.0s' $(seq 30))
pushover() { post pushover "{\"user\": \"$u30\", \"token\": \"$1\"}"; for _ in $(seq 60); do [ "$(field 'd["pushover"]["last"].get("ts", 0) > '"${2:-0}")" = True ] && return; sleep 0.5; done; }
sent() { x 'cat /tmp/pushover.txt 2>/dev/null; true'; }

echo "== Access"
fresh
ok "state needs a login" "^401" "$(x "curl -s -o /dev/null -w '%{http_code}' localhost:8080/extras/updater/api/state")"
ok "log needs a login" "^401" "$(x "curl -s -o /dev/null -w '%{http_code}' localhost:8080/extras/updater/api/log")"
ok "install needs a login" "^401" "$(x "curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d '{$login}' localhost:8080/extras/updater/api/install")"
ok "page redirects to login" "^302" "$(x "curl -s -o /dev/null -w '%{http_code}' localhost:8080/extras/updater/")"
ok "page opens" "^200" "$(x "curl -s -o /dev/null -w '%{http_code}' -H 'Cookie: auth_token=good' localhost:8080/extras/updater/")"
ok "cross-site form is rejected" "code=415" "$(x "curl -s -w ' code=%{http_code}' -H 'Cookie: auth_token=good' -H 'Content-Type: text/plain' -d '{$login}' localhost:8080/extras/updater/api/install")"
ok "install without a password" "code=403" "$(post install '{}')"
ok "install with a wrong password" "code=403" "$(post install '{"user": "admin", "passwd": "wrong"}')"
ok "header injection in the password" "code=403" "$(post install '{"user": "admin", "passwd": "x\r\nX-KVMD-Passwd: secret"}')"
ok "auto mode without a password" "code=403" "$(post settings '{"mode": "install", "hour": 3}')"
ok "invalid mode" "code=400" "$(post settings '{"mode": "evil", "hour": 3}')"
ok "invalid hour" "code=400" "$(post settings '{"mode": "off", "hour": true}')"
ok "invalid schedule" "code=400" "$(post settings '{"mode": "off", "every": "year", "hour": 3}')"
ok "invalid weekday" "code=400" "$(post settings '{"mode": "off", "every": "week", "weekday": 7, "hour": 3}')"
ok "invalid JSON" "code=400" "$(post check '[1]')"
sleep 1; ok "nothing was started" "^inactive.*{}" "$(x 'systemctl is-active kvmd-updater-install' | tr '\n' ' ')$(field 'd["install"]')"
ok "web user can't start root jobs" "(denied|authentication required|Access)" "$(x 'setpriv --reuid=kvmd-updater --regid=kvmd-updater --init-groups systemctl start --no-ask-password kvmd-updater-install')"

echo "== Check"
check; ok "up to date" "^True 0$" "$(field 'd["check"]["ok"], len(d["check"]["packages"])' | tr -d '(),')"
repo good; check
ok "KVMD lists the add-on on the main page" "Updates \\(20\\).*extras/updater" "$(x "curl -s -H 'Cookie: auth_token=good' localhost:8080/api/info")"
ok "20 updates" "^20$" "$(field 'len(d["check"]["packages"])')"
ok "old and new versions, repo" "pikvm kvmd 4.242-1 4.246-1" "$(field '[" ".join(str(p[k]) for k in ("repo", "name", "old", "new")) for p in d["check"]["packages"]]')"
ok "count on the main page" 'Updates \(20\)' "$(x 'cat /usr/share/kvmd/extras/updater/manifest.yaml')"
ok "filesystem is still read-only" "^ro," "$(x 'findmnt -no OPTIONS /')"
ok "nothing is left in /tmp" "^0$" "$(x 'ls /tmp | grep -c ^kvmd-updater || true')"
repo broken; check; ok "broken dependency (pikvm#1628)" "resolve.*python<3.15" "$(field 'd["check"]["kind"], d["check"]["error"]' | tr '\n' ' ')"
repo offline; check; ok "no network" "download.*error" "$(field 'd["check"]["kind"], d["check"]["error"]')"

echo "== Settings"
ok "save" "code=200" "$(post settings '{"mode": "off", "every": "month", "weekday": 2, "hour": 5}')"; until_field 'd["settings"].get("saved")' True
ok "saved permanently" '"mode": "off", "every": "month", "weekday": 2, "hour": 5' "$(x 'cat /var/lib/kvmd/pst/data/kvmd-updater/settings.json')"
ok "no count when it's off" '^name: "Updates"' "$(x 'cat /run/kvmd-updater/manifest.yaml')"
x 'rw; ln -sf /usr/share/zoneinfo/Asia/Kolkata /etc/localtime; ro' >/dev/null
ok "a new time zone is used without a restart" ":[0-9]+ IST 19800 1$" "$(field 'd["clock"], d["utc_offsets"][0][1], len(d["utc_offsets"])' | tr -d "(),'")"
x 'cd /run/kvmd-updater/request; as() { setpriv --reuid=kvmd-updater --regid=kvmd-updater --init-groups "$@"; }; as ln -s /etc/shadow settings; as mkdir check; as mkfifo install; as sh -c "head -c 100000 /dev/zero > junk"; sleep 2' >/dev/null
ok "malicious request files are ignored and removed" "^0 active inactive$" "$(x 'ls -A /run/kvmd-updater/request | wc -l; systemctl is-active kvmd-updater-request.path kvmd-updater-install' | tr '\n' ' ' | sed 's/ $//')"
ok "settings are not changed by them" "off 5" "$(field 'd["settings"]["mode"], d["settings"]["hour"]' | tr -d "(),'")"

echo "== Install"
repo good; check
x 'touch /tmp/slow; mkdir -p /etc/default; rw; printf "#!/bin/sh\nexit 0\n" > /usr/local/bin/tailscale; chmod +x /usr/local/bin/tailscale; echo "TAILSCALE_FLAGS=\"--authkey=tskey-auth-SECRET123 --ssh\"" > /etc/default/tailscale; printf "[Service]\nExecStart=/bin/sleep inf\n[Install]\nWantedBy=multi-user.target\n" > /etc/systemd/system/tailscaled.service; systemctl daemon-reload; systemctl enable tailscaled 2>/dev/null; ro' >/dev/null
ok "accepted" "code=200" "$(post install "{$login}")"; until_field 'd["install"].get("status")' running
ok "running" "^running$" "$(field 'd["install"]["status"]')"
ok "second install is rejected" "code=409" "$(post install "{$login}")"
ok "check is rejected" "code=409" "$(post check '{}')"
sleep 4; ok "live log" "upgrading \S+\.\.\." "$(get log)"
x 'mv /usr/lib/python3.12 /usr/lib/python3.12.gone; mv /usr/lib/python3 /usr/lib/python3.gone; sleep 8; true' >/dev/null
ok "web API works while Python is being replaced" "running|rebooting" "$(get state)"
for _ in $(seq 60); do s=$(get state); grep -q rebooting <<< "$s" && break; sleep 0.5; done
ok "installed with Python replaced" '"status": "rebooting"' "$s"
x 'mv /usr/lib/python3.12.gone /usr/lib/python3.12; mv /usr/lib/python3.gone /usr/lib/python3' >/dev/null
wait_reboot
ok "installed after the reboot" "installed 100 4.242-1 4.246-1" "$(field '" ".join(str(d["install"][k]) for k in ("status", "code", "kvmd_old", "kvmd_new"))')"
ok "packages are updated" "kvmd 4.246-1" "$(x 'pacman -Q kvmd')"
ok "filesystem is read-only again" "^ro," "$(x 'findmnt -no OPTIONS / | cut -c1-40; systemctl status test-boot --no-pager | tail -5')"
ok "log survived the reboot" "upgrading kvmd" "$(get log)"
ok "Tailscale key is hidden in the log" "authkey=\[hidden\]" "$(get log)"
ok "Tailscale key is not on the disk" "^0$" "$(x 'cat /var/lib/kvmd-updater/* /run/kvmd-updater/*.log 2>/dev/null | grep -c SECRET123 || true')"
ok "settings survived the reboot" "off month 2 5" "$(field 'd["settings"]["mode"], d["settings"]["every"], d["settings"]["weekday"], d["settings"]["hour"]' | tr -d "(),'")"

echo "== Failures"
fresh; repo broken
post install "{$login}" >/dev/null; until_field 'd["install"].get("status")' failed
ok "failed update" "^failed False$" "$(field 'd["install"]["status"], d["checking"]' | tr -d "(),'")"
hour=$(x 'date +%-H')
x 'systemctl start kvmd-updater-auto' >/dev/null; post settings "{\"mode\": \"install\", \"hour\": $hour, $login}" >/dev/null; until_field 'd["settings"].get("saved")' True
old_settings; x 'systemctl start kvmd-updater-auto' >/dev/null
ok "auto mode is paused after a failure" "paused" "$(field 'd["auto"]')"
fresh; repo good; x 'touch /tmp/kvmd-broken' >/dev/null
post install "{$login}" >/dev/null; until_field 'd["install"].get("status")' config-broken; sleep 12
ok "no reboot with a broken KVMD config" "config-broken true" "$(field 'd["install"]["status"]') $(docker inspect -f '{{.State.Running}}' $name)"
fresh; repo good; x 'touch /tmp/slow' >/dev/null
post install "{$login}" >/dev/null; until_field 'd["install"].get("status")' running; sleep 5
docker kill $name >/dev/null; docker start $name >/dev/null; wait_boot api
ok "power loss is reported" "^interrupted$" "$(field 'd["install"]["status"]')"

echo "== Automatic installation"
fresh; repo good; hour=$(x 'date +%-H')
x 'systemctl start kvmd-updater-auto' >/dev/null
ok "only checks by default" "^20 {}$" "$(field 'len(d["check"]["packages"]), d["install"]' | tr -d "(),")"
post settings "{\"mode\": \"install\", \"hour\": $(((hour + 5) % 24)), $login}" >/dev/null; until_field 'd["settings"].get("saved")' True
x 'systemctl start kvmd-updater-auto' >/dev/null; ok "waits for the right hour" "^{} {}$" "$(field 'd["auto"], d["install"]' | tr -d "(),")"
post settings "{\"mode\": \"install\", \"hour\": $hour, $login}" >/dev/null; until_field "d['settings']['hour']" "$hour"; sleep 2
x 'systemctl start kvmd-updater-auto' >/dev/null; ok "a time before saving the settings doesn't count" "^{} {}$" "$(field 'd["auto"], d["install"]' | tr -d "(),")"
old_settings
x 'echo 1 > /tmp/kvmd-viewers.json; systemctl start kvmd-updater-auto' >/dev/null; ok "waits while someone is connected" "someone has the KVM page or VNC open.* {}" "$(field 'd["auto"], d["install"]')"
x 'rm /tmp/kvmd-viewers.json; echo true > /tmp/kvmd-msd.json; systemctl start kvmd-updater-auto' >/dev/null; ok "waits while the virtual drive is connected" "virtual drive" "$(field 'd["auto"]["reason"]')"
x 'rm /tmp/kvmd-msd.json; echo "\"x\"" > /tmp/kvmd-viewers.json; systemctl start kvmd-updater-auto; rm /tmp/kvmd-viewers.json' >/dev/null; ok "waits if the number of viewers is unknown" "can't find out" "$(field 'd["auto"]["reason"]')"
x 'systemctl stop kvmd; systemctl start kvmd-updater-auto; cat /run/kvmd-updater/auto.json; systemctl start kvmd' > "$ctx/out"; wait_api; ok "waits if KVMD doesn't answer" "can't find out" "$(cat "$ctx/out")"
ok "the stream is always on in these tests, like on V4 Plus" "^{\"ok\": true, \"result\": {\"streamer\": {}}}$" "$(x 'curl -s --unix-socket /run/kvmd/kvmd.sock localhost/streamer')"
x 'systemctl start kvmd-updater-auto' >/dev/null; until_field 'd["install"].get("status")' rebooting
wait_reboot; ok "installed automatically" "^installed True$" "$(field 'd["install"]["status"], d["install"]["automatic"]' | tr -d "(),'")"

echo "== Pushover"
fresh
ok "invalid keys" "code=400" "$(post pushover '{"user": "x", "token": "y"}')"
pushover $(printf 'b%.0s' $(seq 30)) >/dev/null
ok "rejected token is reported" "False application token is invalid" "$(field 'd["pushover"]["last"]["ok"], d["pushover"]["last"]["error"]' | tr -d "(),'")"
pushover $a30 "$(field 'd["pushover"]["last"]["ts"]')" >/dev/null
ok "test message" "^PiKVM \| Test notification" "$(sent)"
ok "keys are saved and hidden from the web service" "^600 root .*600 root .*Permission denied.*Permission denied" "$(x 'for f in /run/kvmd-updater /var/lib/kvmd/pst/data/kvmd-updater; do stat -c "%a %U" $f/pushover.json; done; for f in /run/kvmd-updater /var/lib/kvmd/pst/data/kvmd-updater; do setpriv --reuid=kvmd-updater --regid=kvmd-updater --init-groups cat $f/pushover.json; done' | tr '\n' ' ')"
ok "keys are not in the API or system log" "^0$" "$( (get state; x 'journalctl --no-pager') | grep -cE "$a30|$u30|bbbbbbbbbb" || true)"
repo good; x 'rm /tmp/pushover.txt; rm -f /run/kvmd-updater/check.json; systemctl start kvmd-updater-auto; rm /run/kvmd-updater/check.json; systemctl start kvmd-updater-auto' >/dev/null
ok "available updates are reported once" "^PiKVM updates available \| 20 updates available for PiKVM. KVMD 4.242-1 -> 4.246-1.$" "$(sent | sort | uniq -c | sed 's/^ *1 //')"
post install "{$login}" >/dev/null; until_field 'd["install"].get("status")' rebooting; wait_reboot
for _ in $(seq 60); do sent | grep -q updated && break; sleep 0.5; done
ok "success is reported after the reboot" "^PiKVM is updated \| .*back online. KVMD 4.242-1 -> 4.246-1.$" "$(sent)"
x 'rm /tmp/pushover.txt; systemctl restart kvmd-updater-report; sleep 3' >/dev/null; ok "and only once" "^$" "$(sent)"
ok "an installation resets what was reported" "'blocked': None" "$(x "python3 -c 'import json; print(json.load(open(\"/run/kvmd-updater/notified.json\")))'")"

# The night: automatic installation is allowed now, but someone is connected. The morning: 5 hours later.
night() { x "sed -i 's/\"hour\": [0-9]*/\"hour\": $(x 'date +%-H')/' /run/kvmd-updater/settings.json; systemctl start kvmd-updater-auto" >/dev/null; }
morning() { x "sed -i 's/\"hour\": [0-9]*/\"hour\": $((($(x 'date +%-H') + 19) % 24))/' /run/kvmd-updater/settings.json; systemctl start kvmd-updater-auto" >/dev/null; }
fresh; pushover $a30 >/dev/null; repo good; x 'echo 1 > /tmp/kvmd-viewers.json; rm /tmp/pushover.txt' >/dev/null
post settings "{\"mode\": \"install\", \"hour\": 3, $login}" >/dev/null; until_field 'd["settings"].get("saved")' True; old_settings
night; night; ok "nothing is sent while it can still be installed" "^$" "$(sent)"
morning; ok "waiting updates are reported in the morning" "^PiKVM updates are waiting \| 20 updates were not installed automatically: someone has the KVM page or VNC open. PiKVM will try again after [0-9]{2}:00. KVMD 4.242-1 -> 4.246-1.$" "$(sent)"
ok "and the page still shows why" "'reason': 'someone has the KVM page or VNC open', 'skipped': True" "$(field 'd["auto"]')"
x 'systemctl start kvmd-updater-auto' >/dev/null; ok "also an hour later" "'skipped': True" "$(field 'd["auto"]')"
morning; night; morning; ok "but not every day" "^1$" "$(sent | grep -c .)"
x "sed -i -E 's/(\"blocked\": \{\"ts\": )[0-9.]+/\11/' /run/kvmd-updater/notified.json" >/dev/null; night; morning
ok "and again after a week" "^2$" "$(sent | grep -c .)"
repo broken; x 'rm /tmp/pushover.txt /run/kvmd-updater/check.json' >/dev/null; night; morning
ok "failed checks are reported too" "^PiKVM can't check for updates \| Automatic installation was skipped." "$(sent)"
repo good; x 'rm /tmp/pushover.txt /tmp/kvmd-viewers.json /run/kvmd-updater/check.json' >/dev/null; night; until_field 'd["install"].get("status")' rebooting; wait_reboot
for _ in $(seq 60); do sent | grep -q updated && break; sleep 0.5; done
ok "waiting updates are installed the next night" "^PiKVM is updated [^#]*$" "$(sent | tr '\n' '#' | sed 's/#$//')"

fresh; pushover $a30 >/dev/null; repo broken; x 'rm /tmp/pushover.txt' >/dev/null
post install "{$login}" >/dev/null; until_field 'd["install"].get("status")' failed; sleep 3
ok "failure is reported" "^PiKVM update failed \| " "$(sent)"
x 'rw; rm /usr/local/share/ca-certificates/pushover.crt /etc/ssl/certs/pushover.pem; update-ca-certificates --fresh; ro' >/dev/null
before=$(field 'd["pushover"]["last"]["ts"]'); post pushover-test '{}' >/dev/null; for _ in $(seq 100); do [ "$(field 'd["pushover"]["last"]["ts"]')" != "$before" ] && break; sleep 0.5; done
ok "untrusted server doesn't get the keys" "False can't connect" "$(field 'd["pushover"]["last"]["ok"], d["pushover"]["last"]["error"]' | tr -d '(),"')"
post pushover-remove '{}' >/dev/null; until_field 'd["pushover"]["enabled"]' False
ok "turning off removes the keys" "^$" "$(x 'ls /run/kvmd-updater/pushover.json /var/lib/kvmd/pst/data/kvmd-updater/pushover.json 2>/dev/null')"

echo "== KVMD without authorization"
fresh; x 'echo false > /tmp/kvmd-auth.json' >/dev/null
ok "no password is needed" "code=200" "$(post settings '{"mode": "install", "hour": 3}')"

echo "== Removal"
x 'rw; pacman -R --noconfirm kvmd-updater-thirdparty; ro; systemctl daemon-reload' >/dev/null
ok "nothing is left" "^$" "$(x 'ls -d /run/kvmd-updater /var/lib/kvmd-updater /usr/lib/kvmd-updater /usr/share/kvmd/extras/updater 2>/dev/null; systemctl list-units --all --no-legend "kvmd-updater*"')"
ok "PiKVM's web interface works" "^200" "$(x "curl -s -o /dev/null -w '%{http_code}' localhost:8080/")"

echo; echo "Passed: $passed, failed: $failed"
[ $failed -eq 0 ]
