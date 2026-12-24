#!/usr/bin/env python3
"""LinBPQ Pi control service for the LinBPQ dashboard's Control tab. Standard library only.

LAN only, and every request needs a node SYSOP login (a USER= line marked SYSOP in
/etc/bpq32.cfg), sent as HTTP Basic auth. Runs as root so it can restart LinBPQ, take a
backup, run bpq-update and reboot. Only the fixed actions below can be run; nothing from the
request reaches a shell.

  GET  /status            what can be run, the current job, recent jobs
  GET  /job?id=N          one job with its output
  POST /run   JSON {"action": "...", "call": "...", "calls": [...], "op": "..."}
"""
import base64, ipaddress, json, os, re, socket, subprocess, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

VERSION = "1.2"
PORT = int(os.environ.get("PORT", "8099"))
ALLOW = [ipaddress.ip_network(n) for n in os.environ.get(
    "ALLOW", "10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 127.0.0.0/8 ::1/128").split()]
BPQ_CFG = os.environ.get("BPQ_CFG", "/etc/bpq32.cfg")
BPQ_DIR = os.environ.get("BPQ_DIR", "/opt/oarc/bpq")
UNIT = os.environ.get("BPQ_UNIT", "linbpq")
BACKUP_CMD = os.environ.get("BACKUP_CMD", "/usr/local/sbin/bpq-backup.sh")
UPDATE_CMD = os.environ.get("UPDATE_CMD", "/usr/local/sbin/bpq-update")
SDCLONE_CMD = os.environ.get("SDCLONE_CMD", "/usr/local/sbin/bpq-sdclone")
LOG_FILE = os.environ.get("LOG_FILE", "/var/lib/pi-control/actions.log")
TELNET_HOST = os.environ.get("TELNET_HOST", "127.0.0.1")

CALL_RE = re.compile(r"^[A-Z0-9]{3,7}(-[0-9]{1,2})?$")
LOCK = threading.Lock()
JOBS = []                 # newest last, at most 50 kept in memory
FAILS = {}                # ip -> [count, until]


# ---------------------------------------------------------------- config

def read(path):
    try:
        with open(path, encoding="latin-1") as f:
            return f.read()
    except Exception:
        return ""


def bpq_config():
    """USER= lines, the telnet TCPPORT and the BBS application command from bpq32.cfg."""
    users, tcpport, bbs_cmd = [], None, "BBS"
    for raw in read(BPQ_CFG).splitlines():
        line = raw.split(";", 1)[0].strip()
        up = line.upper()
        if up.startswith("USER="):
            f = [x.strip() for x in line[5:].split(",")]
            if len(f) >= 3:
                users.append({"user": f[0], "pass": f[1], "call": f[2].upper(),
                              "appl": (f[3] if len(f) > 3 else "").upper(),
                              "sysop": "SYSOP" in [x.upper() for x in f[4:]]})
        elif up.startswith("TCPPORT=") and tcpport is None:
            try:
                tcpport = int(up[8:].split()[0])
            except (ValueError, IndexError):
                pass
        elif up.startswith("APPLICATION") and ",BBS" in up.replace(" ", ""):
            parts = [x.strip() for x in line.split(None, 1)[-1].split(",")]
            if len(parts) > 1 and parts[1].upper() == "BBS":
                bbs_cmd = "BBS"
    return users, tcpport, bbs_cmd


def bbs_sysops():
    """Calls with the BBS sysop flag (0x8) in linmail.cfg."""
    out = set()
    m = re.search(r"BBSUsers\s*:\s*\{(.*?)\};", read(os.path.join(BPQ_DIR, "linmail.cfg")), re.S)
    for call, val in re.findall(r'([A-Z0-9-]+)\s*=\s*"([^"]*)"', m.group(1) if m else ""):
        f = val.split("^")
        try:
            if int(f[8]) & 0x8:
                out.add(call.upper())
        except (IndexError, ValueError):
            pass
    return out


def check_login(user, pw):
    users, _, _ = bpq_config()
    return any(u["sysop"] and u["user"].upper() == user.upper() and u["pass"] == pw for u in users)


def telnet_identity():
    users, port, bbs_cmd = bpq_config()
    sysops = [u for u in users if u["sysop"]]
    good = bbs_sysops()
    best = [u for u in sysops if u["call"] in good or u["call"].split("-")[0] in good]
    who = (best or sysops or [None])[0]
    return who, port, bbs_cmd, bool(best)


