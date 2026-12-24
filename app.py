# LinBPQ status dashboard - single file, Python standard library only.
# Reads pages and logs from the node; the Mail and Control tabs act on it only after a confirm page.
import os, re, json, time, html, ssl, sqlite3, smtplib, threading, traceback, zlib
import urllib.request, urllib.parse, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from html.parser import HTMLParser
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo


SETTINGS_FILE = os.environ.get("SETTINGS_FILE", "/config/settings.env")
SETTINGS_LOADED = []
SETTINGS_NOTES = []      # lines that were fixed up or skipped, shown on /debug
SETTINGS_LINES = {}      # key -> line number it was read from
SETTINGS_MTIME = [0.0]   # file time when read, to spot edits made after the start


def _settings_value(v):
    """Tidy one value: strip spaces, matching quotes and a trailing ' # comment'."""
    v = v.strip()
    if v[:1] in ("'", '"'):
        q = v[0]
        end = v.find(q, 1)
        if end > 0:
            return v[1:end]
        return v[1:]
    v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
    return v


def load_settings(path):
    """Your own values live in settings.env next to the compose on the NAS, so a new compose can be
    pasted unchanged. KEY=value per line (KEY: value as copied from the compose works too), # for
    comments. These override the compose's defaults. Forgiving: Windows line ends, quotes, spaces,
    'export ', trailing comments and a long token wrapped onto the next line are all handled."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        SETTINGS_MTIME[0] = os.path.getmtime(path)
    except OSError:
        return
    text = raw.decode("utf-8-sig", "replace").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    last = None
    for n, line in enumerate(text.split("\n"), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^(?:export\s+)?-?\s*([A-Za-z][A-Za-z0-9_]*)\s*[=:]\s?(.*)\Z", s)
        if m and (m.group(1).upper() == m.group(1)):
            k, v = m.group(1), _settings_value(m.group(2))
            if k in SETTINGS_LINES:
                SETTINGS_NOTES.append("%s is in the file more than once (lines %d and %d): the LAST one is used"
                                      % (k, SETTINGS_LINES[k], n))
            SETTINGS_LINES[k] = n
            os.environ[k] = v
            if k not in SETTINGS_LOADED:
                SETTINGS_LOADED.append(k)
            last = k
            continue
        if last and " " not in s and "=" not in s:
            # a long value (usually HA_TOKEN) that wrapped onto the next line
            os.environ[last] = os.environ.get(last, "") + _settings_value(s)
            SETTINGS_NOTES.append("line %d joined onto %s (it looked like a wrapped value)" % (n, last))
            continue
        SETTINGS_NOTES.append("line %d ignored: not KEY=value" % n)
    for k in ("HA_TOKEN", "WL_PASS", "NODE_PASS", "BBS_PASS"):
        v = os.environ.get(k, "")
        if k == "HA_TOKEN":
            v2 = re.sub(r"\s+", "", v)
            if v2.lower().startswith("bearer"):
                v2 = v2[6:]
            if v2 != v:
                os.environ[k] = v2
                SETTINGS_NOTES.append("HA_TOKEN: removed spaces/'Bearer' from it")
    u = os.environ.get("HA_URL", "").strip()
    mu = re.match(r"^(https?://[^/\s]+)(/.*)?\Z", u)
    if mu and mu.group(2) and mu.group(2) != "/":
        os.environ["HA_URL"] = mu.group(1)
        SETTINGS_NOTES.append("HA_URL: dropped the page path %s (only the address is needed)" % mu.group(2))


def settings_changed():
    try:
        return bool(SETTINGS_MTIME[0]) and os.path.getmtime(SETTINGS_FILE) > SETTINGS_MTIME[0] + 1
    except OSError:
        return False


def settings_report():
    """What /debug shows: which values arrived, with lengths (never the secrets themselves)."""
    out = []
    if not SETTINGS_LOADED:
        return "%s not found or empty: using only the values in the compose" % SETTINGS_FILE
    out.append("%s: %d values loaded" % (SETTINGS_FILE, len(SETTINGS_LOADED)))
    if settings_changed():
        out.append("  ! settings.env has been edited since the dashboard started: restart the project to use the new values")
    secret = re.compile(r"PASS|TOKEN|SECRET|KEY")
    for k in SETTINGS_LOADED:
        v = os.environ.get(k, "")
        if secret.search(k):
            out.append("  %-20s %s" % (k, ("set, %d characters" % len(v)) if v else "EMPTY"))
        else:
            out.append("  %-20s %s" % (k, v if v else "(blank)"))
        out[-1] += "   (line %d)" % SETTINGS_LINES.get(k, 0)
    tok = os.environ.get("HA_TOKEN", "")
    if tok and (len(tok) < 100 or tok.count(".") != 2):
        out.append("  ! HA_TOKEN doesn't look like a Home Assistant long-lived token (about 180 characters, two dots)")
    hu = os.environ.get("HA_URL", "").rstrip("/")
    bu = os.environ.get("BPQ_URL", "http://192.168.1.50:8008").rstrip("/")
    if hu and (hu == bu or hu.endswith(":8008")):
        out.append("  ! HA_URL points at the LinBPQ node, not Home Assistant (that is usually http://<HA address>:8123)")
    for x in SETTINGS_NOTES:
        out.append("  note: " + x)
    return "\n".join(out)


load_settings(SETTINGS_FILE)


def env(name, default=""):
    return os.environ.get(name, default).strip()


def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_bool(name, default=False):
    v = env(name, "true" if default else "false").lower()
    return v in ("1", "true", "yes", "on")


BPQ_URL = env("BPQ_URL", "http://192.168.1.50:8008").rstrip("/")
NODE_USER = env("NODE_USER")          # node sysop (USER= line in bpq32.cfg)
NODE_PASS = env("NODE_PASS")
BBS_USER = env("BBS_USER")            # your own BBS user
BBS_PASS = env("BBS_PASS")
PERSONAL_CALLS = [c.strip().upper() for c in env("PERSONAL_CALLS", "SYSOP").split(",") if c.strip()]
IP_PORT = env_int("IP_PORT", 1)
VHF_PORT = env_int("VHF_PORT", 5)
POLL_SECONDS = max(30, env_int("POLL_SECONDS", 120))
LOG_POLL_SECONDS = max(300, env_int("LOG_POLL_SECONDS", 900))
MAIL_POLL_SECONDS = max(60, env_int("MAIL_POLL_SECONDS", 600))
READ_TELNET_LOG = env_bool("READ_TELNET_LOG", False)   # only useful if users log in by telnet
FAIL_THRESHOLD = max(1, env_int("FAIL_THRESHOLD", 3))
FWD_STALE_HOURS = env_int("FWD_STALE_HOURS", 12)
ALERT_ON_LINKS = env_bool("ALERT_ON_LINKS", False)
NEIGHBOUR_WARN_MINUTES = env_int("NEIGHBOUR_WARN_MINUTES", 60)    # not heard this long = amber
NEIGHBOUR_DOWN_MINUTES = env_int("NEIGHBOUR_DOWN_MINUTES", 180)   # not heard this long = red
N8N_WEBHOOK_URL = env("N8N_WEBHOOK_URL")
DISPLAY_TZ = ZoneInfo(env("DISPLAY_TZ", "Europe/London"))
BPQ_TZ = ZoneInfo(env("BPQ_TZ", "Europe/London"))   # Pi local time, used in the Telnet log
MSG_LIMIT = env_int("MSG_LIMIT", 25)
LOG_BACKFILL_DAYS = max(2, env_int("LOG_BACKFILL_DAYS", 14))   # days of logs read on first start
HIDE_HELD_NOTICES = env_bool("HIDE_HELD_NOTICES", True)   # SYSTEM "Message N Held" notices
EMAIL_FORWARD = env_bool("EMAIL_FORWARD", False)
SMTP_HOST = env("SMTP_HOST")
SMTP_PORT = env_int("SMTP_PORT", 587)
SMTP_SECURITY = env("SMTP_SECURITY", "starttls").lower()   # starttls | ssl | none
SMTP_USER = env("SMTP_USER")
SMTP_PASS = env("SMTP_PASS")
SMTP_FROM = env("SMTP_FROM", SMTP_USER)
EMAIL_TO = env("EMAIL_TO")
WEB_PORT = env_int("WEB_PORT", 8080)
DB_PATH = env("DB_PATH", "/data/dashboard.db")
NODE_NAME = env("NODE_NAME", "N0CALL")

LOCK = threading.RLock()
STATE = {"started": time.time(), "info": {}, "ports": [], "links": [], "users": [], "routes": [],
         "msgs": [], "fwdq": {}, "fwdcfg": {}, "errors": {}, "last_poll": 0, "last_log_poll": 0,
         "logs_ok": None, "mail_auth": "", "raw": {}, "alerts": {}}


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- database

def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def db_init():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    _db_tables()
    with db() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(fwd)")}
        for col in ("last_out_ok", "last_out_bad", "last_xfer"):
            if col not in cols:
                c.execute("ALTER TABLE fwd ADD COLUMN %s REAL" % col)
        if c.execute("SELECT v FROM kv WHERE k='events_v4'").fetchone() is None:
            # drop alerts raised by older, wrong rules ("refused" forwarding, idle "link" drops)
            c.execute("DELETE FROM events WHERE state='refused' OR name LIKE 'link:%'")
            c.execute("DELETE FROM alerts WHERE name LIKE 'link:%'")
            c.execute("INSERT INTO kv VALUES('events_v4', ?)", (str(time.time()),))
        if c.execute("SELECT v FROM kv WHERE k='fwd_v3'").fetchone() is None:
            # earlier versions counted any reply as a good session: rebuild from the logs
            c.execute("DELETE FROM fwd")
            c.execute("DELETE FROM kv WHERE k IN ('logs_backfilled', 'logs_last_day')")
            c.execute("DELETE FROM alerts WHERE name LIKE 'forward:%'")
            c.execute("INSERT INTO kv VALUES('fwd_v3', ?)", (str(time.time()),))


def _db_tables():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS heard(call TEXT, port INTEGER, last_heard REAL, packets INTEGER,
            PRIMARY KEY(call, port));
        CREATE TABLE IF NOT EXISTS linkseen(call TEXT, port INTEGER, first_seen REAL, last_active REAL,
            PRIMARY KEY(call, port));
        CREATE TABLE IF NOT EXISTS accesses(call TEXT, ts REAL, via TEXT, PRIMARY KEY(call, ts, via));
        CREATE TABLE IF NOT EXISTS fwd(partner TEXT PRIMARY KEY, last_ok REAL, last_attempt REAL,
            last_incoming REAL);
        CREATE TABLE IF NOT EXISTS alerts(name TEXT PRIMARY KEY, state TEXT, since REAL, pending TEXT,
            count INTEGER);
        CREATE TABLE IF NOT EXISTS events(ts REAL, name TEXT, state TEXT, detail TEXT);
        CREATE TABLE IF NOT EXISTS notified(msgid TEXT PRIMARY KEY, ts REAL);
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS polls(ts REAL PRIMARY KEY, node INTEGER, bbs INTEGER, fwd INTEGER);
        """)


def kv_get(k, default=None):
    with db() as c:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(k, v):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES(?, ?)", (k, str(v)))


# ---------------------------------------------------------------- helpers

def base_call(call):
    return (call or "").upper().split("-")[0].strip()


def own_call(call):
    """True for this node's own call (node or BBS), which LinBPQ lists in its forwarding config."""
    own = {base_call(NODE_NAME), base_call(STATE.get("info", {}).get("NodeCall")),
           base_call(env("BBS_CALL", NODE_NAME))}
    return base_call(call) in own - {""}


def loads_loose(text):
    """LinBPQ builds JSON by hand; repair the usual faults before giving up."""
    t = (text or "").strip()
    try:
        return json.loads(t, strict=False)
    except Exception:
        pass
    t2 = re.sub(r'\\(?![\\"/bfnrtu])', r'\\\\', t)
    t2 = re.sub(r',\s*([\]}])', r'\1', t2)
    t2 = re.sub(r'^\{\s*"(\w+)"\s*\]\s*\}\Z', r'{"\1":[]}', t2)
    try:
        return json.loads(t2, strict=False)
    except Exception:
        return None


def redact(text):
    text = re.sub(r"(Password\s*=).*", r"\1 [hidden]", text or "", flags=re.I)
    text = re.sub(r"(access_token\"\s*:\s*\")[^\"]+", r"\1[hidden]", text)
    return text


def fmt_ts(ts):
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts, DISPLAY_TZ).strftime("%a %d %b %Y %H:%M")


