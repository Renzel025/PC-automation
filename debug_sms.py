import subprocess

print("Fetching all raw SMS inbox rows via ADB...")
try:
    cmd = [
        "adb",
        "shell",
        "content query --uri content://sms/inbox --projection body"
    ]
    output = subprocess.check_output(cmd, stderr=subprocess.STDOUT).decode("utf-8", errors="ignore")
    
    print("\n--- RAW ADB SMS OUTPUT START ---")
    print(output)
    print("--- RAW ADB SMS OUTPUT END ---\n")

except Exception as e:
    print(f"Error querying ADB: {e}")