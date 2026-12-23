# Imitates the parts of KVMD's API that the add-on uses. /tmp/kvmd-*.json change the answers.
import http.server, json, os, pathlib, socketserver, subprocess
SOCK = "/run/kvmd/kvmd.sock"
def conf(name, default):
    try: return json.loads(pathlib.Path(f"/tmp/kvmd-{name}.json").read_text())
    except OSError: return default
def extras():  # Like kvmd/apps/kvmd/info/extras.py
    found = {}
    for path in pathlib.Path("/usr/share/kvmd/extras").glob("*/manifest.yaml"):
        data = dict(line.split(": ", 1) for line in path.read_text().splitlines())
        data = {key: value.strip('"') for (key, value) in data.items()}
        enabled = (subprocess.run(["systemctl", "is-enabled", "-q", data["daemon"]]).returncode == 0)
        found[path.parent.name] = {**data, "place": int(data["place"]), "enabled": enabled, "started": enabled}
    return found
class H(http.server.BaseHTTPRequestHandler):
    def address_string(self): return "-"
    def log_message(self, *_): pass
    def do_GET(self):
        path = self.path.split("?")[0]
        auth = conf("auth", True)
        user = self.headers.get("X-KVMD-User", "")
        if auth and user: ok = (user, self.headers.get("X-KVMD-Passwd", "")) == ("admin", "secret")
        elif auth: ok = "auth_token=good" in self.headers.get("Cookie", "") or path in ("/streamer", "/msd")  # Local root
        else: ok = True
        if not ok: return self.send(403 if user else 401, {})
        self.send(200, {
            "/auth/check": {},
            "/info": {"auth": {"enabled": auth}, "node": {"host": "pikvm"}, "meta": {}, "extras": extras()},
            "/streamer": {"streamer": conf("streamer", None)},
            "/msd": {"drive": {"connected": conf("msd", False)}},
        }.get(path, {}))
    def send(self, code, result):
        body = json.dumps({"ok": code == 200, "result": result}).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer): daemon_threads = True
if os.path.exists(SOCK): os.unlink(SOCK)
with S(SOCK, H) as s:
    os.chmod(SOCK, 0o660); s.serve_forever()
