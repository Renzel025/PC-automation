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

# 1b. Bring up the phone mirror BEFORE the first stage, so the phone is in frame
# from the start of the recording rather than appearing partway in. This used to
# be a manual pre-step ("start scrcpy before ./run.sh"), which a scheduled run has
# nobody to perform - so those runs recorded a video with no phone in it at all.
# window_utils starts scrcpy already positioned via its own --window-x/y flags and
# is a no-op if scrcpy is already running, so this is safe either way.
FAILED_STAGE="scrcpy startup"
python -c "import window_utils; window_utils.position_scrcpy_window()" || true

# 1c. Password recovery pre-flight.
# change_password.py runs LAST but mutates the account password mid-flight. It
# lays down downloaded_files/password_state.json BEFORE the first change and
# removes it only once the original password is restored AND verified by a real
# login - so that file existing here means a previous run died inside that
# window and the account may still be on the temporary password.
# That has to be repaired BEFORE script.py, because script.py logs in by
# PASSWORD (main.py uses OTP, so it survives): script.py would fail first,
# `set -e` would abort the run, and change_password.py's own recovery at the end
# of the pipeline would never be reached - leaving every subsequent scheduled
# run broken with no way out but a human. Costs nothing on a healthy run, since
# the file is absent.
# Non-fatal on purpose: if the repair itself fails, let the run proceed and fail
# at its real stage so the Lark card reports that, rather than masking it here.
if [ -f "downloaded_files/password_state.json" ]; then
    FAILED_STAGE="change_password.py --ensure-only (password recovery pre-flight)"
    echo "=========================================="
    echo " [RECOVERY] password_state.json exists - a previous run may have left the"
    echo " account on its temporary password. Repairing before the test stages..."
    echo "=========================================="
    python change_password.py --ensure-only \
        || echo "[WARNING] Password recovery pre-flight FAILED - script.py will likely fail to log in."
fi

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

# 3. Change Password verification - LAST on purpose. It temporarily changes the
# account password and changes it back, so anything that logs in has to already
# be done; a failure here still leaves the account on the original password via
# its own rollback (and writes downloaded_files/password_state.json if even that
# fails), but its non-zero exit makes run.sh report FAIL to Lark.
FAILED_STAGE="change_password.py"
echo "Running change_password.py..."
python change_password.py

FAILED_STAGE=""
echo "All scripts completed successfully!"
