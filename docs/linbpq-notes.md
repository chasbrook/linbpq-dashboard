# Notes on LinBPQ's web interface

Things learned while building the dashboard, checked against the LinBPQ source and against real
LinBPQ 6.0.24.71 and 6.0.25.41 builds. They may help anyone else scripting against a BPQ node.

## Endpoints

| Path | Auth | Notes |
|---|---|---|
| `GET /api/info` | none | `{"info": {"NodeCall", "Alias", "Locator", "Version"}}` |
| `GET /api/ports` | none | `{"ports": [{"Number", "ID", "State"}]}` |
| `GET /api/links` | none | `{"links": [{"farCall", "ourCall", "port", "state"}]}`, where state is `Active` when up |
| `GET /api/users` | none | users connected now |
| `GET /api/mheard/<port>` | none | `lastHeard` is UTC, `YYYY-MM-DD HH:MM:SS` |
| `GET /api/v1/mail/login?USER&PASS` | BBS user | returns `access_token`, valid about 2 hours. The user and password are read raw, so avoid `& ? % +` and spaces |
| `GET /api/v1/mail/msgs?TOKEN` | token | Put the token in the query string (not only a Bearer header) so your own callsign applies. The reply stops at about 244 KB, roughly the newest 1300 messages |
| `GET /api/v1/mail/FwdQLen?TOKEN` | BBS sysop | queue length per partner. A 200 here is a handy "am I sysop?" test |
| `GET /api/v1/mail/FwdConfig?TOKEN` | BBS sysop | per partner: `forwardingInterval` (`HH:MM:SS`), `enableForwarding`. Your own BBS call is listed too, so filter it out |
| `POST /Node/Signon?Node` | node SYSOP | form body `user=..&password=..`, which sets `BPQSessionCookie` |
| `GET /Node/ShowLog.html?date=YYYY-MM-DD&BBS=BBS+Log` | cookie | log text inside a `<textarea>`. `Telnet=Telnet+Log` and others work the same way |
| `GET /Node/Routes.html` | none | HTML table only, with no JSON equivalent. A `!` after the call means a locked route, and `>` in the port column means the link is up |
| `GET /Node/Stats.html` | none | uptime as `D:HH:MM` |

## Quirks

- **Deflate or nothing.** `/Mail/*` and `/WebMail/*` pages return all-NUL bytes unless the request has `Accept-Encoding: deflate`. Send it, and zlib-decompress the reply (try raw deflate if zlib fails).
- **Hand-built JSON.** Expect trailing commas, unescaped backslashes, and `{"msgs"]}` for an empty list. Repair before you parse.
- **WebMail sign-on** is `POST /WebMail/Signon` with the raw body `user=X&password=Y` (not URL-encoded). The session key is `W` plus 8 hex digits, taken from the links in the reply. Sessions expire after 20 minutes idle.
- **Reading a message** is `GET /WebMail/WM?KEY&NUM`, and the text is in `<textarea id="txt">`. This marks personal mail read if it is addressed to you. Bulletins stay as they are.
- **A read-only fallback** goes through Mail Mgmt with the node SYSOP cookie: `GET /Mail/Header` (which creates an `M` + 12 hex key), then `POST /Mail/MsgDetails?KEY` with the message number as the body, then `GET /Mail/SaveMessage?KEY`, which returns plain text.
- **Killing** is `GET /WebMail/WMDel/NUM?KEY` (needs sysop). Each kill rewrites the message database, which takes about 0.4 s or more per message. For thousands, the BBS command `K< SYSTEM` is much faster.
- **Replies through LinBPQ's SMTP entry** don't look up the sender's home BBS for a bare callsign, so a reply to someone on another BBS must be addressed `CALL@BBS.#HIER.GBR.EURO`, or it waits on your BBS. The home BBS is in the bottom `R:` line of the original message.
- **LinBPQ's SMTP server** is case-sensitive (`EHLO`, `DATA`, `QUIT` in capitals), and it doesn't undo dot-stuffing. Python's `smtplib` sends lower case, so drive the commands by hand.
- **The Telnet log stores passwords in plain text.** Redact them before you show a log anywhere.
- **Each page hit is a TCP connection,** and a line in the Telnet log. Poll the cheap things often and the rest on slow timers.

## Calls that crash LinBPQ (6.0.24.71 and 6.0.25.41)

1. `WMDel` before any `WM` view since LinBPQ started, because the WebMail message template is still NULL.
2. `WM` for a message number that doesn't exist, or one that isn't yours to read (a sprintf argument mismatch).
3. `SaveMessage` when no message has been selected.
4. **The Web Terminal** (`WebSockTerm.html`). `HTTPcode.c` does `strcpy(conn->WebURL, &URL[4])` into a 32-byte `WebURL`, and the `WEBTERM` URL is always longer. Builds compiled with `_FORTIFY_SOURCE` (Debian/Hibbian packages) abort in `__strcpy_chk` every time, and you see "Websock Connection Lost". Unfortified builds just overflow quietly. It is still there in 6.0.26.1. The same URL also carries the user and password in plain text. Use `/Node/Terminal.html` or a plain Telnet session (the dashboard's Terminal tab) instead.

So always view a message before killing it, only use numbers from a fresh list, and check that `MsgDetails` echoed the BID before calling `SaveMessage`.

## Forwarding from the BBS log

The line format is `YYMMDD HH:MM:SS` + a flag (`|` event, `<` received, `>` sent) + the call padded to 10 characters + the text.

- `Connecting to BBS X` starts an outgoing session, and `Incoming Connect from X` starts an incoming one.
- A received `[...$]` line is the partner's SID. Without one, the call failed (for example "Downlink connect needs port number").
- `FA`, `FB`, `FS`, `FF` and `FQ` show that the FBB exchange happened.
- Some BBSes send "Please enter your Name" after their SID when they have no name on record for you. It's harmless: the messages still transfer.
