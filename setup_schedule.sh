#!/bin/bash
# ──────────────────────────────────────────────────────────────────────────────
# PolitiQuant — install the catch-up job as a macOS LaunchAgent
#
# Built for a laptop that is closed most of the time. Instead of firing at a
# fixed hour (which a sleeping Mac simply misses), the agent runs whenever the
# machine is awake — at login and once an hour after that — and nightly.sh
# decides whether anything is actually due:
#
#     new week  → build the Video Kit     (~20 Yahoo requests)
#     new day   → score the congressional universe (~1,600 requests)
#     otherwise → exit immediately, no network, no log noise
#
# So opening the lid at any point in the day is enough. No `sudo`, no scheduled
# wake, no leaving the laptop plugged in overnight.
#
# The full-market scan is deliberately NOT scheduled: ~50,000 Yahoo requests is
# what gets the machine rate-limited. Run it by hand when you want it:
#     ./nightly.sh --market
#
# Usage:
#   ./setup_schedule.sh                 # install (recommended)
#   ./setup_schedule.sh --interval 7200 # check every 2h instead of 1h
#   ./setup_schedule.sh --uninstall
# ──────────────────────────────────────────────────────────────────────────────

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LABEL="com.politiquant.nightly"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
INTERVAL=3600
UNINSTALL=0

while [ $# -gt 0 ]; do
    case "$1" in
        --interval)  INTERVAL="$2"; shift 2 ;;
        --uninstall) UNINSTALL=1; shift ;;
        *) echo "Unknown option: $1"; exit 2 ;;
    esac
done

if [ "$UNINSTALL" -eq 1 ]; then
    launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "✅  Catch-up job removed."
    echo "    If you ever set a scheduled wake, clear it with:  sudo pmset repeat cancel"
    exit 0
fi

chmod +x "$DIR/nightly.sh" 2>/dev/null || { echo "❌  nightly.sh missing"; exit 1; }
if [ ! -x "$DIR/venv/bin/python3" ]; then
    echo "❌  No virtualenv. Run: python3 -m venv venv && venv/bin/pip install -r requirements.txt"
    exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>

    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$DIR/nightly.sh</string>
        <string>--auto</string>
    </array>

    <!-- Run at login and every \$INTERVAL seconds while the Mac is awake.
         nightly.sh exits in milliseconds when nothing is due, so an hourly
         check costs nothing. A sleeping Mac simply checks again on wake. -->
    <key>RunAtLoad</key>
    <true/>
    <key>StartInterval</key>
    <integer>$INTERVAL</integer>

    <key>WorkingDirectory</key>
    <string>$DIR</string>
    <key>StandardOutPath</key>
    <string>$DIR/launchd.out.log</string>
    <key>StandardErrorPath</key>
    <string>$DIR/launchd.err.log</string>

    <key>LowPriorityIO</key>
    <true/>
    <key>ProcessType</key>
    <string>Background</string>
</dict>
</plist>
PLIST_EOF

launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UID" "$PLIST"

echo ""
echo "✅  Catch-up job installed — nothing else to set up."
echo ""
echo "   Runs      : at login, then every $((INTERVAL / 60)) min while the Mac is awake"
echo "   Video Kit : once a week (first time you open the laptop in a new week)"
echo "   Scoring   : once a day  (first time you open it that day)"
echo "   Log       : $DIR/nightly.log"
echo ""
echo "   Run something now:"
echo "     ./nightly.sh --video     build this week's kit"
echo "     ./nightly.sh --ml        score the congressional universe"
echo "     ./nightly.sh --market    full-market scan (manual; risks rate limiting)"
echo ""
echo "   Check it is live:  launchctl print gui/$UID/$LABEL | head -20"
echo "   Remove it:         ./setup_schedule.sh --uninstall"
echo ""
