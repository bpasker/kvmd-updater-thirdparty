# Web updates for PiKVM

Check, install and schedule [PiKVM](https://pikvm.org) updates from the web interface instead of the terminal.

This is a third-party add-on. It isn't made or supported by the PiKVM team.

![The number of updates on PiKVM's main page](docs/main-page.jpg)

![The Updates page](docs/screenshot.jpg)

![Installing updates](docs/installing.jpg)

## What it does

- Shows the available updates, PiKVM's own packages first. The check changes nothing and keeps the filesystem read-only.
- Checks every day, week or month, and shows the number of updates on PiKVM's main page.
- Installs updates with one button and shows the progress. It runs PiKVM's own `pikvm-update`, then restarts PiKVM.
- Keeps going if you close the page or lose the connection, and keeps the log after the restart.
- Can also install updates by itself on the same schedule, if you turn it on. This is experimental.
- Can send [Pushover](https://pushover.net) notifications when updates are available, installed, or failed.

## Before you use it

**There is no rollback.** PiKVM can't return to the previous version if an update goes wrong. This is the same with
`pikvm-update` in the terminal. Only install updates when you can physically reach PiKVM to reflash it.

**What has been tested.** On a PiKVM V4 Plus: installing 68 real updates (KVMD 4.242 to 4.246, with a new kernel),
the restart after them, and Pushover. Failed updates, power loss, and automatic installation have been tested only
in a container that imitates PiKVM OS. Other PiKVM models haven't been tested.

## Install

1. Become root on PiKVM. The commands below don't work without it.

   - With SSH, connect as `root`.
   - In PiKVM's web terminal, run this and enter the root password. It's not the password of the web interface:

     ```bash
     su -
     ```

2. Download and install the add-on:

   ```bash
   cd /tmp
   curl -fLO https://github.com/bpasker/kvmd-updater-thirdparty/releases/download/v0.2.1/kvmd-updater-thirdparty-0.2.1-1-any.pkg.tar.xz
   rw
   pacman -U kvmd-updater-thirdparty-0.2.1-1-any.pkg.tar.xz
   ro
   ```

3. Open PiKVM's main page and click **Updates**.

`pikvm-update` doesn't update this add-on. To install a new version, do the same with the package from the
[latest release](https://github.com/bpasker/kvmd-updater-thirdparty/releases/latest). Your settings are kept.

You can also build the package yourself with `make package`. It needs Docker.

## Remove

Run this as root:

```bash
rw
pacman -R kvmd-updater-thirdparty
ro
```

The settings and Pushover keys remain in `/var/lib/kvmd/pst/data/kvmd-updater`. Click **Turn off** in the Pushover
section before removing the add-on to delete the keys.

## Schedule

By default, PiKVM checks for updates every day after 09:00 and doesn't install them. On the Updates page you can turn this off,
turn on automatic installation, or choose another time:

- **every day**;
- **every week**, on the selected day;
- **every month**, on the first Sunday, Monday, or another day.

The time is in PiKVM's time zone. The page shows the next check or installation in yours. To change PiKVM's time zone, run this as root:

```bash
rw
timedatectl set-timezone Europe/London
ro
```

If PiKVM is turned off at that time, it checks after it starts. It also checks after each restart, because the list of updates isn't kept.
With Pushover, the weekly and monthly checks send a message each time there are updates. The daily one sends it only about
the first updates, and then about new versions of PiKVM's own packages, because system packages change almost every day.

### Automatic installation

It's experimental and off by default. If you turn it on, PiKVM installs updates within three hours after the selected time, but only if:

- no one is watching the stream, and the virtual drive isn't connected to the server;
- the check has found no conflicts between packages, and there is enough free space;
- the previous update didn't fail. After a failure it's paused until you save the settings again.

If updates are still waiting when the three hours are over, PiKVM tries again the next night, even if the schedule is weekly or monthly.
You get a Pushover notification with the reason. It isn't repeated every day: only when there's a new version of PiKVM's own packages, or after a week.

If PiKVM is configured to keep the video stream always on, it always looks like someone is connected,
so updates won't be installed automatically.

## Security

- The page and its API are available only to users who are logged in to PiKVM.
- Installing updates and turning on automatic installation also need the password. KVMD checks it, the add-on doesn't store it.
- The web service runs as a separate user without any privileges or network access. It can only ask systemd to start
  a few fixed jobs, and can't pass commands to them.
- Pushover keys are readable only by root, and are never sent to the browser or written to logs.
  Notifications contain only the number of updates, KVMD's version, and the result or the reason for waiting.

## Files

| Path | What it is |
|---|---|
| `src/jobs.py` | Root jobs: check, install, schedule, notifications |
| `src/server.py` | Unprivileged web API |
| `web/`, `extras/` | The page, and how it's added to PiKVM |
| `systemd/`, `packaging/` | Services, user and directories |
| `tests/` | Tests in a container that imitates PiKVM OS. Run `make package test` |

## License

GPL-3.0-or-later, the same as PiKVM.
