from logging import Logger
import os
import sys
import time
import json
import signal
import threading
import subprocess
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler

SRC_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from logger_setup import get_node_logger

# --- CONFIGURATION & PATHS ---
CONFIG_PATH = PROJECT_ROOT / "config" / "main_config.json"
PATCH_PATH = PROJECT_ROOT / "config" / "patch.json"
IPC_PORT = 5001  # Internal API port for IPC communication from app.py / CLI

MANAGED_NODES = ("web_server", "scheduler", "sacn_listener")


class State:
    OFF = "OFF"
    STATIC_ON = "STATIC_ON"
    SHOW_RUNNING = "SHOW_RUNNING"
    PANIC = "PANIC"


class QuietHTTPServer(HTTPServer):
    """Custom HTTPServer that suppresses socket reset errors caused by killed client processes."""
    def handle_error(self, request, client_address):
        ex_type, _ex_val, _ = sys.exc_info()
        if issubclass(ex_type, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def terminate_process_tree(proc, graceful_timeout: float = 1.5):
    """Send SIGTERM to a child process group, wait briefly, then SIGKILL stragglers."""
    if proc is None or proc.poll() is not None:
        return

    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return

        pgid = os.getpgid(proc.pid)
        own_pgid = os.getpgid(0)

        if pgid != own_pgid:
            os.killpg(pgid, signal.SIGTERM)
        else:
            proc.terminate()

        try:
            proc.wait(timeout=graceful_timeout)
        except subprocess.TimeoutExpired:
            if pgid != own_pgid:
                os.killpg(pgid, signal.SIGKILL)
            else:
                proc.kill()
            proc.wait(timeout=1.0)
    except Exception:
        pass


class InitializerNode:
    def __init__(self, config_path: Path, log: Logger):
        self.config_path = config_path
        self.config = self._load_config()
        self._lock = threading.RLock()
        self.current_state = State.OFF
        self.running = True

        # Track active playback titles
        self.now_playing = ""
        self.next_up = ""

        # Process Registry
        self.processes = {
            "web_server": None,
            "scheduler": None,
            "sacn_listener": None,
            "show_control": None,
        }
        self.manually_stopped = set()
        self.active_worker_pids = []

        # Background threads
        self.macro_thread = None
        self.macro_active = False
        self.monitor_thread = None
        self.http_server = None
        self.log = log

    def _resolve_project_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    def _get_patch_path(self) -> Path:
        cfg_patch = self.config.get("system", {}).get("paths", {}).get("patch_config")
        return self._resolve_project_path(cfg_patch) if cfg_patch else PATCH_PATH

    def _load_config(self) -> dict:
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                self.log.warning(f"[INIT] Failed to read {self.config_path}: {e}")

        return {
            "system": {
                "show_name": "Holiday Lightshow",
                "playlist_name": "Winter 2026",
                "schedule_name": "",
                "log_level": "INFO",
                "services": {
                    "sacn_listener": True,
                    "scheduler": True,
                },
                "network": {
                    "sacn_universe": 1,
                    "priority_normal": 100,
                    "priority_panic": 200,
                    "multicast": True,
                },
                "paths": {
                    "playlist_config": "config/playlist.json",
                    "patch_config": "config/patch.json",
                },
            }
        }

    def _get_node_script(self, name: str) -> Path | None:
        script_map = {
            "web_server": PROJECT_ROOT / "src" / "web" / "app.py",
            "scheduler": PROJECT_ROOT / "src" / "scheduler.py",
            "sacn_listener": PROJECT_ROOT / "src" / "sacn" / "sacn_listener.py",
        }
        return script_map.get(name)

    def _spawn_node(self, name: str, script_path: Path):
        if not script_path.exists():
            self.log.warning(f"[INIT] Script not found for '{name}': {script_path}")
            return None

        cmd = [sys.executable, str(script_path)]
        if name == "sacn_listener":
            cmd.extend(["-p", str(self._get_patch_path())])

        kwargs = {"cwd": str(PROJECT_ROOT)}
        if os.name != "nt":
            kwargs["start_new_session"] = True

        return subprocess.Popen(cmd, **kwargs)

    # --- PROCESS SUPERVISION ---
    def start_core_nodes(self):
        sys_cfg = self.config.get("system", {})
        show_name = sys_cfg.get("show_name", "Holiday Lightshow")
        self.log.info("==================================================")
        self.log.info(f"   {show_name.upper()} - INITIALIZER NODE   ")
        self.log.info("==================================================")
        self.log.info(f"[INIT] Loaded main configuration from: {self.config_path.resolve()}")

        with self._lock:
            web_script = PROJECT_ROOT / "src" / "web" / "app.py"
            if web_script.exists():
                self.log.info("[INIT] Launching Web Server (src/web/app.py)...")
                self.processes["web_server"] = self._spawn_node("web_server", web_script)

            if sys_cfg.get("services", {}).get("scheduler", True) is True:
                sched_script = PROJECT_ROOT / "src" / "scheduler.py"
                if sched_script.exists():
                    self.log.info("[INIT] Launching Scheduler Node (src/scheduler.py)...")
                    self.processes["scheduler"] = self._spawn_node("scheduler", sched_script)
            else:
                self.log.info("Scheduler node disabled, skipping...")

            if sys_cfg.get("services", {}).get("sacn_listener", True) is True:
                listener_script = PROJECT_ROOT / "src" / "sacn" / "sacn_listener.py"
                if listener_script.exists():
                    self.log.info("[INIT] Launching sACN Listener (src/sacn/sacn_listener.py)...")
                    self.processes["sacn_listener"] = self._spawn_node("sacn_listener", listener_script)
            else:
                self.log.info("sACN Listener node disabled, skipping...")

        self.monitor_thread = threading.Thread(target=self._monitor_processes, daemon=True)
        self.monitor_thread.start()

    def _monitor_processes(self):
        """Continuously checks child processes and re-spawns core nodes if they crash."""
        sys_cfg = self.config.get("system", {})
        script_map = {
            "web_server": PROJECT_ROOT / "src" / "web" / "app.py",
        }
        if sys_cfg.get("services", {}).get("scheduler", True) is True:
            script_map["scheduler"] = PROJECT_ROOT / "src" / "scheduler.py"
        if sys_cfg.get("services", {}).get("sacn_listener", True) is True:
            script_map["sacn_listener"] = PROJECT_ROOT / "src" / "sacn" / "sacn_listener.py"

        last_restart_ts = {}

        while self.running:
            with self._lock:
                if not self.running:
                    break

                now = time.monotonic()
                for name, script_path in script_map.items():
                    if name in self.manually_stopped:
                        continue
                    proc = self.processes.get(name)
                    if proc and proc.poll() is not None:
                        prev = last_restart_ts.get(name, 0.0)
                        if (now - prev) < 10.0:
                            if (now - prev) < 5.0:
                                continue
                        last_restart_ts[name] = now
                        self.log.warning(
                            f"[INIT] Process '{name}' exited unexpectedly with code {proc.returncode}. Restarting..."
                        )
                        self.processes[name] = self._spawn_node(name, script_path)

                show_proc = self.processes.get("show_control")
                if show_proc and show_proc.poll() is not None:
                    self.log.info(
                        f"[INIT] Show Control process finished (code {show_proc.returncode}). Returning to OFF state."
                    )
                    self.processes["show_control"] = None
                    if os.name != "nt":
                        try:
                            os.killpg(show_proc.pid, signal.SIGKILL)
                        except Exception:
                            pass
                    for pid in self.active_worker_pids:
                        try:
                            if os.name != "nt":
                                os.kill(pid, signal.SIGKILL)
                            else:
                                subprocess.run(
                                    ["taskkill", "/F", "/PID", str(pid)],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                )
                        except Exception:
                            pass
                    self.active_worker_pids.clear()
                    self.now_playing = ""
                    self.next_up = ""
                    if self.current_state == State.SHOW_RUNNING:
                        self.current_state = State.OFF

            time.sleep(2.0)

    # --- NODE & SERVICE CONTROL ACTIONS ---
    def start_node(self, name: str) -> tuple[bool, str]:
        if name not in MANAGED_NODES:
            return False, f"Unknown node '{name}'"

        script_path = self._get_node_script(name)
        if not script_path or not script_path.exists():
            return False, f"Script not found for '{name}'"

        with self._lock:
            self.manually_stopped.discard(name)
            proc = self.processes.get(name)
            if proc and proc.poll() is None:
                return True, f"Node '{name}' is already running (PID {proc.pid})."

            self.log.info(f"[INIT] Starting node '{name}'...")
            self.processes[name] = self._spawn_node(name, script_path)
            new_proc = self.processes.get(name)
            if new_proc:
                return True, f"Node '{name}' started (PID {new_proc.pid})."
            return False, f"Failed to start node '{name}'."

    def stop_node(self, name: str) -> tuple[bool, str]:
        if name not in MANAGED_NODES:
            return False, f"Unknown node '{name}'"

        with self._lock:
            self.manually_stopped.add(name)
            proc = self.processes.get(name)
            if proc and proc.poll() is None:
                self.log.info(f"[INIT] Stopping node '{name}' (PID {proc.pid})...")
                terminate_process_tree(proc)
            self.processes[name] = None
            return True, f"Node '{name}' stopped."

    def restart_node(self, name: str) -> tuple[bool, str]:
        """Safely restarts a single managed child node process."""
        if name not in MANAGED_NODES:
            self.log.warning(f"[INIT] Cannot restart unknown node: {name}")
            return False, f"Unknown node '{name}'"

        script_path = self._get_node_script(name)
        if not script_path or not script_path.exists():
            return False, f"Script not found for '{name}'"

        with self._lock:
            self.manually_stopped.discard(name)
            proc = self.processes.get(name)
            if proc and proc.poll() is None:
                self.log.info(f"[INIT] Terminating '{name}' (PID {proc.pid}) for restart...")
                terminate_process_tree(proc)

            self.log.info(f"[INIT] Respawning '{name}' ({script_path})...")
            self.processes[name] = self._spawn_node(name, script_path)
            new_proc = self.processes.get(name)
            if new_proc:
                return True, f"Node '{name}' restarted (PID {new_proc.pid})."
            return False, f"Failed to respawn '{name}'."

    def restart_full_system(self):
        """Executes a full stack teardown and process restart."""
        self.log.warning("[INIT] Executing full system stack reload...")
        self.cleanup()
        if os.name != "nt":
            os._exit(0)
        else:
            os.execv(sys.executable, [sys.executable] + sys.argv)

    def restart_systemd_service(self):
        """Restarts lightshow.service via systemd if active, falling back to full stack reload."""
        if os.name != "nt":
            try:
                res = subprocess.run(
                    ["systemctl", "is-active", "--quiet", "lightshow.service"],
                    capture_output=True,
                )
                if res.returncode == 0:
                    self.log.warning("[INIT] Requesting systemd restart of 'lightshow.service'...")
                    # Let systemd send SIGTERM to main.py so _sig_handler executes clean teardown
                    restart_res = subprocess.run(
                        ["sudo", "-n", "systemctl", "restart", "lightshow.service"],
                        capture_output=True,
                        text=True,
                    )
                    if restart_res.returncode == 0:
                        return
                    self.log.warning(
                        f"[INIT] sudo systemctl restart failed ({restart_res.stderr.strip()}); exiting with code 1 for supervisor recovery."
                    )
                    self.cleanup()
                    os._exit(1)
            except Exception as e:
                self.log.warning(f"[INIT] systemd service restart unavailable ({e}); falling back to process reload.")
        self.restart_full_system()

    def _get_all_patched_universes(self) -> dict[int, list[int]]:
        """
        Reads patch.json and returns:
        { universe_id: [512-slot DMX list with 255 for patched addresses, 0 for unpatched] }
        """
        universe_frames = {}
        patch_path = self._get_patch_path()

        if not patch_path.exists():
            fallback_universe = self.config.get("system", {}).get("network", {}).get("sacn_universe", 1)
            self.log.warning(
                f"[INIT] Patch config not found at {patch_path}. Defaulting Universe {fallback_universe} to all 512 slots."
            )
            return {fallback_universe: [255] * 512}

        try:
            with open(patch_path, "r", encoding="utf-8") as f:
                raw_data = json.load(f)

            patch_map = raw_data.get("patch", {})

            for univ_str, univ_data in patch_map.items():
                try:
                    univ_id = int(univ_str)
                except ValueError:
                    continue

                dmx_frame = [0] * 512
                devices = univ_data.get("devices", {})
                patched_count = 0

                for _device_id, device in devices.items():
                    parameters = device.get("parameters", [])
                    for param in parameters:
                        address = param.get("address")
                        if address is not None and 1 <= address <= 512:
                            dmx_frame[address - 1] = 255
                            patched_count += 1

                if patched_count > 0:
                    universe_frames[univ_id] = dmx_frame
                    self.log.info(f"[INIT] Loaded patch for Universe {univ_id}: {patched_count} active channels.")

            if not universe_frames:
                fallback_universe = self.config.get("system", {}).get("network", {}).get("sacn_universe", 1)
                universe_frames[fallback_universe] = [0] * 512

            return universe_frames

        except Exception as e:
            fallback_universe = self.config.get("system", {}).get("network", {}).get("sacn_universe", 1)
            self.log.error(
                f"[INIT] Failed to parse {patch_path}: {e}. Defaulting Universe {fallback_universe} to all 512 slots."
            )
            return {fallback_universe: [255] * 512}

    def get_process_status(self) -> dict:
        """Returns process status map and track info for web dashboard telemetry."""
        with self._lock:
            status = {
                "system_state": self.current_state,
                "now_playing": self.now_playing if self.current_state == State.SHOW_RUNNING else "",
                "next_up": self.next_up if self.current_state == State.SHOW_RUNNING else "",
                "nodes": {},
            }
            for name, proc in self.processes.items():
                if proc is None:
                    state_str = "STOPPED"
                elif proc.poll() is None:
                    state_str = "RUNNING"
                else:
                    state_str = f"EXITED ({proc.returncode})"
                status["nodes"][name] = {"pid": proc.pid if proc else None, "status": state_str}
            return status

    # --- STATE ACTIONS & MACROS ---
    def stop_active_output(self):
        """Halts active show execution, joins macro threads, and purges worker processes."""
        with self._lock:
            self.macro_active = False
            macro_thread = self.macro_thread
            self.macro_thread = None

        if macro_thread and macro_thread.is_alive():
            macro_thread.join(timeout=2.0)

        with self._lock:
            show_proc = self.processes.get("show_control")
            for pid in self.active_worker_pids:
                try:
                    if os.name != "nt":
                        os.kill(pid, signal.SIGKILL)
                    else:
                        subprocess.run(
                            ["taskkill", "/F", "/PID", str(pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                except Exception:
                    pass
            self.active_worker_pids.clear()
            self.processes["show_control"] = None

        if show_proc and show_proc.poll() is None:
            self.log.info("[INIT] Terminating active Show Control process tree...")
            terminate_process_tree(show_proc)

    def release_all_universes(self, priority: int = None, force: bool = False):
        """Sends zero-value frames to ALL patched universes and deactivates outputs."""
        with self._lock:
            if not force and self.current_state == State.PANIC:
                self.log.error("Cannot release universes while system is in panic.")
                return

        net_cfg = self.config.get("system", {}).get("network", {})
        priority = priority or net_cfg.get("priority_normal", 100)
        is_multicast = net_cfg.get("multicast", True)

        all_universe_frames = self._get_all_patched_universes()
        target_universes = list(all_universe_frames.keys())

        self.log.info(f"[INIT] Releasing sACN Universes {target_universes} (Priority {priority}, Blackout)...")
        try:
            import sacn
            sender = sacn.sACNsender(
                source_name="Initializer_Blackout",
                bind_address=net_cfg.get("bind_address", "10.101.1.10"),
                bind_port=0,
            )
            sender.start()

            for u_id in target_universes:
                sender.activate_output(u_id)
                sender[u_id].priority = priority
                sender[u_id].multicast = is_multicast
                sender[u_id].dmx_data = (0,) * 512

            time.sleep(0.1)

            for u_id in target_universes:
                sender[u_id].dmx_data = (0,) * 512
                time.sleep(0.02)
                sender.deactivate_output(u_id)
            sender.stop()

        except ImportError:
            self.log.warning("[INIT] sACN package not installed. Skipping DMX blackout frame.")
        except Exception as e:
            self.log.error(f"[INIT] Failed to send blackout sACN: {e}")

    def send_panic(self):
        """Latches zero-value frames at panic priority across all patched universes."""
        net_cfg = self.config.get("system", {}).get("network", {})
        panic_priority = net_cfg.get("priority_panic", 200)
        is_multicast = net_cfg.get("multicast", True)

        all_universe_frames = self._get_all_patched_universes()
        self.stop_active_output()

        with self._lock:
            self.current_state = State.PANIC
            self.macro_active = True

        self.log.warning(f"[PANIC] Latching all universes to 0 @ Priority {panic_priority}")

        def _panic_loop():
            sender = None
            active_universes = list(all_universe_frames.keys())
            try:
                import sacn
                sender = sacn.sACNsender(
                    source_name="PANIC",
                    bind_address=net_cfg.get("bind_address", "10.101.1.10"),
                    bind_port=0,
                )
                sender.start()

                for u_id in active_universes:
                    sender.activate_output(u_id)
                    sender[u_id].priority = panic_priority
                    sender[u_id].multicast = is_multicast
                    sender[u_id].dmx_data = (0,) * 512

                while self.macro_active and self.running and self.current_state == State.PANIC:
                    time.sleep(0.2)

            except Exception as err:
                self.log.error(f"[INIT] Failed to send panic blackout: {err}")
            finally:
                if sender is not None:
                    try:
                        for u_id in active_universes:
                            sender[u_id].dmx_data = (0,) * 512
                            time.sleep(0.02)
                            sender.deactivate_output(u_id)
                        sender.stop()
                    except Exception:
                        pass

        thread = threading.Thread(target=_panic_loop, daemon=True)
        with self._lock:
            self.macro_thread = thread
        thread.start()

    def trigger_all_on(self, level: int = 255):
        """Drives ONLY patched channels on ALL universes defined in patch.json to full level."""
        with self._lock:
            if self.current_state == State.PANIC:
                self.log.error("Cannot send macro 'All ON' while system is in panic.")
                return

        self.stop_active_output()

        with self._lock:
            if self.current_state == State.PANIC:
                return
            self.current_state = State.STATIC_ON
            self.macro_active = True

        net_cfg = self.config.get("system", {}).get("network", {})
        priority = net_cfg.get("priority_normal", 100)
        is_multicast = net_cfg.get("multicast", True)
        all_universe_frames = self._get_all_patched_universes()

        def _on_loop():
            sender = None
            active_universes = list(all_universe_frames.keys())
            try:
                import sacn
                sender = sacn.sACNsender(
                    source_name="Initializer_AllON",
                    bind_address=net_cfg.get("bind_address", "10.101.1.10"),
                    bind_port=0,
                )
                sender.start()

                for u_id, mask in all_universe_frames.items():
                    sender.activate_output(u_id)
                    sender[u_id].priority = priority
                    sender[u_id].multicast = is_multicast
                    frame = tuple(level if val > 0 else 0 for val in mask)
                    sender[u_id].dmx_data = frame

                self.log.info(f"[INIT] ALL ON macro active across Universes {active_universes} @ level {level}.")

                while self.macro_active and self.running:
                    time.sleep(0.2)

            except Exception as err:
                self.log.error(f"[INIT] All ON macro exception: {err}")
            finally:
                if sender is not None:
                    try:
                        for u_id in active_universes:
                            sender[u_id].dmx_data = (0,) * 512
                            time.sleep(0.02)
                            sender.deactivate_output(u_id)
                        sender.stop()
                    except Exception:
                        pass

        thread = threading.Thread(target=_on_loop, daemon=True)
        with self._lock:
            self.macro_thread = thread
        thread.start()

    def start_show(self, playlist_name: str = None):
        """Stops static output and launches show_control.py with the requested playlist."""
        with self._lock:
            if self.current_state == State.PANIC:
                self.log.error("Cannot start show while system is in panic.")
                return

        self.stop_active_output()

        with self._lock:
            if self.current_state == State.PANIC:
                return
            self.current_state = State.SHOW_RUNNING

        target_playlist = playlist_name or self.config.get("system", {}).get("playlist_name", "Winter 2026")
        cmd = [
            sys.executable,
            str(PROJECT_ROOT / "src" / "show_control.py"),
            "--config",
            str(self.config_path),
            "--playlist",
            target_playlist,
        ]
        kwargs = {"cwd": str(PROJECT_ROOT)}
        if os.name != "nt":
            kwargs["start_new_session"] = True

        self.log.info(f"[INIT] Starting show control with playlist '{target_playlist}'...")
        with self._lock:
            self.processes["show_control"] = subprocess.Popen(cmd, **kwargs)

    def execute_host_command(self, action: str):
        """Executes system-level host operations."""
        self.cleanup()
        if action == "reboot":
            self.log.info("[INIT] Executing system reboot...")
            if os.name != "nt":
                subprocess.run(["systemctl", "reboot"], capture_output=True, text=True, check=True)
        elif action == "shutdown":
            self.log.info("[INIT] Executing system shutdown...")
            if os.name != "nt":
                subprocess.run(["systemctl", "poweroff"], capture_output=True, text=True, check=True)

    # --- CLEAN TEARDOWN ---
    def cleanup(self):
        """Gracefully terminates all child processes, zeros all channels, and exits."""
        with self._lock:
            if not self.running:
                return
            self.running = False

        self.log.info("\n[INIT] Commencing graceful shutdown of Initializer Node...")

        self.stop_active_output()

        with self._lock:
            non_listener = [
                (name, proc)
                for name, proc in self.processes.items()
                if name != "sacn_listener" and proc and proc.poll() is None
            ]
        for name, proc in non_listener:
            self.log.info(f"[INIT] Stopping {name} (PID {proc.pid})...")
            terminate_process_tree(proc)

        self.release_all_universes(force=True)

        with self._lock:
            listener_proc = self.processes.get("sacn_listener")
        if listener_proc and listener_proc.poll() is None:
            self.log.info(f"[INIT] Stopping sacn_listener (PID {listener_proc.pid})...")
            terminate_process_tree(listener_proc, graceful_timeout=2.0)

        self.log.info("[INIT] Teardown complete. All processes terminated and universes released.")


# --- INTERNAL HTTP IPC SERVER ---
def make_ipc_handler(node: InitializerNode):
    class IPCHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict):
            try:
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
            except (ConnectionResetError, BrokenPipeError, OSError):
                pass

        def do_GET(self):
            if self.path == "/api/status":
                self._send_json(200, node.get_process_status())
            else:
                self._send_json(404, {"error": "Endpoint not found"})

        def do_POST(self):
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
            try:
                data = json.loads(body)
            except Exception:
                data = {}

            if self.path == "/api/macro":
                action = str(data.get("action", "")).upper()
                if action == "ON":
                    node.trigger_all_on(data.get("level", 255))
                    self._send_json(200, {"status": "ok", "state": node.current_state})
                elif action in ("OFF", "BLACKOUT"):
                    node.stop_active_output()
                    node.release_all_universes()
                    with node._lock:
                        if node.current_state != State.PANIC:
                            node.current_state = State.OFF
                    self._send_json(200, {"status": "ok", "state": node.current_state})
                elif action == "PANIC":
                    node.send_panic()
                    self._send_json(200, {"status": "ok", "state": node.current_state})
                elif action == "RESET":
                    node.stop_active_output()
                    with node._lock:
                        node.current_state = State.OFF
                    self._send_json(200, {"status": "ok", "state": node.current_state})
                else:
                    self._send_json(400, {"error": f"Unknown macro action '{action}'"})

            elif self.path == "/api/show/register_workers":
                pids = data.get("pids", [])
                with node._lock:
                    node.active_worker_pids = list(pids)
                self._send_json(200, {"status": "ok"})

            elif self.path == "/api/show/start":
                playlist = data.get("playlist")
                node.start_show(playlist)
                self._send_json(200, {"status": "ok", "state": node.current_state, "playlist": playlist})

            elif self.path == "/api/show/progress":
                with node._lock:
                    node.now_playing = data.get("now_playing", "")
                    node.next_up = data.get("next_up", "")
                self._send_json(200, {"status": "ok"})

            elif self.path == "/api/host":
                action = str(data.get("action", "")).lower()
                if action in ("reboot", "shutdown"):
                    self._send_json(200, {"status": "ok", "message": f"Host command '{action}' accepted."})
                    threading.Timer(0.2, node.execute_host_command, args=(action,)).start()
                else:
                    self._send_json(400, {"error": f"Invalid host command '{action}'"})

            elif self.path.startswith("/api/node/"):
                parts = [p for p in self.path.split("/") if p]
                # Expect ['api', 'node', '<name>', '<action>']
                if len(parts) != 4:
                    self._send_json(400, {"error": "Expected /api/node/<name>/<action>"})
                    return

                _, _, node_name, action = parts
                node_name = node_name.lower()
                action = action.lower()

                if node_name not in MANAGED_NODES:
                    self._send_json(404, {"error": f"Unknown node '{node_name}'"})
                    return

                if action not in ("start", "stop", "restart"):
                    self._send_json(400, {"error": f"Unsupported node action '{action}'"})
                    return

                with node._lock:
                    if node.current_state in (State.SHOW_RUNNING, State.PANIC):
                        self._send_json(409, {
                            "error": f"Cannot {action} '{node_name}' while system is in {node.current_state}."
                        })
                        return

                if action == "start":
                    ok, msg = node.start_node(node_name)
                elif action == "stop":
                    ok, msg = node.stop_node(node_name)
                else:
                    ok, msg = node.restart_node(node_name)

                self._send_json(200 if ok else 500, {"status": "ok" if ok else "error", "message": msg})

            elif self.path == "/api/service/restart":
                with node._lock:
                    if node.current_state in (State.SHOW_RUNNING, State.PANIC):
                        self._send_json(409, {
                            "error": f"Cannot restart service while system is in {node.current_state}."
                        })
                        return

                self._send_json(200, {
                    "status": "ok",
                    "message": "Restarting LightShow service stack...",
                })
                threading.Timer(0.2, node.restart_systemd_service).start()

            elif self.path == "/api/config/reload":
                config_type = str(data.get("config_type", "")).lower()

                with node._lock:
                    if node.current_state == State.SHOW_RUNNING:
                        self._send_json(409, {
                            "error": f"Cannot reload {config_type}.json while show is running. Stop show first."
                        })
                        return

                if config_type == "playlist":
                    self._send_json(200, {
                        "status": "ok",
                        "message": "Playlist config updated. Will take effect on next play cycle.",
                    })

                elif config_type == "schedule":
                    node.restart_node("scheduler")
                    self._send_json(200, {
                        "status": "ok",
                        "message": "Scheduler node process restarted with new schedule.",
                    })

                elif config_type == "patch":
                    node.restart_node("sacn_listener")
                    self._send_json(200, {
                        "status": "ok",
                        "message": "sACN listener process restarted with new channel patch.",
                    })

                elif config_type == "main_config":
                    self._send_json(200, {
                        "status": "ok",
                        "message": "Full system process stack reloading...",
                    })
                    threading.Timer(0.2, node.restart_full_system).start()

                else:
                    self._send_json(400, {"error": f"Unknown config_type '{config_type}'"})
            else:
                self._send_json(404, {"error": "Endpoint not found"})

        def log_message(self, format, *args):
            pass

    return IPCHandler


def main():
    def load_log_level() -> str:
        try:
            if CONFIG_PATH.exists():
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    return cfg.get("system", {}).get("log_level") or cfg.get("log_level", "INFO")
        except Exception:
            pass
        return "INFO"

    log = get_node_logger("main", load_log_level())
    node = InitializerNode(CONFIG_PATH, log)

    def _sig_handler(signum, frame):
        log.info(f"\n[INIT] Received signal {signum}.")
        node.cleanup()
        sys.exit(0)

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    node.start_core_nodes()

    handler_cls = make_ipc_handler(node)
    httpd = QuietHTTPServer(("127.0.0.1", IPC_PORT), handler_cls)
    node.http_server = httpd
    log.info(f"[INIT] IPC Command Server listening on http://127.0.0.1:{IPC_PORT}")

    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        node.cleanup()


if __name__ == "__main__":
    main()