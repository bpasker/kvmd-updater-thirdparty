#!/usr/bin/python3 -I
# Runs the scheduled job hour by hour with a fake clock, to test weeks, months and clock changes.
# It's started by run.sh in the container, but doesn't touch anything outside of a temporary directory.

import datetime
import importlib.util
import os
import random
import shutil
import sys
import tempfile
import time


spec = importlib.util.spec_from_file_location("jobs", os.path.join(os.path.dirname(os.path.abspath(__file__)), "../src/jobs.py"))
jobs = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(jobs)

HOUR = 3600
DAY = 24 * HOUR
failed = 0


def ok(name: str, expected: object, actual: object) -> None:
    global failed
    if expected == actual:
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}\n        expected: {expected}\n        actual:   {actual}")


def set_zone(zone: str) -> None:
    os.environ["TZ"] = zone
    time.tzset()


def at(*args: int) -> float:
    return datetime.datetime(*args).timestamp()


def fmt(ts: float) -> str:
    return time.strftime("%a %Y-%m-%d %H", time.localtime(ts))


class Clock:
    # Replaces the time module in jobs.py
    now = 0.0
    localtime = staticmethod(time.localtime)

    def time(self) -> float:
        return self.now

    def sleep(self, _: float) -> None:
        pass


class World:
    def __init__(self, start: float, **settings: object) -> None:
        self.dir = tempfile.mkdtemp()
        os.makedirs(f"{self.dir}/run")
        os.makedirs(f"{self.dir}/last")
        os.makedirs(f"{self.dir}/pst")
        for (name, value) in vars(jobs).copy().items():
            if isinstance(value, str):
                for (old, new) in ((ORIG["PST"], "pst"), (ORIG["RUN"], "run"), (ORIG["LAST"], "last")):
                    if ORIG.get(name, "").startswith(old):
                        setattr(jobs, name, f"{self.dir}/{new}" + ORIG[name][len(old):])
                        break
        self.clock = jobs.time = Clock()
        self.clock.now = start
        self.rand = random.Random(1)
        self.updates = (lambda now: 5)
        self.busy = (lambda now: "")
        self.powered = (lambda now: True)
        self.was_powered = True
        self.installs: list[float] = []
        self.checks: list[float] = []
        self.messages: list[tuple[float, str]] = []
        jobs.find_updates = self.find_updates
        jobs.take_lock = (lambda: os.open(os.devnull, os.O_RDONLY))  # The real one is released when the job exits
        jobs.get_busy_reason = (lambda: self.busy(self.clock.now))
        jobs.start = self.install
        jobs.notify = self.notify
        jobs.load_pushover = (lambda: {"user": "x"})
        jobs.run_with_pst = self.run_with_pst
        jobs.log = (lambda _: None)
        self.save(**settings)

    def save(self, **settings: object) -> None:
        jobs.save_settings({"every": "day", "weekday": 6, "hour": 3, **settings})

    def run_with_pst(self, *cmd: str) -> bool:
        assert cmd[0] == "install"
        shutil.copyfile(cmd[-2], cmd[-1])
        return True

    def find_updates(self) -> dict:
        self.checks.append(self.clock.now)
        count = self.updates(self.clock.now)
        return {
            "ok": (count is not None),
            "packages": [{"repo": "core", "name": str(n), "old": "1", "new": "2", "size": 1} for n in range(count or 0)],
            "download_size": 1,
            "free_space": 1000,
        }

    def notify(self, title: str, message: str, attempts: int=3) -> bool:
        self.messages.append((self.clock.now, title))
        return True

    def install(self, _: str) -> None:
        self.installs.append(self.clock.now)
        state = {"status": "installed", "automatic": True, "started": self.clock.now, "finished": self.clock.now + 60}
        jobs.write_json(f"{self.dir}/last/install.json", state)
        self.reboot()

    def reboot(self) -> None:
        shutil.rmtree(f"{self.dir}/run")
        os.makedirs(f"{self.dir}/run")

    def run(self, until: float) -> "World":
        hour = self.clock.now // HOUR * HOUR
        while hour < until:
            now = hour + self.rand.random() * 20 * 60  # See the timer
            hour += HOUR
            if now < self.clock.now:
                continue
            self.clock.now = now
            powered = self.powered(now)
            if powered:
                if not self.was_powered:
                    self.reboot()
                first = os.open(os.devnull, os.O_RDONLY)
                jobs.auto()
                os.closerange(first, first + 10)
            self.was_powered = powered
        self.clock.now = until
        return self


