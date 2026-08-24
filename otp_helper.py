import re
import subprocess
import time

def is_device_connected():
    """Checks if an Android phone is connected via ADB."""
    try:
        output = subprocess.check_output(
            ["adb", "devices"], stderr=subprocess.STDOUT
        ).decode("utf-8")
        devices = [
            line for line in output.splitlines() 
            if line.strip() and not line.startswith("List")
        ]
        return any("device" in line for line in devices)
    except Exception:
        return False

def get_latest_sms_body():
    """Fetches only the message text content cleanly using shell SQLite or projection."""
    try:
        # Pulls the last 3 rows sorted by date to ensure we get the absolute newest text
        cmd = [
            "adb",
            "shell",
            "content query --uri content://sms/inbox --projection body --sort 'date DESC'"
        ]
        output = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=3).decode("utf-8", errors="ignore")
        
        for line in output.splitlines():
            if "body=" in line:
                # Cleanly extract just the text after 'body='
                parts = line.split("body=", 1)
                if len(parts) > 1:
                    return parts[1].strip()
    except Exception:
        pass
    return ""

def fetch_otp(timeout=45):
    """Waits for a real verification code SMS using clean text parsing."""
    if not is_device_connected():
        print("[ERROR] No Android device found via ADB.")
        return None

    print("[OTP] Scanning current inbox baseline...")
    initial_latest = get_latest_sms_body()
    print(f"[OTP] Listening for incoming SMS verification code (Timeout: {timeout}s)...")
    
    start_time = time.time()
    last_print_time = start_time

    while time.time() - start_time < timeout:
        try:
            current_latest = get_latest_sms_body()
            
            if time.time() - last_print_time >= 5:
                print("[OTP] Still waiting for new code text...")
                last_print_time = time.time()

            if current_latest and current_latest != initial_latest:
                print(f"[OTP] New SMS content detected: {current_latest}")
                
                # Extract 4-digit code (e.g., 1145)
                numbers = re.findall(r"\b\d{4}\b", current_latest)
                valid_numbers = [num for num in numbers if not num.startswith("20")]
                
                if valid_numbers:
                    code = valid_numbers[0]
                    print(f"[OTP SUCCESS] Extracted code: {code}")
                    return code
        except Exception:
            pass

        time.sleep(1.5)

    print("[OTP TIMEOUT] No SMS verification code detected.")
    return None