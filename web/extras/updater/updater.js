// kvmd-updater-thirdparty: web updates for PiKVM
// SPDX-License-Identifier: GPL-3.0-or-later

"use strict";


const $ = (id) => document.getElementById(id);

const FAST = 2000;
const SLOW = 10000;
const RESTARTING = "This page will come back by itself. It usually takes a minute or two.";
const START_TIMEOUT = 60;  // Seconds for systemd to start a requested job
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const USUAL_HOURS = {"notify": 9, "install": 3};  // Messages are better in the morning, restarts at night

let g_state = null;
let g_requested = {"check": 0, "install": 0, "pushover": 0};  // By PiKVM's clock
let g_auth = true;
let g_dirty = false;  // The settings are changed but not saved
let g_timer = null;
let g_last_log = null;


// ===== Tools

class HttpError extends Error {
	constructor(status, msg) {
		super(msg);
		this.status = status;
	}
}

async function request(path, body=null) {
	let resp = await fetch(`./api/${path}`, {
		"method": (body === null ? "GET" : "POST"),
		"headers": (body === null ? {} : {"Content-Type": "application/json"}),
		"body": (body === null ? null : JSON.stringify(body)),
		"cache": "no-store",
		"signal": AbortSignal.timeout(40000),
	});
	let text = await resp.text();
	if (resp.ok) {
		return text;
	}
	let msg = `Error ${resp.status}`;
	try {
		msg = JSON.parse(text).result.error_msg || msg;
	} catch { /* Not from the add-on, for example a page from Nginx */ }
	throw new HttpError(resp.status, msg);
}

function make(tag, cls="", ...children) {
	let el = document.createElement(tag);
	el.className = cls;
	el.append(...children);
	return el;
}

function plural(count, word) {
	return `${count} ${word}${count === 1 ? "" : "s"}`;
}

function formatSize(size) {
	return (size >= 1e9 ? `${(size / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(size / 1e6))} MB`);
}

function formatTime(ts) {
	return new Date(ts * 1000).toLocaleString([], {"dateStyle": "medium", "timeStyle": "short"});
}

function getNext(settings) {
	// The next scheduled time, in seconds. Days are counted by PiKVM's calendar, see also get_slot() in jobs.py.
	const DAY = 24 * 3600;
	let today = Math.floor((g_state.now + g_state.utc_offsets[0][1]) / DAY);
	for (let day = today; day < today + 40; ++day) {
		let date = new Date(day * DAY * 1000);
		if (settings.every !== "day" && (date.getUTCDay() + 6) % 7 !== settings.weekday) {
			continue;
		}
		if (settings.every === "month" && date.getUTCDate() > 7) {
			continue;
		}
		let local = day * DAY + settings.hour * 3600;
		let ts = local - g_state.utc_offsets[0][1];
		for (let [since, offset] of g_state.utc_offsets.slice(1)) {
			// If this hour is repeated because the clocks go back, use the first one
			if (ts >= since && local - offset >= since) {
				ts = local - offset;
			}
		}
		if (ts > g_state.now) {
			return ts;
		}
	}
	return null;
}

function formatNext(ts) {
	let date = new Date(ts * 1000);
	let text = date.toLocaleString([], {
		"weekday": "short", "month": "short", "day": "numeric", "hour": "numeric", "minute": "2-digit",
	});
	let offset = g_state.utc_offsets.filter(([since, _]) => since <= ts).pop()[1];
	return text + (offset === -60 * date.getTimezoneOffset() ? "" : " in your time zone");
}

function getScheduleText(settings) {
	let day = {
		"day": "every day",
		"week": `every ${WEEKDAYS[settings.weekday]}`,
		"month": `on the first ${WEEKDAYS[settings.weekday]} of every month`,
	}[settings.every];
	return `${day} after ${String(settings.hour).padStart(2, "0")}:00`;
}

