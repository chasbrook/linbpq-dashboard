#!/usr/bin/env python3
"""LinBPQ Pi health for the LinBPQ dashboard. Read-only, LAN-only, standard library only.
GET /stats returns JSON. Nothing on the Pi is changed."""
import glob, ipaddress, json, os, re, shutil, subprocess, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = int(os.environ.get("PORT", "8098"))
ALLOW = [ipaddress.ip_network(n) for n in os.environ.get(
    "ALLOW", "10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 127.0.0.0/8 ::1/128").split()]
BACKUP_DIR = os.environ.get("BACKUP_DIR", "/mnt/usbbackup")
BACKUP_GLOB = os.environ.get("BACKUP_GLOB", "bpq-*.tgz")
UNITS = os.environ.get("BPQ_UNITS", "linbpq bpq linbpq32 bpq32").split()
_updates = {"count": None, "ts": 0}
_diag = {}


def run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode and r.stderr:
            _diag[cmd[0]] = r.stderr.strip()[:200]
        return r.stdout.strip()
    except Exception as ex:
        _diag[cmd[0]] = str(ex)[:200]
        return ""


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return ""


def temp_c():
    t = read("/sys/class/thermal/thermal_zone0/temp")
    return round(int(t) / 1000, 1) if t.isdigit() else None


def throttled():
    v = read("/sys/devices/platform/soc/soc:firmware/get_throttled")
    if v:
        try:
            return int(v, 16)
        except ValueError:
            pass
    m = re.search(r"0x([0-9a-fA-F]+)", run(["vcgencmd", "get_throttled"]))
    if m:
        return int(m.group(1), 16)
    for h in glob.glob("/sys/class/hwmon/hwmon*"):          # rpi_volt: under-voltage alarm only
        if read(h + "/name") == "rpi_volt":
            return 0x1 if read(h + "/in0_lcrit_alarm") == "1" else 0
    return None


def disk(path):
    try:
        u = shutil.disk_usage(path)
        return {"path": path, "used_pct": round(100 * u.used / u.total, 1), "free_gb": round(u.free / 1e9, 1)}
    except Exception:
        return None


def memory():
    mi = {}
    for line in read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        mi[k] = int(v.split()[0]) if v.split() else 0
    tot, avail = mi.get("MemTotal", 0), mi.get("MemAvailable", 0)
    return {"total_mb": tot // 1024, "used_pct": round(100 * (tot - avail) / tot, 1) if tot else None}


def backup():
    if not os.path.isdir(BACKUP_DIR):
        return {"configured": False}
    out = {"configured": True, "dir": BACKUP_DIR, "mounted": os.path.ismount(BACKUP_DIR)}
    files = sorted(glob.glob(os.path.join(BACKUP_DIR, BACKUP_GLOB)), key=lambda p: os.path.getmtime(p))
    if files:
        st = os.stat(files[-1])
        out.update(last=os.path.basename(files[-1]), last_ts=int(st.st_mtime), size_mb=round(st.st_size / 1e6, 1),
                   count=len(files))
    if out["mounted"]:
        out["disk"] = disk(BACKUP_DIR)
    return out


def bpq_service():
    for u in UNITS:
        o = run(["systemctl", "show", u + ".service", "-p", "LoadState,ActiveState,SubState,NRestarts,ActiveEnterTimestampMonotonic"])
        d = dict(l.split("=", 1) for l in o.splitlines() if "=" in l)
        if d.get("LoadState") == "loaded":
            since = None
            mono = d.get("ActiveEnterTimestampMonotonic", "0")
            if mono.isdigit() and int(mono) and d.get("ActiveState") == "active":
                since = int(time.time() - (time.monotonic() - int(mono) / 1e6))
            return {"unit": u, "active": d.get("ActiveState") == "active", "state": d.get("SubState", ""),
                    "since": since, "restarts": int(d.get("NRestarts", "0") or 0)}
    for p in glob.glob("/proc/[0-9]*"):                       # not a systemd service: look for the process
        if read(p + "/comm").lower().startswith("linbpq"):
            ticks = os.sysconf("SC_CLK_TCK")
            start = int(read(p + "/stat").rsplit(")", 1)[1].split()[19]) / ticks
            boot = time.time() - float(read("/proc/uptime").split()[0])
            m = re.search(r"/([^/]+)\.service\s*$", read(p + "/cgroup"), re.M)   # which unit started it
            return {"unit": m.group(1) if m else None, "active": True, "state": "running",
                    "since": int(boot + start), "restarts": None}
    return {"unit": None, "active": False, "state": "not found", "since": None, "restarts": None}


def clock_synced():
    v = run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if v in ("yes", "no"):
        return v == "yes"
    try:                                     # fallback: ask the kernel (read-only adjtimex, 5 = TIME_ERROR = unsynced)
        import ctypes
        buf = ctypes.create_string_buffer(512)
        return ctypes.CDLL(None).adjtimex(buf) != 5
    except Exception:
        return None


def updates_worker():
    while True:
        o = run(["apt-get", "-s", "-o", "Debug::NoLocking=1", "upgrade"], timeout=120)
        if o:
            _updates.update(count=sum(1 for l in o.splitlines() if l.startswith("Inst ")), ts=int(time.time()))
        time.sleep(6 * 3600)


def stats():
    la = read("/proc/loadavg").split()
    return {"host": os.uname().nodename, "time": int(time.time()),
            "uptime_s": int(float(read("/proc/uptime").split()[0] or 0)),
            "os": next((l.split("=", 1)[1].strip('"') for l in read("/etc/os-release").splitlines()
                        if l.startswith("PRETTY_NAME=")), ""),
            "temp_c": temp_c(), "throttled": throttled(), "root": disk("/"), "mem": memory(),
            "load": [float(x) for x in la[:3]] if la else None, "cpus": os.cpu_count(),
            "bpq": bpq_service(), "ntp_synced": clock_synced(), "backup": backup(),
            "updates": _updates["count"], "updates_ts": _updates["ts"], "diag": _diag}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            ok = any(ipaddress.ip_address(self.client_address[0].replace("::ffff:", "")) in n for n in ALLOW)
        except ValueError:
            ok = False
        if not ok:
            self.send_response(403); self.end_headers(); return
        if self.path.split("?")[0] not in ("/stats", "/"):
            self.send_response(404); self.end_headers(); return
        b = json.dumps(stats()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=updates_worker, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
