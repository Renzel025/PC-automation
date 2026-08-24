#!/bin/bash
# One-time setup for a fresh machine. Handles everything that CAN be scripted -
# it cannot grant macOS permissions or pair your phone (Apple blocks scripting
# those on purpose); see the checklist this script prints at the end for those.
set -e
set -o pipefail

cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"

echo "=========================================="
echo " PC-automation setup"
echo " Installing into: $PROJECT_DIR"
echo "=========================================="

# 1. Homebrew - required for ffmpeg / adb / scrcpy / Chrome below
if ! command -v brew &>/dev/null; then
    echo "Homebrew not found. Installing..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
else
    echo "Homebrew already installed, skipping."
fi

# 2. System dependencies via Homebrew
echo "Installing ffmpeg, android-platform-tools (adb), scrcpy..."
brew install ffmpeg android-platform-tools scrcpy

if ! ls /Applications/ | grep -qi "Google Chrome.app"; then
    echo "Installing Google Chrome..."
    brew install --cask google-chrome
else
    echo "Google Chrome already installed, skipping."
fi

# 3. Python virtual environment
if [ ! -d ".venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv .venv
else
    echo ".venv already exists, skipping creation."
fi

source .venv/bin/activate
echo "Installing Python packages from requirements.txt..."
pip install --upgrade pip
pip install -r requirements.txt

# 4. Playwright needs its own browser binary downloaded separately from system Chrome
echo "Installing Playwright's Chromium browser..."
playwright install chromium

# 5. .env - never auto-generate secrets, just make sure the template exists
if [ ! -f ".env" ]; then
    if [ -f ".env.example" ]; then
        cp .env.example .env
        echo "Created .env from .env.example - YOU MUST fill in real values before running anything."
    else
        echo "WARNING: No .env or .env.example found - you'll need to create .env manually."
    fi
else
    echo ".env already exists, leaving it as-is."
fi

chmod +x run.sh

# 6. Generate the launchd plist for THIS machine's actual paths (not hardcoded)
PLIST_PATH="$HOME/Library/LaunchAgents/com.pcweb.automation.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST_PATH" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.pcweb.automation</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$PROJECT_DIR/run.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>
    <key>StartCalendarInterval</key>
    <array>
        <dict><key>Hour</key><integer>0</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>2</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>4</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>6</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>8</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>12</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>14</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>16</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>20</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>22</integer><key>Minute</key><integer>0</integer></dict>
    </array>
    <key>StandardOutPath</key>
    <string>$PROJECT_DIR/downloaded_files/launchd_stdout.log</string>
    <key>StandardErrorPath</key>
    <string>$PROJECT_DIR/downloaded_files/launchd_stderr.log</string>
</dict>
</plist>
EOF
plutil -lint "$PLIST_PATH"
mkdir -p "$PROJECT_DIR/downloaded_files" "$PROJECT_DIR/recordings" "$PROJECT_DIR/larkdrive"

echo ""
echo "=========================================="
echo " Scripted setup done. NOT loaded into launchd yet - see checklist below."
echo "=========================================="
echo ""
echo "MANUAL STEPS - macOS blocks scripting these on purpose:"
echo ""
echo "1. Fill in real credentials in: $PROJECT_DIR/.env"
echo ""
echo "2. Connect the Android phone via USB, enable Developer Options + USB"
echo "   debugging on it, then run: adb devices"
echo "   -> Accept the 'Allow USB debugging?' prompt ON THE PHONE ITSELF."
echo "   -> If no prompt ever appears, try Wireless debugging's pairing-code"
echo "      method instead (Android 11+) - see SETUP.md section 4 for both."
echo "   -> Only ever have ONE device connected (USB or wireless, not both) -"
echo "      adb shell commands fail with 'more than one device' otherwise."
echo ""
echo "3. Grant these in System Settings -> Privacy & Security (add the exact"
echo "   binary via the '+' picker -> Cmd+Shift+G to type a hidden path):"
echo "   - Full Disk Access -> /bin/bash"
echo "     (only needed if this project sits inside Desktop/Documents/Downloads -"
echo "     put it elsewhere, e.g. ~/PC-automation, to skip this grant entirely)"
echo "   - Screen Recording -> /opt/homebrew/bin/ffmpeg"
echo "     (without this, ffmpeg silently records nothing - 0.4s CPU time over"
echo "     hours is the telltale sign it's stuck waiting on this permission)"
echo "   - Accessibility    -> /usr/bin/osascript AND /bin/bash"
echo "     (needed for window_utils.py to position the scrcpy window via"
echo "     System Events, and for PyAutoGUI's mouse/keyboard control)"
echo ""
echo "4. Test manually first: ./run.sh"
echo "   Only once that works cleanly, load the scheduler:"
echo "   launchctl load $PLIST_PATH"
