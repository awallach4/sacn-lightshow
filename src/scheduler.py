from logging import Logger
import json
import signal
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from logger_setup import get_node_logger, setup_global_exception_handler

# --- PATHS & CONFIGURATION ---
BASE_DIR = SRC_DIR.parent
MAIN_CONFIG_PATH = BASE_DIR / "config" / "main_config.json"
INIT_NODE_URL = "http://127.0.0.1:5001"


def query_initializer_api(endpoint: str, payload: dict, log: Logger) -> bool:
    """Sends POST command payloads to the Initializer Node IPC server."""
    url = f"{INIT_NODE_URL}{endpoint}"
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return resp.status == 200
    except Exception as e:
        log.error(f"[SCHEDULER] Failed to send IPC command to {endpoint}: {e}")
        return False


def get_system_status() -> dict:
    """Queries Initializer Node for system state."""
    url = f"{INIT_NODE_URL}/api/status"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}


class SchedulerNode:
    def __init__(self, main_config_path: Path, log: Logger):
        self.main_config_path = main_config_path
        self.log = log
        self.main_config = self._load_json(self.main_config_path)

        # Resolve config/schedule.json
        self.schedule_path = BASE_DIR / "config" / "schedule.json"
        paths_cfg = self.main_config.get("system", {}).get("paths", {})
        if paths_cfg.get("schedule_config"):
            raw_sched = Path(paths_cfg["schedule_config"])
            self.schedule_path = raw_sched if raw_sched.is_absolute() else (BASE_DIR / raw_sched)

        self._cached_schedule = {}
        self._cached_mtime = None
        self.running = True
        self.last_triggered_event = None

    def _load_json(self, path: Path) -> dict:
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
            except Exception as e:
                self.log.warning(f"[SCHEDULER] Failed to read {path}: {e}")
        else:
            self.log.warning(f"[SCHEDULER] File not found: {path}")
        return {}

    _VALID_DAYS = frozenset({
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "weekdays", "weekends", "all",
    })

    def _validate_schedule_matrix(self, schedule_data: dict) -> None:
        schedule_name = self.main_config.get("system", {}).get("schedule_name") or "schedule"
        matrix = schedule_data.get(schedule_name)
        if not isinstance(matrix, dict):
            self.log.warning(
                f"[SCHEDULER] Schedule '{schedule_name}' missing or invalid in {self.schedule_path}."
            )
            return

        for day_key, times in matrix.items():
            if day_key not in self._VALID_DAYS:
                self.log.warning(
                    f"[SCHEDULER] Invalid day key {day_key!r} in '{schedule_name}' "
                    "(expected lowercase weekday name, 'weekdays', 'weekends', or 'all')."
                )
            if not isinstance(times, dict):
                self.log.warning(
                    f"[SCHEDULER] Entries for '{day_key}' in '{schedule_name}' must be an object."
                )
                continue
            for time_key in times:
                if (
                    not isinstance(time_key, str)
                    or len(time_key) != 6
                    or not time_key.isdigit()
                    or not (
                        0 <= int(time_key[:2]) <= 23
                        and 0 <= int(time_key[2:4]) <= 59
                        and 0 <= int(time_key[4:6]) <= 59
                    )
                ):
                    self.log.warning(
                        f"[SCHEDULER] Invalid time key {time_key!r} under '{day_key}' "
                        "(expected 6-digit 24h HHMMSS format, e.g. '200300')."
                    )

    def _get_schedule_data(self) -> dict:
        """Reloads schedule.json only when its mtime changes to avoid constant SD card reads."""
        try:
            mtime = self.schedule_path.stat().st_mtime
            if mtime != self._cached_mtime:
                self._cached_schedule = self._load_json(self.schedule_path)
                self._cached_mtime = mtime
                self._validate_schedule_matrix(self._cached_schedule)
        except FileNotFoundError:
            if self._cached_mtime is not None:
                self.log.warning(f"[SCHEDULER] File not found: {self.schedule_path}")
                self._cached_schedule = {}
                self._cached_mtime = None
        except Exception as e:
            self.log.warning(f"[SCHEDULER] Failed to stat {self.schedule_path}: {e}")
        return self._cached_schedule

    def run(self):
        show_name = self.main_config.get("system", {}).get("show_name") or "Holiday Lightshow"
        schedule_name = self.main_config.get("system", {}).get("schedule_name") or "schedule"

        self.log.info("==================================================")
        self.log.info(f"   {show_name.upper()} - SCHEDULER DAEMON   ")
        self.log.info("==================================================")
        self.log.info(f"[SCHEDULER] Main config: {self.main_config_path}")
        self.log.info(f"[SCHEDULER] Schedule: {schedule_name}")
        self.log.info(f"[SCHEDULER] Schedule matrix source: {self.schedule_path}")
        self.log.info(f"[SCHEDULER] API Target: {INIT_NODE_URL}")

        while self.running:
            try:
                now = datetime.now()
                day_name = now.strftime("%A").lower()  # e.g. "wednesday"
                time_key = now.strftime("%H%M%S")         # e.g. "2003"
                event_id = f"{day_name}_{time_key}"

                # Query Initializer status
                status = get_system_status()
                current_state = status.get("system_state", "UNKNOWN")

                # Do not execute scheduled items during emergency PANIC
                if current_state == "PANIC":
                    time.sleep(2.0)
                    continue

                # Load latest schedule matrix (cached by mtime)
                schedule_data = self._get_schedule_data()
                matrix = schedule_data.get(schedule_name) or {}

                # Merge matching day buckets from least to most specific:
                # all -> weekdays/weekends -> specific weekday (e.g. "friday")
                is_weekend = now.weekday() >= 5  # 5 = Saturday, 6 = Sunday
                group_key = "weekends" if is_weekend else "weekdays"

                day_schedule = {}
                for bucket in ("all", group_key, day_name):
                    entries = matrix.get(bucket)
                    if isinstance(entries, dict):
                        day_schedule.update(entries)

                # Check if current minute key exists in schedule
                if time_key in day_schedule and day_schedule[time_key] is not None:
                    action_target = str(day_schedule[time_key]).strip()

                    if action_target and self.last_triggered_event != event_id:
                        self.log.info(
                            f"\n[SCHEDULER] Match found! [{day_name.upper()} {time_key}] -> Target: '{action_target}'"
                        )

                        success = False
                        if action_target.upper() in ("ON", "ALL_ON"):
                            success = query_initializer_api("/api/macro", {"action": "ON"}, self.log)
                        elif action_target.upper() in ("OFF", "BLACKOUT"):
                            success = query_initializer_api("/api/macro", {"action": "OFF"}, self.log)
                        elif action_target.upper() == "PANIC":
                            success = query_initializer_api("/api/macro", {"action": "PANIC"}, self.log)
                        else:
                            if current_state == "SHOW_RUNNING":
                                now_playing = status.get("now_playing") or "unknown track"
                                self.log.info(
                                    f"[SCHEDULER] Skipping '{action_target}' for {event_id}: a show is already "
                                    f"running (now playing: {now_playing})."
                                )
                                self.last_triggered_event = event_id
                                time.sleep(0.5)
                                continue
                            success = query_initializer_api("/api/show/start", {"playlist": action_target}, self.log)

                        if success:
                            self.last_triggered_event = event_id
                            self.log.info(f"[SCHEDULER] Command successfully dispatched for {event_id}.")
                else:
                    self.last_triggered_event = None

            except Exception as e:
                self.log.error(f"[SCHEDULER] Exception in main loop: {e}")

            # Sleep .25 seconds to ensure we hit the 1-second window reliably
            time.sleep(0.25)

    def stop(self):
        self.running = False


def main():
    def load_log_level() -> str:
        try:
            if MAIN_CONFIG_PATH.exists():
                with open(MAIN_CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    return cfg.get("system", {}).get("log_level") or cfg.get("log_level", "INFO")
        except Exception:
            pass
        return "INFO"

    log = get_node_logger("scheduler", load_log_level())
    setup_global_exception_handler(log)
    scheduler = SchedulerNode(MAIN_CONFIG_PATH, log)

    def _sig_handler(signum, frame):
        scheduler.stop()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    try:
        scheduler.run()
    except (KeyboardInterrupt, SystemExit):
        log.info("\n[SCHEDULER] Scheduler shutting down cleanly.")


if __name__ == "__main__":
    main()