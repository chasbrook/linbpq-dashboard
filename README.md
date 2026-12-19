# LinBPQ status dashboard

A one-screen status board for a [LinBPQ](https://www.cantab.net/users/john.wiseman/Documents/) (G8BPQ) packet node and BBS, running as a single Docker container. It reads the node's own web pages, JSON API and logs, and shows at a glance whether the node, the BBS and mail forwarding are healthy. It also has a small mail client, a chat window, a control tab and a 1280x400 kiosk view for a touchscreen beside the radio.

- **One file of Python, standard library only.** It runs on the stock `python:3.12-slim` image, with no build and no pip install.
- **Read-only by default.** It only changes anything on the node from the Mail and Control tabs, and only after a confirmation page.
- **LAN only.** There is no login page, so keep it behind your firewall or VPN.

![Status board](docs/screenshots/status.png)

*All screenshots use a pretend node from [`demo/`](demo/). Every callsign in them is made up: the Q prefixes are never issued to amateurs.*

## What it shows

| Lamp / card | What it means | Where the data comes from |
|---|---|---|
| **Node** | LinBPQ answers, and how long it has been up | `/api/info`, `/Node/Stats.html` |
| **BBS** | The mail server answers, with its message count | `/api/v1/mail/login`, `/api/v1/mail/msgs` |
| **Forward** | Each forwarding partner: queue length, last good session, stalled or paused | `/api/v1/mail/FwdQLen`, `FwdConfig`, and the BBS log |
| **Neighbours** | Routes from the node table, heard recently or gone quiet | `/Node/Routes.html`, `/api/mheard/<port>`, `/api/links` |
| **Heard on IP / RF** | The last stations heard on your AXIP and radio ports | `/api/mheard/<port>`, kept in SQLite |
| **Latest users** | Who connected to the BBS and when, plus who is on now | BBS log, `/api/users` |
| **Your mail** | The newest personal messages, with unread ones lit | mail API |
| **Pi** | Temperature, under-voltage, SD use, USB backup age, clock sync, pending updates | `pi/stats` service on the Pi |
| **24 h bar** | Half-hour slots: green good, amber forwarding problem, red node or BBS down | the dashboard's own poll history |

The overall verdict at the top right (ALL GOOD, FORWARDING STALLED, NODE DOWN and so on) also sets the browser tab's icon colour, so you can see it from another tab.

### Forwarding health, done carefully

A queue of one or two messages between scheduled calls is normal, and an idle AX.25 link drops on its own, so neither counts as a fault. Instead:

- A **good session** is one where the partner sent its BBS SID and took part in the FBB exchange (`FA`/`FB`/`FS`/`FF`/`FQ`), read from the BBS log.
- A partner is **stalled** only when mail is queued and there has been no good session for three times that partner's own forwarding interval (at least an hour).
- A call out counts as **failed** only if the partner never sent a SID.
- A neighbour goes **amber** after 60 minutes unheard and **red** after 3 hours (you can change both).

## Other pages

| Kiosk (`/kiosk`, 1280x400) | Mail (`/mail`) |
|---|---|
| ![Kiosk](docs/screenshots/kiosk.png) | ![Mail](docs/screenshots/mail.png) |
| **Chat (`/chat`)** | **Control (`/control`)** |
| ![Chat](docs/screenshots/chat.png) | ![Control](docs/screenshots/control.png) |

- **`/kiosk`** is made for a GeeekPi DP-0059 1280x400 bar display, but works on any wide screen. It updates in place every 30 s without reloading, shows a red banner if the dashboard stops answering, and can dim itself from sunset to sunrise (`/kiosk?sun=LAT,LON&dim=25&touch=5&shift=3`). It shifts the picture a few pixels every few minutes to avoid image retention.
- **`/mail`** is a small BBS mail client with Personal, Sent, Bulletins and All folders, search, read, reply, forward, follow-up bulletin and kill. It can also kill in bulk, as a background job with progress. Reading uses LinBPQ's WebMail, and sending uses LinBPQ's own SMTP server.
- **`/chat`** joins the node's BPQ chat server over Telnet while the page is open, with history, who's on, and a send box. It leaves a few minutes after you close the page.
- **`/control`** has buttons to restart LinBPQ, check for and install updates safely, forward now, pause or resume a partner, back up to USB, reboot the Pi and switch the kiosk screen mode. Every action has a confirmation page and goes in an action log. It needs the `pi/control` service. If you set up Home Assistant, it can also power-cycle the radio and show a 24 h power chart.
- **`/details`** has the full tables, and **`/debug`** shows the raw replies from the node with passwords hidden, plus test buttons for the webhook and email.

## Alerts

When a state changes, the dashboard POSTs JSON to `N8N_WEBHOOK_URL` (n8n, Node-RED, Home Assistant or anything else that takes a webhook):

```json
{"node": "N0CALL", "check": "forward:Q1BBS", "state": "stalled", "previous": "ok",
 "detail": "3 queued, last good session 19 Dec 14:02", "time_utc": "2026-12-19T17:30:00+00:00",
 "dashboard": "LinBPQ dashboard"}
```

The checks are `node`, `bbs`, `forward:<PARTNER>`, `pi`, and `neighbour:<CALL>` if you set `ALERT_ON_LINKS=true`. A "down" has to be seen `FAIL_THRESHOLD` polls in a row before it is sent, and a recovery is sent straight away.

As an option, it can email you a one-line notice of each new personal message (sender, subject and a link, but never the body), plus a daily summary.

## Install

### 1. On the node

Turn on LinBPQ's web server and JSON API in `bpq32.cfg`. The JSON API has been there since 6.0.24.

```
HTTPPORT=8008
```

You need a node SYSOP login (a `USER=` line ending in `SYSOP`) for the logs and the forwarding queue, and your own BBS login for mail. For the Mail tab's send button, set an SMTP port and tick **Enable Remote Access** in *BBS Mail Mgmt > Configuration*, then restart LinBPQ.

### 2. The dashboard

```sh
git clone https://github.com/<you>/linbpq-dashboard.git
cd linbpq-dashboard
nano docker-compose.yml        # set BPQ_URL, NODE_NAME, the logins and your port numbers
docker compose up -d
```

Then open `http://<docker-host>:8090`. History (last heard, last session, the 24 h bar) is kept in the `linbpq-dashboard-data` volume, so it survives restarts.

**NAS Docker UIs** (UGREEN, Synology Container Manager, Portainer and others) often want one pasted compose file with no extra files. Run `python3 tools/make_single_compose.py` to get `docker-compose.single.yml`, which has the app packed inside it, and paste that in.

> Avoid `& ? % +` and spaces in the passwords. LinBPQ's sign-in pages don't decode them.

### 3. On the Raspberry Pi (all optional)

| Folder | What it adds | Install |
|---|---|---|
| [`pi/stats`](pi/stats) | The Pi health tile (read-only, LAN-only, port 8098) | `sudo bash pi/stats/install.sh` |
| [`pi/control`](pi/control) | The Control tab's buttons (port 8099, checks your node SYSOP login) | `sudo bash pi/control/install.sh` |
| [`pi/backup`](pi/backup) | Nightly 7-day rolling backup to a USB stick | `sudo bash pi/backup/install.sh` |
| [`pi/update-guard`](pi/update-guard) | Snapshot before any `linbpq` package upgrade, a check afterwards, `bpq-guard restore`, and a safe `bpq-update` | `sudo sh pi/update-guard/install.sh` |
| [`pi/kiosk`](pi/kiosk) | Chromium kiosk on an HDMI touchscreen, on Pi OS Bookworm or Trixie, desktop or Lite | `bash pi/kiosk/setup-kiosk.sh` (as your normal user) |

These assume the Hibbian/OARC package layout (`/etc/bpq32.cfg`, data in `/opt/oarc/bpq`, systemd unit `linbpq`). Each service reads its paths from environment variables if yours differ. If the Pi runs a firewall, allow TCP 8098 and 8099 from the dashboard host only.

## Try it without a node

```sh
docker compose -f demo/docker-compose.demo.yml up
```

Then open `http://localhost:8090`. [`demo/mock_linbpq.py`](demo/mock_linbpq.py) pretends to be a LinBPQ node, pi-stats, pi-control and a Telnet chat port, all with made-up data. It's also handy for working on the code.

## Code examples

**The LinBPQ JSON API needs no login for node data.** The dashboard reads it like this:

```python
info = CLIENT.api("/api/info", "api_info").get("info", {})
# {"NodeCall": "N0CALL", "Alias": "NODE", "Locator": "IO91", "Version": "6.0.25.41"}
heard = CLIENT.api("/api/mheard/%d" % port, "api_mheard")
# {"mheard": [{"callSign": "Q1BBS-1", "lastHeard": "2026-12-19 18:50:02", "packets": 4211}, ...]}
```

**LinBPQ builds its JSON by hand,** so the parser repairs the usual faults before giving up:

```python
def loads_loose(text):
    t = (text or "").strip()
    try:
        return json.loads(t, strict=False)
    except Exception:
        pass
    t2 = re.sub(r'\\(?![\\"/bfnrtu])', r'\\\\', t)          # stray backslashes in paths
    t2 = re.sub(r',\s*([\]}])', r'\1', t2)                  # trailing commas
    t2 = re.sub(r'^\{\s*"(\w+)"\s*\]\s*\}\Z', r'{"\1":[]}', t2)   # {"msgs"]} for an empty list
    return json.loads(t2, strict=False)
```

**The `/Mail` and `/WebMail` pages come back as zero bytes unless you accept deflate:**

```python
headers["Accept-Encoding"] = "deflate"
with urllib.request.urlopen(req) as r:
    body = r.read()
    if "deflate" in (r.headers.get("Content-Encoding") or "").lower():
        try:
            body = zlib.decompress(body)
        except zlib.error:
            body = zlib.decompress(body, -15)      # raw deflate
```

**Reading the BBS log** for forwarding sessions (the line format is `YYMMDD HH:MM:SS`, a flag, the call padded to 10, then the text):

```python
BBS_LINE = re.compile(r"^(\d\d)(\d\d)(\d\d) (\d\d):(\d\d):(\d\d) (.)(.{0,10})(.*)\Z")
# 261219 18:02:11 |Q1BBS     Connecting to BBS Q1BBS
# 261219 18:02:13 <Q1BBS     [BPQ-6.0.25.41-B2FWIHJM$]      <- partner's SID: the session is real
# 261219 18:02:14 >Q1BBS     FF
```

There's more in [docs/linbpq-notes.md](docs/linbpq-notes.md), including the endpoints, the sign-in quirks and two WebMail calls that crash LinBPQ.

## Project layout

```
app.py                       the whole dashboard (web server, poller, pages, SQLite history)
docker-compose.yml           run it with git clone + docker compose
tools/make_single_compose.py build a single paste-in compose for NAS Docker UIs
demo/                        a pretend LinBPQ node, a demo compose and history seeding
pi/stats, pi/control         small services on the Pi for the health tile and Control tab
pi/kiosk                     touchscreen kiosk setup
pi/backup, pi/update-guard   USB backup and safe LinBPQ package upgrades
docs/                        notes on LinBPQ's web API, and the screenshots
```

## Status and limits

- Tested with LinBPQ 6.0.24.71 and 6.0.25.41 on a Raspberry Pi 4 (Pi OS Bookworm and Trixie), with the dashboard on a NAS.
- It has no authentication of its own. Do not expose it to the internet.
- Log formats change between LinBPQ versions now and then. If a card stays empty, `/debug` shows what the node actually sent.

## Licence

See [LICENSE](LICENSE).
