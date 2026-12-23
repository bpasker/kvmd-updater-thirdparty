# Imitates https://api.pushover.net. The messages go to /tmp/pushover.txt.
import http.server, json, ssl, urllib.parse
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        data = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        good = (self.path == "/1/messages.json" and data.get("token") == "a" * 30 and data.get("user") == "u" * 30)
        body = json.dumps({"status": 1} if good else {"status": 0, "errors": ["application token is invalid"]}).encode()
        if good:
            with open("/tmp/pushover.txt", "a") as file: file.write(f"{data['title']} | {data['message']}\n")
        self.send_response(200 if good else 400); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
server = http.server.ThreadingHTTPServer(("127.0.0.1", 443), H)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain("/usr/local/share/ca-certificates/pushover.crt", "/etc/pushover.key")
server.socket = context.wrap_socket(server.socket, server_side=True); server.serve_forever()
