import os
import shutil
from datetime import datetime
import openpyxl

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LARKDRIVE_DIR = os.path.join(BASE_DIR, "larkdrive")
TEMPLATE_PATH = os.path.join(LARKDRIVE_DIR, "PC_Web Template Copy.xlsx")

# Shift hour thresholds mapped to sheet prefixes
SHIFT_SLOTS = [
    (0, "0000H"),
    (2, "0200H"),
    (4, "0400H"),
    (6, "0600H"),
    (8, "0800H"),
    (10, "1000H"),
    (12, "1200H"),
    (14, "1400H"),
    (16, "1600H"),
    (18, "1800H"),
    (20, "2000H"),
    (22, "2200H"),
]

def get_current_shift_prefix(dt=None):
    """Returns the shift prefix (e.g. '1200H') corresponding to dt (or current time)."""
    if dt is None:
        dt = datetime.now()
    hour = dt.hour
    for start_h, prefix in reversed(SHIFT_SLOTS):
        if hour >= start_h:
            return prefix
    return "0000H"

def get_or_create_daily_workbook(target_date=None):
    """
    Returns (workbook_path, openpyxl_workbook).
    If a workbook for target_date doesn't exist, copies from template.
    """
    if target_date is None:
        target_date = datetime.now().date()
    elif isinstance(target_date, str):
        target_date = datetime.strptime(target_date, "%Y-%m-%d").date()

    date_str = target_date.strftime("%Y-%m-%d")
    daily_filename = f"PC_Web_{date_str}.xlsx"
    daily_filepath = os.path.join(LARKDRIVE_DIR, daily_filename)

    if not os.path.exists(daily_filepath):
        if not os.path.exists(TEMPLATE_PATH):
            raise FileNotFoundError(f"Master template not found at {TEMPLATE_PATH}")
        print(f"[SheetUpdater] Creating new daily template for {date_str} -> {daily_filepath}")
        shutil.copyfile(TEMPLATE_PATH, daily_filepath)

    wb = openpyxl.load_workbook(daily_filepath)
    return daily_filepath, wb

def find_matching_sheet(wb, shift_prefix):
    """Finds the sheet whose title starts with shift_prefix, e.g. '1200H WEB'."""
    for name in wb.sheetnames:
        if name.startswith(shift_prefix):
            return wb[name]
    return None

def update_shift_results(
    start_time=None,
    end_time=None,
    video_attachment=None,
    status="SUCCESS",
    results_map=None,
    target_date=None,
    shift_override=None
):
    """
    Updates the 2-hour shift tab in today's workbook.
    - Fills START TIME, END TIME, ATTACHMENTS.
    - Fills Test result (Col E) for all test cases (PASS / FAIL).
    - Leaves Manual KYC (rows 11-22) blank.
    """
    now = datetime.now()
    start_time_str = start_time.strftime("%H:%M:%S") if isinstance(start_time, datetime) else (start_time or now.strftime("%H:%M:%S"))
    end_time_str = end_time.strftime("%H:%M:%S") if isinstance(end_time, datetime) else (end_time or now.strftime("%H:%M:%S"))

    shift_prefix = shift_override or get_current_shift_prefix(now)
    daily_filepath, wb = get_or_create_daily_workbook(target_date)

    sheet = find_matching_sheet(wb, shift_prefix)
    if not sheet:
        raise ValueError(f"[SheetUpdater] Could not find sheet tab starting with '{shift_prefix}' in {daily_filepath}")

    print(f"[SheetUpdater] Updating sheet '{sheet.title}' in {os.path.basename(daily_filepath)} (Status: {status})...")

    # Set Header Information
    if video_attachment:
        sheet["B1"] = os.path.basename(video_attachment)
    sheet["B2"] = start_time_str
    sheet["B3"] = end_time_str

    standard_rows = [5, 6, 7, 8, 9, 10, 23, 24, 25, 26, 27, 28, 29, 30, 31]
    default_status = "PASS" if status == "SUCCESS" else "FAIL"

    for r in standard_rows:
        row_status = default_status
        if results_map and r in results_map:
            row_status = results_map[r]
        elif results_map and sheet.cell(r, 2).value in results_map:
            row_status = results_map[sheet.cell(r, 2).value]
        sheet.cell(r, 5, value=row_status)

    # Ensure Manual KYC (rows 11 to 22) is kept blank
    for r in range(11, 23):
        sheet.cell(r, 5, value=None)

    wb.save(daily_filepath)
    print(f"[SheetUpdater] Successfully updated and saved {daily_filepath}")
    return daily_filepath, sheet.title

if __name__ == "__main__":
    import sys
    video_arg = sys.argv[1] if len(sys.argv) > 1 else None
    filepath, tab_name = update_shift_results(video_attachment=video_arg)
    print(f"Daily file: {filepath}, Tab: {tab_name}")