function setText(el, text) {
	// Don't touch the same text, so screen readers won't repeat it
	if (el.textContent !== text) {
		el.textContent = text;
	}
}


// ===== State

function isPending(job, started) {
	let requested = g_requested[job];
	return (requested > 0 && !(started >= requested) && g_state.now - requested < START_TIMEOUT);
}

function isChecking() {
	return (g_state.checking || isPending("check", g_state.check.ts));
}

function isInstalling() {
	return (
		["running", "rebooting"].includes(g_state.install.status)
		|| isPending("install", g_state.install.started)
	);
}

async function refresh() {
	clearTimeout(g_timer);
	let delay = SLOW;
	try {
		g_state = JSON.parse(await request("state")).result;
		render();
		if (isInstalling()) {
			await renderProgress();
		}
		if (isInstalling() || isChecking() || isPending("pushover", g_state.pushover.last.ts)) {
			delay = FAST;
		}
	} catch (ex) {
		if (g_state !== null && isInstalling()) {
			// Also covers 401 and 403: KVMD forgets the session after a restart
			if (ex.status === 401 || ex.status === 403) {
				window.location.href = "../../login";
				return;
			}
			setText($("title"), "PiKVM is restarting ...");
			setText($("subtitle"), RESTARTING);
			delay = FAST;
		} else if (ex.status === 401 || ex.status === 403) {
			window.location.href = "../../login";
			return;
		} else {
			setText($("title"), "Can't connect to the update service");
			setText($("subtitle"), `${ex.message}. Trying again ...`);
		}
	}
	clearTimeout(g_timer);
	g_timer = setTimeout(refresh, delay);
}


// ===== Rendering

function render() {
	let checking = isChecking();
	let installing = isInstalling();
	let check = g_state.check;
	let packages = (check.packages || []);

	if (installing) {
		if (g_state.install.status === "rebooting") {
			setText($("title"), "Installed. PiKVM is restarting ...");
			setText($("subtitle"), RESTARTING);
		} else {
			setText($("title"), "Installing updates ...");
			setText($("subtitle"), "Don't turn off PiKVM. You can close this page, the update will continue.");
		}
	} else {
		if (checking) {
			setText($("title"), "Checking for updates ...");
		} else if (!check.ts) {
			setText($("title"), (g_state.install.status === "installed" ? "Updates installed" : "Not checked yet"));
		} else if (!check.ok) {
			setText($("title"), "The check has failed");
		} else if (packages.length > 0) {
			setText($("title"), `${plural(packages.length, "update")} available`);
		} else {
			setText($("title"), "Your PiKVM is up to date");
		}
		let subtitle = "Automatic checks are off.";
		if (check.ts) {
			subtitle = `Last checked: ${formatTime(check.ts)}`;
		} else if (g_state.settings.mode !== "off") {
			subtitle = "PiKVM will check for updates within half an hour after starting.";
		}
		if (check.download_size) {
			subtitle += `. Download: ${formatSize(check.download_size)}`;
		}
		setText($("subtitle"), subtitle);
	}

	renderNotices(installing || checking);
	renderPackages(packages);
	renderLast();
	renderSettings();

	$("progress").hidden = !installing;
	$("updates").hidden = (installing || packages.length === 0);
	$("buttons").hidden = installing;
	$("install-button").hidden = (packages.length === 0);
	$("install-button").disabled = checking;
	$("check-button").disabled = checking;
	$("settings").hidden = installing;
	$("pushover").hidden = installing;
	renderPushover();
	setText($("version"), g_state.version);
}

