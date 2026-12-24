#!/usr/bin/env python3
"""A pretend LinBPQ node for trying the dashboard without a real one (and for the screenshots).

It answers the same URLs the dashboard reads from a real node, plus the two small Pi services:
  :8008  LinBPQ web server   (/api/*, /api/v1/mail/*, /Node/*, /WebMail/*)
  :8098  pi-stats            (/stats)
  :8099  pi-control          (/status, /run)
  :8010  node Telnet port    (node prompt and commands for the Terminal tab, plus chat)
  :8123  Home Assistant      (radio power, current and mains switch)
  :8180  Pat                 (Winlink mailbox, for the Winlink card)

All callsigns are made up. Q prefixes are never issued to radio amateurs.
Standard library only:  python3 demo/mock_linbpq.py
"""
import json, socket, socketserver, threading, time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NODE, ALIAS, BBS = "Q0DEMO", "DEMO", "Q0DEMO"
PARTNERS = {"Q1BBS": ("00:30:00", 1), "Q2BBS": ("01:00:00", 0)}      # call: (forwarding interval, queued)
START = time.time() - 3 * 86400 - 5 * 3600
NOW = time.time

MSGS = []
_subjects_b = [("ALL", "Q5ABC", "Club net tonight 20:00 on the local repeater"),
               ("ALL", "Q6XYZ", "Packet node map updated"),
               ("KEPS", "Q7SAT", "Weekly Keplerian elements"),
               ("DX", "Q8DX", "Band conditions report"),
               ("ALL", "Q5ABC", "Rally this weekend, bring your spare TNCs"),
               ("WX", "Q9WX", "Weather summary for the region"),
               ("ALL", "Q3RFZ", "New BBS on the network, please add to your forwarding")]
_subjects_p = [("Q4AAA", "Q7RF", "Thanks for the help with the TNC", "N"),
               ("Q4AAA", "Q3RFZ", "Re: link test last night", "N"),
               ("SYSOP", "SYSTEM", "Message 1203 Held", "N"),
               ("Q4AAA", "Q6XYZ", "Forwarding schedule", "Y"),
               ("SYSOP", "Q5ABC", "Account request", "Y")]
_n = 1180
for i, (to, frm, subj) in enumerate(_subjects_b * 3):
    _n += 1
    MSGS.append({"id": _n, "mid": "%d_Q1BBS" % (40000 + _n), "rcvd": int(NOW() - (60 - i) * 2900),
                 "type": "B", "status": "$", "to": to, "from": frm, "size": 800 + i * 37, "subject": subj})
for i, (to, frm, subj, st) in enumerate(_subjects_p):
    _n += 1
    MSGS.append({"id": _n, "mid": "%d_Q0DEMO" % (50000 + _n), "rcvd": int(NOW() - (5 - i) * 5400),
                 "type": "P", "status": st, "to": to, "from": frm, "size": 420 + i * 50, "subject": subj})
BODY = ("Hi,\n\nThe link tested fine last night on the IP side and the queue cleared in one\n"
        "session. I'll leave forwarding at every 30 minutes for now.\n\n73 de Q3RFZ\n")


