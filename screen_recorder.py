import os
import signal
import subprocess
import sys
import time
from datetime import datetime

from dotenv import load_dotenv

load_dotenv()

PID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloaded_files", "recorder.pid")
DEFAULT_RECORDINGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recordings")

def get_screen_device():
    """
    Detects avfoundation screen device.
    Defaults to RECORDING_SCREEN_INDEX from .env (0 = MacBook Built-in, 1 = External 1, 2 = External 2).
    """
    screen_idx = os.getenv("RECORDING_SCREEN_INDEX", "0").strip()
    return f"Capture screen {screen_idx}"

class ScreenRecorder:
    def __init__(self, output_path=None, fps=15):
        if output_path is None:
            os.makedirs(DEFAULT_RECORDINGS_DIR, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.output_path = os.path.join(DEFAULT_RECORDINGS_DIR, f"automation_{timestamp}.mp4")
        else:
            self.output_path = output_path
            os.makedirs(os.path.dirname(os.path.abspath(self.output_path)), exist_ok=True)
            
        self.fps = fps
        self.process = None

    def start(self):
        screen_dev = get_screen_device()
        print(f"[Recorder] Starting screen recording on '{screen_dev}' -> {self.output_path}")
        
        cmd = [
            "ffmpeg",
            "-f", "avfoundation",
            "-framerate", str(self.fps),
            "-capture_cursor", "1",
            "-i", f"{screen_dev}:none",
            "-vf", "scale=1920:-2",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "28",
            "-pix_fmt", "yuv420p",
            self.output_path,
            "-y"
        ]

        self.process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True
        )

        os.makedirs(os.path.dirname(PID_FILE), exist_ok=True)
        with open(PID_FILE, "w") as f:
            f.write(f"{self.process.pid}:{self.output_path}")

        time.sleep(1)
        if self.process.poll() is not None:
            print("[Recorder] Failed to start ffmpeg process!")
            return False
        
        print(f"[Recorder] Recording started (PID: {self.process.pid}).")
        return True

    def stop(self):
        if self.process and self.process.poll() is None:
            print("[Recorder] Stopping screen recording...")
            try:
                if self.process.stdin:
                    self.process.stdin.write(b"q\n")
                    self.process.stdin.flush()
            except Exception:
                pass
            
            try:
                self.process.send_signal(signal.SIGINT)
                self.process.wait(timeout=8)
            except Exception:
                try:
                    self.process.terminate()
                    self.process.wait(timeout=3)
                except Exception:
                    self.process.kill()

        if os.path.exists(PID_FILE):
            try:
                os.remove(PID_FILE)
            except Exception:
                pass

        if os.path.exists(self.output_path):
            size_mb = os.path.getsize(self.output_path) / (1024 * 1024)
            print(f"[Recorder] Recording saved: {self.output_path} ({size_mb:.2f} MB)")
            return self.output_path
        else:
            print(f"[Recorder] Warning: Output file {self.output_path} not found.")
            return None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()

def stop_external_recorder():
    """Stops a recorder process started via CLI."""
    if not os.path.exists(PID_FILE):
        print("[Recorder] No active recorder found.")
        return None

    try:
        with open(PID_FILE, "r") as f:
            content = f.read().strip()
        parts = content.split(":", 1)
        pid = int(parts[0])
        output_file = parts[1] if len(parts) > 1 else None

        print(f"[Recorder] Stopping recorder with PID {pid}...")
        try:
            os.kill(pid, signal.SIGINT)
            for _ in range(30):
                time.sleep(0.2)
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
        except OSError:
            pass

        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)

        if output_file and os.path.exists(output_file):
            size_mb = os.path.getsize(output_file) / (1024 * 1024)
            print(f"[Recorder] Video saved successfully: {output_file} ({size_mb:.2f} MB)")
            return output_file
        return output_file
    except Exception as e:
        print(f"[Recorder] Error stopping recorder: {e}")
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
        return None

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "stop":
        stopped_file = stop_external_recorder()
        if stopped_file:
            print(f"OUTPUT_FILE={stopped_file}")
    elif len(sys.argv) > 1 and sys.argv[1] == "start":
        out = sys.argv[2] if len(sys.argv) > 2 else None
        rec = ScreenRecorder(out)
        rec.start()
    else:
        print("Usage:")
        print("  python screen_recorder.py start [optional_output.mp4]")
        print("  python screen_recorder.py stop")
