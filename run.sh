#!/bin/bash
set -e
set -o pipefail

# Always run relative to this script's own location, regardless of what
# invoked it (interactive shell vs. launchd, which has no guaranteed working
# directory). Needed before the lock file check below, since that path is
# relative to here.
cd "$(dirname "$0")"

# Prevent overlapping runs - e.g. launchd firing a scheduled run while a
# manual run is still going. Two instances at once race on the same Lark
# report state file (each unaware of the other's upload, producing duplicate
# files instead of one replacing the other), on top of two Chrome/ffmpeg/ADB
# sessions fighting over the same phone simultaneously. This check must run
# BEFORE the cleanup trap is registered below, so a skipped run exits cleanly
# without firing a bogus Lark notification for work that never happened.
mkdir -p downloaded_files
LOCK_FILE="downloaded_files/automation.lock"
if [ -f "$LOCK_FILE" ]; then
    LOCK_PID=$(cat "$LOCK_FILE" 2>/dev/null || echo "")
    if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
        echo "=========================================="
        echo " Another automation run is already in progress (PID $LOCK_PID)."
        echo " Skipping this run entirely to avoid duplicate uploads and two"
        echo " Chrome/ffmpeg/ADB sessions fighting over the same phone at once."
        echo "=========================================="
        exit 0
    else
        echo "Stale lock file found (PID $LOCK_PID no longer running) - removing it."
        rm -f "$LOCK_FILE"
    fi
fi
echo $$ > "$LOCK_FILE"

# Define these and register the cleanup trap next, before anything else that
# could fail (venv activation, PATH export, starting the recorder). If a
# failure happens before the trap is registered, cleanup() never runs at all -
# no Lark notification, no recorder stop, nothing. This exact scenario is what
# silently swallowed a failed run before this fix.
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
START_TIME=$(date +"%H:%M:%S")
RECORDING_PATH="recordings/automation_${TIMESTAMP}.mp4"
FAILED_STAGE="startup"

cleanup() {
    EXIT_CODE=$?
    END_TIME=$(date +"%H:%M:%S")
    echo "Stopping screen recorder..."
    # "|| true" so a failure here can't itself skip the Lark notification below
    python screen_recorder.py stop || true

    if [ $EXIT_CODE -eq 0 ]; then
        echo "=========================================="
        echo " Automation Finished Successfully!"
        echo " Updating daily sheet, uploading to folders, and notifying Lark..."
        echo "=========================================="
        python lark_bot.py "$RECORDING_PATH" "SUCCESS" "$START_TIME" "$END_TIME"
    else
        echo "=========================================="
        echo " [WARNING] Automation failed at stage: ${FAILED_STAGE:-'Unknown'} (Exit Code: $EXIT_CODE)"
        echo " Uploading recording & reporting failure to Lark..."
        echo "=========================================="
        python lark_bot.py "$RECORDING_PATH" "FAIL" "$START_TIME" "$END_TIME"
    fi

    rm -f "$LOCK_FILE"
}
trap cleanup EXIT

source .venv/bin/activate

# launchd gives spawned processes a bare-minimum PATH with no Homebrew location,
# so ffmpeg/adb (both installed via brew) can't be found unless we add it here.
export PATH="/opt/homebrew/bin:$PATH"

mkdir -p recordings
mkdir -p larkdrive

# Recordings are already uploaded to Lark Drive each run, so keep only today's
# locally - delete anything whose filename date isn't today's.
TODAY_YMD=$(date +"%Y%m%d")
find recordings -name "automation_*.mp4" ! -name "automation_${TODAY_YMD}_*" -delete

echo "=========================================="
echo " Starting 2-Hour Automation Workflow"
echo " Time: $START_TIME | Video: $RECORDING_PATH"
echo "=========================================="

# 1. Start Screen Recorder
FAILED_STAGE="screen_recorder.py (start)"
python screen_recorder.py start "$RECORDING_PATH"

# 2. Run Automation Sequence step-by-step
FAILED_STAGE="visit_site.py"
echo "Running visit_site.py..."
python visit_site.py

FAILED_STAGE="main.py"
echo "Running main.py..."
python main.py

FAILED_STAGE="script.py"
echo "Running script.py..."
python script.py

FAILED_STAGE=""
echo "All scripts completed successfully!"
