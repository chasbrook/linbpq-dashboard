# LinBPQ status dashboard

A one-screen status board for a [LinBPQ](https://www.cantab.net/users/john.wiseman/Documents/) (G8BPQ) packet node and BBS, running as a single Docker container. It reads the node's own web pages, JSON API and logs, and shows at a glance whether the node, the BBS and mail forwarding are healthy. It also has a small mail client, a chat window, a Telnet terminal, Winlink mail, a control tab (with optional Home Assistant power control) and a 1280x400 kiosk view for a touchscreen beside the radio.

- **One file of Python, standard library only.** It runs on the stock `python:3.12-slim` image, with no build and no pip install.
- **Read-only by default.** It only changes anything on the node from the Mail and Control tabs (after a confirmation page) or from the Terminal tab (when you type).
- **Your secrets stay in one file.** Logins, tokens and options go in `settings.env`, so the compose file holds none and can be replaced by a newer one as it is.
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
| **Your mail** | The newest personal messages, with unread ones lit, plus Winlink unread | mail API, Pat |
| **Pi** | Temperature, under-voltage, SD use, USB backup age, clock sync, pending updates | `pi/stats` service on the Pi |
| **Radio** (optional) | Mains on/off, receive or transmit by power draw, and a 24 h power chart | Home Assistant REST API |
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
| **Terminal (`/term`)** | **Control (`/control`)** |
| ![Terminal](docs/screenshots/terminal.png) | ![Control](docs/screenshots/control.png) |
| **Chat (`/chat`)** | |
| ![Chat](docs/screenshots/chat.png) | |

- **`/kiosk`** is made for a GeeekPi DP-0059 1280x400 bar display, but works on any wide screen. It updates in place every 30 s without reloading, shows a red banner if the dashboard stops answering, and can dim itself from sunset to sunrise (`/kiosk?sun=LAT,LON&dim=25&touch=5&shift=3`). It shifts the picture a few pixels every few minutes to avoid image retention.
- **`/mail`** is a small BBS mail client with Personal, Sent, Bulletins and All folders, search, read, reply, forward, follow-up bulletin and kill. It can also kill in bulk, as a background job with progress. Reading uses LinBPQ's WebMail, and sending uses LinBPQ's own SMTP server.
- **`/chat`** joins the node's BPQ chat server over Telnet while the page is open, with history, who's on, and a send box. It leaves a few minutes after you close the page.
- **`/term`** is a plain Telnet session to the node, with auto-login and one tab per login (your own call and the node sysop), quick buttons for common commands, and command history. It closes itself 15 minutes after you leave the page. It's a dependable stand-in for LinBPQ's own Web Terminal, which crashes some builds (see the notes).
- **`/control`** has buttons to restart LinBPQ, check for and install updates safely, forward now, pause or resume a partner, back up to USB, clone the SD card to a USB card reader, reboot the Pi and switch the kiosk screen mode. Every action has a confirmation page and goes in an action log. It needs the `pi/control` service.
- **Home Assistant power** (optional): if the node's mains goes through a smart switch in Home Assistant, the Control tab shows the switch state and a 24 h power chart, and can do a **clean power-cycle** (shut the Pi down through `pi/control`, wait for it to go quiet, then switch off and on), a **hard reset** (cut the power at once), or turn the whole station off and on. The kiosk gets a RADIO light: RX, TX, low or mains off.
- **Winlink mail** (optional): a [Pat](https://getpat.io) container signs in to Winlink through your own node's Winlink gateway on the LAN, never by radio. The dashboard shows the unread count, runs send/receive on a timer or on demand, and links to Pat's own web page.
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
git clone https://github.com/chasbrook/linbpq-dashboard.git
cd linbpq-dashboard
cp settings.env.example settings.env
nano settings.env              # your logins, and any of the optional extras
nano docker-compose.yml        # BPQ_URL, NODE_NAME and your port numbers
docker compose up -d           # add --profile winlink to start Pat as well
```

Then open `http://<docker-host>:8090`. `settings.env` is read at start-up, so restart the container after editing it (`/debug` shows which values arrived, never the secrets themselves). History (last heard, last session, the 24 h bar) is kept in the `linbpq-dashboard-data` volume, so it survives restarts.

**NAS Docker UIs** (UGREEN, Synology Container Manager, Portainer and others) often want one pasted compose file with no extra files. Run `python3 tools/make_single_compose.py` to get `docker-compose.single.yml`, which has the app packed inside it, and paste that in. Put `settings.env` in the project's folder on the NAS, next to the compose.

> Avoid `& ? % +` and spaces in the passwords. LinBPQ's sign-in pages don't decode them.

### 3. On the Raspberry Pi (all optional)

| Folder | What it adds | Install |
|---|---|---|
| [`pi/stats`](pi/stats) | The Pi health tile (read-only, LAN-only, port 8098) | `sudo bash pi/stats/install.sh` |
| [`pi/control`](pi/control) | The Control tab's buttons (port 8099, checks your node SYSOP login) | `sudo bash pi/control/install.sh` |
| [`pi/backup`](pi/backup) | Nightly 7-day rolling backup to a USB stick | `sudo bash pi/backup/install.sh` |
| [`pi/sd-clone`](pi/sd-clone) | Clone the running SD card to a spare in a USB card reader (file by file, so the spare can be smaller), for the Control tab's button | `sudo bash pi/sd-clone/install.sh`, then `sudo bpq-sdclone --init /dev/sdX` once |
| [`pi/update-guard`](pi/update-guard) | Snapshot before any `linbpq` package upgrade, a check afterwards, `bpq-guard restore`, and a safe `bpq-update` | `sudo sh pi/update-guard/install.sh` |
| [`pi/kiosk`](pi/kiosk) | Chromium kiosk on an HDMI touchscreen, on Pi OS Bookworm or Trixie, desktop or Lite | `bash pi/kiosk/setup-kiosk.sh` (as your normal user) |

These assume the Hibbian/OARC package layout (`/etc/bpq32.cfg`, data in `/opt/oarc/bpq`, systemd unit `linbpq`). Each service reads its paths from environment variables if yours differ. `pi/control` also needs to be up to date for the clean power-cycle and SD clone. If the Pi runs a firewall, allow TCP 8098 and 8099 from the dashboard host only.

## Try it without a node

```sh
docker compose -f demo/docker-compose.demo.yml up
```

Then open `http://localhost:8090`. [`demo/mock_linbpq.py`](demo/mock_linbpq.py) pretends to be a LinBPQ node (web and Telnet), pi-stats, pi-control, Home Assistant and Pat, all with made-up data. It's also handy for working on the code.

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

There's more in [docs/linbpq-notes.md](docs/linbpq-notes.md), including the endpoints, the sign-in quirks, and the calls that crash LinBPQ (two in WebMail, plus the Web Terminal).

## Project layout

```
app.py                       the whole dashboard (web server, poller, pages, SQLite history)
docker-compose.yml           run it with git clone + docker compose (optional Pat service for Winlink)
settings.env.example         template for your logins and options (copy to settings.env)
tools/make_single_compose.py build a single paste-in compose for NAS Docker UIs
demo/                        a pretend LinBPQ node (plus Home Assistant and Pat), a demo compose and history seeding
pi/stats, pi/control         small services on the Pi for the health tile and Control tab
pi/kiosk                     touchscreen kiosk setup
pi/backup, pi/update-guard   USB backup and safe LinBPQ package upgrades
pi/sd-clone                  clone the SD card to a USB card reader
docs/                        notes on LinBPQ's web API, and the screenshots
```

## Status and limits

- Tested with LinBPQ 6.0.24.71 and 6.0.25.41 on a Raspberry Pi 4 (Pi OS Bookworm and Trixie), with the dashboard on a NAS.
- It has no authentication of its own. Do not expose it to the internet.
- Log formats change between LinBPQ versions now and then. If a card stays empty, `/debug` shows what the node actually sent.

## Licence

See [LICENSE](LICENSE).