function renderNotices(busy) {
	let notices = [];
	let add = function(cls, text, details="") {
		let el = make("div", `notice ${cls}`, text);
		if (details) {
			el.append(make("pre", "", details));
		}
		notices.push(el);
	};

	if (!busy) {
		let check = g_state.check;
		if (check.ts && !check.ok) {
			if (check.kind === "download") {
				add("error", "PiKVM can't download the list of updates. Check its network connection and clock.", check.error);
			} else if (check.kind === "resolve") {
				add(
					"warn",
					"The updates can't be installed together right now. Usually it's a temporary problem in the package"
					+ " repositories, so try again tomorrow. If it doesn't go away, run pikvm-update in the terminal.",
					check.error,
				);
			} else {
				add("error", "Something went wrong during the check.", check.error);
			}
		}
		if (check.ok && check.free_space < check.download_size * 2) {
			add("warn", `Only ${formatSize(check.free_space)} is free on PiKVM, the update may fail.`);
		}
		let auto = g_state.auto;
		if (auto.skipped) {
			if (!check.ok || check.packages.length > 0) {
				add("warn", `The last automatic installation was skipped (${formatTime(auto.ts)}): ${auto.reason}.`);
			}
		} else if (auto.waiting) {
			add("warn", `Automatic installation is waiting: ${auto.reason}.`);
		} else if (auto.reason) {
			add("warn", `Automatic installation: ${auto.reason}.`);
		}
		if (g_state.settings.saved === false) {
			add("warn", "The settings couldn't be saved permanently and will be lost after a restart.");
		}

		let texts = {
			"failed": ["error", "The last update has failed. See the log below. Restart PiKVM before trying again."],
			"interrupted": ["error", "The last update was interrupted, maybe by a power loss. Install the updates again."],
			"config-broken": [
				"error",
				"The updates are installed, but PiKVM's configuration has an error. Don't restart PiKVM until it's fixed:"
				+ " open the terminal, run kvmd -m, and correct the reported problem.",
			],
		};
		let text = texts[g_state.install.status];
		if (text) {
			add(...text);
		}
	}

	let box = $("notices");
	if (box.textContent !== notices.map((el) => el.textContent).join("")) {
		box.replaceChildren(...notices);
	}
}

function renderPackages(packages) {
	let fill = function(el, items) {
		el.replaceChildren(...items.map(function(item) {
			let version = make("td", "version", (item.old ? `${item.old} → ` : "new: "), make("b", "", item.new));
			return make("tr", "", make("td", "", item.name), version);
		}));
	};
	let own = packages.filter((item) => item.repo === "pikvm");
	let system = packages.filter((item) => item.repo !== "pikvm");
	fill($("pikvm-packages"), own);
	fill($("system-packages"), system);
	$("system").hidden = (system.length === 0);
	setText($("system-title"), `${plural(system.length, "system package")}`);
}

async function renderProgress() {
	let log = await request("log");
	let el = $("progress-log");
	let follow = (el.scrollHeight - el.scrollTop - el.clientHeight < 40);
	setText(el, log);
	if (follow) {
		el.scrollTop = el.scrollHeight;
	}

	let total = g_state.install.updates;
	let done = (log.match(/^(upgrading|installing|reinstalling|downgrading) \S+\.\.\.$/gm) || []).length;
	let bar = $("progress-bar");
	if (g_state.install.status === "rebooting") {
		bar.max = bar.value = 1;
		setText($("progress-text"), "Restarting");
	} else if (done > 0 && total > 0) {
		bar.max = total;
		bar.value = Math.min(done, total);
		setText($("progress-text"), (done < total ? `Installing ${done} of ${total}` : "Finishing"));
	} else {
		bar.removeAttribute("value");
		setText($("progress-text"), (/ downloading\.\.\.$/m.test(log) ? "Downloading" : "Preparing"));
	}
}

function renderLast() {
	let last = g_state.install;
	$("last").hidden = (isInstalling() || (!last.finished && last.status !== "interrupted"));
	if (!$("last").hidden) {
		let titles = {
			"installed": "Last update: installed",
			"up-to-date": "Last update: nothing to install",
			"config-broken": "Last update: installed with a configuration error",
			"interrupted": "Last update: interrupted",
			"failed": "Last update: failed",
		};
		let text = `${titles[last.status] || "Last update"}, ${formatTime(last.finished || last.started)}`;
		if (last.kvmd_old && last.kvmd_new && last.kvmd_old !== last.kvmd_new) {
			text += ` (KVMD ${last.kvmd_old} → ${last.kvmd_new})`;
		}
		setText($("last-title"), text);
	}
}