def ago(ts):
    if not ts:
        return ""
    s = int(time.time() - ts)
    if s < 0:
        return "just now"
    if s < 90:
        return "%ds ago" % s
    if s < 5400:
        return "%dm ago" % (s // 60)
    if s < 172800:
        return "%dh ago" % (s // 3600)
    return "%dd ago" % (s // 86400)


class TableParser(HTMLParser):
    """Collects every <table> as a list of rows of cell text."""

    def __init__(self):
        super().__init__()
        self.tables, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            if self.cell is not None:      # LinBPQ sometimes omits </td>
                self.row.append(" ".join("".join(self.cell).split()))
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None and self.tables:
            if self.row:
                self.tables[-1].append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def html_tables(text):
    p = TableParser()
    try:
        p.feed(text or "")
    except Exception:
        pass
    return p.tables


# ---------------------------------------------------------------- LinBPQ client

class BPQ:
    def __init__(self):
        self.cookie = None          # node SYSOP session (BPQSessionCookie)
        self.token = None           # mail API token
        self.token_exp = 0
        self.token_call = ""
        self.token_sysop = False

    def request(self, path, data=None, headers=None, timeout=20, deflate=False):
        headers = dict(headers or {})
        if deflate:
            # LinBPQ's /Mail and /WebMail pages come back as zero bytes unless the client accepts
            # deflate (seen on 6.0.24.71), so ask for deflate there and unpack it here
            headers["Accept-Encoding"] = "deflate"
        req = urllib.request.Request(BPQ_URL + path, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                if "deflate" in (r.headers.get("Content-Encoding") or "").lower():
                    try:
                        body = zlib.decompress(body)
                    except zlib.error:
                        body = zlib.decompress(body, -15)
                return r.status, body.decode("latin-1"), r.headers
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("latin-1")
            except Exception:
                body = ""
            return e.code, body, e.headers

    def raw(self, key, text):
        with LOCK:
            STATE["raw"][key] = redact(text)[:30000]

    def api(self, path, key):
        status, body, _ = self.request(path)
        self.raw(key, "HTTP %s %s\n\n%s" % (status, path, body))
        if status != 200:
            raise RuntimeError("HTTP %s from %s" % (status, path))
        data = loads_loose(body)
        if data is None:
            raise RuntimeError("could not parse JSON from %s" % path)
        return data

    # --- node SYSOP sign-in, needed to read logs (unless the NAS is in LOCALNET)
    def node_login(self):
        if not (NODE_USER and NODE_PASS):
            return False
        q = urllib.parse.quote
        body = ("user=%s&password=%s" % (q(NODE_USER, safe=""), q(NODE_PASS, safe=""))).encode()
        status, text, headers = self.request("/Node/Signon?Node", data=body,
                                             headers={"Content-Type": "application/x-www-form-urlencoded"})
        cookies = headers.get_all("Set-Cookie") or [] if headers else []
        for c in cookies:
            m = re.search(r"BPQSessionCookie=([^;,\s]+)", c)
            if m:
                self.cookie = m.group(1)
                log("node sign-in OK as", NODE_USER)
                return True
        log("node sign-in failed for", NODE_USER, "(HTTP %s)" % status)
        return False

    def show_log(self, kind, day):
        path = "/Node/ShowLog.html?date=%s&%s=%s+Log" % (day.strftime("%Y-%m-%d"), kind, kind)
        for attempt in (1, 2):
            hdrs = {"Cookie": "BPQSessionCookie=%s" % self.cookie} if self.cookie else {}
            status, text, _ = self.request(path, headers=hdrs, timeout=40)
            if "Not authorized" in text or status != 200:
                if attempt == 1 and self.node_login():
                    continue
                raise RuntimeError("log page not authorised (check NODE_USER / NODE_PASS)")
            m = re.search(r"<textarea[^>]*>(.*?)</textarea>", text, re.S | re.I)
            body = m.group(1) if m else ""
            if body.startswith("Log ") and "not found" in body[:300]:
                body = ""
            self.raw("log_%s_%s (last 20 KB only)" % (kind, day.strftime("%Y%m%d")), body[-20000:])
            return body
        return ""

    # --- mail API
    def mail_login(self):
        creds = []
        if BBS_USER and BBS_PASS:
            creds.append((BBS_USER, BBS_PASS))
        if NODE_USER and NODE_PASS:
            creds.append((NODE_USER, NODE_PASS))
        best = None
        for user, pw in creds:
            # LinBPQ reads ?user&password raw, so these must not contain & ? or spaces
            status, body, _ = self.request("/api/v1/mail/login?%s&%s" % (user, pw))
            data = loads_loose(body) if status == 200 else None
            if not data or "access_token" not in data:
                log("mail API login failed for", user, "(HTTP %s)" % status)
                continue
            tok = data["access_token"]
            st, _, _ = self.request("/api/v1/mail/FwdQLen?" + tok, headers={"Authorization": "Bearer " + tok})
            sysop = st == 200
            if best is None or (sysop and not best[2]):
                best = (tok, user, sysop)
            if sysop:
                break
        if best:
            self.token, self.token_call, self.token_sysop = best
            self.token_exp = time.time() + 6600     # LinBPQ tokens last 2 hours
            log("mail API login OK as", self.token_call, "sysop" if self.token_sysop else "user")
            return True
        self.token = None
        return False

    def mail(self, ep, key):
        if (not self.token or time.time() > self.token_exp) and (BBS_USER or NODE_USER):
            self.mail_login()
        for attempt in (1, 2):
            path = "/api/v1/mail/" + ep
            hdrs = {}
            if self.token:
                path += "?" + self.token
                hdrs["Authorization"] = "Bearer " + self.token
            status, body, _ = self.request(path, headers=hdrs)
            self.raw(key, "HTTP %s /api/v1/mail/%s\n\n%s" % (status, ep, body))
            if status == 403 and attempt == 1 and self.mail_login():
                continue
            if status != 200:
                raise RuntimeError("HTTP %s from mail API %s" % (status, ep))
            data = loads_loose(body)
            if data is None:
                raise RuntimeError("could not parse JSON from mail API %s" % ep)
            return data


CLIENT = BPQ()


# ---------------------------------------------------------------- alerts / n8n

def post_webhook(payload):
    if not N8N_WEBHOOK_URL:
        return "no N8N_WEBHOOK_URL set"
    req = urllib.request.Request(N8N_WEBHOOK_URL, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return "HTTP %s" % r.status
    except Exception as e:
        return "failed: %s" % e


def observe(name, value, detail="", good=("up", "ok")):
    """Debounced state machine: a change must be seen FAIL_THRESHOLD polls in a row
    (recoveries only need one) before it counts and n8n is told."""
    now = time.time()
    with db() as c:
        r = c.execute("SELECT * FROM alerts WHERE name=?", (name,)).fetchone()
        if r is None:
            c.execute("INSERT INTO alerts VALUES(?,?,?,?,?)", (name, value, now, None, 0))
            return
        if value == r["state"]:
            c.execute("UPDATE alerts SET pending=NULL, count=0 WHERE name=?", (name,))
            return
        count = (r["count"] or 0) + 1 if r["pending"] == value else 1
        needed = 1 if value in good else FAIL_THRESHOLD
        if count < needed:
            c.execute("UPDATE alerts SET pending=?, count=? WHERE name=?", (value, count, name))
            return
        c.execute("UPDATE alerts SET state=?, since=?, pending=NULL, count=0 WHERE name=?",
                  (value, now, name))
        c.execute("INSERT INTO events VALUES(?,?,?,?)", (now, name, value, detail))
        previous = r["state"]
    payload = {"node": NODE_NAME, "check": name, "state": value, "previous": previous,
               "detail": detail, "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "dashboard": "LinBPQ dashboard"}
    res = post_webhook(payload)
    log("ALERT", name, previous, "->", value, detail, "| n8n:", res)


# ---------------------------------------------------------------- polling

def set_err(key, err):
    with LOCK:
        if err:
            STATE["errors"][key] = str(err)
        else:
            STATE["errors"].pop(key, None)


_DUE = {}


def due(key, seconds):
    """True when a slow-changing item is due for a refresh (keeps load on the Pi down)."""
    now = time.time()
    if now >= _DUE.get(key, 0):
        _DUE[key] = now + seconds
        return True
    return False


def poll_node():
    # Each LinBPQ page is a separate TCP connection (and a line in the Telnet log),
    # so only the essentials are fetched every poll; the rest on slower timers.
    now = time.time()
    node_ok = False
    try:
        info = CLIENT.api("/api/info", "api_info").get("info", {})
        with LOCK:
            STATE["info"] = info
        node_ok = True
        set_err("node", None)
    except Exception as e:
        set_err("node", e)
    observe("node", "up" if node_ok else "down", "" if node_ok else STATE["errors"].get("node", ""))
    if not node_ok:
        _DUE.clear()      # refresh everything as soon as it comes back
        return

    if due("stats", 900) or not STATE.get("node_started"):
        try:
            status, text, _ = CLIENT.request("/Node/Stats.html")
            CLIENT.raw("stats_html", text[:5000])
            m = re.search(r"Uptime[^<]*</td>\s*<td[^>]*>\s*(\d+):(\d+):(\d+)", text)
            if m:
                d, h, mi = (int(x) for x in m.groups())
                with LOCK:
                    STATE["node_started"] = now - (d * 86400 + h * 3600 + mi * 60)
        except Exception:
            pass

    items = [("links", "/api/links"), ("users", "/api/users")]
    if due("ports", 1800):
        items.insert(0, ("ports", "/api/ports"))
    for key, path in items:
        try:
            data = CLIENT.api(path, "api_" + key)
            with LOCK:
                STATE[key] = data.get(key, []) if isinstance(data, dict) else []
            set_err(key, None)
        except Exception as e:
            set_err(key, e)

    with db() as c:
        ports = [IP_PORT] if due("mheard_ip", POLL_SECONDS * 2 - 5) else []
        if due("mheard_vhf", 600):
            ports.append(VHF_PORT)
        for port in ports:
            try:
                data = CLIENT.api("/api/mheard/%d" % port, "api_mheard_%d" % port)
                for h in data.get("mheard", []):
                    try:
                        y, mo, d = [int(x) for x in h["lastHeard"].split(" ")[0].split("-")]
                        hh, mm, ss = [int(x) for x in h["lastHeard"].split(" ")[1].split(":")]
                        ts = datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc).timestamp()
                    except Exception:
                        continue
                    c.execute("""INSERT INTO heard VALUES(?,?,?,?) ON CONFLICT(call, port) DO UPDATE SET
                                 last_heard=max(last_heard, excluded.last_heard), packets=excluded.packets""",
                              (h.get("callSign", "?").strip(), port, ts, int(h.get("packets", 0) or 0)))
                set_err("mheard%d" % port, None)
            except Exception as e:
                set_err("mheard%d" % port, e)

        for l in STATE["links"]:
            if l.get("state") == "Active":
                try:
                    port = int(l.get("port", 0))
                except ValueError:
                    port = 0
                c.execute("""INSERT INTO linkseen VALUES(?,?,?,?) ON CONFLICT(call, port) DO UPDATE SET
                             last_active=excluded.last_active""", (l.get("farCall", "?"), port, now, now))

    # Routes page has no JSON equivalent: parsed from HTML. Link up/down itself comes from /api/links.
    if due("routes", 600):
        try:
            status, text, _ = CLIENT.request("/Node/Routes.html")
            CLIENT.raw("routes_html", text)
            rows = []
            for t in html_tables(text):
                if t and any("Last Heard" in c for c in t[0]):
                    head = t[0]
                    for r in t[1:]:
                        d = dict(zip(head, r))
                        d["Call"] = (d.get("Call") or "").rstrip("! ")     # "!" = locked route
                        rows.append(d)
            with LOCK:
                STATE["routes"] = rows
            set_err("routes", None)
        except Exception as e:
            set_err("routes", e)

    if ALERT_ON_LINKS:
        for call, (lvl, _ts, _lk) in neighbour_states().items():
            observe("neighbour:" + call, "down" if lvl == "bad" else "up")


def neighbour_states():
    """Neighbour health. AX.25 links drop when idle, so a missing link alone isn't a fault:
    health comes from the route existing plus how recently it was heard (MHeard); the link
    state is information only. Returns {call: (ok|warn|bad, last_heard, linked)}."""
    out = {}
    active = {(l.get("farCall") or "").upper() for l in STATE["links"] if l.get("state") == "Active"}
    with db() as c:
        for r in STATE["routes"]:
            call = (r.get("Call") or "").upper()
            if not call:
                continue
            row = c.execute("SELECT max(last_heard) AS t FROM heard WHERE upper(call)=?", (call,)).fetchone()
            ts = row["t"] if row else None
            linked = call in active or (r.get("Port") or "").strip().startswith(">")   # ">" = link up
            age = (time.time() - ts) / 60 if ts else None
            if linked or (age is not None and age < NEIGHBOUR_WARN_MINUTES):
                lvl = "ok"
            elif age is not None and age < NEIGHBOUR_DOWN_MINUTES:
                lvl = "warn"
            else:
                lvl = "bad"
            out[call] = (lvl, ts, linked)
    return out


def poll_mail():
    ok = False
    # With a sysop login the small FwdQLen call is the BBS heartbeat every poll and the
    # (large) message list is fetched every MAIL_POLL_SECONDS; without one, msgs is the heartbeat.
    if (CLIENT.token is None or time.time() > CLIENT.token_exp) and (BBS_USER or NODE_USER):
        CLIENT.mail_login()
    if CLIENT.token_sysop:
        try:
            q = CLIENT.mail("FwdQLen", "mail_fwdqlen")
            if q is not None:
                with LOCK:
                    STATE["fwdq"] = {base_call(x.get("call")): int(x.get("queueLength", 0) or 0)
                                     for x in q.get("forwardqueuelength", []) if not own_call(x.get("call"))}
                ok = True
                set_err("fwd", None)
                if due("fwdconfig", 1800):
                    cfg = CLIENT.mail("FwdConfig", "mail_fwdconfig")
                    with LOCK:
                        STATE["fwdcfg"] = {base_call(k): v for k, v in (cfg or {}).items()
                                           if isinstance(v, dict) and not own_call(k)}
        except Exception as e:
            set_err("fwd", e)
    if not ok or due("msgs", MAIL_POLL_SECONDS):
        try:
            data = CLIENT.mail("msgs", "mail_msgs")
            msgs = data.get("msgs", []) if isinstance(data, dict) else []
            for m in msgs:
                m["subject"] = html.unescape(m.get("subject", ""))
            with LOCK:
                STATE["msgs"] = msgs
                STATE["msgs_ts"] = time.time()
                STATE["mail_auth"] = ("%s (%s)" % (CLIENT.token_call, "sysop" if CLIENT.token_sysop else "user")
                                      if CLIENT.token else "not signed in - bulletins only")
            ok = True
            set_err("mail", None)
            email_new_personal()
        except Exception as e:
            set_err("mail", e)
            _DUE.pop("msgs", None)
    if ok:
        set_err("mail", None)
    observe("bbs", "up" if ok else "down", "" if ok else STATE["errors"].get("mail", STATE["errors"].get("fwd", "")))


BBS_LINE = re.compile(r"^(\d\d)(\d\d)(\d\d) (\d\d):(\d\d):(\d\d) (.)(.{0,10})(.*)\Z")
TEL_LINE = re.compile(r"^(\d\d)/(\d\d)/(\d{4}) (\d\d):(\d\d):(\d\d) (\d+) (\S+) (.*)\Z")


def fwd_threshold(partner):
    """Seconds without a good session (while mail is queued) before a partner counts as stalled:
    3 x its own forwarding interval, at least 1 hour; FWD_STALE_HOURS if the interval is unknown."""
    iv = str(STATE["fwdcfg"].get(partner, {}).get("forwardingInterval", ""))
    m = re.match(r"(\d+):(\d+):(\d+)", iv)
    if m:
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if secs > 0:
            return max(3 * secs, 3600)
    return FWD_STALE_HOURS * 3600


def poll_logs():
    if not (NODE_USER and NODE_PASS) and CLIENT.cookie is None:
        pass   # may still work if the NAS is inside LOCALNET
    today = datetime.now(timezone.utc).date()
    if not kv_get("logs_backfilled"):
        back = LOG_BACKFILL_DAYS
    elif kv_get("logs_last_day") != today.isoformat():
        back = 2          # first read after UTC midnight: finish yesterday's log too
    else:
        back = 1
    days = [today - timedelta(days=n) for n in range(back - 1, -1, -1)]
    partners = {p for p in set(STATE["fwdq"].keys()) | set(STATE["fwdcfg"].keys()) if not own_call(p)}
    fwd = {}
    accesses = []
    sess = {}

    def close(p):
        # good session: the partner sent its BBS SID and took part in the FBB exchange
        # (FA/FB/FS/FF/FQ). A "Please enter your Name" prompt is harmless and ignored.
        # A call out counts as failed only if the partner never sent a SID.
        x = sess.pop(p, None)
        if not x:
            return
        f = fwd.setdefault(p, {})
        if x["out"] and not x["sid"]:
            f["last_out_bad"] = x["start"]
        elif x["sid"] and x["proto"]:
            f["last_ok"] = x["start"]
            if x["out"]:
                f["last_out_ok"] = x["start"]

    try:
        for day in days:
            for line in CLIENT.show_log("BBS", day).splitlines():
                m = BBS_LINE.match(line.rstrip("\r"))
                if not m:
                    continue
                yy, mo, dd, hh, mi, ss, flag, call, msg = m.groups()
                ts = datetime(2000 + int(yy), int(mo), int(dd), int(hh), int(mi), int(ss),
                              tzinfo=timezone.utc).timestamp()
                call = call.strip().upper()
                bc = base_call(call)
                mc = re.match(r"Incoming Connect from (\S+)(?!.*Rejected)", msg)
                if mc:
                    who = mc.group(1).upper()
                    if base_call(who) in partners:
                        close(base_call(who))
                        sess[base_call(who)] = {"start": ts, "out": False, "sid": False, "proto": False}
                        fwd.setdefault(base_call(who), {})["last_incoming"] = ts
                    else:
                        accesses.append((who, ts, "BBS"))
                    continue
                mc = re.match(r"Connecting to BBS (\S+)", msg)
                if mc:
                    p = base_call(mc.group(1))
                    close(p)
                    sess[p] = {"start": ts, "out": True, "sid": False, "proto": False}
                    fwd.setdefault(p, {})["last_attempt"] = ts
                    continue
                if bc not in partners:
                    continue
                body = msg.strip()
                if flag == "<" and bc in sess:
                    if body.startswith("[") and body.endswith("\x24]"):
                        sess[bc]["sid"] = True
                    if re.match(r"F[ABFQS>]", body):
                        sess[bc]["proto"] = True
                    # plain-text (MBL) forwarding, e.g. a BPQ partner without B/F in its SID:
                    # SB/SP lines answered by OK or NO, ">" prompts and "*** DONE" at the end
                    if sess[bc]["sid"] and (re.match(r"(OK|NO)\b", body) or body in (">", "*** DONE")
                                            or re.match(r"S[BPT]\s", body)):
                        sess[bc]["proto"] = True
                if flag in "<>" and re.match(r"FS\s.*\+", body):
                    fwd.setdefault(bc, {})["last_xfer"] = ts
                if flag in "<>" and body == "OK" and bc in sess:
                    fwd.setdefault(bc, {})["last_xfer"] = ts
                if flag == "|" and body.endswith("Disconnected"):
                    close(bc)
            for p in list(sess):
                close(p)
            for line in (CLIENT.show_log("Telnet", day) if READ_TELNET_LOG else "").splitlines():
                m = TEL_LINE.match(line.rstrip("\r"))
                if not m:
                    continue
                d, mo, y, hh, mi, ss, _sock, _addr, msg = m.groups()
                mc = re.search(r"Call Accepted Callsign\s*=\s*(\S+)", msg)
                if mc:
                    ts = datetime(int(y), int(mo), int(d), int(hh), int(mi), int(ss), tzinfo=BPQ_TZ).timestamp()
                    who = mc.group(1).upper()
                    if base_call(who) not in partners:
                        accesses.append((who, ts, "Telnet"))
        with db() as c:
            for a in accesses:
                c.execute("INSERT OR IGNORE INTO accesses VALUES(?,?,?)", a)
            for p, v in fwd.items():
                c.execute("INSERT OR IGNORE INTO fwd(partner) VALUES(?)", (p,))
                for col in ("last_ok", "last_attempt", "last_incoming", "last_out_ok", "last_out_bad", "last_xfer"):
                    if col in v:
                        c.execute("UPDATE fwd SET %s=max(coalesce(%s,0), ?) WHERE partner=?" % (col, col),
                                  (v[col], p))
        kv_set("logs_backfilled", time.time())
        kv_set("logs_last_day", today.isoformat())
        with LOCK:
            STATE["logs_ok"] = True
        set_err("logs", None)
    except Exception as e:
        with LOCK:
            STATE["logs_ok"] = False
        set_err("logs", e)

    # forwarding health per partner
    with db() as c:
        rows = {r["partner"]: r for r in c.execute("SELECT * FROM fwd")}
    for p in partners:
        if (STATE["fwdcfg"].get(p) or {}).get("enableForwarding") is False:
            continue          # paused from the Control tab or BBS config: not a stall
        q = STATE["fwdq"].get(p, 0)
        last = 0
        if p in rows:
            last = max(rows[p]["last_ok"] or 0, rows[p]["last_incoming"] or 0)
        stale = q > 0 and (time.time() - last) > fwd_threshold(p)
        # only a concern when mail is actually waiting: idle partners often don't connect at all
        refused = q > 0 and p in rows and (rows[p]["last_out_bad"] or 0) > (rows[p]["last_out_ok"] or 0)
        if STATE["logs_ok"]:
            if refused:
                observe("forward:" + p, "refused",
                        "our last call to %s (%s) got no BBS reply" % (p, fmt_ts(rows[p]["last_out_bad"])))
            else:
                observe("forward:" + p, "stalled" if stale else "ok",
                        "%d queued, last good session %s" % (q, fmt_ts(last)))


# ---------------------------------------------------------------- email (one way, personal mail only)

def held_notice(m):
    return (m.get("from", "").upper() == "SYSTEM" and "Held" in m.get("subject", "")
            and m.get("type") == "P")


def personal(m):
    return m.get("type") == "P" and base_call(m.get("to")) in PERSONAL_CALLS and not held_notice(m)


def send_email(subject, body):
    if not (SMTP_HOST and EMAIL_TO and SMTP_FROM):
        raise RuntimeError("SMTP_HOST, SMTP_FROM and EMAIL_TO must be set")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, SMTP_FROM, EMAIL_TO
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if SMTP_SECURITY == "ssl":
        s = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30, context=ctx)
    else:
        s = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30)
        if SMTP_SECURITY == "starttls":
            s.starttls(context=ctx)
    with s:
        if SMTP_USER:
            s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)


def email_new_personal():
    if not EMAIL_FORWARD:
        return
    mine = [m for m in STATE["msgs"] if personal(m)]
    seeded = kv_get("email_seeded")
    with db() as c:
        if seeded is None:
            # first run: don't flood the inbox with old mail
            for m in mine:
                c.execute("INSERT OR IGNORE INTO notified VALUES(?,?)", (m.get("mid") or m.get("id"), time.time()))
            c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES('email_seeded', ?)", (str(time.time()),))
            return
        done = {r["msgid"] for r in c.execute("SELECT msgid FROM notified")}
    for m in sorted(mine, key=lambda x: int(x.get("id", 0) or 0)):
        key = m.get("mid") or m.get("id")
        if key in done:
            continue
        body = ("From:    %s\nSubject: %s\n\n%s/WebMail\n"
                % (m.get("from"), m.get("subject"), BPQ_URL))
        try:
            send_email("[%s] %s: %s" % (NODE_NAME, m.get("from"), m.get("subject")), body)
            with db() as c:
                c.execute("INSERT OR IGNORE INTO notified VALUES(?,?)", (key, time.time()))
            log("emailed personal msg", m.get("id"))
        except Exception as e:
            set_err("email", e)
            log("email failed:", e)
            return
    set_err("email", None)


# ---------------------------------------------------------------- Raspberry Pi health (pi-stats service on the Pi)

PI_STATS_URL = env("PI_STATS_URL") or "http://%s:8098/stats" % (urllib.parse.urlparse(BPQ_URL).hostname or "192.168.1.50")
PI_TEMP_WARN = env_int("PI_TEMP_WARN", 70)
PI_TEMP_BAD = env_int("PI_TEMP_BAD", 80)
PI_DISK_WARN = env_int("PI_DISK_WARN", 80)
PI_BACKUP_HOURS = env_int("PI_BACKUP_HOURS", 26)


def poll_pi():
    if not due("pi", max(60, POLL_SECONDS)):
        return
    try:
        req = urllib.request.Request(PI_STATS_URL, headers={"User-Agent": "linbpq-dashboard"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        with LOCK:
            STATE["pi"] = data
            STATE["pi_ts"] = time.time()
        set_err("pi", None)
        lvl, summary, _ = pi_assess(data)
        observe("pi", {"ok": "ok", "warn": "warn", "bad": "bad"}.get(lvl, "ok"), summary, good=("ok",))
    except Exception as ex:
        with LOCK:
            STATE["pi_err"] = str(ex)
        if STATE.get("pi_ts"):                       # only an error once it has worked before
            set_err("pi", "Pi stats: %s" % ex)


def _hours(sec):
    return "%dm" % (sec // 60) if sec < 5400 else ("%dh" % (sec // 3600) if sec < 172800 else "%dd" % (sec // 86400))


def pi_assess(p):
    """Returns (level, short summary, rows) where rows are (level, label, value) for the Pi card."""
    rows = []
    now = time.time()
    t, th = p.get("temp_c"), p.get("throttled")
    tl = "idle" if t is None else ("bad" if t >= PI_TEMP_BAD else "warn" if t >= PI_TEMP_WARN else "ok")
    rows.append((tl, "Temp", "-" if t is None else "%.0f&deg;C" % t))
    if th is None:
        rows.append(("idle", "Power", "unknown"))
    elif th & 0x5:
        rows.append(("warn", "Power", "under-voltage now" if th & 0x1 else "throttled now"))
    elif th & 0x50000:
        rows.append(("info", "Power", "under-voltage since boot" if th & 0x10000 else "throttled since boot"))
    else:
        rows.append(("ok", "Power", "OK"))
    rd = p.get("root") or {}
    if rd.get("used_pct") is not None:
        rows.append(("bad" if rd["used_pct"] >= 95 else "warn" if rd["used_pct"] >= PI_DISK_WARN else "ok",
                     "SD card", "%.0f%% used" % rd["used_pct"]))
    b = p.get("backup") or {}
    if not b.get("configured"):
        rows.append(("idle", "Backup", "not set up"))
    elif not b.get("mounted"):
        rows.append(("warn", "Backup", "stick not mounted"))
    elif not b.get("last_ts"):
        rows.append(("warn", "Backup", "none yet"))
    else:
        age = now - b["last_ts"]
        bd = (b.get("disk") or {}).get("used_pct")
        lvl = "warn" if age > PI_BACKUP_HOURS * 3600 or (bd is not None and bd >= PI_DISK_WARN) else "ok"
        rows.append((lvl, "Backup", "%s ago &middot; %s MB%s" % (_hours(age), b.get("size_mb", "?"),
                                                              " &middot; stick %.0f%%" % bd if bd is not None else "")))
    m = p.get("mem") or {}
    load = (p.get("load") or [None])[0]
    cpus = p.get("cpus") or 4
    ml = "warn" if (m.get("used_pct") or 0) >= 90 or (load is not None and load >= cpus) else "ok"
    rows.append((ml, "Mem/load", "%s%% &middot; %s" % (int(m.get("used_pct") or 0), "-" if load is None else "%.2f" % load)))
    q = p.get("bpq") or {}
    if q.get("active"):
        rows.append(("ok", "LinBPQ", "up %s%s" % (_hours(now - q["since"]) if q.get("since") else "?",
                                                    " &middot; %d restarts" % q["restarts"] if q.get("restarts") else "")))
    else:
        rows.append(("bad", "LinBPQ", e(q.get("state") or "not running")))
    ns = p.get("ntp_synced")
    rows.append(({True: "ok", False: "warn"}.get(ns, "idle"), "Clock", {True: "synced", False: "NOT synced"}.get(ns, "unknown")))
    u = p.get("updates")
    rows.append(("info" if u else "ok", "Updates", "checking" if u is None else "%d pending" % u))
    levels = [r[0] for r in rows]
    lvl = "bad" if "bad" in levels else ("warn" if "warn" in levels else "ok")
    problems = ["%s %s" % (r[1].lower(), r[2]) for r in rows if r[0] in ("warn", "bad")]
    summary = problems[0] if problems else "%s &middot; up %s" % (rows[0][2], _hours(p.get("uptime_s") or 0))
    return lvl, summary, rows


def pi_view(S):
    """(lamp level, lamp text, rows) for the boards, allowing for stale or missing stats."""
    p, ts = S.get("pi"), S.get("pi_ts") or 0
    if not p:
        return "idle", "no stats yet", []
    lvl, summary, rows = pi_assess(p)
    if time.time() - ts > 4 * max(60, POLL_SECONDS):
        return "warn", "stats not answering (%s)" % _hours(time.time() - ts), rows
    return lvl, summary, rows


# ---------------------------------------------------------------- loop

def poller():
    next_logs = 0
    while True:
        t0 = time.time()
        try:
            poll_node()
            poll_mail()
            poll_pi()
            with LOCK:
                STATE["last_poll"] = time.time()
            if time.time() >= next_logs and STATE["errors"].get("node") is None:
                with LOCK:
                    STATE["reading_logs"] = True
                try:
                    poll_logs()
                finally:
                    with LOCK:
                        STATE["reading_logs"] = False
                next_logs = time.time() + LOG_POLL_SECONDS
                with LOCK:
                    STATE["last_log_poll"] = time.time()
        except Exception:
            log("poll error", traceback.format_exc())
        for fn in (poll_ha, poll_winlink, ctrl_sync, maybe_summary_email):   # independent of the node polls
            try:
                fn()
            except Exception as ex:
                log(fn.__name__, "error:", ex)
        with LOCK:
            STATE["last_poll"] = time.time()
        try:
            # record the debounced (confirmed) states, so a single failed poll or a restart
            # doesn't paint the 24 h bar red
            with db() as c:
                states = {r["name"]: r["state"] for r in c.execute("SELECT name, state FROM alerts")}
                paused_ = {p for p, v in STATE["fwdcfg"].items() if (v or {}).get("enableForwarding") is False}
                stalled = any(v in ("stalled", "refused") for k, v in states.items()
                              if k.startswith("forward:") and not own_call(k[8:]) and k[8:] not in paused_)
                c.execute("INSERT OR REPLACE INTO polls VALUES(?,?,?,?)",
                          (time.time(), int(states.get("node") != "down"), int(states.get("bbs") != "down"),
                           int(not stalled)))
                c.execute("DELETE FROM polls WHERE ts < ?", (time.time() - 8 * 86400,))
        except Exception:
            log("poll history error", traceback.format_exc())
        time.sleep(max(5, POLL_SECONDS - (time.time() - t0)))


# ---------------------------------------------------------------- web page

CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;background:#f4f5f7;color:#1d2330}
header{background:#1d2a44;color:#fff;padding:14px 20px}header h1{margin:0;font-size:22px}
header .sub{opacity:.8;font-size:13px;margin-top:4px}
main{padding:16px;display:grid;grid-template-columns:repeat(auto-fit,minmax(460px,1fr));gap:16px}
section{background:#fff;border-radius:8px;padding:12px 16px;box-shadow:0 1px 3px rgba(0,0,0,.08);overflow-x:auto}
h2{font-size:16px;margin:4px 0 10px}table{border-collapse:collapse;width:100%;font-size:13px}
th{text-align:left;color:#5b6475;font-weight:600;border-bottom:1px solid #e3e6eb;padding:4px 6px}
td{border-bottom:1px solid #f0f1f4;padding:4px 6px;vertical-align:top}
.pill{display:inline-block;border-radius:10px;padding:1px 9px;font-size:12px;font-weight:600}
.ok{background:#dff3e4;color:#17663a}.bad{background:#fde2e1;color:#a4161a}.warn{background:#fff1cc;color:#8a5a00}
.mute{color:#8a93a3;font-size:12px}.big{font-size:15px;margin-right:14px}
.err{background:#fde2e1;color:#a4161a;padding:6px 10px;border-radius:6px;font-size:12px;margin:4px 0}
.mine td{background:#fffbe6}a{color:#2456c4}
@media(max-width:520px){main{grid-template-columns:1fr;padding:8px}}
"""


def pill(state):
    cls = {"up": "ok", "ok": "ok", "down": "bad", "stalled": "warn", "refused": "warn"}.get(state, "warn")
    return '<span class="pill %s">%s</span>' % (cls, html.escape(state.upper()))


def table(head, rows, empty="Nothing yet"):
    if not rows:
        return '<p class="mute">%s</p>' % empty
    out = ["<table><tr>" + "".join("<th>%s</th>" % h for h in head) + "</tr>"]
    for r in rows:
        cls = ""
        if isinstance(r, tuple) and len(r) == 2 and isinstance(r[1], str) and r[1].startswith("class="):
            r, cls = r[0], " " + r[1]
        out.append("<tr%s>" % cls + "".join("<td>%s</td>" % c for c in r) + "</tr>")
    return "".join(out) + "</table>"


def e(x):
    return html.escape(str(x if x is not None else ""))


def when(ts):
    return '%s <span class="mute">%s</span>' % (e(fmt_ts(ts)), e(ago(ts))) if ts else "-"


def render_details():
    with LOCK:
        S = json.loads(json.dumps({k: v for k, v in STATE.items() if k != "raw"}))
    with db() as c:
        alerts = {r["name"]: dict(r) for r in c.execute("SELECT * FROM alerts")}
        users = c.execute("SELECT call, ts, via FROM accesses ORDER BY ts DESC LIMIT 10").fetchall()
        fwdrows = {r["partner"]: dict(r) for r in c.execute("SELECT * FROM fwd")}
        heard = {p: c.execute("SELECT * FROM heard WHERE port=? ORDER BY last_heard DESC LIMIT 25", (p,)).fetchall()
                 for p in (IP_PORT, VHF_PORT)}
        seen = {(r["call"], r["port"]): r["last_active"] for r in c.execute("SELECT * FROM linkseen")}
        events = c.execute("SELECT * FROM events ORDER BY ts DESC LIMIT 8").fetchall()

    info = S["info"]
    st = lambda n: (alerts.get(n) or {}).get("state", "unknown")
    portname = {int(p.get("Number", 0)): p.get("ID", "") for p in S["ports"] if str(p.get("Number", "")).isdigit()}
    active, active_exact = {}, set()
    for l in S["links"]:
        if l.get("state") == "Active":
            active_exact.add(((l.get("farCall") or "").upper(), str(l.get("port"))))
        if l.get("state") == "Active":
            active[base_call(l.get("farCall"))] = l

    errs = "".join('<div class="err">%s: %s</div>' % (e(k), e(v)) for k, v in S["errors"].items())

    # status
    status = ('<span class="big">Node %s</span><span class="big">BBS %s</span>'
              % (pill(st("node")), pill(st("bbs"))))
    status += '<p class="mute">%s %s &middot; version %s &middot; locator %s</p>' % (
        e(info.get("NodeCall", NODE_NAME)), e(info.get("Alias", "")), e(info.get("Version", "?")), e(info.get("Locator", "")))
    up = S.get("node_started")
    status += ('<p class="mute">LinBPQ running since %s (%s) &middot; dashboard has seen node %s since %s, BBS %s since %s'
               ' &middot; n8n alerts %s</p>') % (
        e(fmt_ts(up)), e(ago(up).replace(" ago", "")) if up else "uptime unknown",
        e(st("node")), e(fmt_ts((alerts.get("node") or {}).get("since"))),
        e(st("bbs")), e(fmt_ts((alerts.get("bbs") or {}).get("since"))),
        "on" if N8N_WEBHOOK_URL else "off (no webhook set)")
    if S["users"]:
        status += "<p>Connected now: %s</p>" % e(", ".join(u.get("Call", "") for u in S["users"]))
    if events:
        status += "<h2>Recent alerts</h2>" + table(["When", "Check", "State", "Detail"],
            [(when(r["ts"]), e(r["name"]), pill(r["state"]), e(r["detail"])) for r in events])

    # forwarding
    partners = sorted(p for p in set(S["fwdq"]) | set(S["fwdcfg"]) | set(fwdrows) if not own_call(p))
    frows = []
    for p in partners:
        cfg = S["fwdcfg"].get(p, {})
        fr = fwdrows.get(p, {})
        link = active.get(p)
        frows.append((
            "<b>%s</b>" % e(p),
            pill(st("forward:" + p)) if ("forward:" + p) in alerts else '<span class="mute">-</span>',
            e(S["fwdq"].get(p, "?")),
            "yes" if cfg.get("enableForwarding", True) else '<span class="pill bad">disabled</span>',
            ('<span class="pill ok">%s</span>' % e(link.get("farCall"))) if link else '<span class="mute">no link</span>',
            when(max(fr.get("last_ok") or 0, fr.get("last_incoming") or 0) or None),
            when(fr.get("last_attempt")),
        ))
    fwd = table(["Partner", "Status", "Queued", "Enabled", "Link now", "Last good session", "Last call out"], frows,
                "No forwarding partners found yet (needs a sysop mail login)")
    fwd += ('<p class="mute">Last good session: last time the partner sent us data, or connected in. '
            'Last call out: last time we dialled them. These match when our call-out worked.</p>')
    if S["logs_ok"] is False:
        fwd += '<p class="mute">Session times come from the BBS log, which needs the node sysop login.</p>'

    # last users
    urows = [(e(r["call"]), e(r["via"]), when(r["ts"])) for r in users]
    ulist = table(["Callsign", "Via", "When"], urows,
                  "No user connects found in the last %d days of BBS and Telnet logs "
                  "(forwarding partners are left out; node-only connects are not logged)" % LOG_BACKFILL_DAYS)

    # nodes heard
    def heard_table(port):
        rows = []
        for r in heard[port]:
            la = seen.get((r["call"], port))
            now = (r["call"].upper(), str(port)) in active_exact
            rows.append((e(r["call"]), when(r["last_heard"]), e(r["packets"]),
                         '<span class="pill ok">linked</span>' if now else (when(la) if la else "-")))
        return table(["Callsign", "Last heard", "Packets", "Link (last active)"], rows)

    ip = heard_table(IP_PORT)
    vhf = heard_table(VHF_PORT)
    rrows = [(e(r.get("Port", "")), e(r.get("Call", "")), e(r.get("Quality", "")), e(r.get("Node Count", "")),
              e(r.get("Last Heard", "")),
              '<span class="pill ok">active</span>' if base_call(r.get("Call")) in active else '<span class="pill bad">no link</span>')
             for r in S["routes"]]
    routes = table(["Port", "Neighbour", "Qual", "Nodes", "Last heard (node time)", "Link"], rrows, "No routes")

    # messages
    msgs = sorted(S["msgs"], key=lambda m: int(m.get("id", 0) or 0), reverse=True)
    def mrows(ms, mark=False):
        rows = []
        for m in ms[:MSG_LIMIT]:
            r = (e(m.get("id")), when(int(m.get("rcvd", 0) or 0)), e(m.get("from")), e(m.get("to")),
                 e(m.get("subject")), e(m.get("status")))
            rows.append((r, "class=mine") if mark and personal(m) else r)
        return rows
    notices = [m for m in msgs if held_notice(m)]
    pers = [m for m in msgs if m.get("type") == "P" and not (HIDE_HELD_NOTICES and held_notice(m))]
    held = [m for m in msgs if m.get("status") == "H"]
    held_note = ""
    if held or notices:
        held_note = ('<p class="pill warn">%d messages held &middot; %d SYSTEM hold notices %s</p>'
                     % (len(held), len(notices), "hidden" if HIDE_HELD_NOTICES else "shown"))
    bulls = [m for m in msgs if m.get("type") == "B"]
    mh = ["#", "Received", "From", "To", "Subject", "St"]

    nowt = fmt_ts(time.time())
    body = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="{POLL_SECONDS}"><title>{e(NODE_NAME)} dashboard</title><style>{CSS}</style></head><body>
<header><h1>{e(NODE_NAME)} details</h1><div class="sub">Last poll {e(fmt_ts(S['last_poll']))} &middot; logs read {e(fmt_ts(S['last_log_poll']))} &middot; page {e(nowt)} &middot; <a style="color:#cfe0ff" href="/debug">debug</a></div></header>
<main>
<section><h2><a href="/">&larr; back to status screen</a></h2></section><section><h2>Status</h2>{errs}{status}</section>
<section><h2>Mail forwarding</h2>{fwd}</section>
<section><h2>Last 10 user connects</h2>{ulist}</section>
<section><h2>Neighbours (routes)</h2>{routes}</section>
<section><h2>Heard on IP &ndash; port {IP_PORT} {e(portname.get(IP_PORT, ''))}</h2>{ip}</section>
<section><h2>Heard on VHF &ndash; port {VHF_PORT} {e(portname.get(VHF_PORT, ''))}</h2>{vhf}</section>
<section><h2>Personal messages</h2><p class="mute">Mail login: {e(S['mail_auth'])} &middot; yours highlighted &middot; email forward {'on to ' + e(EMAIL_TO) if EMAIL_FORWARD else 'off'}</p>{held_note}{table(mh, mrows(pers, True), 'No personal messages visible')}</section>
<section><h2>Bulletins</h2><p class="mute">St: N new, Y read, F forwarded, H held, K killed</p>{table(mh, mrows(bulls), 'No bulletins')}</section>
</main></body></html>"""
    return body


# ---------------------------------------------------------------- glanceable status screen

SCSS = """
*{box-sizing:border-box}
body{margin:0;background:#0d141c;color:#d7dee8;font:14px/1.35 -apple-system,Segoe UI,Helvetica,Arial,sans-serif}
.wrap{max-width:1280px;margin:0 auto;padding:14px}
.top{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:12px}
.call{font:700 28px/1 ui-monospace,Menlo,Consolas,monospace;letter-spacing:1px}
.alias{color:#7d8a9c;font:15px ui-monospace,Menlo,Consolas,monospace}
.verdict{margin-left:auto;display:flex;align-items:center;gap:12px;font-weight:700;font-size:18px;letter-spacing:.5px}
.verdict small{display:block;font-weight:400;font-size:12px;color:#7d8a9c;letter-spacing:0}
.led{display:inline-block;width:12px;height:12px;border-radius:50%;flex:none;vertical-align:middle}
.led.big{width:30px;height:30px}
.ok{background:radial-gradient(circle at 35% 35%,#b8ffcf,#22c55e 55%,#15803d);box-shadow:0 0 10px #22c55e88}
.warn{background:radial-gradient(circle at 35% 35%,#fff1b8,#f59e0b 55%,#b45309);box-shadow:0 0 10px #f59e0b88}
.bad{background:radial-gradient(circle at 35% 35%,#ffc9c9,#ef4444 55%,#991b1b);box-shadow:0 0 12px #ef4444aa;animation:pulse 1.2s infinite}
.info{background:radial-gradient(circle at 35% 35%,#cfe6ff,#3b82f6 55%,#1d4ed8);box-shadow:0 0 10px #3b82f688}
.idle{background:#3a4656;box-shadow:none}
@keyframes pulse{50%{opacity:.35}}
.lamps{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-bottom:8px}
.lamp{background:#151f2b;border:1px solid #1f2b3a;border-radius:10px;padding:10px 12px;display:flex;gap:10px;align-items:center}
.lamp b{display:block;font-size:12px;letter-spacing:1px;color:#9fb0c4}
.lamp span.v{font-size:13px;color:#e8eef6}
.strip{display:flex;gap:2px;height:16px;margin:6px 0 2px}
.strip i{flex:1;border-radius:2px}
.strip i.ok{background:#16a34a;box-shadow:none}.strip i.warn{background:#d97706;box-shadow:none}
.strip i.bad{background:#dc2626;box-shadow:none;animation:none}.strip i.idle{background:#243040}
.stripl{display:flex;justify-content:space-between;color:#5f6d80;font-size:11px;margin-bottom:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:8px}
.card{background:#151f2b;border:1px solid #1f2b3a;border-radius:10px;padding:10px 12px}
.card h3{margin:0 0 6px;font-size:12px;letter-spacing:1px;color:#9fb0c4;font-weight:600;text-transform:uppercase}
.row{display:flex;align-items:center;gap:8px;padding:3px 0;border-top:1px solid #1c2633;white-space:nowrap}
.row:first-of-type{border-top:0}.row.wrap{white-space:normal}.row.wrap .grow{overflow:visible}
.mono{font-family:ui-monospace,Menlo,Consolas,monospace}
.c{min-width:80px}.row .tag{flex:none}.grow{flex:1;overflow:hidden;text-overflow:ellipsis}
.dim{color:#6f7d90;font-size:12px}
.tag{font-size:11px;border-radius:8px;padding:0 6px;background:#243040;color:#b7c4d4}
.tag.q{background:#4a3208;color:#fcd38d}
.empty{color:#5f6d80;font-size:12px;padding:4px 0}
.foot{margin-top:10px;color:#5f6d80;font-size:12px;display:flex;gap:14px;flex-wrap:wrap}
.nav{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 12px}
.nav a{background:#1d2a3a;border:1px solid #2c3d52;color:#cfe0f5;text-decoration:none;font-size:15px;font-weight:600;
padding:8px 16px;border-radius:8px}.nav a:hover{background:#263a52;border-color:#3d5878}
.err{color:#fca5a5;font-size:12px;margin:2px 0}
@media(max-width:600px){.call{font-size:22px}.verdict{margin-left:0;width:100%}}
"""

LED_COLOURS = {"ok": "%2322c55e", "warn": "%23f59e0b", "bad": "%23ef4444", "idle": "%23607080", "info": "%233b82f6"}


def short_ago(ts):
    return ago(ts).replace(" ago", "") if ts else "never"


def led(cls, big=False, title=""):
    return '<span class="led %s%s" title="%s"></span>' % (cls, " big" if big else "", e(title))


def status_model():
    """Everything the status board and the kiosk view show, computed once."""
    with LOCK:
        S = json.loads(json.dumps({k: v for k, v in STATE.items() if k != "raw"}))
    now = time.time()
    with db() as c:
        alerts = {r["name"]: dict(r) for r in c.execute("SELECT * FROM alerts")}
        users = c.execute("SELECT call, ts, via FROM accesses ORDER BY ts DESC LIMIT 5").fetchall()
        fwdrows = {r["partner"]: dict(r) for r in c.execute("SELECT * FROM fwd")}
        heard = {p: c.execute("SELECT * FROM heard WHERE port=? ORDER BY last_heard DESC LIMIT 5", (p,)).fetchall()
                 for p in (IP_PORT, VHF_PORT)}
        r_ = c.execute("SELECT v FROM kv WHERE k='alerts_cleared'").fetchone()
        alerts_since = max(now - 86400, float(r_["v"]) if r_ else 0)
        events = c.execute("SELECT * FROM events WHERE ts > ? ORDER BY ts DESC LIMIT 5", (alerts_since,)).fetchall()
        polls = c.execute("SELECT * FROM polls WHERE ts > ?", (now - 86400,)).fetchall()

    st = lambda n: (alerts.get(n) or {}).get("state", "unknown")
    info = S["info"]
    active_exact, active_base = set(), set()
    for l in S["links"]:
        if l.get("state") == "Active":
            active_exact.add(((l.get("farCall") or "").upper(), str(l.get("port"))))
            active_base.add(base_call(l.get("farCall")))
    ports = {str(p.get("Number")): p for p in S["ports"]}

    # --- lamps
    lamps = []
    node_cls = {"up": "ok", "down": "bad"}.get(st("node"), "idle")
    up = S.get("node_started")
    lamps.append(("NODE", node_cls, ("up %s" % short_ago(up)) if (up and node_cls == "ok")
                  else "down: mains off" if (ha_on() and HA_SWITCH and _HA["switch"] == "off") else st("node")))
    bbs_cls = {"up": "ok", "down": "bad"}.get(st("bbs"), "idle")
    lamps.append(("BBS", bbs_cls, "%d msgs" % len(S["msgs"]) if bbs_cls == "ok" else st("bbs")))

    partners = sorted(p for p in set(S["fwdq"]) | set(S["fwdcfg"]) | set(fwdrows) if not own_call(p))
    paused = [p for p in partners if (S["fwdcfg"].get(p) or {}).get("enableForwarding") is False]
    stalled = [p for p in partners if st("forward:" + p) in ("stalled", "refused") and p not in paused]
    refused = [p for p in partners if st("forward:" + p) == "refused" and p not in paused]
    queued = sum(S["fwdq"].values()) if S["fwdq"] else 0
    fwd_cls = "idle" if not partners else ("warn" if stalled or paused else "ok")
    lamps.append(("FORWARD", fwd_cls, ("calls to %s failing" % ", ".join(refused)) if refused
                  else ("%s stalled" % ", ".join(stalled)) if stalled
                  else ("paused: %s" % ", ".join(paused)) if paused
                  else "%d partners, %d queued" % (len(partners), queued)))

    neigh = neighbour_states()
    nup = [c_ for c_, v in neigh.items() if v[0] == "ok"]
    nbad = [c_ for c_, v in neigh.items() if v[0] == "bad"]
    nlinked = [c_ for c_, v in neigh.items() if v[2]]
    if not neigh:
        link_cls = "idle"
    elif len(nup) == len(neigh):
        link_cls = "ok"
    elif len(nbad) == len(neigh):
        link_cls = "bad"
    else:
        link_cls = "warn"
    lamps.append(("NEIGHBOURS", link_cls, "%d of %d heard &middot; %d linked" % (len(nup), len(neigh), len(nlinked))))

    vhf_last = heard[VHF_PORT][0]["last_heard"] if heard[VHF_PORT] else None
    vport = ports.get(str(VHF_PORT), {})
    vhf_cls = "ok" if vhf_last and now - vhf_last < 3 * 3600 else "idle"
    if ha_on() and _HA["switch"] == "off":
        vhf_cls = "warn"
        vhf_last = None
    lamps.append(("VHF", vhf_cls, "mains off" if (ha_on() and _HA["switch"] == "off") else ("heard %s ago" % short_ago(vhf_last)) if vhf_cls == "ok"
                  else "quiet %s" % short_ago(vhf_last) + (" &middot; %s" % e(vport.get("State", "")).lower()
                                                          if vport.get("State") else "")))

    mine_new = [m for m in S["msgs"] if personal(m) and m.get("status") == "N"]
    wls = wl_summary()
    lamps.append(("MAIL", "info" if mine_new or WL["unread"] else ("warn" if wls and "failed" in wls else "ok"),
                  ("%d new for you" % len(mine_new) if mine_new else "nothing new") + (" &middot; " + wls if wls else "")))
    pi_cls, pi_txt, pi_rows = pi_view(S)
    lamps.append(("PI", pi_cls, pi_txt))
    lamps.append(("ALERTS", "ok" if N8N_WEBHOOK_URL else "idle", "n8n on" if N8N_WEBHOOK_URL else "n8n off"))

    # --- overall verdict (VHF and mail are informational only)
    stale = S["last_poll"] and now - S["last_poll"] > 3 * POLL_SECONDS
    mains_off = ha_on() and HA_SWITCH and _HA["switch"] == "off"
    if mains_off:
        verdict, vcls = "MAINS OFF", "bad"        # the mains switch feeds the Pi and the radio
    elif node_cls == "bad":
        verdict, vcls = "NODE DOWN", "bad"
    elif bbs_cls == "bad":
        verdict, vcls = "BBS DOWN", "bad"
    elif stale or not S["last_poll"]:
        verdict, vcls = "NO RECENT POLL" if S["last_poll"] else "STARTING UP", "warn"
    elif stalled:
        verdict, vcls = "FORWARDING PROBLEM" if refused else "FORWARDING STALLED", "warn"
    elif paused:
        verdict, vcls = "FORWARDING PAUSED", "warn"
    elif link_cls in ("warn", "bad"):
        verdict, vcls = ("NEIGHBOURS SILENT", "bad") if link_cls == "bad" else ("NEIGHBOUR QUIET", "warn")
    elif pi_cls in ("warn", "bad"):
        verdict, vcls = ("PI PROBLEM", "bad") if pi_cls == "bad" else ("PI NEEDS ATTENTION", "warn")
    else:
        verdict, vcls = "ALL GOOD", "ok"

    if not S["last_poll"]:
        checked = "first check in progress"
    else:
        checked = "checked %s ago &middot; every %d min" % (short_ago(S["last_poll"]), POLL_SECONDS // 60 or 1)
    if S.get("reading_logs"):
        checked += " &middot; reading logs"

    # --- 24h heartbeat, 48 half-hour slots
    slots = []
    for i in range(48):
        a, b = now - 86400 + i * 1800, now - 86400 + (i + 1) * 1800
        ps = [p for p in polls if a <= p["ts"] < b]
        if not ps:
            cls = "idle"
        elif any(not p["node"] or not p["bbs"] for p in ps):
            cls = "bad"
        elif any(not p["fwd"] for p in ps):
            cls = "warn"
        else:
            cls = "ok"
        slots.append('<i class="%s" title="%s"></i>' % (cls, e(fmt_ts(a))))

    # --- cards
    def rows(items, empty):
        return "".join(items) if items else '<div class="empty">%s</div>' % empty

    frows = []
    for p in partners:
        fr = fwdrows.get(p, {})
        good = max(fr.get("last_ok") or 0, fr.get("last_incoming") or 0) or None
        s_ = st("forward:" + p)
        q = S["fwdq"].get(p, 0)
        if p in paused:
            s_ = "paused"
        frows.append('<div class="row wrap">%s<span class="mono c">%s</span><span class="grow dim">%s</span>%s</div>' % (
            led({"ok": "ok", "stalled": "warn", "refused": "warn", "paused": "warn"}.get(s_, "idle"), title=s_), e(p),
            ("<span style='color:#fcd38d'>paused</span> &middot; " if s_ == "paused" else "")
            + ("<span style='color:#fcd38d'>last call failed</span> &middot; " if s_ == "refused" else "")
            + (("good %s ago" % e(short_ago(good))) if good else "no session yet"),
            '<span class="tag q">%d queued</span>' % q if q else '<span class="tag">0 queued</span>'))

    rrows = []
    for r in S["routes"]:
        call = r.get("Call", "")
        lvl_, ts_, lk_ = neigh.get(call.upper(), ("bad", None, False))
        rrows.append('<div class="row">%s<span class="mono c">%s</span><span class="grow dim">%s nodes &middot; %s</span>'
                     '<span class="dim">heard %s</span></div>' % (
                         led(lvl_, title="linked" if lk_ else {"ok": "heard recently, link idle",
                                                                 "warn": "quiet", "bad": "silent"}[lvl_]),
                         e(call), e(r.get("Node Count", "?")), "linked" if lk_ else "idle",
                         e(short_ago(ts_)) if ts_ else e(r.get("Last Heard", "?"))))

    def heard_rows(port):
        out = []
        for r in heard[port]:
            lk = (r["call"].upper(), str(port)) in active_exact
            fresh = now - r["last_heard"] < 3600
            out.append('<div class="row">%s<span class="mono c">%s</span><span class="grow dim">%s pkts</span>'
                       '<span class="dim">%s</span></div>' % (
                           led("ok" if lk else ("info" if fresh else "idle"), title="linked" if lk else ""),
                           e(r["call"]), e(r["packets"]), e(short_ago(r["last_heard"]))))
        return out

    urows = ['<div class="row">%s<span class="mono c">%s</span><span class="grow dim">%s</span><span class="dim">%s</span></div>'
             % (led("info" if now - r["ts"] < 86400 else "idle"), e(r["call"]), e(r["via"]),
                e(datetime.fromtimestamp(r["ts"], DISPLAY_TZ).strftime("%d %b %H:%M")))
             for r in users]
    not_users = {base_call(NODE_NAME), base_call(info.get("NodeCall"))} | set(partners)
    for u in S["users"]:
        if base_call(u.get("Call")) in not_users:
            continue
        urows.insert(0, '<div class="row">%s<span class="mono c">%s</span><span class="grow dim">connected now</span></div>'
                     % (led("ok"), e(u.get("Call", ""))))

    erows = ['<div class="row">%s<span class="mono c">%s</span><span class="grow dim">%s</span><span class="dim">%s</span></div>'
             % (led({"up": "ok", "ok": "ok", "down": "bad", "stalled": "warn", "refused": "warn"}.get(r["state"], "idle")),
                e(r["name"]), e(r["state"]), e(short_ago(r["ts"]) + " ago")) for r in events]

    latest = sorted([m for m in S["msgs"] if personal(m)], key=lambda m: int(m.get("id", 0) or 0), reverse=True)[:3]
    mrows = ['<div class="row">%s<span class="mono c">%s</span><span class="grow">%s</span><span class="dim">%s</span></div>'
             % (led("info" if m.get("status") == "N" else "idle"), e(m.get("from")), e(m.get("subject")),
                e(short_ago(int(m.get("rcvd", 0) or 0)))) for m in latest]

    errs = "".join('<div class="err">%s: %s</div>' % (e(k), e(v)) for k, v in S["errors"].items())
    if not SETTINGS_LOADED and not (NODE_PASS or BBS_PASS):
        errs = ('<div class="err">settings: %s not found and no logins in the compose, so your passwords and options '
                'are missing. Put settings.env next to docker-compose.yml and restart.</div>' % e(SETTINGS_FILE)) + errs
    lamp_html = "".join('<div class="lamp">%s<div><b>%s</b><span class="v">%s</span></div></div>' % (led(c_), n, v)
                        for n, c_, v in lamps)
    fav = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='7' fill='"
           + LED_COLOURS[vcls] + "'/%3E%3C/svg%3E")
    icon = {"ok": "\U0001F7E2", "warn": "\U0001F7E0", "bad": "\U0001F534"}.get(vcls, "")
    users_now = sum(1 for u in S["users"] if base_call(u.get("Call")) not in not_users)
    pirows = ['<div class="row">%s<span class="mono c">%s</span><span class="grow"></span><span class="dim">%s</span></div>'
              % (led(l_), e(k_), v_) for l_, k_, v_ in pi_rows]
    pi_title = "Raspberry Pi" + (" &middot; %s" % e((S.get("pi") or {}).get("host")) if S.get("pi") else "")
    return dict(locals())


def radio_card():
    if not (ha_on() and HA_POWER):
        return ""
    svg, tx = power_svg(40)
    return ('<div class="card"><h3>Radio power &middot; 24 h</h3>%s<div class="dim" style="margin-top:4px">%s &middot; '
            '%d of 96 slots above %d W (transmitting) &middot; <a href="/control" style="color:#9fb0c4">control</a></div></div>'
            % (svg, (("%.0f W now" % _HA["power"]) if _HA["power"] is not None else "no reading")
               + ((" &middot; " + e(amps_txt())) if amps_txt() else ""), tx, HA_TX_WATTS))


def render_status():
    m = status_model()
    info, verdict, vcls, checked, errs, lamp_html = (m[k] for k in ("info", "verdict", "vcls", "checked", "errs", "lamp_html"))
    slots, frows, rrows, urows, heard_rows, mrows, erows = (m[k] for k in ("slots", "frows", "rrows", "urows", "heard_rows", "mrows", "erows"))
    vhf_cls, now, fav, icon, rows = (m[k] for k in ("vhf_cls", "now", "fav", "icon", "rows"))
    pirows, pi_title = m["pirows"], m["pi_title"]
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60"><link rel="icon" href="{fav}"><title>{icon} {e(NODE_NAME)} {e(verdict.lower())}</title>
<style>{SCSS}</style></head><body><div class="wrap">
<div class="top"><span class="call">{e(info.get('NodeCall', NODE_NAME))}</span><span class="alias">{e(info.get('Alias', ''))} &middot; {e(info.get('Locator', ''))} &middot; v{e(info.get('Version', '?'))}</span>
<div class="verdict">{led(vcls, True)}<div>{e(verdict)}<small>{checked}</small></div></div></div>
<nav class="nav"><a href="/mail">Mail</a><a href="/winlink" target="_blank">Winlink</a><a href="/chat">Chat</a><a href="/term">Terminal</a><a href="/control">Control</a><a href="/details">Details &amp; messages</a><a href="{e(BPQ_URL)}/WebMail" target="_blank">WebMail</a>
<a href="{e(BPQ_URL)}/Node/NodeIndex.html" target="_blank">Node web</a><a href="/debug">Debug</a></nav>
{errs}
<div class="lamps">{lamp_html}</div>
<div class="strip">{''.join(slots)}</div><div class="stripl"><span>24 h ago</span><span>node &middot; BBS &middot; forwarding over the last day</span><span>now</span></div>
<div class="grid">
<div class="card"><h3>Forwarding</h3>{rows(frows, 'No partners yet (needs sysop mail login)')}</div>
<div class="card"><h3>Neighbours</h3>{rows(rrows, 'No routes')}</div>
<div class="card"><h3>Latest users</h3>{rows(urows, 'No BBS user connects in the last %d days%s' % (LOG_BACKFILL_DAYS, ' (VHF quiet)' if vhf_cls != 'ok' else ''))}</div>
<div class="card"><h3>Heard on IP &middot; port {IP_PORT}</h3>{rows(heard_rows(IP_PORT), 'Nothing heard')}</div>
<div class="card"><h3>Heard on VHF &middot; port {VHF_PORT}</h3>{rows(heard_rows(VHF_PORT), 'Nothing heard')}</div>
<div class="card"><h3>Your mail</h3>{rows(mrows, 'No personal mail')}</div>
<div class="card"><h3>Recent alerts</h3>{rows(erows, 'No alerts in the last 24 hours')}</div>
<div class="card"><h3>{pi_title}</h3>{rows(pirows, 'No Pi stats yet: install pi-stats on the Pi (%s)' % e(PI_STATS_URL))}</div>
{radio_card()}</div>
<div class="foot"><span>Page {e(fmt_ts(now))} &middot; refreshes every minute</span></div>
</div></body></html>"""


# ---------------------------------------------------------------- kiosk view (1280x400 rack touchscreen on the Pi)

KCSS = """
*{box-sizing:border-box}
html,body{margin:0;height:100%;overflow:hidden;cursor:none;user-select:none;-webkit-user-select:none}
body{background:#0b1118;color:#d7dee8;font:15px/1.3 -apple-system,Segoe UI,Helvetica,Arial,sans-serif}
#k{height:100vh;padding:8px 10px;display:flex;flex-direction:column;gap:6px}
.hd{display:flex;align-items:center;gap:14px;height:56px}
.vd{display:flex;align-items:center;gap:12px;min-width:390px;padding:4px 14px 4px 8px;border-radius:12px;background:#121b26;border:1px solid #1f2b3a;height:56px}
.vd.v-bad{border-color:#ef4444;background:#2a1215}.vd.v-warn{border-color:#b45309;background:#24190a}.vd.v-ok{border-color:#166534}
.vt{font-weight:800;font-size:25px;letter-spacing:.5px;white-space:nowrap}
.sm{display:block;color:#7d8a9c;font-size:12.5px;white-space:nowrap}
.id{flex:1;min-width:0}
.call{font:700 30px/1 ui-monospace,Menlo,Consolas,monospace;letter-spacing:1px}
.clk{text-align:right}
#clk{font:700 40px/1 ui-monospace,Menlo,Consolas,monospace}
.led{display:inline-block;width:13px;height:13px;border-radius:50%;flex:none}
.led.big{width:34px;height:34px}
.ok{background:radial-gradient(circle at 35% 35%,#b8ffcf,#22c55e 55%,#15803d);box-shadow:0 0 10px #22c55e88}
.warn{background:radial-gradient(circle at 35% 35%,#fff1b8,#f59e0b 55%,#b45309);box-shadow:0 0 10px #f59e0b88}
.bad{background:radial-gradient(circle at 35% 35%,#ffc9c9,#ef4444 55%,#991b1b);box-shadow:0 0 12px #ef4444aa;animation:pulse 1.2s infinite}
.info{background:radial-gradient(circle at 35% 35%,#cfe6ff,#3b82f6 55%,#1d4ed8);box-shadow:0 0 10px #3b82f688}
.idle{background:#3a4656;box-shadow:none}
@keyframes pulse{50%{opacity:.35}}
.lamps{display:grid;grid-template-columns:repeat(6,1fr);gap:6px}
.lamp{background:#121b26;border:1px solid #1f2b3a;border-radius:10px;padding:7px 10px;display:flex;gap:10px;align-items:center;min-width:0}
.lamp b{display:block;font-size:12px;letter-spacing:1px;color:#9fb0c4}
.lamp .v{display:block;font-size:14px;color:#e8eef6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lamp>div{min-width:0}
.strip{display:flex;gap:2px;height:12px}
.strip i{flex:1;border-radius:2px;box-shadow:none;animation:none}
.strip i.ok{background:#16a34a}.strip i.warn{background:#d97706}.strip i.bad{background:#dc2626}.strip i.idle{background:#1f2a38}
.cards{flex:1;display:grid;grid-template-columns:repeat(5,1fr) 1.25fr;gap:6px;min-height:0}
.pl{flex:1;font-size:14px;color:#c4cfdc}
.card{background:#121b26;border:1px solid #1f2b3a;border-radius:10px;padding:6px 9px;overflow:hidden;min-width:0}
.card h3{margin:0 0 4px;font-size:12px;letter-spacing:1px;color:#9fb0c4;font-weight:600;text-transform:uppercase;white-space:nowrap}
.row{display:flex;align-items:center;gap:7px;padding:5px 0;border-top:1px solid #1a2430;white-space:nowrap}
.row:first-of-type{border-top:0}
.c{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:16px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis}
.a{color:#8a97a8;font-size:13.5px}
.q{font-size:11px;border-radius:8px;padding:0 6px;background:#4a3208;color:#fcd38d}
.empty{color:#5f6d80;font-size:12.5px;padding:3px 0;white-space:normal}
#dim{position:fixed;inset:-10px;background:#000;opacity:0;pointer-events:none;transition:opacity 4s;z-index:9}
#k{transition:transform 2s}
#off{display:none;position:fixed;left:0;right:0;bottom:0;background:#7f1d1d;color:#fff;font-weight:700;text-align:center;padding:6px;font-size:15px}
"""


def kiosk_inner(m):
    now = m["now"]
    S = m["S"]
    info = m["info"]

    def card(title, items, empty, n=6):
        body = "".join(items[:n]) if items else '<div class="empty">%s</div>' % e(empty)
        return '<div class="card"><h3>%s</h3>%s</div>' % (title, body)

    def row(cls, call, right, extra=""):
        return '<div class="row">%s<span class="c">%s</span>%s<span class="a">%s</span></div>' % (
            led(cls), e(call), extra, e(right))

    st = lambda n: (m["alerts"].get(n) or {}).get("state", "unknown")
    fw = []
    for p in m["partners"]:
        fr = m["fwdrows"].get(p, {})
        good = max(fr.get("last_ok") or 0, fr.get("last_incoming") or 0) or None
        s_ = st("forward:" + p)
        q = S["fwdq"].get(p, 0)
        if p in m["paused"]:
            fw.append(row("warn", p, "paused", '<span class="q">%d</span>' % q if q else ""))
            continue
        fw.append(row({"ok": "ok", "stalled": "warn", "refused": "warn"}.get(s_, "idle"), p,
                      short_ago(good) if good else "none", '<span class="q">%d</span>' % q if q else ""))
    nb = []
    for call, (lvl_, ts_, lk_) in sorted(m["neigh"].items(), key=lambda kv: -(kv[1][1] or 0)):
        nb.append(row(lvl_, call, "linked" if lk_ else (short_ago(ts_) if ts_ else "never")))

    def heard(port):
        out = []
        for r in m["heard"][port]:
            lk = (r["call"].upper(), str(port)) in m["active_exact"]
            out.append(row("ok" if lk else ("info" if now - r["last_heard"] < 3600 else "idle"),
                           r["call"], short_ago(r["last_heard"])))
        return out

    us = [row("ok", u.get("Call", ""), "now") for u in S["users"]
          if base_call(u.get("Call")) not in m["not_users"]]
    us += [row("info" if now - r["ts"] < 86400 else "idle", r["call"],
               datetime.fromtimestamp(r["ts"], DISPLAY_TZ).strftime("%d %b %H:%M")) for r in m["users"]]
    ev = [row({"up": "ok", "ok": "ok", "down": "bad", "stalled": "warn", "refused": "warn"}.get(r["state"], "idle"),
              "%s %s" % (r["name"].replace("forward:", ""), r["state"]), short_ago(r["ts"])) for r in m["events"]]

    def short(k_, v_):
        v_ = v_.replace("under-voltage", "low volts").replace(" since boot", " earlier").replace(" pending", "")
        if k_ == "Backup":
            v_ = " &middot; ".join(v_.split(" &middot; ")[:2]).replace(" ago", "")
        return {"SD card": "SD", "Updates": "Updates"}.get(k_, k_), v_.replace("% used", "%")
    pk = ['<div class="row">%s<span class="pl">%s</span><span class="a">%s</span></div>' % ((led(l_),) + tuple(
          e(x) if i == 0 else x for i, x in enumerate(short(k_, v_)))) for l_, k_, v_ in m["pi_rows"] if k_ != "Mem/load"]
    lamps = "".join('<div class="lamp">%s<div><b>%s</b><span class="v">%s</span></div></div>' % (led(c_), n, v)
                    for n, c_, v in m["lamps"] if n not in ("ALERTS", "MAIL", "RADIO"))
    ncol = 6
    if ha_on() and HA_POWER:
        pw, sw = _HA["power"], _HA["switch"]
        if sw == "off":
            cls, txt = "warn", "mains off"
        elif _HA["err"] or pw is None:
            cls, txt = "idle", "no reading"
        elif pw >= HA_TX_WATTS:
            cls, txt = "info", "TX &middot; %.0f W" % pw
        elif pw < HA_LOW_WATTS:
            cls, txt = "warn", "low &middot; radio off? &middot; %.0f W" % pw
        else:
            cls, txt = "ok", "RX ok &middot; %.0f W" % pw
        lamps += '<div class="lamp">%s<div><b>RADIO</b><span class="v">%s</span></div></div>' % (led(cls), txt)
        ncol = 7
    vcls = m["vcls"]
    nowdt = datetime.fromtimestamp(now, DISPLAY_TZ)
    return (
        '<div class="hd"><div class="vd v-%s">%s<div><span class="vt">%s</span><span class="sm">%s</span></div></div>'
        '<div class="id"><span class="call">%s</span><span class="sm">%s &middot; %s &middot; v%s</span></div>'
        '<div class="clk"><span id="clk">%s</span><span class="sm" id="dt">%s</span></div></div>'
        '<div class="lamps" style="grid-template-columns:repeat(%d,1fr)">%s</div><div class="strip">%s</div><div class="cards">%s%s%s%s%s%s</div>'
        '<span id="lvl" data-l="%s" data-s="%s" hidden></span>'
    ) % (vcls, led(vcls, True), e(m["verdict"]), m["checked"],
         e(info.get("NodeCall", NODE_NAME)), e(info.get("Alias", "")), e(info.get("Locator", "")),
         e(info.get("Version", "?")), nowdt.strftime("%H:%M"), nowdt.strftime("%a %d %b"),
         ncol, lamps, "".join(m["slots"]),
         card("Forwarding", fw, "No partners yet"),
         card("Heard IP &middot; port %s" % e(IP_PORT), heard(IP_PORT), "Nothing heard", 5),
         card("Heard VHF &middot; port %s" % e(VHF_PORT), heard(VHF_PORT), "Nothing heard (radio off?)", 5),
         card("Latest users", us, "No user connects lately", 5),
         card("Recent alerts", ev, "No alerts in the last 24 h", 5),
         card("Raspberry Pi", pk, "No Pi stats yet: run the pi-stats paste on the Pi", 8),
         vcls, e(screen_mode()))


KJS = """
var TZ = '%s', fails = 0, loaded = Date.now();
function tick() {
  var d = new Date(), c = document.getElementById('clk'), t = document.getElementById('dt');
  if (c) c.textContent = d.toLocaleTimeString('en-GB', {hour: '2-digit', minute: '2-digit', timeZone: TZ});
  if (t) t.textContent = d.toLocaleDateString('en-GB', {weekday: 'short', day: '2-digit', month: 'short', timeZone: TZ});
}
function load() {
  if (Date.now() - loaded > 6 * 3600 * 1000) { location.reload(); return; }
  fetch('/kiosk?part=1', {cache: 'no-store'}).then(function (r) {
    if (!r.ok) throw new Error(r.status); return r.text();
  }).then(function (t) {
    document.getElementById('k').innerHTML = t; fails = 0; tick(); dim();
    document.getElementById('off').style.display = 'none';
  }).catch(function () {
    fails += 1;
    if (fails >= 2) document.getElementById('off').style.display = 'block';
  });
}
document.addEventListener('contextmenu', function (ev) { ev.preventDefault(); });
// Night dimming and pixel shift, set by the Pi in the page address:
//   /kiosk?sun=51.50,-0.12&dim=25&touch=5&shift=3      dim from sunset to sunrise at that latitude,longitude
//   /kiosk?dim_from=22:00&dim_to=07:00&dim=25          or between fixed times
//   dim = night brightness in percent, touch = minutes bright after a touch, shift = minutes between pixel shifts
var P = new URLSearchParams(location.search), touched = 0, step = 0;
var DFROM = P.get('dim_from') || '', DTO = P.get('dim_to') || '';
var SUN = (P.get('sun') || '').split(',').map(parseFloat), SUNOFF = parseFloat(P.get('sun_offset') || '0') || 0;
var DIM = Math.min(100, Math.max(5, parseInt(P.get('dim') || '100', 10) || 100));
var SHIFT = parseFloat(P.get('shift') || '0') || 0;
var TOUCH = (parseFloat(P.get('touch') || '5') || 5) * 60000;
function hm(d) { return d.toLocaleTimeString('en-GB', {hour: '2-digit', minute: '2-digit', hour12: false, timeZone: TZ}); }
function suntimes(now, lat, lon) {
  // sunrise equation (about 2 minutes accuracy); returns [rise, set] in ms for today's UTC date
  var r = Math.PI / 180, day = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  var n = Math.ceil(day / 86400000 + 2440587.5 - 2451545.0 + 0.0008), js = n - lon / 360;
  var M = (357.5291 + 0.98560028 * js) %% 360;
  var C = 1.9148 * Math.sin(M * r) + 0.02 * Math.sin(2 * M * r) + 0.0003 * Math.sin(3 * M * r);
  var L = (M + C + 180 + 102.9372) %% 360;
  var jt = 2451545.0 + js + 0.0053 * Math.sin(M * r) - 0.0069 * Math.sin(2 * L * r);
  var sd = Math.sin(L * r) * Math.sin(23.4397 * r), cd = Math.cos(Math.asin(sd));
  var cw = (Math.sin(-0.833 * r) - Math.sin(lat * r) * sd) / (Math.cos(lat * r) * cd);
  var w = Math.acos(Math.max(-1, Math.min(1, cw))) / r / 360;
  var ms = function (j) { return (j - 2440587.5) * 86400000; };
  return [ms(jt - w), ms(jt + w)];
}
function night() {
  if (DIM >= 100) return false;
  var now = new Date();
  if (SUN.length === 2 && !isNaN(SUN[0]) && !isNaN(SUN[1])) {
    var st = suntimes(now, SUN[0], SUN[1]), t = now.getTime(), off = SUNOFF * 60000;
    return t < st[0] - off || t >= st[1] + off;
  }
  if (!DFROM || !DTO) return false;
  var h = hm(now);
  return DFROM <= DTO ? (h >= DFROM && h < DTO) : (h >= DFROM || h < DTO);
}
function suninfo() {
  if (SUN.length !== 2 || isNaN(SUN[0])) return '';
  var st = suntimes(new Date(), SUN[0], SUN[1]);
  return 'sunrise ' + hm(new Date(st[0])) + ' / sunset ' + hm(new Date(st[1]));
}
function dim() {
  // screen mode from the dashboard's Control tab: normal (night dimming), bright, dim, off.
  // A touch or an amber/red board always brings it back to full brightness for a while.
  var l = document.getElementById('lvl'), lv = l ? l.getAttribute('data-l') : 'ok';
  var mode = l ? (l.getAttribute('data-s') || 'normal') : 'normal';
  var alert = lv === 'bad' || lv === 'warn' || document.getElementById('off').style.display === 'block';
  var awake = alert || Date.now() - touched < TOUCH, op = 0;
  var dv = DIM < 100 ? DIM : 25;
  if (mode === 'off') op = awake ? 0 : 1;
  else if (mode === 'dim') op = awake ? 0 : 1 - dv / 100;
  else if (mode === 'bright') op = 0;
  else op = night() && !awake ? 1 - DIM / 100 : 0;
  document.getElementById('dim').style.opacity = op.toFixed(2);
}
var OFFS = [[0, 0], [3, 0], [3, 3], [0, 3], [-3, 3], [-3, 0], [-3, -3], [0, -3], [3, -3]];
function shift() {
  step = (step + 1) %% OFFS.length;
  document.getElementById('k').style.transform = 'translate(' + OFFS[step][0] + 'px,' + OFFS[step][1] + 'px)';
}
document.addEventListener('pointerdown', function () { touched = Date.now(); dim(); });
if (SHIFT > 0) setInterval(shift, SHIFT * 60000);
setInterval(dim, 10000);
setInterval(tick, 5000); setInterval(load, 30000); tick(); dim();
document.title += ' ' + suninfo();
"""


def render_kiosk(part=False):
    m = status_model()
    inner = kiosk_inner(m)
    if part:
        return inner
    return ('<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=1280,height=400,initial-scale=1,user-scalable=no">'
            '<link rel="icon" href="%s"><title>%s kiosk</title><style>%s</style></head>'
            '<body><div id="k">%s</div><div id="off">Dashboard not reachable - showing the last known state</div><div id="dim"></div>'
            '<script>%s</script></body></html>') % (m["fav"], e(NODE_NAME), KCSS, inner, KJS % str(DISPLAY_TZ))


def kiosk_json():
    """Small status summary for the Pi's screen-wake script."""
    m = status_model()
    return json.dumps({"node": NODE_NAME, "level": m["vcls"], "verdict": m["verdict"],
                       "users_now": m["users_now"], "last_poll": m["S"].get("last_poll") or 0, "screen": screen_mode(),
                       "time": int(time.time())})



# ---------------------------------------------------------------- mail tab (BPQ's own POP3 + SMTP server)

import poplib
import base64
from email.parser import BytesParser
from email import policy as email_policy

MAIL_HOST = env("MAIL_HOST", urllib.parse.urlparse(BPQ_URL).hostname or "")
MAIL_POP3_PORT = env_int("MAIL_POP3_PORT", 8110)      # BBS Main Configuration > POP3 Port
MAIL_SMTP_PORT = env_int("MAIL_SMTP_PORT", 8025)      # BBS Main Configuration > SMTP Port
MAIL_FROM_BBS = env("MAIL_FROM_BBS", NODE_NAME)
_INBOX = {"ts": 0, "items": [], "err": ""}

MCSS = """
.mail{display:grid;grid-template-columns:minmax(300px,1fr) 2fr;gap:10px}
@media(max-width:800px){.mail{grid-template-columns:1fr}}
.mlist a{display:flex;gap:8px;align-items:center;padding:6px 4px;border-top:1px solid #1c2633;color:#d7dee8;text-decoration:none}
.mlist a:hover,.mlist a.sel{background:#1c2a3b}
.mlist .s{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
pre.body{white-space:pre-wrap;font:13px/1.45 ui-monospace,Menlo,Consolas,monospace;background:#0f1822;border:1px solid #1f2b3a;border-radius:8px;padding:12px;margin:8px 0;max-height:60vh;overflow:auto}
.hdr{font-size:13px;color:#9fb0c4}.hdr b{color:#e8eef6;font-weight:600}
form.compose label{display:block;font-size:12px;color:#9fb0c4;margin:8px 0 3px;letter-spacing:.5px}
form.compose input,form.compose select,form.compose textarea{width:100%;background:#0f1822;color:#e8eef6;border:1px solid #2c3d52;border-radius:6px;padding:8px;font:14px ui-monospace,Menlo,Consolas,monospace}
form.compose textarea{min-height:320px;resize:vertical}
.btn{display:inline-block;background:#2456c4;color:#fff;border:0;border-radius:8px;padding:9px 18px;font-weight:600;font-size:14px;cursor:pointer;text-decoration:none;margin-right:6px}
.btn.alt{background:#1d2a3a;border:1px solid #2c3d52;color:#cfe0f5}
.note{background:#151f2b;border:1px solid #2c3d52;border-radius:8px;padding:10px 14px;font-size:13px;line-height:1.5}
.okmsg{color:#86efac}.errmsg{color:#fca5a5}
.nav a.on{background:#2456c4;border-color:#2456c4;color:#fff}
.chips{display:flex;flex-wrap:wrap;gap:5px;margin:4px 0 8px}
.chip{font-size:12px;padding:3px 9px;border-radius:12px;border:1px solid #2c3d52;color:#cfe0f5;text-decoration:none}
.chip.on{background:#2456c4;border-color:#2456c4;color:#fff}
.mlist .tag{font-size:11px;color:#9fb0c4;border:1px solid #2c3d52;border-radius:4px;padding:0 5px}
"""


def _decode_body(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("latin-1")


def send_bbs_message(to, subject, body, kind="P"):
    """Hands a message to BPQ's SMTP server as BBS_USER. To is CALL or CALL@BBS (or TOPIC@AREA
    for a bulletin); BPQ turns 'bull/' into a bulletin."""
    to = to.strip().upper()
    if not re.match(r"^[A-Z0-9/#.\-]+(@[A-Z0-9#.\-]+)?\Z", to):
        raise RuntimeError("address should look like N0CALL or N0CALL@N0BBS")
    rcpt = ("bull/" + to) if kind == "B" else to
    subject = " ".join(subject.split())[:60]
    lines = [l.rstrip() for l in body.replace("\r\n", "\n").split("\n")]
    text = ("From: %s@%s\r\nTo: %s\r\nSubject: %s\r\n\r\n%s\r\n"
            % (BBS_USER.upper(), MAIL_FROM_BBS, rcpt, subject, "\r\n".join(lines)))
    # BPQ's SMTP server only understands upper-case commands (EHLO, DATA, QUIT), and Python's
    # smtplib sends lower case, so the conversation is driven by hand with docmd
    s = smtplib.SMTP(MAIL_HOST, MAIL_SMTP_PORT, timeout=30)
    try:
        code, _ = s.docmd("EHLO", "linbpq-dashboard")
        if code != 250:
            raise RuntimeError("SMTP EHLO refused (%s)" % code)
        # BPQ only offers AUTH LOGIN and expects user and password as two separate answers
        code, _ = s.docmd("AUTH", "LOGIN")
        if code != 334:
            raise RuntimeError("SMTP AUTH not offered (%s)" % code)
        code, _ = s.docmd(base64.b64encode(BBS_USER.encode()).decode())
        code, resp = s.docmd(base64.b64encode(BBS_PASS.encode()).decode())
        if code != 235:
            raise RuntimeError("SMTP login refused for %s (%s %s)" % (BBS_USER, code, resp.decode(errors="replace")))
        for cmd, arg in (("MAIL", "FROM:<%s@%s>" % (BBS_USER.upper(), MAIL_FROM_BBS)), ("RCPT", "TO:<%s>" % rcpt), ("DATA", "")):
            code, resp = s.docmd(cmd, arg) if arg else s.docmd(cmd)
            if code not in (250, 354):
                raise RuntimeError("SMTP %s refused (%s %s)" % (cmd, code, resp.decode(errors="replace")))
        # BPQ does not undo dot-stuffing, so only a line that is a lone "." (end of message) is changed
        data = "\r\n".join(" ." if l == "." else l for l in text.rstrip("\r\n").split("\r\n"))
        s.send(data.encode("latin-1", errors="replace") + b"\r\n.\r\n")
        code, resp = s.getreply()
        if code != 250:
            raise RuntimeError("SMTP message not accepted (%s %s)" % (code, resp.decode(errors="replace")))
    finally:
        try:
            s.docmd("QUIT")
            s.close()
        except Exception:
            pass
    with LOCK:
        STATE["msgs_ts"] = 0
    log("BBS message sent to", rcpt, "subject:", subject)


def diag(what, st, rh, text):
    hdrs = "\n".join("%s: %s" % kv for kv in (rh.items() if rh else []))
    return "%s -> HTTP %s, %d bytes\n%s\n\n%r" % (what, st, len(text or ""), hdrs, (text or "")[:2500])


def wm_signon():
    body = ("user=%s&password=%s" % (BBS_USER, BBS_PASS)).encode("latin-1", errors="replace")
    st, text, rh = CLIENT.request("/WebMail/Signon", data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"}, deflate=True)
    m = re.search(r"[?&](W[0-9A-Fa-f]{8})(?![0-9A-Fa-f])", text)
    if st != 200 or not m:
        CLIENT.raw("bulletin_webmail_signon", diag("POST /WebMail/Signon", st, rh, text))
        if "action=/WebMail/Signon" in text:
            raise RuntimeError("WebMail sign-in page came back for %s (the password in Mail Mgmt > Users "
                               "for %s may differ from BBS_PASS)" % (BBS_USER, BBS_USER))
        raise RuntimeError("WebMail sign-on gave an unexpected reply (HTTP %s)" % st)
    _WM.update(key=m.group(1), ts=time.time())
    log("WebMail session opened as", BBS_USER)


def _parse_wm_text(raw):
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    hdr, _sep, body = raw.partition("\n\n")
    fields = {}
    for l in hdr.split("\n"):
        k, _c, v = l.partition(":")
        fields[k.strip().lower()] = v.strip()
    body = re.sub(r"\n*\[End of Message #\d+ from [^\]]*\]\s*\Z", "", body)
    return fields, body.strip("\n")


def _to_text(raw_latin1):
    b = raw_latin1.encode("latin-1")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return raw_latin1


def mm_read(num, bid):
    """Reads a message through the node's Mail Mgmt pages using the sysop node sign-in (the same
    one used for the logs): /Mail/Header opens a mail session, /Mail/MsgDetails selects the message
    and /Mail/SaveMessage returns it as plain text. Nothing is changed on the BBS."""
    if not (NODE_USER and NODE_PASS):
        raise RuntimeError("NODE_USER / NODE_PASS not set")
    for attempt in (1, 2):
        if not _MM["key"]:
            if not CLIENT.cookie and not CLIENT.node_login():
                raise RuntimeError("node sign-in failed for %s" % NODE_USER)
            st, text, rh = CLIENT.request("/Mail/Header", headers={"Cookie": "BPQSessionCookie=%s" % CLIENT.cookie}, deflate=True)
            m = re.search(r"[?&](M[0-9A-Fa-f]{12})(?![0-9A-Fa-f])", text)
            if not m:
                CLIENT.raw("bulletin_mailmgmt", diag("GET /Mail/Header", st, rh, text))
                CLIENT.cookie = None
                if attempt == 1:
                    continue
                raise RuntimeError("Mail Mgmt did not open a session (HTTP %s)" % st)
            _MM["key"] = m.group(1)
            log("Mail Mgmt session opened")
        key = _MM["key"]
        st, det, _ = CLIENT.request("/Mail/MsgDetails?%s" % key, data=str(int(num)).encode(),
                                    headers={"Content-Type": "text/plain"}, deflate=True)
        if bid and bid not in det:
            CLIENT.raw("bulletin_mailmgmt", "HTTP %s /Mail/MsgDetails %s\n\n%s" % (st, num, det[:3000]))
            _MM["key"] = ""          # session lost (LinBPQ restarted?) - open a new one once
            if attempt == 1:
                continue
            raise RuntimeError("Mail Mgmt could not select message %s (HTTP %s)" % (num, st))
        st, txt, _ = CLIENT.request("/Mail/SaveMessage?%s" % key, deflate=True)
        txt = _to_text(txt)
        if not txt.startswith("From:") or (bid and ("Bid: %s" % bid) not in txt[:2000]):
            CLIENT.raw("bulletin_mailmgmt", "HTTP %s /Mail/SaveMessage %s\n\n%s" % (st, num, txt[:3000]))
            raise RuntimeError("unexpected reply from Mail Mgmt for message %s (HTTP %s)" % (num, st))
        return txt
    raise RuntimeError("Mail Mgmt session could not be opened")


def mail_ready():
    return bool(BBS_USER and BBS_PASS)


# ---------------------------------------------------------------- mail client
# Lists come from the mail API (/api/v1/mail/msgs, refreshed on demand). Reading and killing go
# through WebMail signed in as BBS_USER, so the BBS itself records it: reading personal mail to
# BBS_USER or SYSOP marks it read (status Y) and Kill flags the message K, exactly as in WebMail.
# Sending (new, reply, forward) goes through BPQ's SMTP server as BBS_USER.
#
# Two LinBPQ quirks are guarded against here (both crash LinBPQ 6.0.24/6.0.25):
#  * asking WebMail for a message number that does not exist, so only numbers from a fresh list are used;
#  * a WebMail Kill before any message has been shown since LinBPQ started, so each kill shows the
#    message first and only kills it if it came back.

BULL_AREA = env("BULL_AREA", "GBR")
MAIL_PAGE_SIZE = env_int("MAIL_PAGE_SIZE", 100)
_WM = {"key": "", "ts": 0}
_WM_LOCK = threading.Lock()
_API_LOCK = threading.Lock()
_MSG_CACHE = {}
_MM = {"key": ""}
JOB = {"running": False, "total": 0, "done": 0, "failed": 0, "note": "", "ts": 0, "err": ""}
FOLDERS = (("inbox", "Personal"), ("sent", "Sent"), ("bulls", "Bulletins"), ("all", "All mail"))


def refresh_msgs(max_age=30):
    """Fetches the message list from the mail API unless the copy we have is younger than max_age."""
    with LOCK:
        age = time.time() - STATE.get("msgs_ts", 0)
    if age < max_age:
        return
    with _API_LOCK:
        with LOCK:
            if time.time() - STATE.get("msgs_ts", 0) < max_age:
                return
        data = CLIENT.mail("msgs", "mail_msgs")
        msgs = data.get("msgs", []) if isinstance(data, dict) else []
        for m in msgs:
            m["subject"] = html.unescape(m.get("subject", ""))
        with LOCK:
            STATE["msgs"] = msgs
            STATE["msgs_ts"] = time.time()


def find_msg(num):
    with LOCK:
        return next((m for m in STATE.get("msgs") or [] if str(m.get("id")) == str(num)), None)


def set_local_status(num, status):
    with LOCK:
        for m in STATE.get("msgs") or []:
            if str(m.get("id")) == str(num):
                m["status"] = status


def me_calls():
    return {base_call(BBS_USER), "SYSOP"} | set(PERSONAL_CALLS)


def in_folder(m, folder):
    if m.get("status") in ("K", "D"):
        return False
    t = m.get("type")
    if folder == "bulls":
        return t == "B"
    if folder == "sent":
        return base_call(m.get("from")) == base_call(BBS_USER)
    if folder == "inbox":
        return t in ("P", "T") and base_call(m.get("to")) in me_calls()
    return True


def chip_of(m, folder):
    if folder == "bulls":
        return (m.get("to") or "?").upper()
    if held_notice(m):
        return "Held notices"
    if (m.get("from") or "").upper() == "SYSTEM":
        return "System"
    return "Personal" if m.get("type") == "P" else "Traffic"


def folder_list(folder, chip="", q=""):
    with LOCK:
        msgs = list(STATE.get("msgs") or [])
    sel = [m for m in msgs if in_folder(m, folder)]
    sel.sort(key=lambda m: -int(m.get("id", 0) or 0))
    chips = {}
    for m in sel:
        c = chip_of(m, folder)
        chips[c] = chips.get(c, 0) + 1
    if chip:
        sel = [m for m in sel if chip_of(m, folder) == chip]
    if q:
        ql = q.lower()
        sel = [m for m in sel if ql in ("%s %s %s %s" % (m.get("from"), m.get("to"), m.get("subject"), m.get("id"))).lower()]
    return sel, chips


def wm_get(path):
    """GET a WebMail page, putting the session key where path says KEY; signs on (again) when
    needed. Callers hold _WM_LOCK."""
    for attempt in (1, 2):
        if not _WM["key"] or time.time() - _WM["ts"] > 900:     # BPQ drops idle sessions after 20 min
            wm_signon()
        st, text, _ = CLIENT.request(path.replace("KEY", _WM["key"]), deflate=True)
        if "action=/WebMail/Signon" in text:                    # session lost (LinBPQ restarted?)
            _WM["key"] = ""
            continue
        _WM["ts"] = time.time()
        return _to_text(text)
    raise RuntimeError("could not keep a WebMail session open")


def _wm_message_text(text):
    m = re.search(r'<(textarea|div)\s+id="txt"[^>]*>', text, re.I)
    if not m:
        return None
    rest = text[m.end():]
    if m.group(1).lower() == "textarea":
        return rest[:rest.rfind("</textarea>")] if "</textarea>" in rest else rest
    end = re.search(r"\[End of Message #\d+ from [^\]]*\]", rest)       # HTML message shown as a div
    raw = rest[:end.end()] if end else rest
    raw = html.unescape(re.sub(r"(?i)<br\s*/?>|</p>", "\n", raw))
    return re.sub(r"<[^>]+>", "", raw)


def wm_show(num):
    """Shows message num in WebMail (this is what marks personal mail read on the BBS).
    Returns the raw text block, or raises. num must come from a fresh list."""
    text = wm_get("/WebMail/WM?KEY&%d" % int(num))
    raw = _wm_message_text(text)
    if raw is None:
        raise RuntimeError("WebMail did not return message %s" % num)
    return raw


def read_msg(num):
    num = int(num)
    h = find_msg(num)
    if not h:
        refresh_msgs(0)
        h = find_msg(num)
    if not h or h.get("status") in ("K", "D"):
        raise RuntimeError("message %d is not in the current list (killed or removed?)" % num)
    mine = base_call(h.get("to")) in (base_call(BBS_USER), "SYSOP")
    if num in _MSG_CACHE and not (mine and h.get("status") == "N"):
        return _MSG_CACHE[num]
    raw, errors = None, []
    with _WM_LOCK:
        try:
            raw = wm_show(num)
        except Exception as ex:
            errors.append("WebMail: %s" % ex)
    if raw is None:                       # read-only fallback through Mail Mgmt (sysop node login)
        try:
            with _WM_LOCK:
                raw = mm_read(num, h.get("mid", ""))
        except Exception as ex:
            errors.append("Mail Mgmt: %s" % ex)
            raise RuntimeError("; ".join(errors))
    elif mine and h.get("status") == "N":
        set_local_status(num, "Y")
    fields, body = _parse_wm_text(raw)
    res = {"id": num, "from": fields.get("from") or h.get("from", ""), "to": fields.get("to") or h.get("to", ""),
           "date": fields.get("date/time", ""), "bid": fields.get("bid") or h.get("mid", ""),
           "subject": fields.get("title") or h.get("subject", ""), "type": h.get("type", ""),
           "status": h.get("status", ""), "body": body}
    if len(_MSG_CACHE) > 300:
        _MSG_CACHE.clear()
    _MSG_CACHE[num] = res
    return res


def kill_one(num):
    """Kills one message through WebMail, as BBS_USER. Shows it first (see the note above)."""
    with _WM_LOCK:
        wm_show(num)
        text = wm_get("/WebMail/WMDel/%d?KEY" % int(num))
    if re.search(r"Message #%d Killed" % int(num), text):
        set_local_status(num, "K")
        _MSG_CACHE.pop(int(num), None)
        return True
    if "Not your message" in text:
        raise RuntimeError("the BBS says message %s is not yours to kill (is %s a BBS sysop?)" % (num, BBS_USER))
    raise RuntimeError("no confirmation from the BBS for message %s" % num)


def _kill_job(ids, folder, chip, q):
    try:
        refresh_msgs(0)
        rounds = 0
        while True:
            if ids is None:                   # "kill all shown": take whatever still matches
                todo = [int(m["id"]) for m in folder_list(folder, chip, q)[0]]
            else:
                todo = [int(i) for i in ids if find_msg(i) and find_msg(i).get("status") not in ("K", "D")]
            with LOCK:
                JOB["total"] = JOB["done"] + JOB["failed"] + len(todo)
            if not todo:
                break
            for n in todo:
                if not JOB["running"]:
                    break
                try:
                    kill_one(n)
                    JOB["done"] += 1
                except Exception as ex:
                    JOB["failed"] += 1
                    JOB["err"] = str(ex)
                    if "not yours" in str(ex):
                        JOB["running"] = False
            if ids is not None or not JOB["running"]:
                break
            rounds += 1
            if rounds >= 10:                  # the API lists about 1300 messages; older ones appear as these go
                break
            with LOCK:
                STATE["msgs_ts"] = 0
            refresh_msgs(0)
    except Exception as ex:
        JOB["err"] = str(ex)
    finally:
        with LOCK:
            STATE["msgs_ts"] = 0
        JOB["running"] = False
        JOB["ts"] = time.time()
        log("kill job finished: %d killed, %d failed %s" % (JOB["done"], JOB["failed"], JOB["err"]))


def start_kill(ids, folder="inbox", chip="", q="", note=""):
    if JOB["running"]:
        raise RuntimeError("a kill is already running")
    JOB.update(running=True, total=len(ids) if ids else 0, done=0, failed=0, note=note, ts=time.time(), err="")
    threading.Thread(target=_kill_job, args=(ids, folder, chip, q), daemon=True).start()


# ---------------------------------------------------------------- mail pages

MCSS2 = """
.mail{display:grid;grid-template-columns:minmax(380px,1.1fr) 2fr;gap:10px}
@media(max-width:900px){.mail{grid-template-columns:1fr}}
.mrow{display:flex;gap:8px;align-items:center;padding:5px 4px;border-top:1px solid #1c2633}
.mrow:hover,.mrow.sel{background:#1c2a3b}
.mrow a{display:flex;gap:8px;align-items:center;flex:1;min-width:0;color:#d7dee8;text-decoration:none}
.mrow .c{width:78px;flex:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mrow .s{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mrow.unread .s,.mrow.unread .c{font-weight:700;color:#fff}
.mrow input{width:16px;height:16px;flex:none}
.mtools{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:4px 0 6px}
.mtools input[type=search]{flex:1;min-width:140px;background:#0f1822;color:#e8eef6;border:1px solid #2c3d52;border-radius:6px;padding:6px 8px}
.sbtn{background:#1d2a3a;border:1px solid #2c3d52;color:#cfe0f5;border-radius:6px;padding:5px 10px;font-size:13px;cursor:pointer;text-decoration:none}
.sbtn.red{background:#5b1d1d;border-color:#8a2c2c;color:#ffd7d7}
.btn.red{background:#8a2c2c}
.pager{display:flex;gap:6px;align-items:center;justify-content:space-between;margin-top:6px;font-size:13px;color:#9fb0c4}
.job{background:#151f2b;border:1px solid #2c3d52;border-radius:8px;padding:8px 12px;margin-bottom:8px;font-size:14px}
.bar{height:8px;background:#0f1822;border-radius:4px;overflow:hidden;margin-top:6px}.bar i{display:block;height:100%;background:#2456c4}
.st{font:11px ui-monospace,Menlo,monospace;color:#9fb0c4;width:14px;flex:none;text-align:center}
"""

MAIL_JS = """<script>
function selAll(cb){document.querySelectorAll('input.pick').forEach(function(x){x.checked=cb.checked});cnt()}
function cnt(){var n=document.querySelectorAll('input.pick:checked').length;var b=document.getElementById('killsel');if(b){b.textContent='Kill selected ('+n+')';b.disabled=!n}}
var lastPick=null;
document.addEventListener('click',function(ev){var t=ev.target;if(!t.classList||!t.classList.contains('pick'))return;
 var all=Array.prototype.slice.call(document.querySelectorAll('input.pick'));
 if(ev.shiftKey&&lastPick){var a=all.indexOf(lastPick),b=all.indexOf(t);for(var i=Math.min(a,b);i<=Math.max(a,b);i++)all[i].checked=t.checked}
 lastPick=t;cnt()});
</script>"""


def mail_qs(**kw):
    return urllib.parse.urlencode({k: v for k, v in kw.items() if v not in (None, "", 0, "0")})


def job_banner():
    if not JOB["ts"] or (not JOB["running"] and time.time() - JOB["ts"] > 120):
        return ""
    total = max(JOB["total"], JOB["done"] + JOB["failed"], 1)
    pct = int(100 * (JOB["done"] + JOB["failed"]) / total)
    if JOB["running"]:
        head = "Killing %s: %d of %d done" % (e(JOB["note"] or "messages"), JOB["done"] + JOB["failed"], total)
        stop = ('<form method="post" action="/mail/stop" style="display:inline;margin-left:10px">'
                '<button class="sbtn">Stop</button></form>')
    else:
        head = "Kill finished: %d killed%s" % (JOB["done"], ", %d failed" % JOB["failed"] if JOB["failed"] else "")
        stop = ""
    err = '<div class="errmsg">%s</div>' % e(JOB["err"]) if JOB["err"] else ""
    return '<div class="job">%s%s<div class="bar"><i style="width:%d%%"></i></div>%s</div>' % (head, stop, pct, err)


def mail_page(inner, title="Mail", tab="inbox", refresh=False):
    with LOCK:
        msgs = list(STATE.get("msgs") or [])
    unread = sum(1 for m in msgs if in_folder(m, "inbox") and m.get("status") == "N")
    nav = ['<a href="/">&larr; Status</a>']
    for f, label in FOLDERS:
        extra = " (%d)" % unread if f == "inbox" and unread else ""
        nav.append('<a href="/mail?f=%s"%s>%s%s</a>' % (f, ' class="on"' if tab == f else "", label, extra))
    nav.append('<a href="/mail/compose"%s>New message</a>' % (' class="on"' if tab == "new" else ""))
    nav.append('<a href="/winlink" target="_blank">Winlink</a>')
    nav.append('<a href="/chat">Chat</a>')
    nav.append('<a href="/term">Terminal</a>')
    nav.append('<a href="/control">Control</a>')
    nav.append('<a href="%s/WebMail" target="_blank">WebMail</a>' % e(BPQ_URL))
    meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{meta}
<title>{e(NODE_NAME)} {e(title)}</title><style>{SCSS}{MCSS}{MCSS2}</style></head><body><div class="wrap">
<div class="top"><span class="call">{e(NODE_NAME)}</span><span class="alias">mail &middot; signed in as {e(BBS_USER.upper())}</span></div>
<nav class="nav">{''.join(nav)}</nav>
{job_banner()}{inner}</div>{MAIL_JS}</body></html>"""


def setup_note():
    return """<div class="note"><b>Mail needs BBS_USER and BBS_PASS</b> (your BBS call and BBS password) in the compose.
Sending also needs BPQ's SMTP server: in <b>Mail Mgmt &gt; Configuration</b> set <b>SMTP Port</b> to 8025 and tick
<b>Enable Remote Access</b>, then restart LinBPQ. Kill and mark-read need BBS_USER to be a BBS sysop.</div>"""


def _status_led(m):
    st = m.get("status", "")
    if st == "N" and m.get("type") != "B":
        return led("info", title="unread")
    if st == "H":
        return led("warn", title="held")
    return led("idle", title={"Y": "read", "F": "forwarded", "\x24": "forwarded", "N": "new"}.get(st, st))


def render_mail(q):
    if not mail_ready():
        return mail_page(setup_note())
    folder = q.get("f") or ("bulls" if q.get("view") == "bulls" else "inbox")
    if folder not in dict(FOLDERS):
        folder = "inbox"
    chip, search, flash = q.get("t", ""), q.get("q", "").strip(), q.get("flash", "")
    sel = q.get("m") or q.get("b") or ""
    try:
        page = max(1, int(q.get("p", 1)))
    except ValueError:
        page = 1
    err = ""
    try:
        refresh_msgs(30)
    except Exception as ex:
        err = "Could not refresh the list: %s" % ex
    opened, open_err = None, None
    if sel:                                   # read first, so the list already shows it as read
        try:
            opened = read_msg(sel)
        except Exception as ex:
            open_err = ex
    items, chips = folder_list(folder, chip, search)
    with LOCK:
        ts = STATE.get("msgs_ts", 0)
    pages = max(1, (len(items) + MAIL_PAGE_SIZE - 1) // MAIL_PAGE_SIZE)
    page = min(page, pages)
    shown = items[(page - 1) * MAIL_PAGE_SIZE: page * MAIL_PAGE_SIZE]
    base = dict(f=folder, t=chip, q=search)

    chip_html = ['<a class="chip%s" href="/mail?%s">All &middot; %d</a>' % (
        "" if chip else " on", mail_qs(f=folder, q=search), sum(chips.values()))]
    for c, n in sorted(chips.items(), key=lambda x: (-x[1], x[0]))[:16]:
        chip_html.append('<a class="chip%s" href="/mail?%s">%s &middot; %d</a>' % (
            " on" if c == chip else "", mail_qs(f=folder, t=c, q=search), e(c), n))
    rows = []
    for m in shown:
        mid = str(m.get("id", ""))
        who = m.get("to") if folder == "sent" else m.get("from")
        tag = m.get("to", "") if folder in ("bulls", "all") else ""
        unread = m.get("status") == "N" and m.get("type") != "B" and folder != "sent"
        rows.append(
            '<div class="mrow%s%s"><input type="checkbox" class="pick" name="id" value="%s" form="killform">'
            '<a href="/mail?%s">%s<span class="mono c">%s</span><span class="s">%s</span>%s'
            '<span class="st" title="status">%s</span><span class="dim">%s</span></a></div>' % (
                " sel" if mid == sel else "", " unread" if unread else "", e(mid),
                mail_qs(m=mid, p=page, **base), _status_led(m), e(who or "?"), e(m.get("subject", "")),
                '<span class="tag">%s</span>' % e(tag) if tag else "", e(m.get("status", "")),
                e(short_ago(int(m.get("rcvd", 0) or 0)))))
    label = dict(FOLDERS)[folder]
    hidden = "".join('<input type="hidden" name="%s" value="%s">' % (k, e(v)) for k, v in base.items() if v)
    kill_all = ""
    if items and (len(items) > len(shown) or chip or search):
        kill_all = '<button class="sbtn red" formaction="/mail/killall">Kill all %d</button>' % len(items)
    if chip == "Held notices" or any(held_notice(m) for m in items[:200]):
        kill_all += ('<button class="sbtn red" formaction="/mail/killheld" title="Uses the BBS command line, so it also '
                     'reaches older notices this list can\'t show">Kill every Held notice on the BBS</button>')
    tools = (f'<form id="killform" method="post" action="/mail/kill" class="mtools">{hidden}'
             f'<label class="dim"><input type="checkbox" onclick="selAll(this)"> all on page</label>'
             f'<button id="killsel" class="sbtn red" disabled>Kill selected (0)</button>{kill_all}</form>'
             f'<form method="get" action="/mail" class="mtools"><input type="hidden" name="f" value="{e(folder)}">'
             f'{"<input type=hidden name=t value=%s>" % e(chip) if chip else ""}'
             f'<input type="search" name="q" value="{e(search)}" placeholder="Search from, to, subject"></form>')
    pager = ""
    if pages > 1:
        prev = '<a class="sbtn" href="/mail?%s">&larr; Newer</a>' % mail_qs(p=page - 1, **base) if page > 1 else "<span></span>"
        nxt = '<a class="sbtn" href="/mail?%s">Older &rarr;</a>' % mail_qs(p=page + 1, **base) if page < pages else "<span></span>"
        pager = '<div class="pager">%s<span>page %d of %d</span>%s</div>' % (prev, page, pages, nxt)
    upd = "updated %s ago" % short_ago(ts) if ts else "not loaded yet"
    left = ('<div class="card mlist"><h3>%s &middot; %d <span class="dim" style="font-weight:400">%s</span></h3>'
            '<div class="chips">%s</div>%s%s%s%s</div>') % (
        e(label), len(items), e(upd), "".join(chip_html), tools,
        '<div class="errmsg">%s</div>' % e(err) if err else "",
        "".join(rows) or '<div class="empty">Nothing here</div>', pager)

    if sel:
        try:
            if open_err:
                raise open_err
            m = opened
            ret = mail_qs(p=page, **base)
            held = ' &middot; <span class="errmsg">held</span>' if m["status"] == "H" else ""
            btns = []
            if m["type"] == "B":
                btns.append('<a class="btn" href="/mail/compose?%s">Reply to %s</a>' % (mail_qs(reply=m["id"]), e(m["from"])))
                btns.append('<a class="btn alt" href="/mail/compose?%s">Follow-up bulletin</a>' % mail_qs(reply=m["id"], mode="b"))
            else:
                btns.append('<a class="btn" href="/mail/compose?%s">Reply</a>' % mail_qs(reply=m["id"]))
            btns.append('<a class="btn alt" href="/mail/compose?%s">Forward</a>' % mail_qs(fwd=m["id"]))
            btns.append('<form method="post" action="/mail/kill" style="display:inline">'
                        '<input type="hidden" name="confirm" value="1">'
                        '<input type="hidden" name="id" value="%s"><input type="hidden" name="back" value="%s">'
                        '<button class="btn red">Kill</button></form>' % (m["id"], e(ret)))
            right = ('<div class="card"><div class="hdr"><b>%s</b><br>From <b>%s</b> to <b>%s</b> &middot; %s'
                     ' &middot; #%s &middot; BID %s%s</div><pre class="body">%s</pre>%s</div>'
                     % (e(m["subject"]), e(m["from"]), e(m["to"]), e(m["date"]), m["id"], e(m["bid"]), held,
                        e(m["body"]), "".join(btns)))
        except Exception as ex:
            right = '<div class="card"><div class="errmsg">Could not read message %s: %s</div></div>' % (e(sel), e(ex))
    else:
        right = ('<div class="card"><div class="empty">Pick a message to read it. Reading personal mail here marks it read '
                 'on the BBS, and Kill kills it on the BBS, as %s.</div>%s</div>') % (
            e(BBS_USER.upper()), '<p class="okmsg">%s</p>' % e(flash) if flash else "")
    return mail_page('<div class="mail">%s%s</div>' % (left, right), label, folder, refresh=JOB["running"])


def render_kill_confirm(path, form):
    """A plain confirmation page (no JavaScript dialogs, which browsers can silently block)."""
    one = lambda k: (form.get(k) or [""])[0]
    ids = [i for i in form.get("id", []) if i.isdigit()]
    if path == "/mail/killheld":
        what = ("every SYSTEM \"Held\" notice on the BBS, including older ones beyond what this list can show "
                "(the BBS command L< %s, then K in batches)" % HELD_FROM)
    elif path == "/mail/killall":
        items, _ = folder_list(one("f") or "inbox", one("t"), one("q"))
        what = "all %d messages in this view%s" % (len(items), (" (%s)" % one("t")) if one("t") else "")
    else:
        what = "%d selected message%s" % (len(ids), "" if len(ids) == 1 else "s")
    fields = "".join('<input type="hidden" name="%s" value="%s">' % (e(k), e(v))
                     for k, vs in form.items() if k != "confirm" for v in vs)
    back = mail_qs(f=one("f"), t=one("t"), q=one("q"))
    return mail_page('<div class="card" style="max-width:640px"><h3>Kill on the BBS?</h3>'
                     '<p>This kills %s on %s as %s. It can\'t be undone from here.</p>'
                     '<form method="post" action="%s">%s<input type="hidden" name="confirm" value="1">'
                     '<button class="btn red">Yes, kill %s</button><a class="btn alt" href="/mail?%s">Cancel</a></form></div>'
                     % (e(what), e(NODE_NAME), e(BBS_USER.upper()), e(path), fields, e(what), e(back)),
                     "Confirm kill", one("f") or "inbox")


R_LINE = re.compile(r"^R:\S+\s+(?:\d+\s*)?@:?([A-Z0-9][A-Z0-9-]*(?:\.[#A-Z0-9-]+)*)", re.I)


def origin_bbs(body):
    """The sender's home BBS with its hierarchy (e.g. N0BBS.#00.GBR.EURO), from the last R: line.
    BBSs add their R: line on top, so the bottom one is the originating BBS."""
    last = ""
    for l in body.replace("\r", "").split("\n")[:60]:
        m = R_LINE.match(l.strip())
        if m:
            last = m.group(1).upper()
    return last


def reply_address(m):
    """Where a personal reply should go. LinBPQ's SMTP entry doesn't look up the sender's home BBS
    for a bare call, so a reply to someone on another BBS needs CALL@BBS.hierarchy, or it sits here."""
    frm = (m.get("from") or "").strip()
    if not frm or "@" in frm or ":" in frm:
        return frm                           # already addressed, or an email/Winlink sender
    home = origin_bbs(m.get("body", ""))
    if not home or own_call(home.split(".")[0]):
        return frm                           # local sender
    return "%s@%s" % (frm, home)


def strip_r_lines(body):
    lines = body.replace("\r", "").split("\n")
    i = 0
    while i < len(lines) and (R_LINE.match(lines[i].strip()) or (i == 0 and not lines[i].strip())):
        i += 1
    while i < len(lines) and not lines[i].strip() and i < 3:
        i += 1
    return "\n".join(lines[i:])


def render_compose(q, flash=""):
    if not mail_ready():
        return mail_page(setup_note())
    to, subj, body, kind = q.get("to", ""), q.get("subject", ""), q.get("body", ""), q.get("kind", "P")
    src = q.get("reply") or q.get("fwd")
    if src and not q.get("body"):
        try:
            m = read_msg(src)
            quoted = "\n".join("> " + l for l in strip_r_lines(m["body"]).splitlines())
            if q.get("fwd"):
                to, kind = "", "P"
                subj = m["subject"] if m["subject"].lower().startswith("fwd:") else "Fwd: " + m["subject"]
                body = ("\n\n---------- Forwarded message ----------\nFrom: %s\nTo: %s\nDate: %s\nSubject: %s\n\n%s\n"
                        % (m["from"], m["to"], m["date"], m["subject"], m["body"]))
            else:
                subj = m["subject"] if m["subject"].lower().startswith("re:") else "Re: " + m["subject"]
                body = "\n\n%s wrote:\n%s\n" % (m["from"], quoted)
                if q.get("mode") == "b":
                    kind, to = "B", "%s@%s" % (m["to"].split("@")[0], BULL_AREA)
                else:
                    kind, to = "P", reply_address(m)
            subj = subj[:60]
        except Exception as ex:
            flash = "Could not load the original: %s" % ex
    sel = lambda k: " selected" if kind == k else ""
    return mail_page(f"""<div class="card" style="max-width:860px">
{'<p class="errmsg">%s</p>' % e(flash) if flash else ''}
<form class="compose" method="post" action="/mail/send">
<label>TYPE</label><select name="kind"><option value="P"{sel('P')}>Personal (to a callsign)</option><option value="B"{sel('B')}>Bulletin (to a topic @ area, e.g. ALL@GBR)</option></select>
<label>TO</label><input name="to" value="{e(to)}" placeholder="N0CALL or N0CALL@N0BBS" required autofocus>
<label>SUBJECT (max 60)</label><input name="subject" value="{e(subj)}" maxlength="60" required>
<label>MESSAGE</label><textarea name="body" cols="79" wrap="hard">{e(body)}</textarea>
<p style="margin-top:12px"><button class="btn" type="submit">Send via {e(NODE_NAME)}</button><a class="btn alt" href="/mail">Cancel</a>
<span class="dim">Sent as {e(BBS_USER.upper())}@{e(MAIL_FROM_BBS)}. Lines wrap at 79 characters.</span></p>
</form></div>""", "New message", "new")



# ---------------------------------------------------------------- control tab (Pi control service + Home Assistant)

PI_CONTROL_URL = (env("PI_CONTROL_URL") or "http://%s:8099" % (urllib.parse.urlparse(BPQ_URL).hostname or "192.168.1.50")).rstrip("/")
HA_URL = env("HA_URL").rstrip("/")
HA_TOKEN = env("HA_TOKEN")
HA_SWITCH = env("HA_SWITCH")              # e.g. switch.radio_psu
HA_POWER = env("HA_POWER")                # e.g. sensor.radio_psu_power
HA_AMPS = env("HA_AMPS")                  # e.g. sensor.radio_psu_amperage (optional)
HA_CYCLE_SECONDS = max(5, env_int("HA_CYCLE_SECONDS", 15))
HA_TX_WATTS = env_int("HA_TX_WATTS", 20)   # power above this counts as transmitting
HA_LOW_WATTS = env_int("HA_LOW_WATTS", 12)  # below this (Pi alone) the radio isn't drawing power: RADIO shows "low"
SUMMARY_EMAIL_HOUR = env("SUMMARY_EMAIL_HOUR")   # e.g. "07" = a daily summary email at 07:00; blank = off
SCREEN_MODES = (("normal", "Normal", "full brightness by day, dimmed at night"),
                ("bright", "Always bright", "never dims"),
                ("dim", "Dim", "dimmed all the time"),
                ("off", "Off", "black; a touch or an amber/red board wakes it"))
_PIC = {"cred": 0, "status": None, "ts": 0, "err": ""}
_HA = {"power": None, "amps": None, "switch": None, "ts": 0, "err": "", "hist": [], "hist_ts": 0}
CTRL_LOCK = threading.Lock()


def ha_on():
    return bool(HA_URL and HA_TOKEN and (HA_SWITCH or HA_POWER))


def ctrl_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, action TEXT,
                     target TEXT, state TEXT, result TEXT, job INTEGER, done REAL)""")


def act_log(action, target="", state="ok", result="", job=None):
    ctrl_db()
    with db() as c:
        cur = c.execute("INSERT INTO actions(ts, action, target, state, result, job, done) VALUES(?,?,?,?,?,?,?)",
                        (time.time(), action, target, state, result, job, None if state == "running" else time.time()))
        return cur.lastrowid


def act_finish(rowid, state, result):
    with db() as c:
        c.execute("UPDATE actions SET state=?, result=?, done=? WHERE id=?", (state, result[:400], time.time(), rowid))


def screen_mode():
    try:
        v = kv_get("screen_mode", "normal")
    except Exception:
        return "normal"
    return v if v in [m[0] for m in SCREEN_MODES] else "normal"


# --- Pi control service client

def pic(path, body=None, timeout=8):
    creds = [c for c in ((NODE_USER, NODE_PASS), (BBS_USER, BBS_PASS)) if c[0] and c[1]]
    if not creds:
        raise RuntimeError("set NODE_USER/NODE_PASS (a node SYSOP login) in the compose")
    order = list(range(len(creds)))
    order.sort(key=lambda i: i != _PIC["cred"])
    last = ""
    for i in order:
        u, p = creds[i]
        hdr = {"Authorization": "Basic " + base64.b64encode(("%s:%s" % (u, p)).encode("latin-1")).decode()}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdr["Content-Type"] = "application/json"
        req = urllib.request.Request(PI_CONTROL_URL + path, data=data, headers=hdr, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                _PIC["cred"] = i
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as ex:
            try:
                msg = json.loads(ex.read()).get("error", "")
            except Exception:
                msg = ""
            last = "HTTP %s %s" % (ex.code, msg)
            if ex.code != 401:
                raise RuntimeError(last)
    raise RuntimeError("the Pi refused the login (%s): NODE_USER must be a USER= line marked SYSOP in bpq32.cfg" % last)


def pic_status(max_age=5):
    if time.time() - _PIC["ts"] < max_age and _PIC["status"] is not None:
        return _PIC["status"]
    try:
        st = pic("/status", timeout=5)
        _PIC.update(status=st, ts=time.time(), err="")
    except Exception as ex:
        _PIC.update(status=None, ts=time.time(), err=str(ex))
    return _PIC["status"]


def ctrl_sync():
    """Copy results of finished Pi jobs into our action log; refresh forwarding state after FWD commands."""
    ctrl_db()
    with db() as c:
        running = c.execute("SELECT * FROM actions WHERE state='running' AND job IS NOT NULL").fetchall()
    if not running:
        return
    st = pic_status(0)
    if not st:
        return
    jobs = {j["id"]: j for j in st.get("jobs", [])}
    refresh = False
    for r in running:
        j = jobs.get(r["job"])
        if j is None:
            if time.time() - r["ts"] > 1800:     # the Pi restarted (e.g. reboot) and forgot the job
                act_finish(r["id"], "ok" if r["action"] == "reboot" else "unknown", "no result (the Pi service restarted)")
            continue
        if j.get("running"):
            continue
        act_finish(r["id"], "ok" if j.get("ok") else "failed", j.get("summary") or "")
        if r["action"].startswith("fwd"):
            refresh = True
    if refresh:
        try:
            cfg = CLIENT.mail("FwdConfig", "mail_fwdconfig")
            if cfg:
                with LOCK:
                    STATE["fwdcfg"] = {base_call(k): v for k, v in cfg.items() if isinstance(v, dict) and not own_call(k)}
        except Exception as ex:
            log("fwdconfig refresh failed", ex)


def pi_job(action, label, body):
    try:
        res = pic("/run", body)
    except Exception as ex:
        act_log(action, label, "failed", str(ex))
        raise
    act_log(action, label, "running", "started on the Pi", res.get("id"))
    _PIC["ts"] = 0
    return res.get("id")


# --- Home Assistant (optional)

def ha_err_text(ex):
    if HA_URL.rstrip("/") == BPQ_URL or HA_URL.rstrip("/").endswith(":8008"):
        return ("The dashboard is using HA_URL=%s (line %d of settings.env), which is the LinBPQ port, not Home Assistant (usually :8123)%s"
                % (HA_URL, SETTINGS_LINES.get("HA_URL", 0),
                   "; the file has changed since the start, so restart the project" if settings_changed() else ""))
    if isinstance(ex, urllib.error.HTTPError) and ex.code == 401:
        return ("Home Assistant refused the token (401): check HA_TOKEN in settings.env, "
                "one line, no quotes needed (Debug shows its length; a good one is about 180 characters)")
    if isinstance(ex, urllib.error.HTTPError) and ex.code == 404:
        return "Home Assistant says not found (404): check the entity ids and HA_URL (address only, e.g. http://192.168.x.x:8123)"
    return str(ex)


def ha_req(path, body=None, timeout=10):
    hdr = {"Authorization": "Bearer " + HA_TOKEN, "Content-Type": "application/json"}
    req = urllib.request.Request(HA_URL + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=hdr, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def poll_ha():
    if not ha_on():
        return
    try:
        if HA_POWER:
            s_ = ha_req("/api/states/" + HA_POWER)
            try:
                _HA["power"] = float(s_.get("state"))
            except (TypeError, ValueError):
                _HA["power"] = None
        if HA_AMPS:
            a_ = ha_req("/api/states/" + HA_AMPS)
            try:
                _HA["amps"] = float(a_.get("state"))
            except (TypeError, ValueError):
                _HA["amps"] = None
            _HA["amps_unit"] = ((a_.get("attributes") or {}).get("unit_of_measurement") or "A")
        if HA_SWITCH:
            _HA["switch"] = ha_req("/api/states/" + HA_SWITCH).get("state")
        _HA.update(ts=time.time(), err="")
        if HA_POWER and time.time() - _HA["hist_ts"] > 600:
            start = datetime.fromtimestamp(time.time() - 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
            h = ha_req("/api/history/period/%s?filter_entity_id=%s&minimal_response&no_attributes"
                       % (urllib.parse.quote(start), urllib.parse.quote(HA_POWER)), timeout=20)
            pts = []
            for item in (h[0] if h else []):
                try:
                    ts = datetime.fromisoformat(str(item.get("last_changed")).replace("Z", "+00:00")).timestamp()
                    pts.append((ts, float(item.get("state"))))
                except (TypeError, ValueError):
                    continue
            _HA.update(hist=pts, hist_ts=time.time())
    except Exception as ex:
        _HA["err"] = ha_err_text(ex)


def power_buckets(n=96):
    """Highest power in each of n slots over the last 24 h (state is held between changes)."""
    pts = sorted(_HA["hist"])
    now = time.time()
    t0, w = now - 86400, 86400 / n
    out, last, i = [], None, 0
    while i < len(pts) and pts[i][0] < t0:
        last = pts[i][1]
        i += 1
    for k in range(n):
        a, b = t0 + k * w, t0 + (k + 1) * w
        vals = [last] if last is not None else []
        while i < len(pts) and pts[i][0] < b:
            vals.append(pts[i][1])
            last = pts[i][1]
            i += 1
        out.append(max(vals) if vals else None)
    return out


def amps_txt():
    v = _HA["amps"]
    if v is None:
        return ""
    return "%s %s" % (("%.2f" % v) if abs(v) < 10 else ("%.0f" % v), _HA.get("amps_unit") or "A")


def power_svg(height=46):
    b = power_buckets()
    top = max([v for v in b if v is not None] + [HA_TX_WATTS * 1.5, 1])
    n = len(b)
    bars = []
    for k, v in enumerate(b):
        if v is None:
            continue
        h = max(1, int(round(v / top * (height - 2))))
        col = "#f59e0b" if v >= HA_TX_WATTS else "#3b82f6"
        bars.append('<rect x="%d" y="%d" width="3" height="%d" fill="%s"><title>%s: %.0f W</title></rect>'
                    % (k * 4, height - h, h, col, e(fmt_ts(time.time() - 86400 + k * 86400 / n)), v))
    tx = sum(1 for v in b if v is not None and v >= HA_TX_WATTS)
    return ('<svg viewBox="0 0 %d %d" preserveAspectRatio="none" style="width:100%%;height:%dpx;background:#0f1822;border-radius:6px">%s</svg>'
            % (n * 4, height, height, "".join(bars)), tx)


HA_SHUTDOWN_WAIT = env_int("HA_SHUTDOWN_WAIT", 120)   # seconds to wait for a clean Pi shutdown


def _pi_answers():
    try:
        pic("/status", timeout=4)
        return True
    except Exception:
        return False


def pi_clean_shutdown(rowid):
    """Ask pi-control for a clean power-off and wait until the Pi has gone quiet.
    Returns a note for the log; never raises (a hung Pi must still be power-cycled)."""
    st = pic_status(0)
    if not st:
        return "Pi not answering (hung?), so no clean shutdown possible"
    if not st.get("available", {}).get("shutdown"):
        return "pi-control is too old for a clean shutdown (paste the new pi-control line on the Pi)"
    try:
        pic("/run", {"action": "shutdown"})
    except Exception as ex:
        return "clean shutdown refused: %s" % ex
    act_finish(rowid, "running", "shutting the Pi down cleanly")
    time.sleep(10)
    end, gone = time.time() + HA_SHUTDOWN_WAIT, 0
    while time.time() < end:
        gone = 0 if _pi_answers() else gone + 1
        if gone >= 2:
            time.sleep(15)                 # let the SD card finish writing after the network goes
            return "Pi shut down cleanly"
        time.sleep(5)
    return "Pi still answering after %d s, switching anyway" % HA_SHUTDOWN_WAIT


def ha_power(rowid, mode):
    """mode: cycle (clean shutdown, off, wait, on), hard (off, wait, on at once), off (clean shutdown, off)."""
    def run():
        note = ""
        try:
            if mode in ("cycle", "off"):
                note = pi_clean_shutdown(rowid) + "; "
            act_finish(rowid, "running", note + "mains off")
            ha_req("/api/services/switch/turn_off", {"entity_id": HA_SWITCH})
            if mode == "off":
                time.sleep(3)
                st = ha_req("/api/states/" + HA_SWITCH).get("state")
                act_finish(rowid, "ok" if st == "off" else "failed", note + "mains switched off (switch now %s)" % st)
            else:
                time.sleep(HA_CYCLE_SECONDS)
                ha_req("/api/services/switch/turn_on", {"entity_id": HA_SWITCH})
                time.sleep(3)
                st = ha_req("/api/states/" + HA_SWITCH).get("state")
                act_finish(rowid, "ok" if st == "on" else "failed",
                           note + "mains off %d s, then on (switch now %s); the node is back in a minute or two" % (HA_CYCLE_SECONDS, st))
        except Exception as ex:
            act_finish(rowid, "failed", note + "Home Assistant: %s (check the switch in HA)" % ex)
        _HA["hist_ts"] = 0
        poll_ha()
    threading.Thread(target=run, daemon=True).start()


def ha_switch(rowid, on):
    try:
        ha_req("/api/services/switch/turn_%s" % ("on" if on else "off"), {"entity_id": HA_SWITCH})
        time.sleep(2)
        st = ha_req("/api/states/" + HA_SWITCH).get("state")
        act_finish(rowid, "ok", "switch now %s" % st)
    except Exception as ex:
        act_finish(rowid, "failed", "Home Assistant: %s" % ex)
    poll_ha()


# --- daily summary email (optional)

def maybe_summary_email():
    if not (SUMMARY_EMAIL_HOUR and SMTP_HOST and EMAIL_TO) or SMTP_HOST == "CHANGE_ME":
        return
    now = datetime.now(DISPLAY_TZ)
    try:
        hour = int(SUMMARY_EMAIL_HOUR)
    except ValueError:
        return
    if now.hour != hour or kv_get("summary_day") == now.strftime("%Y-%m-%d"):
        return
    kv_set("summary_day", now.strftime("%Y-%m-%d"))
    m = status_model()
    strip = lambda t: re.sub(r"<[^>]+>", "", html.unescape(str(t)))
    lines = ["%s daily summary, %s" % (NODE_NAME, now.strftime("%a %d %b %Y %H:%M")), "",
             "Status: %s" % m["verdict"], ""]
    lines += ["%-11s %s" % (n, strip(v)) for n, c_, v in m["lamps"]]
    since = time.time() - 86400
    with db() as c:
        ev = c.execute("SELECT * FROM events WHERE ts > ? ORDER BY ts", (since,)).fetchall()
        ctrl_db()
        acts = c.execute("SELECT * FROM actions WHERE ts > ? ORDER BY ts", (since,)).fetchall()
        bad = c.execute("SELECT COUNT(*) FROM polls WHERE ts > ? AND (node=0 OR bbs=0)", (since,)).fetchone()[0]
    lines += ["", "Alerts in the last 24 h: %d" % len(ev)]
    lines += ["  %s %s %s" % (fmt_ts(r["ts"]), r["name"], r["state"]) for r in ev]
    lines += ["", "Polls with node or BBS down: %d" % bad]
    if acts:
        lines += ["", "Control actions:"] + ["  %s %s %s: %s" % (fmt_ts(r["ts"]), r["action"], r["target"] or "", r["state"]) for r in acts]
    lines += ["", "Dashboard: open it on your LAN or VPN."]
    try:
        send_email("[%s] daily summary: %s" % (NODE_NAME, m["verdict"]), "\n".join(lines))
    except Exception as ex:
        log("summary email failed", ex)


# --- pages

CCSS = """
.cgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:10px}
.cbtns{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.cbtns form{display:inline;margin:0}
.crow{display:flex;align-items:center;gap:8px;padding:5px 0;border-top:1px solid #1c2633;flex-wrap:wrap}
.crow .c{min-width:70px}
.sbtn.on{background:#2456c4;border-color:#2456c4;color:#fff}
.sbtn[disabled]{opacity:.45;cursor:not-allowed}
.hint{color:#6f7d90;font-size:12px;margin:2px 0 4px}
pre.out{white-space:pre-wrap;font:12px/1.4 ui-monospace,Menlo,Consolas,monospace;background:#0f1822;border:1px solid #1f2b3a;border-radius:8px;padding:10px;max-height:300px;overflow:auto;margin:6px 0}
table.log{width:100%;border-collapse:collapse;font-size:13px}table.log td{padding:4px 6px;border-top:1px solid #1c2633;vertical-align:top}
"""

# action -> (title, what happens, button, red, needs confirm)
CTRL_ACTIONS = {
    "restart": ("Restart LinBPQ", "LinBPQ stops and starts again (about 10 seconds). Anyone connected is dropped.", "Restart LinBPQ", True, True),
    "update-check": ("Check for a LinBPQ update", "Refreshes the package lists on the Pi and compares versions. Nothing is installed.", "Check", False, False),
    "update-install": ("Install the LinBPQ update", "Runs bpq-update: a snapshot to the USB stick first, then only linbpq is upgraded, your bpq32.cfg is kept, and the check runs afterwards. The node is down for under a minute.", "Install update", True, True),
    "backup": ("Back up now", "Runs the nightly USB backup now (LinBPQ stops for a few seconds). It overwrites today's bpq-<day>.tgz.", "Back up now", False, True),
    "reboot": ("Reboot the Pi", "The Pi reboots in 10 seconds. The node, kiosk and this control service come back by themselves in a minute or two.", "Reboot the Pi", True, True),
    "sdclone": ("Clone the SD card", "Copies the running SD card to the card in the USB reader.", "Clone SD card", True, True),
    "clear-alerts": ("Clear recent alerts", "Empties the Recent alerts card. Nothing else changes.", "Clear", False, False),
    "fwd-now": ("Forward now", "Starts a forwarding call to %s now.", "Forward now", False, True),
    "fwd-pause": ("Pause forwarding", "Stops our outgoing forwarding calls to %s (FWD -EN on the BBS). They can still connect to us. Mail queues until you resume.", "Pause", False, True),
    "fwd-resume": ("Resume forwarding", "Turns outgoing forwarding to %s back on (FWD +EN).", "Resume", False, True),
    "fwd-pause-all": ("Pause all forwarding", "Stops our outgoing forwarding calls to every partner (%s). Mail queues until you resume.", "Pause all", True, True),
    "fwd-resume-all": ("Resume all forwarding", "Turns outgoing forwarding back on for %s.", "Resume all", False, True),
    "screen": ("Screen", "", "", False, False),
    "winlink-check": ("Winlink send / receive", "", "", False, False),
    "power-cycle": ("Power-cycle the BBS", "The Pi and the radio share the 12 V supply on this switch. The Pi is shut down cleanly first (up to %d s), then Home Assistant turns the mains OFF, waits %d seconds and turns it ON again. If the Pi doesn't answer or doesn't finish shutting down, the mains is cycled anyway. The node, kiosk and dashboard data stop for a couple of minutes." % (HA_SHUTDOWN_WAIT, HA_CYCLE_SECONDS), "Power-cycle the BBS", True, True),
    "power-hard": ("Hard reset (cut the power now)", "Home Assistant cuts the mains to the Pi AND the radio straight away, with no clean shutdown, then turns it back on after %d seconds. Only for a hung Pi: cutting power while the Pi is writing can corrupt the SD card." % HA_CYCLE_SECONDS, "Hard reset now", True, True),
    "power-off": ("Turn the whole BBS OFF", "The Pi is shut down cleanly, then Home Assistant turns the mains OFF. The Pi AND the radio stay off: no node, no RF, no kiosk, no nightly backup, and this dashboard can't reach the node, until you turn the mains on again here or in Home Assistant.", "Turn the BBS off", True, True),
    "power-on": ("Turn the BBS ON", "Home Assistant turns the mains ON. The Pi boots and the node is back in a minute or two.", "Turn the BBS on", False, True),
}


def fmt_interval(v):
    m_ = re.match(r"(\d+):(\d+):(\d+)", str(v))
    if not m_:
        return "?"
    mins = int(m_.group(1)) * 60 + int(m_.group(2))
    return "every %d h" % (mins // 60) if mins and mins % 60 == 0 else "every %d min" % mins


def cbtn(action, label, target="", cls="", disabled=False, title=""):
    return ('<form method="post" action="/control/do"><input type="hidden" name="a" value="%s">'
            '<input type="hidden" name="t" value="%s"><button class="sbtn %s"%s%s>%s</button></form>'
            % (e(action), e(target), cls, " disabled" if disabled else "", ' title="%s"' % e(title) if title else "", label))


def partners_now():
    with LOCK:
        cfg = dict(STATE["fwdcfg"])
        q = dict(STATE["fwdq"])
    return sorted(p for p in set(cfg) | set(q) if not own_call(p)), cfg, q


def control_page(inner, title="Control", refresh=0):
    meta = '<meta http-equiv="refresh" content="%d">' % refresh if refresh else ""
    nav = ['<a href="/">&larr; Status</a>', '<a href="/mail">Mail</a>', '<a href="/chat">Chat</a>', '<a href="/term">Terminal</a>', '<a href="/control" class="on">Control</a>',
           '<a href="%s/Node/NodeIndex.html" target="_blank">Node web</a>' % e(BPQ_URL)]
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{meta}
<title>{e(NODE_NAME)} {e(title)}</title><style>{SCSS}{MCSS}{MCSS2}{CCSS}</style></head><body><div class="wrap">
<div class="top"><span class="call">{e(NODE_NAME)}</span><span class="alias">control</span></div>
<nav class="nav">{''.join(nav)}</nav>{inner}</div></body></html>"""


def render_control(q):
    ctrl_sync()
    st = pic_status(3)
    flash = q.get("flash", "")
    out = []
    if flash:
        out.append('<p class="%s">%s</p>' % ("errmsg" if flash.startswith("Not done") else "okmsg", e(flash)))
    if not st:
        out.append('<div class="note" style="margin-bottom:10px"><b>The Pi control service isn\'t answering</b> at %s '
                   '(%s). Node, mail and Pi buttons need it: run the pi-control one-liner on the Pi. '
                   'Screen and alert buttons work without it.</div>' % (e(PI_CONTROL_URL), e(_PIC["err"])))
    job = (st or {}).get("job")
    av = (st or {}).get("available", {})
    busy = bool(job)
    off = not st or busy
    why = "the Pi control service isn't answering" if not st else ("another action is running" if busy else "")

    # --- running job
    if job:
        try:
            full = pic("/job?id=%d" % job["id"], timeout=5)
        except Exception:
            full = job
        out.append('<div class="job"><b>Running on the Pi:</b> %s %s<pre class="out">%s</pre></div>'
                   % (e(CTRL_ACTIONS.get(job["action"], (job["action"],))[0]), e(job.get("target") or ""),
                      e((full.get("output") or "")[-3000:])))

    cards = []
    # --- node
    c = ['<div class="card"><h3>Node</h3>',
         '<div class="hint">LinBPQ is %s on %s.</div>' % (e((st or {}).get("bpq", "?")), e((st or {}).get("host", "the Pi"))),
         '<div class="cbtns">',
         cbtn("restart", "Restart LinBPQ", disabled=off, title=why),
         cbtn("update-check", "Check for update", disabled=off or not av.get("update"), title=why or ("bpq-update not installed" if not av.get("update") else "")),
         cbtn("update-install", "Install update safely", disabled=off or not av.get("update"), title=why),
         cbtn("clear-alerts", "Clear recent alerts"),
         '</div><div class="hint">Updates go through bpq-update: USB snapshot first, your bpq32.cfg kept, check afterwards.</div></div>']
    cards.append("".join(c))

    # --- mail forwarding
    partners, cfg, fq = partners_now()
    c = ['<div class="card"><h3>Mail forwarding</h3>']
    if not partners:
        c.append('<div class="empty">No partners known yet (needs the sysop mail login).</div>')
    for p in partners:
        en = (cfg.get(p) or {}).get("enableForwarding")
        state = "paused" if en is False else ("on" if en else "?")
        c.append('<div class="crow">%s<span class="mono c">%s</span><span class="grow dim">%s &middot; %d queued<span title="forwarding interval"> &middot; %s</span></span>'
                 '<span class="cbtns">%s%s</span></div>' % (
                     led("warn" if en is False else "ok"), e(p), state, fq.get(p, 0),
                     e(fmt_interval((cfg.get(p) or {}).get("forwardingInterval", ""))),
                     cbtn("fwd-now", "Forward now", p, disabled=off or en is False, title=why or ("paused" if en is False else "")),
                     cbtn("fwd-resume", "Resume", p, "on", disabled=off, title=why) if en is False
                     else cbtn("fwd-pause", "Pause", p, disabled=off, title=why)))
    if partners:
        c.append('<div class="cbtns" style="margin-top:8px">%s%s</div>' % (
            cbtn("fwd-pause-all", "Pause all forwarding", "", "red", disabled=off, title=why),
            cbtn("fwd-resume-all", "Resume all", "", disabled=off, title=why)))
        c.append('<div class="hint">Pause only stops our outgoing calls; partners can still connect in. '
                 'A pause shows as amber on the board until you resume.</div>')
    c.append("</div>")
    cards.append("".join(c))

    # --- Pi
    sd = av.get("sdclone")
    c = ['<div class="card"><h3>Raspberry Pi</h3><div class="cbtns">',
         cbtn("backup", "Back up to USB now", disabled=off or not av.get("backup"), title=why),
         cbtn("reboot", "Reboot the Pi", "", "red", disabled=off, title=why),
         cbtn("sdclone", "Clone SD card", disabled=off or not sd, title=why or ("" if sd else "not set up (needs /usr/local/sbin/bpq-sdclone on the Pi)")),
         '</div><div class="hint">%s</div></div>' % ("SD clone is ready." if sd else
                                                    "SD clone: install pi/sd-clone on the Pi to enable it.")]
    cards.append("".join(c))

    # --- screen
    mode = screen_mode()
    c = ['<div class="card"><h3>Kiosk screen</h3><div class="cbtns">']
    for k, label, hint in SCREEN_MODES:
        c.append(cbtn("screen", label, k, "on" if k == mode else "", title=hint))
    c.append('</div><div class="hint">Now: %s (%s). Applies within 30 seconds. A touch always lights it for a few minutes.</div></div>'
             % (e(dict((m_[0], m_[1]) for m_ in SCREEN_MODES)[mode]), e(dict((m_[0], m_[2]) for m_ in SCREEN_MODES)[mode])))
    cards.append("".join(c))

    # --- power (Home Assistant)
    if ha_on():
        poll_ha() if time.time() - _HA["ts"] > 30 else None
        svg, tx = power_svg() if HA_POWER else ("", 0)
        sw = _HA["switch"]
        c = ['<div class="card"><h3>Radio power (Home Assistant)</h3>',
             '<div class="hint">Mains switch: <b>%s</b>%s%s</div>' % (
                 e(sw or "?"), ((" &middot; %.0f W now" % _HA["power"]) if _HA["power"] is not None else "")
                 + ((" &middot; " + e(amps_txt())) if amps_txt() else ""),
                 (" &middot; <span class='errmsg'>%s</span>" % e(_HA["err"])) if _HA["err"] else ""),
             svg, '<div class="hint">Last 24 h, highest power per 15 min; amber = above %d W (transmitting), %d slots.</div>' % (HA_TX_WATTS, tx) if HA_POWER else ""]
        if HA_SWITCH:
            c.append('<div class="cbtns">%s%s%s</div>' % (
                cbtn("power-cycle", "Power-cycle (clean)", "", "red"),
                cbtn("power-hard", "Hard reset", "", "red"),
                cbtn("power-on", "Turn on") if sw == "off" else cbtn("power-off", "Turn off")))
            c.append('<div class="hint">This switch feeds the Pi AND the radio. Power-cycle shuts the Pi down cleanly first '
                     '(and cycles anyway if the Pi is hung); Hard reset cuts the power at once.</div>')
        c.append("</div>")
        cards.append("".join(c))
    else:
        cards.append('<div class="card"><h3>Radio power</h3><div class="hint">Not set up. Add HA_URL, HA_TOKEN, HA_SWITCH and '
                     'HA_POWER to the compose to show the radio mains switch and power reading from Home Assistant, with a '
                     'power-cycle button.</div></div>')

    if WL_PAT_URL:
        last = float(kv_get("wl_last_check", 0) or 0)
        cards.append('<div class="card"><h3>Winlink mail (%s)</h3><div class="hint">%s unread of %d in the inbox &middot; '
                     'last send/receive %s%s &middot; automatic every %s%s</div><div class="cbtns">%s'
                     '<a class="sbtn" href="/winlink" target="_blank">Open Winlink mail</a></div></div>' % (
                         e(WL_ALIAS), "?" if WL["unread"] is None else WL["unread"], WL["total"],
                         (short_ago(last) + " ago") if last else "never", (": " + e(WL["last_result"])) if WL["last_result"] else "",
                         ("%d min" % WL_CHECK_MINUTES) if WL_CHECK_MINUTES else "(off)",
                         ("<br><span class='errmsg'>%s</span>" % e(WL["err"])) if WL["err"] else "",
                         cbtn("winlink-check", "Checking..." if WL["checking"] else "Send / receive now", disabled=WL["checking"])))
    out.append('<div class="cgrid">%s</div>' % "".join(cards))

    # --- action log
    ctrl_db()
    with db() as c_:
        acts = c_.execute("SELECT * FROM actions ORDER BY id DESC LIMIT 25").fetchall()
    rows_ = "".join('<tr><td class="dim">%s</td><td>%s</td><td class="mono">%s</td><td>%s</td><td class="dim">%s</td></tr>' % (
        e(fmt_ts(r["ts"])), e(CTRL_ACTIONS.get(r["action"], (r["action"],))[0]), e(r["target"] or ""),
        led({"ok": "ok", "failed": "bad", "running": "info"}.get(r["state"], "idle"), title=r["state"]), e(r["result"] or ""))
        for r in acts)
    out.append('<div class="card" style="margin-top:10px"><h3>Action log</h3>%s</div>' % (
        '<table class="log">%s</table>' % rows_ if rows_ else '<div class="empty">Nothing done yet.</div>'))
    running = busy or any(r["state"] == "running" for r in acts[:5])
    return control_page("".join(out), refresh=3 if running else 0)


def ctrl_describe(a, t):
    partners, cfg, _ = partners_now()
    title, what, button, red, confirm = CTRL_ACTIONS[a]
    if a.startswith("fwd-"):
        if a == "fwd-pause-all":
            calls = [p for p in partners if (cfg.get(p) or {}).get("enableForwarding") is not False]
        elif a == "fwd-resume-all":
            mine = [x for x in (kv_get("paused_all", "") or "").split(",") if x]
            calls = [p for p in partners if (cfg.get(p) or {}).get("enableForwarding") is False and (not mine or p in mine)]
        else:
            calls = [t]
        what = what % (", ".join(calls) or "nobody")
        return title, what, button, red, confirm, calls
    return title, what, button, red, confirm, []


def render_ctrl_confirm(a, t):
    title, what, button, red, _, calls = ctrl_describe(a, t)
    if a.startswith("fwd-") and not calls:
        return control_page('<div class="card" style="max-width:640px"><h3>%s</h3><p>Nothing to do: no partners in that state.</p>'
                            '<a class="btn alt" href="/control">Back</a></div>' % e(title))
    return control_page('<div class="card" style="max-width:640px"><h3>%s?</h3><p>%s</p>'
                        '<form method="post" action="/control/do"><input type="hidden" name="a" value="%s">'
                        '<input type="hidden" name="t" value="%s"><input type="hidden" name="confirm" value="1">'
                        '<button class="btn%s">Yes, %s</button><a class="btn alt" href="/control">Cancel</a></form></div>'
                        % (e(title), e(what), e(a), e(t), " red" if red else "", e(button[0].lower() + button[1:])),
                        "Confirm")


def ctrl_do(a, t):
    """Carry out one confirmed action. Returns the flash text."""
    title, what, button, red, confirm, calls = ctrl_describe(a, t)
    if a == "winlink-check":
        if not WL_PAT_URL:
            raise RuntimeError("Winlink is not set up")
        return "Winlink send/receive started; it takes a minute or so." if wl_check_start() else "A Winlink check is already running."
    if a == "clear-alerts":
        kv_set("alerts_cleared", time.time())
        act_log(a)
        return "Recent alerts cleared."
    if a == "screen":
        if t not in [m_[0] for m_ in SCREEN_MODES]:
            raise RuntimeError("unknown screen mode")
        kv_set("screen_mode", t)
        act_log(a, t)
        return "Kiosk screen set to %s." % dict((m_[0], m_[1]) for m_ in SCREEN_MODES)[t]
    if a in ("power-cycle", "power-hard", "power-on", "power-off"):
        if not (ha_on() and HA_SWITCH):
            raise RuntimeError("Home Assistant is not set up")
        rowid = act_log(a, HA_SWITCH, "running", "starting")
        if a == "power-on":
            ha_switch(rowid, True)
            return "Mains switched on; the node is back in a minute or two."
        ha_power(rowid, {"power-cycle": "cycle", "power-hard": "hard", "power-off": "off"}[a])
        return {"power-cycle": "Power-cycle started: clean Pi shutdown first, then the mains. Watch the action log.",
                "power-hard": "Hard reset: mains off for %d seconds, then on." % HA_CYCLE_SECONDS,
                "power-off": "Shutting the Pi down cleanly, then the mains goes off."}[a]
    with CTRL_LOCK:
        if a.startswith("fwd-"):
            if not calls:
                raise RuntimeError("no partners in that state")
            op = {"fwd-now": "now", "fwd-pause": "pause", "fwd-resume": "resume",
                  "fwd-pause-all": "pause", "fwd-resume-all": "resume"}[a]
            pi_job(a, ",".join(calls), {"action": "fwd", "op": op, "calls": calls})
            if a == "fwd-pause-all":
                kv_set("paused_all", ",".join(calls))
            elif a == "fwd-resume-all":
                kv_set("paused_all", "")
            return "%s: sent to the BBS for %s." % (title, ", ".join(calls))
        if a in ("restart", "update-check", "update-install", "backup", "reboot", "sdclone"):
            pi_job(a, "", {"action": a})
            return "%s started on the Pi." % title
    raise RuntimeError("unknown action")


# ---------------------------------------------------------------- chat tab (the node's chat server, over Telnet)

import socket

CHAT_HOST = env("CHAT_HOST", urllib.parse.urlparse(BPQ_URL).hostname or "")
CHAT_PORT = env_int("CHAT_TELNET_PORT", 8010)      # TCPPORT= of the node's Telnet port
CHAT_USER = env("CHAT_USER") or NODE_USER           # a USER= line of the Telnet port; blank = NODE_USER
CHAT_PASS = env("CHAT_PASS") or (NODE_PASS if not env("CHAT_USER") else "")
CHAT_CMD = env("CHAT_CMD", "CHAT")                  # the node command that enters chat
CHAT_NAME = env("CHAT_NAME")                        # name given the first time this call joins chat
CHAT_STAY_MIN = max(1, env_int("CHAT_STAY_MIN", 10))   # stay in chat this long after the page is closed
CHAT_ALWAYS = env_bool("CHAT_ALWAYS", False)        # stay joined all the time (others see you on /U)
CHAT_HISTORY_MIN = env_int("CHAT_HISTORY_MIN", 180)  # on joining, ask the server for this much history
CHAT = {"sock": None, "state": "off", "err": "", "lines": [], "seq": 0, "seen": 0, "thread": None, "since": 0}
CHAT_LOCK = threading.Lock()
CHAT_SEND_LOCK = threading.Lock()


def chat_add(text, kind="in"):
    with CHAT_LOCK:
        CHAT["seq"] += 1
        CHAT["lines"].append({"n": CHAT["seq"], "ts": time.time(), "t": text, "k": kind})
        del CHAT["lines"][:-1500]


def _chat_recv(s, buf, wait):
    s.settimeout(wait)
    try:
        d = s.recv(4096)
    except socket.timeout:
        return buf, False
    if not d:
        raise ConnectionError("the node closed the connection")
    out, i = bytearray(), 0
    while i < len(d):
        if d[i] == 255 and i + 1 < len(d):          # telnet option negotiation
            i += 3 if d[i + 1] in (251, 252, 253, 254) else 2
            continue
        out.append(d[i])
        i += 1
    try:
        txt = out.decode("utf-8")
    except UnicodeDecodeError:
        txt = out.decode("latin-1")
    return buf + txt, True


def _chat_expect(s, buf, pattern, timeout):
    rx = re.compile(pattern, re.I | re.M)
    end = time.time() + timeout
    while not rx.search(buf):
        if time.time() > end:
            raise TimeoutError("no %r from the node (got %r)" % (pattern, buf[-120:]))
        buf, _ = _chat_recv(s, buf, 0.5)
    m = rx.search(buf)
    return buf[:m.end()], buf[m.end():]


def chat_run():
    s = None
    CHAT.update(state="connecting", err="")
    try:
        if not (CHAT_USER and CHAT_PASS):
            raise RuntimeError("set CHAT_USER/CHAT_PASS (or NODE_USER/NODE_PASS) in the compose")
        s = socket.create_connection((CHAT_HOST, CHAT_PORT), timeout=10)
        _, buf = _chat_expect(s, "", r"(user|login|call\w*)\s*:?\s*\Z", 15)
        s.sendall(CHAT_USER.encode("latin-1") + b"\r")
        _, buf = _chat_expect(s, buf, r"password\s*:?\s*\Z", 15)
        s.sendall(CHAT_PASS.encode("latin-1") + b"\r")
        # the node's welcome text (CTEXT) varies, so wait for it to go quiet, then check it wasn't a refusal
        end = time.time() + 8
        while time.time() < end:
            buf, more = _chat_recv(s, buf, 1.5)
            if not more and buf.strip():
                break
        if re.search(r"(invalid|incorrect|failed|bad|wrong)\W+(user|pass|login)|(password|user)\s*:?\s*\Z", buf, re.I):
            raise RuntimeError("Telnet login refused for %s" % CHAT_USER)
        buf = ""
        s.sendall(CHAT_CMD.encode("latin-1") + b"\r")
        got, buf = _chat_expect(s, buf, r"(\[BPQChatServer[^\]]*\]|enter your name|not found|invalid command|sorry)", 20)
        if not re.search(r"BPQChatServer|enter your name", got, re.I):
            raise RuntimeError("the node has no %s command (set CHAT_CMD): %s" % (CHAT_CMD, got.strip()[-80:]))
        end = time.time() + 1.5
        while time.time() < end and "enter your name" not in (got + buf).lower():
            buf, _ = _chat_recv(s, buf, 0.3)
        if "enter your name" in (got + buf).lower():
            buf = re.sub(r"(?is).*enter your name[^\n]*\n?>?", "", buf)
            s.sendall((CHAT_NAME or CHAT_USER).encode("utf-8") + b"\r")
        CHAT.update(sock=s, state="on", since=time.time())
        chat_add("Joined chat as %s" % CHAT_USER.upper(), "sys")
        if CHAT_HISTORY_MIN > 0:
            with CHAT_SEND_LOCK:
                s.sendall(("/History %d\r" % CHAT_HISTORY_MIN).encode())
        while True:
            buf, _ = _chat_recv(s, buf, 1.0)
            while "\n" in buf or "\r" in buf:
                line, buf = re.split(r"\r\n|\r|\n", buf, 1)
                line = line.rstrip()
                if line and line != ">":
                    chat_add(line, "in")
                    if re.match(r"\*\*\* Disconnected|Returned to Node", line):
                        raise ConnectionError("chat closed by the node")
            if not CHAT_ALWAYS and time.time() - CHAT["seen"] > CHAT_STAY_MIN * 60:
                with CHAT_SEND_LOCK:
                    s.sendall(b"/QUIT\r")
                time.sleep(1)
                break
    except Exception as ex:
        CHAT["err"] = str(ex)
        chat_add("Chat problem: %s" % ex, "sys")
    finally:
        CHAT.update(sock=None, state="off")
        if s:
            try:
                s.close()
            except Exception:
                pass
        chat_add("Left chat", "sys")


def chat_ensure():
    CHAT["seen"] = time.time()
    t = CHAT["thread"]
    if t and t.is_alive():
        return
    if CHAT["state"] == "off" and time.time() - CHAT.get("last_try", 0) < 15:
        return                                    # don't hammer the node after a failure
    CHAT["last_try"] = time.time()
    CHAT["thread"] = threading.Thread(target=chat_run, daemon=True)
    CHAT["thread"].start()


def chat_send(text):
    text = text.replace("\r", " ").replace("\n", " ").strip()[:240]
    if not text:
        return
    s = CHAT["sock"]
    if CHAT["state"] != "on" or s is None:
        raise RuntimeError("not in chat yet")
    with CHAT_SEND_LOCK:
        s.sendall(text.encode("utf-8") + b"\r")
    if not text.startswith("/"):
        chat_add("%-6s : %s" % (CHAT_USER.upper(), text), "me")
    else:
        chat_add(text, "cmd")


def chat_poll(after):
    chat_ensure()
    with CHAT_LOCK:
        lines = [dict(l, h=datetime.fromtimestamp(l["ts"], DISPLAY_TZ).strftime("%H:%M")) for l in CHAT["lines"] if l["n"] > after]
    return json.dumps({"state": CHAT["state"], "err": CHAT["err"], "lines": lines})



# ---------------------------------------------------------------- kill Held notices through the BBS command line
# The mail API list stops at about 244 KB (newest first) and still includes killed messages, so older
# notices sit beyond its reach until housekeeping purges the killed ones; the BBS "L<" listing has no limit.

HELD_FROM = env("HELD_FROM", "SYSTEM")
HELD_LINE = re.compile(r"^(\d+)\s+\d\d-\w{3}\s+[PBT]([A-Z])\s+\d+\s.*\bHeld - ", re.M)
BBS_PROMPT = re.compile(r"de [A-Z0-9-]+>\s*\Z")


def bbs_login():
    """Telnet to the node as NODE_USER and enter the BBS. Returns the socket."""
    if not (NODE_USER and NODE_PASS):
        raise RuntimeError("needs NODE_USER/NODE_PASS")
    s = socket.create_connection((CHAT_HOST, CHAT_PORT), timeout=10)
    _, buf = _chat_expect(s, "", r"(user|login|call\w*)\s*:?\s*\Z", 15)
    s.sendall(NODE_USER.encode("latin-1") + b"\r")
    _, buf = _chat_expect(s, buf, r"password\s*:?\s*\Z", 15)
    s.sendall(NODE_PASS.encode("latin-1") + b"\r")
    end = time.time() + 8
    while time.time() < end:
        buf, more = _chat_recv(s, buf, 1.5)
        if not more and buf.strip():
            break
    if re.search(r"(invalid|incorrect|failed|bad|wrong)\W+(user|pass|login)|(password|user)\s*:?\s*\Z", buf, re.I):
        raise RuntimeError("Telnet login refused for %s" % NODE_USER)
    if not BBS_PROMPT.search(buf):
        s.sendall(b"BBS\r")
        bbs_cmd(s, None, 30)
    return s


def bbs_cmd(s, cmd, timeout=120):
    if cmd is not None:
        s.sendall(cmd.encode("latin-1") + b"\r")
    buf, end = "", time.time() + timeout
    while not BBS_PROMPT.search(buf):
        if time.time() > end:
            raise TimeoutError("no BBS prompt after %r" % cmd)
        buf, more = _chat_recv(s, buf, 1.0)
        if re.search(r"(continue|<cr>|more\?)\W*\Z", buf[-60:], re.I):
            s.sendall(b"\r")
    if "needs SYSOP" in buf or "sysop status" in buf.lower():
        raise RuntimeError("%s is not a BBS sysop" % NODE_USER)
    return buf


def _held_job():
    s = None
    try:
        s = bbs_login()
        JOB["note"] = "Held notices (listing them on the BBS)"
        listing = bbs_cmd(s, "L< " + HELD_FROM, 300)
        nums = [n for n, st in HELD_LINE.findall(listing) if st not in ("K", "D")]
        JOB.update(total=len(nums), note="Held notices on the BBS")
        for i in range(0, len(nums), 25):
            if not JOB["running"]:
                break
            chunk = nums[i:i + 25]
            r = bbs_cmd(s, "K " + " ".join(chunk), 120)
            k = len(re.findall(r"Killed", r))
            JOB["done"] += k
            JOB["failed"] += len(chunk) - k
            JOB["ts"] = time.time()
        try:
            s.sendall(b"B\r")
        except Exception:
            pass
    except Exception as ex:
        JOB["err"] = str(ex)
    finally:
        if s:
            try:
                s.close()
            except Exception:
                pass
        JOB.update(running=False, ts=time.time())
        with LOCK:
            STATE["msgs_ts"] = 0


def start_kill_held():
    if JOB["running"]:
        raise RuntimeError("a kill is already running")
    JOB.update(running=True, total=0, done=0, failed=0, note="Held notices", ts=time.time(), err="")
    threading.Thread(target=_held_job, daemon=True).start()


CHCSS = """
.chatwin{background:#0f1822;border:1px solid #1f2b3a;border-radius:8px;height:62vh;overflow-y:auto;padding:8px 10px;font:13px/1.45 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
.chatwin .l{padding:1px 0}.chatwin .h{color:#5f6d80;margin-right:8px}
.chatwin .me{color:#93c5fd}.chatwin .sys{color:#fcd38d;font-style:italic}.chatwin .cmd{color:#6f7d90}
.chatbar{display:flex;gap:6px;margin-top:8px}
.chatbar input{flex:1;background:#0f1822;color:#e8eef6;border:1px solid #2c3d52;border-radius:6px;padding:9px;font:14px ui-monospace,Menlo,Consolas,monospace}
.cstate{font-size:13px;color:#9fb0c4;margin-left:auto}
"""

CHAT_JS = """<script>
var last = 0, win = document.getElementById('win'), st = document.getElementById('cst');
function add(l) {
  var d = document.createElement('div'); d.className = 'l ' + l.k;
  var h = document.createElement('span'); h.className = 'h'; h.textContent = l.h; d.appendChild(h);
  d.appendChild(document.createTextNode(l.t)); win.appendChild(d);
}
function poll() {
  fetch('/chat/poll?after=' + last, {cache: 'no-store'}).then(function (r) { return r.json(); }).then(function (j) {
    var atEnd = win.scrollTop + win.clientHeight >= win.scrollHeight - 30;
    j.lines.forEach(function (l) { add(l); last = l.n; });
    if (j.lines.length && atEnd) win.scrollTop = win.scrollHeight;
    st.textContent = j.state === 'on' ? 'in chat' : (j.state === 'connecting' ? 'joining chat...' : 'not in chat' + (j.err ? ': ' + j.err : ''));
  }).catch(function () { st.textContent = 'dashboard not reachable'; });
}
function send(text) {
  var b = new URLSearchParams(); b.set('text', text);
  return fetch('/chat/send', {method: 'POST', body: b}).then(function (r) { return r.text(); }).then(function (t) {
    if (t !== 'ok') { add({k: 'sys', h: '', t: t}); } poll();
  });
}
document.getElementById('cf').addEventListener('submit', function (ev) {
  ev.preventDefault(); var i = document.getElementById('msg'); if (!i.value.trim()) return;
  send(i.value); i.value = ''; i.focus();
});
document.querySelectorAll('button[data-cmd]').forEach(function (b) {
  b.addEventListener('click', function () { send(b.getAttribute('data-cmd')); });
});
poll(); setInterval(poll, 2500);
</script>"""


def render_chat():
    chat_ensure()
    nav = ['<a href="/">&larr; Status</a>', '<a href="/mail">Mail</a>', '<a href="/chat" class="on">Chat</a>',
           '<a href="/term">Terminal</a>', '<a href="/control">Control</a>']
    who = CHAT_USER.upper() or "?"
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(NODE_NAME)} chat</title><style>{SCSS}{MCSS}{MCSS2}{CCSS}{CHCSS}</style></head><body><div class="wrap">
<div class="top"><span class="call">{e(NODE_NAME)}</span><span class="alias">chat &middot; as {e(who)}</span></div>
<nav class="nav">{''.join(nav)}</nav>
<div class="cbtns"><button class="sbtn" type="button" data-cmd="/U">Who's on</button><button class="sbtn" type="button" data-cmd="/P">Links</button>
<button class="sbtn" type="button" data-cmd="/T">Topics</button><button class="sbtn" type="button" data-cmd="/History 60">Last hour</button>
<span class="cstate" id="cst">joining chat...</span></div>
<div class="chatwin" id="win"></div>
<form class="chatbar" id="cf" method="post" action="/chat/send"><input id="msg" name="text" autocomplete="off" maxlength="240" placeholder="Type a message and press Enter (/h for chat commands)" autofocus>
<button class="btn">Send</button></form>
<div class="hint">You join the node's chat as {e(who)} while this page is open, and leave {CHAT_STAY_MIN} min after you close it.</div>
</div>{CHAT_JS}</body></html>"""



# ---------------------------------------------------------------- terminal (a plain Telnet session to the node)

TERM_IDLE_MIN = max(2, env_int("TERM_IDLE_MIN", 15))   # close a session this long after its page stops polling
TERM_LOGINS = {
    # two tabs: your own call (BBS login) and the node's sysop login
    "me": ((env("TERM_ME_USER") or BBS_USER or "Me").upper(), env("TERM_ME_USER") or BBS_USER, env("TERM_ME_PASS") or BBS_PASS),
    "sysop": (NODE_NAME.upper(), env("TERM_SYSOP_USER") or NODE_USER, env("TERM_SYSOP_PASS") or NODE_PASS),
}
TERMS = {}
TERM_LOCK = threading.Lock()
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def term_add(t, text, kind="in"):
    if not text:
        return
    with TERM_LOCK:
        t["seq"] += 1
        t["out"].append({"n": t["seq"], "t": text, "k": kind})
        size = sum(len(x["t"]) for x in t["out"])
        while size > 200000 and len(t["out"]) > 1:
            size -= len(t["out"].pop(0)["t"])


def _term_clean(txt):
    txt = txt.replace("\r\n", "\n").replace("\n\r", "\n").replace("\r", "\n")
    return ANSI.sub("", txt)


def _term_run(key, gen):
    t = TERMS[key]
    label, user, pw = TERM_LOGINS[key]
    s = None
    mine = lambda: t["gen"] == gen          # a Reconnect starts a new session; this one then stops quietly
    try:
        if not (user and pw):
            raise RuntimeError("no login for %s in settings.env" % label)
        term_add(t, "Connecting to %s:%d as %s...\n" % (CHAT_HOST, CHAT_PORT, user), "sys")
        s = socket.create_connection((CHAT_HOST, CHAT_PORT), timeout=10)
        t["sock"] = s
        got, rest = _chat_expect(s, "", r"(user|login|call\w*)\s*:?\s*\Z", 15)
        term_add(t, _term_clean(got))
        s.sendall(user.encode("latin-1") + b"\r")
        term_add(t, user + "\n", "me")
        got, rest = _chat_expect(s, rest, r"(password|user|login|call\w*)\s*:?\s*\Z", 15)
        if not re.search(r"password\s*:?\s*\Z", got, re.I):
            term_add(t, _term_clean(got))
            raise RuntimeError("the node asked for the user name again: %s is not a Telnet user on the node "
                               "(it needs a USER= line on the Telnet port, or set TERM_%s_USER / TERM_%s_PASS "
                               "in settings.env)" % (user, key.upper(), key.upper()))
        term_add(t, _term_clean(got))
        s.sendall(pw.encode("latin-1") + b"\r")
        term_add(t, "********\n", "me")
        if not mine():
            return
        t["state"] = "on"
        if rest:
            term_add(t, _term_clean(rest))
        while t["state"] == "on" and mine():
            if time.time() - t["seen"] > TERM_IDLE_MIN * 60:
                term_add(t, "\n[closed: page not open for %d min]\n" % TERM_IDLE_MIN, "sys")
                break
            buf, more = _chat_recv(s, "", 1.0)
            if more:
                term_add(t, _term_clean(buf))
    except Exception as ex:
        if mine():
            t["err"] = str(ex)
            term_add(t, "\n[%s]\n" % ex, "sys")
    finally:
        if mine():
            t["state"] = "off"
            t["sock"] = None
        if s:
            try:
                s.close()
            except Exception:
                pass


def term_get(key, start=True):
    if key not in TERM_LOGINS:
        raise KeyError(key)
    with TERM_LOCK:
        t = TERMS.setdefault(key, {"seq": 0, "out": [], "state": "off", "err": "", "sock": None, "seen": time.time(),
                                   "gen": 0})
        t["seen"] = time.time()
        if not (start and t["state"] == "off"):
            return t
        t["gen"] += 1
        t.update(state="connecting", err="", sock=None)
        gen = t["gen"]
    threading.Thread(target=_term_run, args=(key, gen), daemon=True).start()
    return t


def term_send(key, text):
    t = term_get(key, start=False)
    s = t.get("sock")
    if t["state"] != "on" or not s:
        raise RuntimeError("not connected (press Reconnect)")
    s.sendall(text.replace("\n", "\r").encode("latin-1", "replace") + b"\r")
    term_add(t, text + "\n", "me")


def term_close(key):
    t = term_get(key, start=False)
    s = t.get("sock")
    if s and t["state"] == "on":
        try:
            s.sendall(b"BYE\r")
            term_add(t, "BYE\n", "me")
            time.sleep(0.5)
        except Exception:
            pass
    with TERM_LOCK:
        t["gen"] += 1                       # the running thread stops quietly
        t["state"], t["sock"] = "off", None
    if s:
        try:
            s.close()
        except Exception:
            pass
    term_add(t, "[disconnected]\n", "sys")


def term_poll(key, after):
    t = term_get(key, start=False)
    with TERM_LOCK:
        if after > t["seq"]:
            after = 0
        out = [x for x in t["out"] if x["n"] > after]
    return json.dumps({"out": out, "state": t["state"], "err": t["err"]})


TMCSS = """
.termwin{background:#05080c;border:1px solid #1f2b3a;border-radius:8px;height:64vh;overflow-y:auto;padding:8px 10px;
 font:13px/1.35 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word;color:#cfe3cf}
.termwin .me{color:#93c5fd}.termwin .sys{color:#fcd38d;font-style:italic}
.tabs2{display:flex;gap:6px;margin:6px 0}
"""

TERM_JS = """<script>
var KEY = document.body.getAttribute('data-k'), last = 0, win = document.getElementById('win'), st = document.getElementById('cst');
var hist = [], hi = 0;
function add(x) { var s = document.createElement('span'); s.className = x.k; s.textContent = x.t; win.appendChild(s); }
function poll() {
  fetch('/term/poll?as=' + KEY + '&after=' + last, {cache: 'no-store'}).then(function (r) { return r.json(); }).then(function (j) {
    var atEnd = win.scrollTop + win.clientHeight >= win.scrollHeight - 40;
    if (j.out.length && j.out[0].n <= last) { win.textContent = ''; }
    j.out.forEach(function (x) { add(x); last = x.n; });
    if (j.out.length && atEnd) win.scrollTop = win.scrollHeight;
    st.textContent = j.state === 'on' ? 'connected' : (j.state === 'connecting' ? 'connecting...' : 'disconnected');
  }).catch(function () { st.textContent = 'dashboard not reachable'; });
}
function post(path, text) {
  var b = new URLSearchParams(); b.set('as', KEY); if (text !== undefined) b.set('text', text);
  return fetch(path, {method: 'POST', body: b}).then(function (r) { return r.text(); }).then(function (t) {
    if (t !== 'ok') add({k: 'sys', t: '[' + t + ']\\n'}); poll();
  });
}
var inp = document.getElementById('cmd');
document.getElementById('tf').addEventListener('submit', function (ev) {
  ev.preventDefault(); var v = inp.value; if (v) { hist.push(v); hi = hist.length; }
  post('/term/send', v); inp.value = ''; inp.focus(); win.scrollTop = win.scrollHeight;
});
inp.addEventListener('keydown', function (ev) {
  if (ev.key === 'ArrowUp' && hi > 0) { hi--; inp.value = hist[hi]; ev.preventDefault(); }
  if (ev.key === 'ArrowDown') { if (hi < hist.length - 1) { hi++; inp.value = hist[hi]; } else { hi = hist.length; inp.value = ''; } ev.preventDefault(); }
});
document.querySelectorAll('button[data-cmd]').forEach(function (b) {
  b.addEventListener('click', function () { post('/term/send', b.getAttribute('data-cmd')); inp.focus(); });
});
document.getElementById('bye').addEventListener('click', function () { post('/term/close'); });
document.getElementById('rc').addEventListener('click', function () { post('/term/open'); });
poll(); setInterval(poll, 1000);
</script>"""


def render_term(q):
    key = (q.get("as") or "me").lower()
    if key not in TERM_LOGINS:
        key = "me"
    label, user, _pw = TERM_LOGINS[key]
    term_get(key)
    nav = ['<a href="/">&larr; Status</a>', '<a href="/mail">Mail</a>', '<a href="/chat">Chat</a>',
           '<a href="/term" class="on">Terminal</a>', '<a href="/control">Control</a>']
    tabs = "".join('<a class="sbtn%s" href="/term?as=%s">%s</a>' % (" on" if k == key else "", k, e(v[0]))
                   for k, v in TERM_LOGINS.items())
    cmds = [("BBS", "BBS"), ("CHAT", "CHAT"), ("NODES", "NODES"), ("PORTS", "PORTS"), ("USERS", "USERS"),
            ("MHEARD %d" % VHF_PORT, "MH %d" % VHF_PORT), ("?", "?"), ("Enter", "")]
    cb = "".join('<button class="sbtn" type="button" data-cmd="%s">%s</button>' % (e(c), e(l)) for l, c in cmds)
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(NODE_NAME)} terminal ({e(label)})</title><style>{SCSS}{MCSS}{MCSS2}{CCSS}{CHCSS}{TMCSS}
.sbtn.on{{background:#2563eb;color:#fff;border-color:#2563eb}}</style></head><body data-k="{e(key)}"><div class="wrap">
<div class="top"><span class="call">{e(NODE_NAME)}</span><span class="alias">terminal &middot; logged in as {e(user or '?')}</span></div>
<nav class="nav">{''.join(nav)}</nav>
<div class="tabs2">{tabs}<span class="cstate" id="cst">connecting...</span></div>
<div class="cbtns">{cb}<button class="sbtn" type="button" id="rc">Reconnect</button><button class="sbtn" type="button" id="bye">Disconnect (BYE)</button></div>
<div class="termwin" id="win"></div>
<form class="chatbar" id="tf" method="post" action="/term/send"><input id="cmd" name="text" autocomplete="off" maxlength="250" placeholder="Type a node command and press Enter (Enter on its own sends a blank line; Up/Down = history)" autofocus>
<button class="btn">Send</button></form>
<div class="hint">A Telnet session to the node ({e(CHAT_HOST)}:{CHAT_PORT}) from the NAS. Each login is its own session, so you can have both open in two browser tabs.
It stays connected while this page is open and closes {TERM_IDLE_MIN} min after you leave it.</div>
</div>{TERM_JS}</body></html>"""


# ---------------------------------------------------------------- Winlink (Pat, in its own container in this compose)

WL_PAT_URL = env("WL_PAT_URL", "").rstrip("/")   # blank = Winlink off
WL_WEB_PORT = env_int("WL_WEB_PORT", 8091)          # host port of Pat's own web page
WL_ALIAS = env("WL_ALIAS", "node")                # Pat connect alias (set up by the Pat container)
WL_CHECK_MINUTES = env_int("WL_CHECK_MINUTES", 60)  # automatic send/receive; 0 = off
WL = {"unread": None, "total": 0, "ts": 0, "err": "", "last_check": 0, "last_result": "", "last_ok": None,
      "checking": False}


def wl_get(path, timeout=10):
    with urllib.request.urlopen(WL_PAT_URL + path, timeout=timeout) as r:
        return r.read()


def poll_winlink():
    if not WL_PAT_URL or not due("winlink", 300):
        return
    try:
        box = json.loads(wl_get("/api/mailbox/in") or b"[]") or []
        WL.update(unread=sum(1 for m in box if m.get("Unread")), total=len(box), ts=time.time(), err="")
    except Exception as ex:
        WL.update(err=("Pat container not answering (%s): it may still be installing after a re-paste; "
                       "see the linbpq-pat log in Docker" % ex) if isinstance(ex, urllib.error.URLError)
                  and not isinstance(ex, urllib.error.HTTPError) else str(ex), ts=time.time())
    last = float(kv_get("wl_last_check", 0) or 0)
    if WL_CHECK_MINUTES > 0 and not WL["checking"] and time.time() - last > WL_CHECK_MINUTES * 60:
        wl_check_start()


def _wl_check():
    try:
        kv_set("wl_last_check", time.time())
        r = json.loads(wl_get("/api/connect?url=" + urllib.parse.quote(WL_ALIAS), timeout=600) or b"{}")
        WL.update(last_ok=True, last_result="OK, %d received" % int(r.get("NumReceived", 0) or 0))
    except urllib.error.HTTPError as ex:
        WL.update(last_ok=False, last_result="failed: %s" % (ex.read().decode("utf-8", "replace").strip().splitlines() or ["HTTP %s" % ex.code])[0])
    except Exception as ex:
        WL.update(last_ok=False, last_result="failed: %s" % ex)
    finally:
        WL.update(checking=False, last_check=time.time())
        _DUE.pop("winlink", None)
        try:
            act_log("winlink-check", WL_ALIAS, "ok" if WL["last_ok"] else "failed", WL["last_result"])
        except Exception:
            pass


def wl_check_start():
    if WL["checking"]:
        return False
    WL["checking"] = True
    threading.Thread(target=_wl_check, daemon=True).start()
    return True


def wl_summary():
    if not WL_PAT_URL:
        return None
    if WL["err"] and WL["unread"] is None:
        return "Winlink not reachable"
    last = float(kv_get("wl_last_check", 0) or 0)
    bits = []
    if WL["unread"]:
        bits.append("%d Winlink unread" % WL["unread"])
    if WL["checking"]:
        bits.append("checking Winlink")
    elif WL["last_ok"] is False:
        bits.append("Winlink check failed")
    elif last:
        bits.append("WL checked %s ago" % short_ago(last))
    return " &middot; ".join(bits)


def render_debug():
    with LOCK:
        raw = dict(STATE["raw"])
        errs = dict(STATE["errors"])
    parts = ["<!doctype html><html><head><meta charset='utf-8'><title>debug</title><style>%s pre{white-space:pre-wrap;font-size:12px;background:#f7f7f9;padding:8px;max-height:400px;overflow:auto}</style></head><body><main style='display:block'>" % CSS]
    parts.append("<section><h2>Settings file</h2><pre>%s</pre></section>" % e(settings_report()))
    parts.append("<section><h2>Settings</h2><pre>%s</pre>" % e(json.dumps({
        "BPQ_URL": BPQ_URL, "NODE_USER": NODE_USER, "NODE_PASS set": bool(NODE_PASS), "BBS_USER": BBS_USER,
        "BBS_PASS set": bool(BBS_PASS), "PERSONAL_CALLS": PERSONAL_CALLS, "IP_PORT": IP_PORT, "VHF_PORT": VHF_PORT,
        "POLL_SECONDS": POLL_SECONDS, "LOG_POLL_SECONDS": LOG_POLL_SECONDS, "FAIL_THRESHOLD": FAIL_THRESHOLD,
        "FWD_STALE_HOURS": FWD_STALE_HOURS, "N8N_WEBHOOK_URL set": bool(N8N_WEBHOOK_URL), "EMAIL_FORWARD": EMAIL_FORWARD,
        "SMTP_HOST": SMTP_HOST, "SMTP_PORT": SMTP_PORT, "SMTP_SECURITY": SMTP_SECURITY, "EMAIL_TO": EMAIL_TO,
        "errors": errs}, indent=1)))
    parts.append("<form method=post action='/test/webhook' style='display:inline'><button>Send test n8n alert</button></form> "
                 "<form method=post action='/test/email' style='display:inline'><button>Send test email</button></form></section>")
    for k in sorted(raw):
        parts.append("<section><h2>%s</h2><pre>%s</pre></section>" % (e(k), e(raw[k])))
    parts.append("</main></body></html>")
    return "".join(parts)


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="text/html; charset=utf-8"):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        try:
            if self.path == "/healthz":
                return self.send(200, "ok", "text/plain")
            if self.path.startswith("/api/state"):
                with LOCK:
                    s = {k: v for k, v in STATE.items() if k != "raw"}
                return self.send(200, json.dumps(s, default=str, indent=1), "application/json")
            if self.path.startswith("/kiosk.json"):
                return self.send(200, kiosk_json(), "application/json")
            if self.path.startswith("/kiosk"):
                return self.send(200, render_kiosk("part=1" in self.path))
            if self.path.startswith("/debug"):
                return self.send(200, render_debug())
            if self.path.startswith("/details"):
                return self.send(200, render_details())
            u = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            if u.path == "/mail":
                return self.send(200, render_mail(q))
            if u.path == "/mail/compose":
                return self.send(200, render_compose(q))
            if u.path == "/control":
                return self.send(200, render_control(q))
            if u.path == "/chat":
                return self.send(200, render_chat())
            if u.path == "/winlink":
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0] or "localhost"
                self.send_response(302)
                self.send_header("Location", "http://%s:%d/" % (host, WL_WEB_PORT))
                self.end_headers()
                return
            if u.path == "/term":
                return self.send(200, render_term(q))
            if u.path == "/term/poll":
                return self.send(200, term_poll((q.get("as") or "").lower(), int(q.get("after", "0") or 0)), "application/json")
            if u.path == "/chat/poll":
                return self.send(200, chat_poll(int(q.get("after", "0") or 0)), "application/json")
            return self.send(200, render_status())
        except Exception:
            return self.send(500, "<pre>%s</pre>" % e(traceback.format_exc()))

    def do_POST(self):
        # only accept form posts from this dashboard's own pages
        origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
        host = self.headers.get("Host", "")
        if origin and urllib.parse.urlparse(origin).netloc != host:
            return self.send(403, "forbidden")
        if self.path in ("/mail/kill", "/mail/killall", "/mail/stop", "/mail/killheld"):
            n = int(self.headers.get("Content-Length", 0) or 0)
            form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
            one = lambda k: (form.get(k) or [""])[0]
            back = one("back") or mail_qs(f=one("f"), t=one("t"), q=one("q"))
            ids = [i for i in form.get("id", []) if i.isdigit()]
            flash = ""
            if self.path != "/mail/stop" and one("confirm") != "1" and (ids or self.path in ("/mail/killall", "/mail/killheld")):
                return self.send(200, render_kill_confirm(self.path, form))
            try:
                if self.path == "/mail/stop":
                    JOB["running"] = False
                elif self.path == "/mail/killheld":
                    start_kill_held()
                elif self.path == "/mail/killall":
                    start_kill(None, one("f") or "inbox", one("t"), one("q"), note="all in this view")
                elif len(ids) == 1:
                    refresh_msgs(30)
                    h = find_msg(ids[0])
                    if not h or h.get("status") in ("K", "D"):
                        raise RuntimeError("message %s is no longer in the list" % ids[0])
                    kill_one(ids[0])
                    flash = "Killed #%s on the BBS." % ids[0]
                    back = re.sub(r"(^|&)m=\d+", "", back).strip("&")
                elif ids:
                    start_kill(ids, note="%d selected" % len(ids))
            except Exception as ex:
                flash = "Not killed: %s" % ex
            self.send_response(303)
            self.send_header("Location", "/mail?" + back + ("&" + urllib.parse.urlencode({"flash": flash}) if flash else ""))
            self.end_headers()
            return
        if self.path in ("/term/send", "/term/close", "/term/open"):
            n = int(self.headers.get("Content-Length", 0) or 0)
            form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"),
                                                             keep_blank_values=True).items()}
            key = (form.get("as") or "").lower()
            try:
                if self.path == "/term/send":
                    term_send(key, form.get("text", ""))
                elif self.path == "/term/close":
                    term_close(key)
                else:
                    term_close(key)
                    time.sleep(1.2)
                    term_get(key)
                res = "ok"
            except KeyError:
                res = "unknown login"
            except Exception as ex:
                res = "Not sent: %s" % ex
            if "text/html" in (self.headers.get("Accept") or ""):
                self.send_response(303)
                self.send_header("Location", "/term?as=" + urllib.parse.quote(key))
                self.end_headers()
                return
            return self.send(200, res, "text/plain; charset=utf-8")
        if self.path == "/chat/send":
            n = int(self.headers.get("Content-Length", 0) or 0)
            form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}
            try:
                chat_send(form.get("text", ""))
                res = "ok"
            except Exception as ex:
                res = "Not sent: %s" % ex
            if "text/html" in (self.headers.get("Accept") or ""):
                self.send_response(303)
                self.send_header("Location", "/chat")
                self.end_headers()
                return
            return self.send(200, res, "text/plain; charset=utf-8")
        if self.path == "/control/do":
            n = int(self.headers.get("Content-Length", 0) or 0)
            form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}
            a_, t_ = form.get("a", ""), form.get("t", "")
            if a_ not in CTRL_ACTIONS:
                return self.send(400, "unknown action")
            if CTRL_ACTIONS[a_][4] and form.get("confirm") != "1":
                return self.send(200, render_ctrl_confirm(a_, t_))
            try:
                flash = ctrl_do(a_, t_)
            except Exception as ex:
                flash = "Not done: %s" % ex
            self.send_response(303)
            self.send_header("Location", "/control?" + urllib.parse.urlencode({"flash": flash}))
            self.end_headers()
            return
        if self.path == "/mail/send":
            n = int(self.headers.get("Content-Length", 0) or 0)
            form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}
            try:
                send_bbs_message(form.get("to", ""), form.get("subject", ""), form.get("body", ""), form.get("kind", "P"))
            except Exception as ex:
                return self.send(200, render_compose(form, "Not sent: %s" % ex))
            self.send_response(303)
            self.send_header("Location", "/mail?" + urllib.parse.urlencode(
                {"flash": "Sent to %s. It will appear on the BBS straight away." % form.get("to", "").upper()}))
            self.end_headers()
            return
        if self.path == "/test/webhook":
            res = post_webhook({"node": NODE_NAME, "check": "test", "state": "test",
                                "detail": "Test alert from the LinBPQ dashboard",
                                "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            return self.send(200, "<p>n8n test: %s</p><a href='/debug'>back</a>" % e(res))
        if self.path == "/test/email":
            try:
                send_email("[%s] dashboard test email" % NODE_NAME, "Test email from the %s dashboard." % NODE_NAME)
                res = "sent to %s" % EMAIL_TO
            except Exception as ex:
                res = "failed: %s" % ex
            return self.send(200, "<p>Email test: %s</p><a href='/debug'>back</a>" % e(res))
        self.send(404, "not found")

    def log_message(self, *a):
        pass


def main():
    db_init()
    with db() as c:                      # the node's own call was once listed as a forwarding partner
        c.execute("DELETE FROM alerts WHERE name=?", ("forward:" + base_call(NODE_NAME),))
        c.execute("DELETE FROM events WHERE name=?", ("forward:" + base_call(NODE_NAME),))
        c.execute("DELETE FROM fwd WHERE partner=?", (base_call(NODE_NAME),))
    if kv_get("polls_v2") is None:      # earlier versions stored raw poll results; start the bar afresh
        with db() as c:
            c.execute("DELETE FROM polls")
        kv_set("polls_v2", time.time())
    log("LinBPQ dashboard starting; polling", BPQ_URL, "every", POLL_SECONDS, "s; web on port", WEB_PORT)
    threading.Thread(target=poller, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", WEB_PORT), Handler).serve_forever()


main()
