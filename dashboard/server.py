"""Web control dashboard for the field rig - the web server. Run it on the mini PC:

  sudo python3 dashboard/server.py              # then open http://revector-pc.local:8000
  sudo python3 dashboard/server.py --port 8080 --field ~/field

Normally it runs as the service fbs-dashboard (setup/dashboard_service.sh). It does no radio work itself:
it starts the tools as separate processes (dashboard/supervisor.py) and reads what they write.
The page is dashboard/web/; its data comes from dashboard/api/."""
import argparse
import glob
import json
import os
import shutil
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __name__ == "__main__":       # run as a file (python3 dashboard/server.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import core.common as C
import dashboard.api as W
import dashboard.state as S
from dashboard.classic_page import PAGE
from dashboard.recording import REC, rec_start, rec_stop
from dashboard.state import HERE
from dashboard.status import build_state
from dashboard.supervisor import Supervisor, kill_leftovers


WEB = os.path.join(HERE, "dashboard", "web")

STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                ".ico": "image/x-icon", ".json": "application/json"}



class Handler(BaseHTTPRequestHandler):
    sup = None                                           # set in main()

    def log_message(self, *a):                           # quiet
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._static("index.html")
        if u.path.startswith("/static/"):
            return self._static(u.path[len("/static/"):])
        if u.path in ("/classic", "/classic/"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/v2/live":
            return self._send(200, json.dumps(W.live(self.sup), default=str))
        if u.path.startswith("/api/v2/part/"):
            return self._send(200, json.dumps(W.part(self.sup, u.path[len("/api/v2/part/"):], parse_qs(u.query)),
                                              default=str))
        if u.path == "/api/v2/file":
            q = parse_qs(u.query)
            return self._serve_file(W.file_path((q.get("kind") or [""])[0], (q.get("name") or [""])[0]))
        if self.path.startswith("/api/state"):
            return self._send(200, json.dumps(build_state(self.sup)))
        if self.path.startswith("/api/pcap?"):
            return self._serve_pcap()
        if self.path.startswith("/api/record_zip?"):
            return self._serve_record_zip()
        if self.path.startswith("/api/df_bursts"):
            p = os.path.join(self.sup.field, "df_bursts.csv")
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, "{}")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", "attachment; filename=df_bursts.csv")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._send(404, "{}")

    def _static(self, rel):
        """The new page's own files from web/ (no CDN - the rig is offline in the field)."""
        p = os.path.abspath(os.path.join(WEB, rel))
        if not p.startswith(os.path.abspath(WEB) + os.sep) or not os.path.isfile(p):
            return self._send(404, "not found", "text/plain")
        with open(p, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES.get(os.path.splitext(p)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _serve_file(self, path):
        if not path:
            return self._send(404, "{}")
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError:
            return self._send(404, "{}")
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
            self.send_header("Content-Length", str(size))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                shutil.copyfileobj(fh, self.wfile, 65536)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _serve_record_zip(self):
        """Download a whole capture session as one zip (stats.csv, results.jsonl, session.json, its pcaps and raw IQ)."""
        import io
        import zipfile
        from urllib.parse import urlparse, parse_qs
        want = (parse_qs(urlparse(self.path).query).get("dir") or [""])[0]
        rdir = os.path.join(self.sup.field, "records")
        path = os.path.join(rdir, os.path.basename(want))
        if not want or not os.path.isdir(path) or os.path.dirname(os.path.abspath(path)) != os.path.abspath(rdir):
            return self._send(404, "{}")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(glob.glob(os.path.join(path, "*"))):
                if os.path.isfile(f):
                    z.write(f, os.path.join(os.path.basename(path), os.path.basename(f)))
        data = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="%s.zip"' % os.path.basename(path))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _serve_pcap(self):
        """Download one pcap file to the browser (click a file in the list -> saves on the Mac). The name is
        matched against the real listing so only files actually in ~/field/pcap can be fetched."""
        from urllib.parse import urlparse, parse_qs
        want = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
        pdir = os.path.join(self.sup.field, "pcap")
        path = os.path.join(pdir, os.path.basename(want))     # basename: no path traversal
        if not want or not os.path.isfile(path) or os.path.dirname(os.path.abspath(path)) != os.path.abspath(pdir):
            return self._send(404, "{}")
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError:
            return self._send(404, "{}")
        # Stream the file instead of buffering it: IQ-laden pcaps can be large, and a single big write that the
        # browser abandons was showing up as "Check Internet connection". Send Content-Length + Connection: close
        # so the browser knows exactly how many bytes to expect and when the transfer is complete.
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.tcpdump.pcap")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
            self.send_header("Content-Length", str(size))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                shutil.copyfileobj(fh, self.wfile, 65536)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass        # the browser closed the connection mid-download; nothing to do

    def do_POST(self):
        b = self._body()
        if self.path.startswith("/api/v2/"):
            try:
                out = W.post(self.sup, self.path[len("/api/v2/"):], b)
            except Exception as e:                           # noqa: BLE001 - say what went wrong on the page
                out = {"msg": "error: %s" % e}
            return self._send(200, json.dumps(out, default=str))
        if self.path == "/api/control":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            action, job = b.get("action"), b.get("job")
            if action == "auto":
                msg = self.sup.set_auto()
            elif action == "start":
                msg = self.sup.start(job, b.get("targets", ""), b.get("opts") or {})
            elif action == "stop":
                msg = self.sup.stop(job)
            elif action == "stop_all":
                self.sup.stop_all()
                msg = "stopped all tools"
            elif action == "clear":
                msg = self.sup.clear_log(job or None)
            else:
                msg = "unknown action"
            return self._send(200, json.dumps({"msg": msg}))
        if self.path == "/api/df_zero":
            return self._send(200, json.dumps({"msg": self.sup.df_zero(b.get("action") or "zero")}))
        if self.path == "/api/wifi_target":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            return self._send(200, json.dumps({"msg": self.sup.set_wifi_target(b)}))
        if self.path == "/api/target":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            msg = (self.sup.set_freq_target(b) if str(b.get("tech") or "").upper() in ("GSM", "NR", "UMTS")
                   else self.sup.set_manual_target(b))
            return self._send(200, json.dumps({"msg": msg}))
        if self.path == "/api/pcap_delete":
            pdir = os.path.join(self.sup.field, "pcap")
            path = os.path.join(pdir, os.path.basename(b.get("name", "")))
            ok = False
            if os.path.dirname(os.path.abspath(path)) == os.path.abspath(pdir) and os.path.isfile(path):
                try:
                    os.remove(path)
                    ok = True
                except OSError:
                    pass
            return self._send(200, json.dumps({"deleted": ok}))
        if self.path == "/api/pcap_clear":
            pdir = os.path.join(self.sup.field, "pcap")
            n = 0
            for p in glob.glob(os.path.join(pdir, "*.pcap*")):
                try:
                    os.remove(p)
                    n += 1
                except OSError:
                    pass
            return self._send(200, json.dumps({"deleted": n}))
        if self.path == "/api/record":
            if REC["on"]:
                msg = rec_stop()
            else:
                msg = rec_start(self.sup.field, b.get("label", ""))
            return self._send(200, json.dumps({"recording": REC["on"], "label": REC["label"], "msg": msg}))
        if self.path == "/api/record_delete":
            rdir = os.path.join(self.sup.field, "records")
            path = os.path.join(rdir, os.path.basename(b.get("name", "")))
            ok = False
            # don't delete the session that is still recording
            if (os.path.dirname(os.path.abspath(path)) == os.path.abspath(rdir) and os.path.isdir(path)
                    and os.path.abspath(path) != os.path.abspath(REC["dir"] or "")):
                try:
                    shutil.rmtree(path)
                    ok = True
                except OSError:
                    pass
            return self._send(200, json.dumps({"deleted": ok}))
        self._send(404, "{}")



def main():
    ap = argparse.ArgumentParser(description="Web control dashboard for the field rig.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--port", type=int, default=8000, help="port to serve on (default 8000)")
    ap.add_argument("--bind", default="0.0.0.0", help="address to bind (default all interfaces)")
    ap.add_argument("--field", default=None, help="the ~/field folder the tools write to")
    ap.add_argument("--spacing", type=float, default=0.18, help="antenna spacing for DF in metres (default 0.18)")
    args = ap.parse_args()
    field = os.path.expanduser(args.field) if args.field else C.field_dir()
    os.makedirs(field, exist_ok=True)
    S.FIELD_DIR = field
    sup = Supervisor(field, args.spacing)
    Handler.sup = sup
    for pid, cmd in kill_leftovers():
        C.warn("stopped a tool left running by an earlier dashboard: pid %d  %s" % (pid, cmd))

    def on_term(signum, frame):                          # pkill / systemctl stop: stop the tools too
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGHUP, on_term)
    W.MON.start()
    W.start_auto_thread(sup)
    try:
        srv = ThreadingHTTPServer((args.bind, args.port), Handler)
    except OSError as e:
        if e.errno == 98:
            sys.exit("the dashboard is ALREADY RUNNING (port %d is taken) - use that one, or stop it first:\n"
                     "  sudo fuser -k %d/tcp      then start this again" % (args.port, args.port))
        raise
    ips = []
    try:
        import subprocess
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
        ips = [ln.split()[3].split("/")[0] for ln in out.splitlines() if len(ln.split()) > 3 and ln.split()[1] != "lo"]
        ips.sort(key=lambda a: (not a.startswith("10.1.0."), a.startswith("169.254.")))
    except (OSError, subprocess.SubprocessError):
        pass
    C.info("field dashboard: open http://%s.local:%d on the Mac (same link every time) - or one of: %s"
           % (os.uname().nodename, args.port, "  ".join("http://%s:%d" % (a, args.port) for a in ips) or "-"))
    if ips and not any(a.startswith("10.1.0.") for a in ips):
        C.warn("this PC has no 10.1.0.x address - the Mac (10.1.0.50) cannot reach it. Fix:  sudo sh setup/fix_ip.sh")
    C.info("reading %s   -   Ctrl-C to stop (also stops any tools it started)" % field)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        C.info("stopping tools...")
        sup.stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