ORIG = {name: value for (name, value) in vars(jobs).items() if isinstance(value, str) and name.isupper()}


# =====
print("== Schedule")
zones = ["UTC", "America/Chicago", "Europe/London", "Asia/Kolkata", "Australia/Sydney", "Pacific/Kiritimati", "America/St_Johns"]

count = wrong = 0
for zone in zones:
    set_zone(zone)
    start = int(at(2026, 1, 1))
    hours = [(ts, time.localtime(ts)) for ts in range(start // 1800 * 1800, start + 430 * DAY, 1800)]
    for (every, weekday, hour) in [("day", 0, 3), ("day", 0, 23), ("week", 6, 0), ("week", 2, 14), ("month", 6, 3), ("month", 0, 23)]:
        settings = {"every": every, "weekday": weekday, "hour": hour}
        expected = None
        for (ts, tm) in hours:
            if (
                tm.tm_hour == hour and tm.tm_min == 0
                and (expected is None or ts - expected > HOUR)  # The first one if the hour is repeated
                and (every == "day" or tm.tm_wday == weekday)
                and (every != "month" or tm.tm_mday <= 7)
            ):
                expected = ts
            if expected is not None:
                count += 1
                wrong += (jobs.get_slot(settings, ts + 60) != expected)
ok(f"scheduled times in {len(zones)} time zones ({count} hours)", 0, wrong)

# Clocks go forward from 02:00 to 03:00 and back from 02:00 to 01:00
set_zone("America/Chicago")
for (name, month, day) in [("forward", 3, 8), ("back", 11, 1)]:
    for hour in (0, 1, 2, 3):
        noon = datetime.datetime(2026, month, day, 12)
        days = [noon + datetime.timedelta(days=diff) for diff in (-2, -1, 0, 1, 2)]
        world = World(days[0].timestamp(), mode="install", hour=hour).run(days[-1].timestamp())
        ok(f"one installation a day when clocks go {name}, after {hour:02}:00", [day.date() for day in days[1:]],
            [datetime.date.fromtimestamp(ts) for ts in world.installs])

world = World(at(2026, 1, 1, 12), mode="install").run(at(2027, 1, 1, 12))
ok("every day: 365 installations in a year, all after 03:00", (365, {3}),
    (len(world.installs), {time.localtime(ts).tm_hour for ts in world.installs}))
world = World(at(2026, 1, 1, 12), mode="install", every="week", weekday=6).run(at(2027, 1, 1, 12))
ok("every week: 52 installations, all on Sunday", (52, {"Sun 03"}),
    (len(world.installs), {time.strftime("%a %H", time.localtime(ts)) for ts in world.installs}))
ok("and no other messages", [], world.messages)
world = World(at(2026, 1, 1, 12), mode="install", every="month", weekday=5).run(at(2027, 1, 1, 12))
ok("every month: 12 installations, on the first Saturday", (12, {"Sat"}, True),
    (len(world.installs), {fmt(ts)[:3] for ts in world.installs}, all(time.localtime(ts).tm_mday <= 7 for ts in world.installs)))

# December 2026: the 6th, 13th, 20th and 27th are Sundays
world = World(at(2026, 12, 9, 12), mode="install", every="week")
world.busy = (lambda now: ("someone is connected" if now < at(2026, 12, 15) else ""))
world.run(at(2026, 12, 28))
ok("blocked on Sunday and Monday, installed on Tuesday, and then on Sunday again",
    ["Tue 2026-12-15 03", "Sun 2026-12-20 03", "Sun 2026-12-27 03"], [fmt(ts) for ts in world.installs])
ok("with one message about it", [("Sun 2026-12-13 06", "PiKVM updates are waiting")], [(fmt(ts), text) for (ts, text) in world.messages])
world = World(at(2026, 12, 9, 12), mode="install")
world.busy = (lambda now: "busy")
world.run(at(2026, 12, 10, 12))
auto = jobs.read_json(jobs.AUTO)
ok("the reason for skipping is kept after the time is over", ("busy", True, "Thu 2026-12-10 05"),
    (auto.get("reason"), auto.get("skipped"), fmt(auto.get("ts", 0))))
world.updates = (lambda now: 0)
world.run(at(2026, 12, 11, 12))
ok("and removed if there is nothing to install", {}, jobs.read_json(jobs.AUTO))
world = World(at(2026, 12, 9, 12), mode="install", every="week")
world.updates = (lambda now: (0 if now < at(2026, 12, 14) else 5))
world.powered = (lambda now: not at(2026, 12, 14, 12) < now < at(2026, 12, 14, 15))
world.run(at(2026, 12, 21))
ok("nothing to install on Sunday: waits for the next one, even after a restart", ["Sun 2026-12-20 03"], [fmt(ts) for ts in world.installs])
world = World(at(2026, 12, 9, 12), mode="install", every="week")
world.powered = (lambda now: not at(2026, 12, 12, 12) < now < at(2026, 12, 15, 12))
world.run(at(2026, 12, 21))
ok("turned off on Sunday: installed the next night", ["Wed 2026-12-16 03", "Sun 2026-12-20 03"], [fmt(ts) for ts in world.installs])
world = World(at(2026, 12, 9, 12), mode="install", every="week")
world.updates = (lambda now: (None if at(2026, 12, 13) < now < at(2026, 12, 13, 20) else 5))
world.run(at(2026, 12, 19))
ok("no network on Sunday: installed on Monday", ["Mon 2026-12-14 03"], [fmt(ts) for ts in world.installs])
world = World(at(2026, 12, 9, 3, 30), mode="install").run(at(2026, 12, 10, 12))
ok("a time before saving the settings doesn't count", ["Thu 2026-12-10 03"], [fmt(ts) for ts in world.installs])
world = World(at(2026, 12, 9, 12), mode="install", every="week", hour=23).run(at(2026, 12, 21))
ok("the time around midnight", ["Sun 2026-12-13 23", "Sun 2026-12-20 23"], [fmt(ts) for ts in world.installs])

world = World(at(2026, 1, 1, 12), mode="notify", hour=9).run(at(2027, 1, 1, 12))
ok("daily check: 365 and the first one, all after 09:00", (366, {9}),
    (len(world.checks), {time.localtime(ts).tm_hour for ts in world.checks[1:]}))
ok("one message about the same updates", ["Fri 2026-01-02 09"], [fmt(ts) for (ts, _) in world.messages])
world = World(at(2026, 12, 2, 12), mode="notify", every="week", weekday=4, hour=9)
world.powered = (lambda now: not at(2026, 12, 8, 12) < now < at(2026, 12, 8, 15))
world.updates = (lambda now: (0 if at(2026, 12, 18) < now < at(2026, 12, 19) else 5))
world.run(at(2026, 12, 31))
ok("weekly check: a message every Friday if there are updates, even after a restart",
    ["Fri 2026-12-04 09", "Fri 2026-12-11 09", "Fri 2026-12-25 09"], [fmt(ts) for (ts, _) in world.messages])
world = World(at(2026, 1, 1, 12), mode="notify", every="month", weekday=0, hour=9).run(at(2027, 1, 1, 12))
ok("monthly check: 12 messages", 12, len(world.messages))
world = World(at(2026, 1, 1, 12), mode="off").run(at(2026, 2, 1))
ok("nothing happens when it's off", ([], [], []), (world.checks, world.installs, world.messages))

for (name, data) in {
    "settings from 0.1.x": {"mode": "install", "hour": 4, "ts": 5},
    "default settings": None,
}.items():
    ok(name, {"mode": "install", "every": "day", "weekday": 6, "hour": 4, "ts": 5} if data else jobs.DEFAULT_SETTINGS,
        jobs.validate_settings(data or jobs.DEFAULT_SETTINGS))

sys.exit(1 if failed else 0)