def ts_bpq(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%y%m%d %H:%M:%S")


def bbs_log(day):
    """A day of BBS log in LinBPQ's format: YYMMDD HH:MM:SS <flag><call padded to 10><text>."""
    out = []
    d0 = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
    t = d0 + 600
    while t < min(NOW(), d0 + 86400):
        for p, (iv, _q) in PARTNERS.items():
            out += ["%s |%-10sConnecting to BBS %s" % (ts_bpq(t), p, p),
                    "%s <%-10s[BPQ-6.0.25.41-B2FWIHJM$]" % (ts_bpq(t + 2), p),
                    "%s >%-10sFF" % (ts_bpq(t + 3), p),
                    "%s <%-10sFQ" % (ts_bpq(t + 4), p),
                    "%s |%-10s%s Disconnected" % (ts_bpq(t + 5), p, p)]
        t += 1800
    for call, h in (("Q4AAA", 9.2), ("Q5ABC", 13.6), ("Q6XYZ", 19.1)):
        if d0 + h * 3600 < NOW():
            out.append("%s |%-10sIncoming Connect from %s" % (ts_bpq(d0 + h * 3600), call, call))
    out.sort()
    return "\n".join(out)


def routes_html():
    rows = [("1", "Q1BBS-1", "192", "14", "0"), ("1", "Q2BBS-7", "180", "9", "6"), ("5", "Q7RF-2", "160", "3", "41")]
    tr = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s m ago</td></tr>" % r for r in rows)
    return ("<html><body><h2>Routes</h2><table><tr><th>Port</th><th>Call</th><th>Quality</th>"
            "<th>Node Count</th><th>Last Heard</th></tr>%s</table></body></html>" % tr)


def mheard(port):
    now = datetime.now(timezone.utc)
    if port == 1:
        rows = [("Q1BBS-1", 1, 4211), ("Q2BBS-7", 6, 1880), ("Q8DX-5", 47, 212)]
    else:
        rows = [("Q7RF-2", 41, 930), ("Q4AAA-1", 95, 112), ("Q9WX-3", 210, 51)]
    return {"mheard": [{"callSign": c, "lastHeard": (now - timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S"),
                        "packets": p} for c, m, p in rows]}


class Node(BaseHTTPRequestHandler):
    def send(self, body, ctype="application/json", code=200, headers=()):
        b = body.encode("latin-1") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def j(self, obj):
        self.send(json.dumps(obj))

    def do_GET(self):
        p = self.path
        if p.startswith("/api/info"):
            return self.j({"info": {"NodeCall": NODE, "Alias": ALIAS, "Locator": "IO91", "Version": "6.0.25.41"}})
        if p.startswith("/api/ports"):
            return self.j({"ports": [{"Number": 1, "ID": "AXIP", "State": "Active"},
                                     {"Number": 5, "ID": "VHF 1200", "State": "Active"},
                                     {"Number": 9, "ID": "Telnet", "State": "Active"}]})
        if p.startswith("/api/links"):
            return self.j({"links": [{"farCall": "Q1BBS-1", "ourCall": NODE, "port": "1", "state": "Active"}]})
        if p.startswith("/api/users"):
            return self.j({"users": [{"Call": "Q4AAA-1", "Port": 5}]})
        if p.startswith("/api/mheard/"):
            return self.j(mheard(int(p.rsplit("/", 1)[1])))
        if p.startswith("/api/v1/mail/login"):
            return self.j({"access_token": "D3M0T0K3N", "expires_at": int(NOW() + 7200), "scope": "mail"})
        if p.startswith("/api/v1/mail/FwdQLen"):
            return self.j({"forwardqueuelength": [{"call": c, "queueLength": q} for c, (_i, q) in PARTNERS.items()]
                           + [{"call": BBS, "queueLength": 0}]})
        if p.startswith("/api/v1/mail/FwdConfig"):
            return self.j({c: {"forwardingInterval": iv, "enableForwarding": True} for c, (iv, _q) in PARTNERS.items()})
        if p.startswith("/api/v1/mail/msgs"):
            return self.j({"msgs": MSGS})
        if p.startswith("/Node/Stats.html"):
            up = NOW() - START
            return self.send("<table><tr><td>Uptime (Days Hours Mins)</td><td>%d:%02d:%02d</td></tr></table>"
                             % (up // 86400, up % 86400 // 3600, up % 3600 // 60), "text/html")
        if p.startswith("/Node/Routes.html"):
            return self.send(routes_html(), "text/html")
        if p.startswith("/Node/ShowLog.html"):
            day = datetime.strptime(p.split("date=")[1][:10], "%Y-%m-%d")
            text = bbs_log(day) if "BBS" in p else ""
            return self.send("<html><textarea>%s</textarea></html>" % text, "text/html")
        if p.startswith("/WebMail/WM?"):
            num = int(p.rsplit("&", 1)[1])
            m = next((m for m in MSGS if m["id"] == num), None)
            if not m:
                return self.send("<html>not found</html>", "text/html")
            txt = ("From: %s\nTo: %s\nType/Status: %s%s\nDate/Time: %s\nBid: %s\nTitle: %s\n\n%s\n[End of Message #%d from %s]"
                   % (m["from"], m["to"], m["type"], m["status"], datetime.fromtimestamp(m["rcvd"], timezone.utc)
                      .strftime("%d-%b %H:%MZ"), m["mid"], m["subject"], BODY, num, BBS))
            return self.send('<html><textarea id="txt">%s</textarea></html>' % txt, "text/html")
        self.send("not found", "text/plain", 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        if self.path.startswith("/Node/Signon"):
            return self.send("<html>ok</html>", "text/html", headers=[("Set-Cookie", "BPQSessionCookie=N0DEMO0001; Path=/")])
        if self.path.startswith("/WebMail/Signon"):
            return self.send('<html><a href="/WebMail/WMB?W1A2B3C4D">Bulls</a></html>', "text/html")
        self.send("not found", "text/plain", 404)

    def log_message(self, *a):
        pass


class Stats(Node):
    def do_GET(self):
        now = int(NOW())
        last = datetime.now(timezone.utc).replace(hour=3, minute=0, second=0).timestamp()
        if last > now:
            last -= 86400
        self.j({"host": "linbpq", "time": now, "uptime_s": now - int(START) + 600, "os": "Debian GNU/Linux 13 (trixie)",
                "temp_c": 48.2, "throttled": 0, "root": {"path": "/", "used_pct": 11.4, "free_gb": 50.2},
                "mem": {"total_mb": 3796, "used_pct": 14.0}, "load": [0.08, 0.05, 0.01], "cpus": 4,
                "bpq": {"unit": "linbpq", "active": True, "state": "running", "since": int(START), "restarts": 0},
                "ntp_synced": True, "backup": {"configured": True, "dir": "/mnt/usbbackup", "mounted": True,
                                               "last_ts": int(last), "size_mb": 32, "disk": {"used_pct": 7.0}},
                "updates": 0, "updates_ts": now, "diag": {}})


class Control(Node):
    def do_GET(self):
        self.j({"version": "demo", "host": "linbpq", "time": NOW(), "bpq": "active", "job": None,
                "jobs": [{"id": 3, "action": "backup", "target": "", "who": "SYSOP", "running": False, "ok": True,
                          "start": NOW() - 5400, "end": NOW() - 5390, "summary": "bpq-Sat.tgz written (32 MB)"}],
                "available": {"sdclone": False, "backup": True, "update": True, "fwd": True},
                "telnet_as": "SYSOP", "telnet_bbs_sysop": True})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.j({"id": 4})


NODE_REPLIES = {
    "NODES": "DEMO:Q0DEMO} Nodes\r\nQ1BBS:Q1BBS-1  Q2BBS:Q2BBS-7  RFNODE:Q7RF-2\r\n",
    "PORTS": ("DEMO:Q0DEMO} Ports\r\n  1 AXIP\r\n  5 VHF 144.950 1200\r\n  9 Telnet\r\n"),
    "MH 5": ("DEMO:Q0DEMO} Heard List for Port 5\r\nQ7RF-2     00:00:41:12\r\n"
             "Q4AAA-1    00:01:35:02\r\nQ9WX-3     00:03:30:44\r\n"),
    "USERS": ("DEMO:Q0DEMO} BPQ32 Version 6.0.25.41\r\nTelnet(SYSOP)  <--> Node(Q0DEMO)\r\n"
              "Port 5 (Q4AAA-1) <--> BBS(Q0DEMO)\r\n"),
    "?": "DEMO:Q0DEMO} BBS CHAT CONNECT BYE INFO NODES PORTS ROUTES USERS MHEARD\r\n",
    "BBS": ("DEMO:Q0DEMO} Connected to BBS\r\n[BPQ-6.0.25.41-B2FWIHJM$]\r\nHello, 3 messages for you. "
            "Latest Message is 1206, Last listed is 1203\r\nde Q0DEMO>\r\n"),
}


class Telnet(socketserver.BaseRequestHandler):
    """A node Telnet port: login, a node prompt and a few commands, and CHAT for the Chat tab."""
    def handle(self):
        s = self.request
        say = lambda t: s.sendall(t.encode())
        def line():
            buf = b""
            while not buf.endswith(b"\r"):
                d = s.recv(1)
                if not d:
                    raise ConnectionError
                buf += d
            return buf.decode().strip()
        try:
            say("user:"); line(); say("password:"); line()
            say("Welcome to the %s demo node\r\nType ? for a list of commands\r\n" % ALIAS)
            while True:
                cmd = line()
                if cmd.upper() == "CHAT":
                    return self.chat(say, line)
                if cmd.upper() in ("BYE", "B"):
                    return
                say(NODE_REPLIES.get(cmd.upper(), "DEMO:Q0DEMO} " if not cmd else "DEMO:Q0DEMO} Invalid command\r\n"))
        except Exception:
            return

    def chat(self, say, line):
        say("[BPQChatServer-6.0.25.41]\r\nHello. Type /h for help\r\n")
        chat = [("Q5ABC", "evening all, anyone on the net tonight?"), ("Q7RF", "yes, I'll be there on the repeater"),
                ("Q3RFZ", "link to the new BBS is working now, thanks for the help"), ("Q5ABC", "great news 73")]
        while True:
            cmd = line()
            if cmd.startswith("/History"):
                for i, (c, t) in enumerate(chat):
                    say("%s %s:%s\r\n" % ((datetime.now() - timedelta(minutes=40 - i * 9)).strftime("%H:%M"), c, t))
            elif cmd.upper().startswith("/QUIT"):
                say("*** Disconnected\r\n")
                return


class HomeAssistant(Node):
    """Just the REST calls the dashboard makes: entity states and the power history."""
    def do_GET(self):
        p = self.path
        if p.startswith("/api/states/"):
            ent = p.split("/api/states/", 1)[1]
            if ent.startswith("switch."):
                return self.j({"entity_id": ent, "state": "on"})
            if ent.endswith("_current"):
                return self.j({"entity_id": ent, "state": "1.6", "attributes": {"unit_of_measurement": "A"}})
            return self.j({"entity_id": ent, "state": "19.4", "attributes": {"unit_of_measurement": "W"}})
        if p.startswith("/api/history/period/"):
            now = NOW()
            pts = []
            for k in range(288):                 # every 5 min: ~19 W receive, short transmit peaks
                t = now - 86400 + k * 300
                w = 19.0 + (k % 7) * 0.2
                if k % 23 == 0:
                    w = 62.0 + (k % 5)
                pts.append({"state": "%.1f" % w,
                            "last_changed": datetime.fromtimestamp(t, timezone.utc).isoformat()})
            return self.j([pts])
        self.send("not found", "text/plain", 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.j([])


class Pat(Node):
    """Pat's mailbox API, enough for the Winlink card."""
    def do_GET(self):
        if self.path.startswith("/api/mailbox/in"):
            return self.j([{"MID": "DEMO%04d" % i, "Subject": "Test message %d" % i, "Unread": i == 1,
                            "From": {"Addr": "Q5ABC"}, "Date": datetime.now(timezone.utc).isoformat()}
                           for i in range(1, 4)])
        if self.path.startswith("/api/connect"):
            return self.j({"NumSent": 0, "NumReceived": 0})
        self.send("not found", "text/plain", 404)


def serve(port, handler):
    ThreadingHTTPServer(("0.0.0.0", port), handler).serve_forever()


if __name__ == "__main__":
    for port, h in ((8098, Stats), (8099, Control), (8123, HomeAssistant), (8180, Pat)):
        threading.Thread(target=serve, args=(port, h), daemon=True).start()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    threading.Thread(target=socketserver.ThreadingTCPServer(("0.0.0.0", 8010), Telnet).serve_forever, daemon=True).start()
    print("mock LinBPQ on :8008 (web), :8010 (telnet), :8098 (pi-stats), :8099 (pi-control), :8123 (HA), :8180 (Pat)")
    serve(8008, Node)
