#!/data/data/com.termux/files/usr/bin/bash
# Start Mika Remote in Termux. Keeps the phone's CPU awake while it runs.
cd "$(dirname "$0")"
command -v termux-wake-lock >/dev/null && termux-wake-lock
exec python mika_remote.py