function renderSettings() {
	setText($("clock"), g_state.clock);
	if (!g_dirty) {
		document.querySelector(`input[name="mode"][value="${g_state.settings.mode}"]`).checked = true;
		$("every").value = g_state.settings.every;
		$("weekday").value = g_state.settings.weekday;
		$("hour").value = g_state.settings.hour;
	}
	let settings = getSettings();
	$("schedule").hidden = (settings.mode === "off");
	$("weekday-box").hidden = (settings.every === "day");
	for (let option of $("weekday").options) {
		setText(option, (settings.every === "month" ? "the first " : "") + WEEKDAYS[option.value]);
	}
	let next = getNext(settings);
	setText($("next"), (next && `Next ${settings.mode === "install" ? "installation" : "check"}: ${formatNext(next)}.`));
	$("auto-warning").hidden = (settings.mode !== "install");
	$("save-button").disabled = !g_dirty;
}

function renderPushover() {
	let enabled = g_state.pushover.enabled;
	let last = g_state.pushover.last;
	let sending = isPending("pushover", last.ts);

	let texts = {
		"off": "a message after each installation or failure. To hear about new updates too, turn on the scheduled check.",
		"notify": "a message when updates are available, and after each installation or failure.",
		"install": "a message after each installation or failure, and when something keeps updates from being installed.",
	};
	setText($("pushover-about"), `${enabled ? "On. You'll get" : "Get"} ${texts[g_state.settings.mode]}`);
	$("pushover-keys").hidden = enabled;
	$("pushover-save").hidden = enabled;
	$("pushover-test").hidden = !enabled;
	$("pushover-remove").hidden = !enabled;
	$("pushover-save").disabled = $("pushover-test").disabled = $("pushover-remove").disabled = sending;

	if (sending) {
		setText($("pushover-status"), "Sending ...");
	} else if (enabled && last.ts) {
		setText($("pushover-status"), (last.ok
			? `Last message sent: ${formatTime(last.ts)}`
			: `The last message wasn't sent: ${last.error}`
		));
	} else {
		setText($("pushover-status"), "");
	}
}

function getSettings() {
	return {
		"mode": document.querySelector("input[name=\"mode\"]:checked").value,
		"every": $("every").value,
		"weekday": Number($("weekday").value),
		"hour": Number($("hour").value),
	};
}


// ===== Actions

function confirmAction(title, text, ok, action) {
	setText($("confirm-title"), title);
	$("confirm-text").replaceChildren(...text.map((line) => make("p", "", line)));
	setText($("confirm-ok"), ok);
	$("confirm-login").hidden = !g_auth;
	$("confirm-error").hidden = true;
	$("passwd").value = "";

	$("confirm-form").onsubmit = async function(ev) {
		ev.preventDefault();
		$("confirm-ok").disabled = true;
		$("confirm-error").hidden = true;
		try {
			await action(g_auth ? {"user": $("user").value.trim(), "passwd": $("passwd").value} : {});
			$("confirm").close();
		} catch (ex) {
			$("confirm-error").textContent = ex.message;
			$("confirm-error").hidden = false;
			$("passwd").select();
		}
		$("confirm-ok").disabled = false;
	};

	$("confirm").showModal();
	if (g_auth) {
		$("passwd").focus();
	}
}

async function checkNow() {
	$("check-button").disabled = true;
	try {
		await request("check", {});
		g_requested.check = g_state.now;
	} catch (ex) {
		setText($("subtitle"), ex.message);
	}
	refresh();
}