# ---------------------------------------------------------------- jobs

def save_log(job):
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a") as f:
            f.write(json.dumps({k: job[k] for k in ("id", "action", "target", "who", "start", "end", "ok", "summary")}) + "\n")
    except Exception:
        pass


def current():
    with LOCK:
        return next((j for j in JOBS if j["running"]), None)


def start_job(action, target, who, fn):
    with LOCK:
        if any(j["running"] for j in JOBS):
            return None
        job = {"id": (JOBS[-1]["id"] + 1) if JOBS else int(time.time()), "action": action, "target": target,
               "who": who, "start": time.time(), "end": None, "running": True, "ok": None, "summary": "",
               "output": ""}
        JOBS.append(job)
        del JOBS[:-50]

    def runner():
        try:
            ok, summary = fn(job)
        except Exception as ex:
            ok, summary = False, "error: %s" % ex
        job.update(ok=bool(ok), summary=summary[:300], end=time.time(), running=False)
        save_log(job)
    threading.Thread(target=runner, daemon=True).start()
    return job


def run_cmd(job, cmd, timeout=600, env=None):
    job["output"] += "$ %s\n" % " ".join(cmd)
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             env=dict(os.environ, **(env or {})), stdin=subprocess.DEVNULL)
        t0 = time.time()
        for line in p.stdout:
            job["output"] += line
            if time.time() - t0 > timeout:
                p.kill()
                job["output"] += "(timed out)\n"
                return 124
        return p.wait(timeout=30)
    except FileNotFoundError:
        job["output"] += "not installed: %s\n" % cmd[0]
        return 127


def last_line(job):
    lines = [l for l in job["output"].splitlines() if l.strip() and not l.startswith("$ ")]
    return lines[-1] if lines else ""


def act_restart(job):
    rc = run_cmd(job, ["systemctl", "restart", UNIT], 120)
    time.sleep(5)
    st = subprocess.run(["systemctl", "is-active", UNIT], capture_output=True, text=True).stdout.strip()
    job["output"] += "%s is %s\n" % (UNIT, st)
    return rc == 0 and st == "active", "LinBPQ restarted, %s" % st if rc == 0 else "restart failed (%d), %s" % (rc, st)


def act_backup(job):
    rc = run_cmd(job, [BACKUP_CMD], 600)
    return rc == 0, last_line(job) or ("backup exit %d" % rc)


def act_update_check(job):
    run_cmd(job, ["apt-get", "update", "-qq"], 300)
    rc = run_cmd(job, [UPDATE_CMD, "--status"], 60)
    inst = re.search(r"Installed: (\S+)", job["output"])
    avail = re.search(r"Available: (\S+)", job["output"])
    if inst and avail:
        same = inst.group(1) == avail.group(1)
        return rc == 0, ("LinBPQ %s is up to date" % inst.group(1)) if same else (
            "update available: %s -> %s" % (inst.group(1), avail.group(1)))
    return rc == 0, last_line(job)


def act_update_install(job):
    rc = run_cmd(job, [UPDATE_CMD, "-y"], 1200, env={"DEBIAN_FRONTEND": "noninteractive"})
    return rc == 0, last_line(job) or ("bpq-update exit %d" % rc)


def act_reboot(job):
    rc = run_cmd(job, ["systemd-run", "--on-active=10", "--unit=pi-control-reboot-%d" % int(time.time()),
                       "/bin/systemctl", "reboot"], 30)
    return rc == 0, "rebooting in 10 seconds" if rc == 0 else "reboot not scheduled (%d)" % rc


def act_shutdown(job):
    """Clean power-off, used before the dashboard switches the mains off through Home Assistant."""
    rc = run_cmd(job, ["systemd-run", "--on-active=5", "--unit=pi-control-poweroff-%d" % int(time.time()),
                       "/bin/systemctl", "poweroff"], 30)
    return rc == 0, "shutting down in 5 seconds" if rc == 0 else "shutdown not scheduled (%d)" % rc


