"""
results_store.py - shared merge-write for downloaded_files/last_run_results.json.

run.sh runs each stage as its own process, so per-row PASS/FAIL results reach
lark_bot.py only through this one file. Each stage owns only its own rows, so
every write MUST merge rather than replace:

    visit_site.py       row 8   (site version)      writes FIRST
    script.py           rows 23-31                  writes SECOND
    change_password.py  row 10                      writes LAST
    lark_bot.py                                     reads, then DELETES

script.py originally did a blind `json.dump({"results_map": RESULTS_MAP, ...})`,
which silently discarded anything an earlier stage had written - so row 8 from
visit_site.py could never have survived to the sheet. Anything that writes a
row from now on should go through merge_rows() instead of writing this file
directly.

Status is only ever escalated to FAIL, never downgraded, matching lark_bot.py's
own behaviour: a later stage passing must not mask an earlier stage's failure.
"""

import json
import os

RESULTS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "downloaded_files", "last_run_results.json"
)


def load():
    """Current contents, or {} when absent/unreadable. A corrupt file is
    treated as absent rather than raising - losing one stage's rows beats
    taking down the stage that is trying to report."""
    if os.path.exists(RESULTS_FILE):
        try:
            with open(RESULTS_FILE, "r") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception as e:
            print(f"[Results] Warning: could not read {RESULTS_FILE}: {e}")
    return {}


def merge_rows(rows=None, error_details=None, status=None):
    """Merge `rows` ({row_number: "PASS"/"FAIL"/"MANUAL"}) into the file,
    leaving every other row untouched. `error_details` is appended, not
    replaced - each entry becomes part of the Lark card's note."""
    data = load()

    results_map = data.get("results_map", {})
    if not isinstance(results_map, dict):
        results_map = {}
    for row, verdict in (rows or {}).items():
        results_map[str(row)] = verdict
    data["results_map"] = results_map

    if error_details:
        existing = data.get("error_details", [])
        if not isinstance(existing, list):
            existing = []
        data["error_details"] = existing + list(error_details)

    # Escalate-only, so a passing later stage cannot hide an earlier failure.
    if "FAIL" in results_map.values() or status == "FAIL" or data.get("status") == "FAIL":
        data["status"] = "FAIL"
    else:
        data["status"] = status or data.get("status") or "SUCCESS"

    parent = os.path.dirname(RESULTS_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(RESULTS_FILE, "w") as f:
        json.dump(data, f, indent=2)
    return data