function installNow() {
	let check = g_state.check;
	confirmAction(
		`Install ${plural(check.packages.length, "update")}?`,
		[
			"PiKVM will download and install them, then restart. Everyone will be disconnected, and the virtual drive will be ejected."
			+ " The server connected to PiKVM keeps running.",
			"There is no automatic rollback. If something goes wrong, you may need physical access to PiKVM to reflash it.",
		],
		"Install and restart",
		async function(login) {
			await request("install", login);
			g_requested.install = g_state.now;
			refresh();
		},
	);
}

async function saveSettings(ev) {
	ev.preventDefault();
	let settings = getSettings();
	let save = async function(login) {
		await request("settings", {...settings, ...login});
		// Saving takes a few seconds, show the new values right away
		g_state.settings = settings;
		g_dirty = false;
		renderSettings();
		renderPushover();
		setText($("save-status"), "Saved");
		setTimeout(() => setText($("save-status"), ""), 4000);
		clearTimeout(g_timer);
		g_timer = setTimeout(refresh, 5000);
	};
	if (settings.mode === "install") {
		confirmAction(
			"Turn on automatic installation?",
			[
				`PiKVM will install updates and restart by itself ${getScheduleText(settings)}, when no one is connected.`
				+ ` The next time is ${formatNext(getNext(settings))}.`,
				"This is experimental. It will pause after a failed update, but there is no automatic rollback,"
				+ " so don't use it if you can't reach PiKVM physically.",
			],
			"Turn on",
			save,
		);
	} else {
		try {
			await save({});
		} catch (ex) {
			setText($("save-status"), ex.message);
		}
	}
}

async function pushoverAction(path, body) {
	try {
		await request(path, body);
		g_requested.pushover = (path === "pushover-remove" ? 0 : g_state.now);
		$("pushover-user").value = $("pushover-token").value = "";
		// Give the job a moment to apply it
		clearTimeout(g_timer);
		g_timer = setTimeout(refresh, 1500);
		setText($("pushover-status"), (path === "pushover-remove" ? "Turning off ..." : "Sending ..."));
	} catch (ex) {
		setText($("pushover-status"), ex.message);
	}
}

async function toggleLastLog() {
	if ($("last").open && g_last_log !== g_state.install.started) {
		try {
			$("last-log").textContent = (await request("log")) || "The log is empty";
			g_last_log = g_state.install.started;
		} catch (ex) {
			$("last-log").textContent = ex.message;
		}
	}
}


// =====

async function main() {
	for (let hour = 0; hour < 24; ++hour) {
		$("hour").append(new Option(`${String(hour).padStart(2, "0")}:00`, hour));
	}
	WEEKDAYS.forEach((name, weekday) => $("weekday").append(new Option(name, weekday)));
	$("check-button").onclick = checkNow;
	$("install-button").onclick = installNow;
	$("confirm-cancel").onclick = () => $("confirm").close();
	$("last").ontoggle = toggleLastLog;
	$("settings").onsubmit = saveSettings;
	$("settings").onchange = function(ev) {
		if (ev.target.name === "mode") {
			// Suggest another hour, but only if the old one was just a suggestion too
			let other = USUAL_HOURS[ev.target.value === "install" ? "notify" : "install"];
			if (ev.target.value in USUAL_HOURS && Number($("hour").value) === other) {
				$("hour").value = USUAL_HOURS[ev.target.value];
			}
		}
		g_dirty = true;
		renderSettings();
	};
	$("pushover").onsubmit = function(ev) {
		ev.preventDefault();
		pushoverAction("pushover", {"user": $("pushover-user").value.trim(), "token": $("pushover-token").value.trim()});
	};
	$("pushover-test").onclick = () => pushoverAction("pushover-test", {});
	$("pushover-remove").onclick = () => pushoverAction("pushover-remove", {});

	refresh();
	try {
		let resp = await fetch("../../api/info?legacy=0&fields=auth");
		g_auth = (await resp.json()).result.auth.enabled;
	} catch { /* Then just ask for the password */ }
}

main();