def sdclone_info():
    """Is the clone set up, is the reader plugged in, and how did the last clone go."""
    if not os.access(SDCLONE_CMD, os.X_OK):
        return {"installed": False, "setup": False, "present": False, "last": ""}
    conf = read("/etc/bpq-sdclone.conf")
    m = re.search(r"^TARGET_ID=(\S+)", conf, re.M)
    target = m.group(1).strip("'\"") if m else ""
    present = bool(target) and os.path.exists(target)
    if present:
        try:
            dev = os.path.basename(os.path.realpath(target))
            present = int(read("/sys/block/%s/size" % dev).strip() or 0) > 0
        except ValueError:
            present = False
    return {"installed": True, "setup": bool(target), "present": present,
            "last": read("/var/lib/bpq-sdclone/status").strip()[:200]}


def act_sdclone(job):
    if not os.access(SDCLONE_CMD, os.X_OK):
        job["output"] += "%s is not installed yet\n" % SDCLONE_CMD
        return False, "SD clone is not set up on the Pi yet"
    rc = run_cmd(job, [SDCLONE_CMD], 7200)
    return rc == 0, last_line(job) or ("sdclone exit %d" % rc)


# ---------------------------------------------------------------- BBS sysop commands over telnet

class Telnet:
    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=10)
        self.buf = ""

    def _recv(self, wait):
        self.s.settimeout(wait)
        try:
            d = self.s.recv(4096)
        except socket.timeout:
            return False
        if not d:
            raise ConnectionError("the node closed the connection")
        out, i = bytearray(), 0
        while i < len(d):                       # drop telnet option negotiation
            if d[i] == 255 and i + 1 < len(d):
                i += 3 if d[i + 1] in (251, 252, 253, 254) else 2
                continue
            out.append(d[i])
            i += 1
        self.buf += out.decode("latin-1")
        return True

    def expect(self, pattern, timeout=15):
        rx = re.compile(pattern, re.I | re.M)
        end = time.time() + timeout
        while True:
            m = rx.search(self.buf)
            if m:
                got, self.buf = self.buf[:m.end()], self.buf[m.end():]
                return got
            if time.time() > end:
                raise TimeoutError("no reply matching %r (got %r)" % (pattern, self.buf[-200:]))
            self._recv(0.5)

    def settle(self, quiet=1.0, limit=8):
        end = time.time() + limit
        while time.time() < end and self._recv(quiet):
            pass
        got, self.buf = self.buf, ""
        return got

    def send(self, text):
        self.s.sendall(text.encode("latin-1") + b"\r")

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


PROMPT = r"de [A-Z0-9-]+>\s*\Z"


def bbs_session(job, commands):
    """Log in to the node over telnet as a sysop, enter the BBS and run each command.
    Returns a list of (command, reply)."""
    who, port, bbs_cmd, flagged = telnet_identity()
    if not who:
        raise RuntimeError("no USER= line marked SYSOP in %s" % BPQ_CFG)
    if not port:
        raise RuntimeError("no TCPPORT= in %s (the Telnet port)" % BPQ_CFG)
    job["output"] += "telnet 127.0.0.1:%d as %s%s\n" % (port, who["user"], "" if flagged else
                                                         " (warning: %s has no BBS sysop flag)" % who["call"])
    t = Telnet(TELNET_HOST, port)
    out = []
    try:
        t.expect(r"(user|login|call\w*)\s*:?\s*\Z", 15)
        t.send(who["user"])
        t.expect(r"password\s*:?\s*\Z", 15)
        t.send(who["pass"])
        banner = t.settle(1.5, 8)
        if re.search(r"(invalid|incorrect|failed|bad) (user|pass|login)", banner, re.I):
            raise RuntimeError("telnet login refused")
        if not re.search(PROMPT, banner):
            t.send(bbs_cmd)
            banner = t.expect(PROMPT, 20)
        job["output"] += banner.strip()[-300:] + "\n"
        if re.search(r"enter your name", banner, re.I):
            raise RuntimeError("the BBS asked for a name: %s has no BBS user record" % who["call"])
        for c in commands:
            t.send(c)
            reply = t.expect(PROMPT, 30)
            reply = re.sub(PROMPT, "", reply).strip()
            job["output"] += "> %s\n%s\n" % (c, reply)
            out.append((c, reply))
            if "needs SYSOP status" in reply:
                raise RuntimeError("%s is not a BBS sysop (tick Sysop for %s in BBS Users)" % (who["call"], who["call"]))
        t.send("B")
        t.settle(0.5, 2)
    finally:
        t.close()
    return out


FWD_OPS = {"now": "NOW", "pause": "-EN", "resume": "+EN", "show": ""}


