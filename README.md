# Mika Remote

Control **Mika** on a dedicated worker phone (e.g. a Galaxy S20 FE) from your
everyday phone or tablet, over your home Wi-Fi.

- Send Mika a task from your S26 or tablet
- See all tasks and their status
- Answer Mika's questions and cancel tasks
- Installs to your home screen like an app

It runs in **Termux** on the worker phone, talks to Mika's built-in MCP server,
and serves a small PIN-protected web page.

```
S26 / tablet  --home Wi-Fi-->  Mika Remote (Termux, worker phone)  -->  Mika MCP (127.0.0.1:8765)
```

> **Status: first version, untested against a real Mika install.** Mika's
> exact tool fields can change between releases, so the page reads them
> flexibly and has an *Advanced* panel showing what Mika really offers. If
> something doesn't work, open **Advanced → Show tools** and send the output
> to whoever maintains this.

## What it can't do

- **Payments and other gated approvals** must still be approved on the worker
  phone itself. That's Mika's own safety rule. Use a remote-control app
  (RustDesk, AnyDesk) from your S26 to tap those approvals.
- It doesn't show the worker phone's screen. For that, use a remote-control app.

## Setup (about 20 minutes)

### 1. On the worker phone
1. Install and set up **Mika** (see Mika's GitHub page). Turn on its computer
   / remote (MCP) access and note the **token** it shows.
2. Install **Termux** from **F-Droid** (the Play Store version is outdated).
3. In Termux:
   ```bash
   pkg update && pkg install python git
   git clone <this-repo-url> mika-remote
   cd mika-remote
   cp .env.example .env
   nano .env        # paste MIKA_TOKEN, set REMOTE_PIN (6+ characters)
   chmod +x start.sh
   ./start.sh
   ```
4. It prints an address like `http://192.168.1.50:8080`.

### 2. On your S26 or tablet
1. Connect to the **same home Wi-Fi**.
2. Open the address in Chrome and log in with your PIN.
3. Chrome menu → **Add to Home screen** to install it like an app.

### 3. Keep it running
- Settings › Apps › Termux › Battery → **Unrestricted** (same for Mika).
- Optional: install **Termux:Boot** (F-Droid) and add `start.sh` to
  `~/.termux/boot/` so it starts after a reboot.
- Give the worker phone a fixed IP in your router so the address doesn't change.

## If Mika can't be reached

Mika's documented MCP setup uses a computer over USB (`adb forward`), and
access may need restarting after a reboot. Things to check:

1. Is Mika open, with its MCP / computer access turned on?
2. Is the token in `.env` the current one? (It can change after a reboot.)
3. In Termux, try: `curl -i http://127.0.0.1:8765/mcp`. Any HTTP response
   means the port is reachable from the phone; "connection refused" means
   Mika isn't listening there, so check Mika's settings for the address.

## Safety rules

- **Home Wi-Fi only.** The server refuses anything that isn't a private
  home-network address. **Never** forward port 8080 or 8765 on your router.
- Use a PIN that's **not** your bank or phone PIN. Five wrong tries lock
  logins for 15 minutes.
- Traffic on your Wi-Fi is plain HTTP, so only use trusted networks (not
  public Wi-Fi).
- Use a business-only Google account on the worker phone.

## Files

| File | What it is |
|---|---|
| `mika_remote.py` | The server (Python standard library only) |
| `static/index.html` | The web page you open on your S26 or tablet |
| `.env.example` | Settings template; copy to `.env` |
| `start.sh` | Starts the server in Termux with a wake lock |
