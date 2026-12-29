"""Manage one isolated SQLite UAT server. Run via the adjacent Bash scripts."""
import contextlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from http.server import ThreadingHTTPServer

from uat_backup import backup_db, validate_db

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
DB = ROOT / "data" / "skip_loading_uat.db"
LOGS = ROOT / "logs"
STATE = LOGS / "uat.json"
LOG = LOGS / "application.log"
PORT = 8501


@contextlib.contextmanager
def lock(name):
    """OS releases this lock even after an interrupted process."""
    with (LOGS / name).open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def running():
    try:
        with lock("server.lock"):
            return False
    except OSError as error:
        if error.errno not in (11, 13):
            raise
        return True


def settings():
    # No shell evaluation. First line is the VM address, then approved client IPs/networks.
    lines = (ROOT / "scripts" / "uat.conf").read_text(encoding="utf-8-sig").splitlines()
    values = [v.strip() for v in lines if v.strip() and not v.lstrip().startswith("#")]
    if not values:
        raise ValueError("Missing VM IPv4 address")
    host = ipaddress.IPv4Address(values[0])
    networks = [ipaddress.IPv4Network(v) for v in values[1:]]
    if host.is_unspecified or host.is_multicast or host.is_reserved:
        raise ValueError("Specify a single VM IPv4 address")
    if not networks or any(n.prefixlen == 0 for n in networks):
        raise ValueError("Provide approved VDI IPv4 addresses or restricted CIDRs")
    return str(host), networks


def prepare():
    for path in (APP, ROOT / "data", ROOT / "exports", ROOT / "backups", LOGS):
        if not path.is_dir() or path.resolve() != path:
            raise ValueError(f"Missing or redirected directory: {path}")
    if ROOT.is_relative_to("/gcs"):
        raise ValueError("SQLite requires a persistent local disk outside /gcs")
    for path in (DB.parent, ROOT / "exports", LOGS, DB):
        if not os.access(path, os.W_OK):
            raise ValueError(f"Missing or not writable: {path}")
    validate_db(DB)
    for name in ("app.py", "omnibase.py", "static/index.html", "static/app.js", "static/styles.css"):
        if not (APP / name).is_file():
            raise ValueError(f"Missing app/{name}")
    return settings()


def serve():
    with lock("server.lock"):
        host, networks = prepare()
        os.environ.pop("SKIP_LOADING_OMNIBASE_DATASET", None)
        os.environ.update(SKIP_LOADING_DB_PATH=str(DB), SKIP_LOADING_EXPORT_DIR=str(ROOT / "exports"))
        sys.path.insert(0, str(APP))
        import app

        token = secrets.token_hex(16)
        stop_file = LOGS / ("stop-" + token)

        class Handler(app.AppHandler):
            def parse_request(self):
                if not super().parse_request():
                    return False
                expected = f"{host}:{PORT}"
                client = ipaddress.IPv4Address(self.client_address[0])
                local_probe = (str(client) == host and self.command == "GET"
                               and self.path == "/api/summary"
                               and self.headers.get("X-UAT-Probe") == token)
                if not local_probe and not any(client in net for net in networks):
                    self.send_error(403)
                    return False
                if (self.headers.get("Host") != expected or
                        self.headers.get("Origin", "http://" + expected) != "http://" + expected or
                        self.headers.get("Sec-Fetch-Site") == "cross-site"):
                    self.send_error(403)
                    return False
                return True

            def log_message(self, fmt, *args):
                # Do not log query strings, names or form fields.
                print(self.log_date_time_string(), "HTTP", getattr(self, "command", "?"))

        class Server(ThreadingHTTPServer):
            daemon_threads = False
            allow_reuse_address = os.name != "nt"

            def verify_request(self, request, address):
                client = ipaddress.IPv4Address(address[0])
                return str(client) == host or any(client in net for net in networks)

            def get_request(self):
                conn, address = super().get_request()
                conn.settimeout(30)
                return conn, address

        # Reserve the exact interface before any schema initialization.
        with Server((host, PORT), Handler) as server:
            print("Pre-start backup:", backup_db(DB, ROOT / "backups"))
            app.init_db()
            info = dict(host=host, pid=os.getpid(), token=token)
            tmp = STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps(info), encoding="utf-8")
            tmp.replace(STATE)
            print(time.ctime(), "Started", host, PORT, "SQLite", DB)
            server.timeout = 0.25
            while not stop_file.exists():
                server.handle_request()
        stop_file.unlink(missing_ok=True)
        STATE.unlink(missing_ok=True)
        print(time.ctime(), "Stopped")


def health():
    info = json.loads(STATE.read_text(encoding="utf-8"))
    host = str(ipaddress.IPv4Address(info["host"]))
    with contextlib.closing(http.client.HTTPConnection(host, PORT, timeout=4)) as conn:
        conn.request("GET", "/api/summary", headers={"X-UAT-Probe": info["token"]})
        response = conn.getresponse()
        if response.status != 200 or "today" not in json.loads(response.read()):
            raise RuntimeError("Unexpected /api/summary response")
    print(f"RUNNING pid={info['pid']} http://{host}:{PORT}/ (summary OK)")


def start():
    if running():
        raise RuntimeError("Already running. Use status_uat.sh")
    prepare()
    STATE.unlink(missing_ok=True)
    with LOG.open("ab") as output:
        child = subprocess.Popen(
            [sys.executable, "-B", "-u", str(Path(__file__).resolve()), "_serve"],
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            cwd=APP, start_new_session=os.name != "nt",
        )
    for _ in range(450):
        if child.poll() is not None:
            raise RuntimeError(f"Startup failed. Check {LOG}")
        if STATE.exists() and running():
            health()
            return
        time.sleep(0.1)
    if not STATE.exists() and child.poll() is None:
        child.terminate()
        child.wait(timeout=10)
    raise RuntimeError(f"Startup timeout. Check status and {LOG} before retrying")


def stop():
    if not running():
        print("STOPPED")
        return
    token = json.loads(STATE.read_text(encoding="utf-8"))["token"]
    if len(token) != 32 or not all(c in "0123456789abcdef" for c in token):
        raise ValueError("Invalid state file")
    # A per-run marker cannot kill an unrelated process after PID reuse.
    (LOGS / ("stop-" + token)).touch()
    for _ in range(450):
        if not running():
            print("STOPPED")
            return
        time.sleep(0.1)
    raise RuntimeError("Still draining requests. No processes were killed")


def main(action):
    os.umask(0o077)
    os.environ["TZ"] = "Asia/Hong_Kong"
    if hasattr(time, "tzset"):
        time.tzset()
    if LOGS.is_symlink() or not LOGS.is_dir():
        raise ValueError("Expected a local logs/ directory")
    if action == "_serve":
        return serve()
    if action == "status":
        if not running():
            print("STOPPED")
            return 3
        health()
        return 0
    with lock("management.lock"):
        if action == "backup":
            print("Verified backup:", backup_db(DB, ROOT / "backups"))
        elif action == "restart":
            prepare()
            stop()
            start()
        elif action == "start":
            start()
        elif action == "stop":
            stop()
        else:
            raise ValueError("Unknown action")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except Exception as exc:
        sys.exit(f"UAT error: {exc}")
