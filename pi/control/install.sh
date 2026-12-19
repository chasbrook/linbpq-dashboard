#!/bin/bash
# Installs the LinBPQ Pi control service (port 8099, LAN only, needs a node SYSOP login).
set -e
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
python3 -m py_compile pi-control.py
install -d -m 755 /usr/local/lib/pi-control /var/lib/pi-control
install -m 755 pi-control.py /usr/local/lib/pi-control/pi-control.py
cat > /etc/systemd/system/pi-control.service <<'UNIT'
[Unit]
Description=LinBPQ Pi control service for the LinBPQ dashboard (LAN only, sysop login)
After=network-online.target linbpq.service
Wants=network-online.target

[Service]
Environment=PORT=8099
Environment=BPQ_UNIT=linbpq
Environment=BPQ_CFG=/etc/bpq32.cfg
Environment=BPQ_DIR=/opt/oarc/bpq
ExecStart=/usr/bin/python3 /usr/local/lib/pi-control/pi-control.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable pi-control >/dev/null 2>&1
systemctl restart pi-control
sleep 3
echo
echo "pi-control: $(systemctl is-active pi-control)"
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8099/status || true)
[ "$code" = 401 ] && echo "Port 8099 answers and asks for a login: OK" || echo "Port 8099 check: HTTP $code (expected 401)"
cd /usr/local/lib/pi-control && python3 -c '
import importlib.util as u
s = u.spec_from_file_location("pc", "pi-control.py"); m = u.module_from_spec(s); s.loader.exec_module(m)
who, port, cmd, ok = m.telnet_identity()
users = m.bpq_config()[0]
print("SYSOP logins in bpq32.cfg:", ", ".join(x["user"] for x in users if x["sysop"]) or "NONE")
print("Telnet port:", port or "NOT FOUND")
if who:
    print("Forwarding commands will log in as %s (call %s):" % (who["user"], who["call"]),
          "BBS sysop flag OK" if ok else "WARNING: that call is not a BBS sysop; tick Sysop for it in BBS Users")
'
if command -v nft >/dev/null && nft list ruleset 2>/dev/null | grep -q 'policy drop'; then
  echo "NOTE: an nftables firewall with policy drop is active: allow TCP 8099 from the dashboard host."
fi
echo "Done. Set NODE_USER/NODE_PASS in the dashboard compose (already there) and open the Control tab."