def act_fwd(calls, op):
    def fn(job):
        cmds = [("FWD %s %s" % (c, FWD_OPS[op])).strip() for c in calls]
        res = bbs_session(job, cmds)
        bad = [r for _, r in res if "not found" in r or "failed" in r.lower()]
        summ = []
        for c, r in res:
            r1 = r.splitlines()[-1] if r else "no reply"
            m = re.match(r"(\S+) Fwd Interval (\d+) .*?Fwd (Enabled|Disabled)", r1)
            if m:
                r1 = "%s forwarding %s (every %s s)" % (m.group(1), m.group(3).lower(), m.group(2))
            summ.append(r1)
        return not bad, "; ".join(summ)[:300]
    return fn


# ---------------------------------------------------------------- web

ACTIONS = {"restart": act_restart, "backup": act_backup, "update-check": act_update_check,
           "update-install": act_update_install, "reboot": act_reboot, "sdclone": act_sdclone,
           "shutdown": act_shutdown}


def status():
    who, port, _, flagged = telnet_identity()
    with LOCK:
        jobs = [{k: v for k, v in j.items() if k != "output"} for j in JOBS[-15:]]
        cur = next((dict(j) for j in JOBS if j["running"]), None)
    st = subprocess.run(["systemctl", "is-active", UNIT], capture_output=True, text=True).stdout.strip()
    return {"version": VERSION, "host": socket.gethostname(), "time": time.time(), "bpq": st,
            "job": cur, "jobs": jobs[::-1],
            "sdclone": sdclone_info(),
            "available": {"sdclone": os.access(SDCLONE_CMD, os.X_OK), "backup": os.access(BACKUP_CMD, os.X_OK),
                          "update": os.access(UPDATE_CMD, os.X_OK), "fwd": bool(who and port), "shutdown": True},
            "telnet_as": (who or {}).get("call"), "telnet_bbs_sysop": flagged}


class H(BaseHTTPRequestHandler):
    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def gate(self):
        ip = self.client_address[0].replace("::ffff:", "")
        try:
            if not any(ipaddress.ip_address(ip) in n for n in ALLOW):
                self.reply(403, {"error": "not on the LAN"})
                return None
        except ValueError:
            self.reply(403, {"error": "bad address"})
            return None
        f = FAILS.get(ip)
        if f and f[0] >= 5 and time.time() < f[1]:
            self.reply(429, {"error": "too many failed logins, wait a minute"})
            return None
        hdr = self.headers.get("Authorization", "")
        user = pw = ""
        if hdr.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(hdr[6:]).decode("latin-1").partition(":")
            except Exception:
                pass
        if not (user and check_login(user, pw)):
            f = FAILS.setdefault(ip, [0, 0])
            f[0], f[1] = f[0] + 1, time.time() + 60
            self.reply(401, {"error": "needs a node SYSOP login from bpq32.cfg"})
            return None
        FAILS.pop(ip, None)
        return user

    def do_GET(self):
        who = self.gate()
        if who is None:
            return
        if self.path.startswith("/status"):
            return self.reply(200, status())
        m = re.match(r"/job\?id=(\d+)", self.path)
        if m:
            with LOCK:
                j = next((dict(x) for x in JOBS if x["id"] == int(m.group(1))), None)
            return self.reply(200 if j else 404, j or {"error": "no such job"})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        who = self.gate()
        if who is None:
            return
        if self.path != "/run":
            return self.reply(404, {"error": "not found"})
        try:
            n = min(int(self.headers.get("Content-Length", 0) or 0), 10000)
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self.reply(400, {"error": "bad request"})
        action = str(req.get("action", ""))
        target = ""
        if action == "fwd":
            op = str(req.get("op", ""))
            calls = req.get("calls") or ([req.get("call")] if req.get("call") else [])
            calls = [str(c).upper().strip() for c in calls][:20]
            if op not in FWD_OPS or not calls or not all(CALL_RE.match(c) for c in calls):
                return self.reply(400, {"error": "fwd needs op now|pause|resume|show and partner calls"})
            fn, target = act_fwd(calls, op), "%s %s" % (op, ",".join(calls))
        elif action in ACTIONS:
            fn = ACTIONS[action]
        else:
            return self.reply(400, {"error": "unknown action"})
        job = start_job(action, target, who, fn)
        if job is None:
            return self.reply(409, {"error": "another action is still running", "job": current()["id"] if current() else None})
        self.reply(202, {"id": job["id"]})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("pi-control %s on port %d" % (VERSION, PORT), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
