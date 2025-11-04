#!/usr/bin/env python3
"""
نظام إعادة تشغيل تلقائي للزيارات المتوازية
"""

import subprocess
import time
import sys
import signal
import os
import logging

class ParallelAutoRestarter:
    def __init__(self):
        self.process = None
        self.running = True
        self.restart_count = 0

    def signal_handler(self, signum, frame):
        print(f"\n[RESTARTER] Received signal {signum}, shutting down...")
        self.running = False
        if self.process:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        
        # --- تنظيف نهائي عند الإغلاق الكامل ---
        print("[RESTARTER] Performing final cleanup...")
        # استخدم pkill لقتل السكريبت المستهدف فقط، وليس الحارس
        subprocess.run("pkill -9 -f parallel_runner.py", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run("killall -9 chrome", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        
        sys.exit(0)

    def start_parallel_runner(self):
        """Clean up and then start parallel_runner.py"""
        
        # --- التنظيف الوقائي قبل كل بداية ---
        print("[RESTARTER] Cleaning up any old processes before starting...")
        # Kill only the parallel_runner.py processes, not the restarter itself.
        subprocess.run("pkill -9 -f parallel_runner.py", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run("killall -9 chrome", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("[RESTAINTER] Cleanup complete.")

        try:
            logging.debug(f"[RESTARTER] Starting parallel runner (attempt {self.restart_count + 1})")
            self.process = subprocess.Popen(
                [sys.executable, "parallel_runner.py"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True
            )
            return True
        except Exception as e:
            print(f"[RESTARTER] Failed to start parallel runner: {e}")
            return False

    def monitor_process(self):
        """مراقبة العملية وإعادة تشغيلها"""
        while self.running:
            if self.process is None or self.process.poll() is not None:
                if self.process and self.process.returncode != 0:
                    logging.debug(f"[RESTARTER] Parallel runner exited with code {self.process.returncode}")

                wait_time = min(10, 2 * self.restart_count)
                if wait_time > 0:
                    logging.debug(f"[RESTARTER] Waiting {wait_time} seconds before restart...")
                    time.sleep(wait_time)

                if self.start_parallel_runner():
                    self.restart_count += 1
                else:
                    print("[RESTARTER] Failed to start, will retry in 30 seconds...")
                    time.sleep(30)
                    continue

            # قراءة الإخراج
            if self.process.stdout:
                try:
                    line = self.process.stdout.readline()
                    if line:
                        print(f"[PARALLEL] {line.strip()}")
                except Exception:
                    pass

            time.sleep(0.1)

    def run(self):
        print("[ROCKET] Parallel Auto-Restart System Started")
        print("=====================================")
        print("New browser every 2 seconds, up to 20 concurrent browsers")
        print("Press Ctrl+C to stop the entire system.")
        print("")

        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)

        try:
            if not self.start_parallel_runner():
                print("[RESTARTER] Initial start failed, exiting...")
                return

            self.monitor_process()

        except KeyboardInterrupt:
            self.signal_handler(signal.SIGINT, None)
        except Exception as e:
            print(f"[RESTARTER] Unexpected error: {e}")
            self.signal_handler(signal.SIGINT, None)


def main():
    restarter = ParallelAutoRestarter()
    restarter.run()


if __name__ == "__main__":
    main()
