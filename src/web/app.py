import sys
from pathlib import Path
import json

IMPORT_ROOT = Path(__file__).resolve().parent.parent
PROJECT_ROOT = IMPORT_ROOT.parent

if str(IMPORT_ROOT) not in sys.path:
    sys.path.insert(0, str(IMPORT_ROOT))

from logger_setup import get_node_logger

CONFIG_FILE = PROJECT_ROOT / "config" / "main_config.json"
CERT_PATH = PROJECT_ROOT / "config" / "jobber.tail7de9f9.ts.net.crt"
KEY_PATH = PROJECT_ROOT / "config" / "jobber.tail7de9f9.ts.net.key"


def load_log_level() -> str:
    try:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                return cfg.get("system", {}).get("log_level") or cfg.get("log_level", "INFO")
    except Exception:
        pass
    return "INFO"


# Initialize node logger
log = get_node_logger("web", load_log_level())


def _fatal_import(exc):
    """Explain a missing/broken dependency in terms of the exact interpreter that failed."""
    log.error(f"[Flask] FATAL: could not import a required package: {exc}")
    log.error(f"[Flask]   Python in use : {sys.executable} ({sys.version.split()[0]})")
    log.error(f"[Flask]   Fix           : {sys.executable} -m pip install -r requirements.txt")
    log.error("[Flask]   (Ubuntu 23.04+ blocks system-wide pip installs: use a venv, and start main.py with that "
              "venv's python, also under sudo.)")
    sys.exit(1)


try:
    from gevent import monkey
    monkey.patch_all()
except ImportError as _exc:
    _fatal_import(_exc)

import os
import io
import time
import zipfile
import platform
import urllib.request
import urllib.error
from collections import deque
import signal

try:
    import gevent
    from gevent.pywsgi import WSGIServer
    from geventwebsocket.handler import WebSocketHandler
    import psutil
    from flask import Flask, jsonify, request, send_from_directory, send_file
    from flask_cors import CORS
    from werkzeug.utils import secure_filename
    import sacn
except ImportError as _exc:
    _fatal_import(_exc)

# Resolve base directories
DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
LOGS_DIR = PROJECT_ROOT / "logs"

# Windows IPC fallback path vs Linux /dev/shm shared memory
IS_WINDOWS = platform.system() == "Windows"
if IS_WINDOWS:
    IPC_DIR = PROJECT_ROOT / ".tmp"
    IPC_DIR.mkdir(exist_ok=True)
else:
    IPC_DIR = Path("/dev/shm")

# Initializer Node IPC Endpoint
INIT_NODE_URL = "http://127.0.0.1:5001"

app = Flask(__name__, static_folder=None)
CORS(app)
app.config['MAX_CONTENT_LENGTH'] = 150 * 1024 * 1024


def get_cpu_temp() -> float:
    """Cross-platform CPU temperature reader."""
    if IS_WINDOWS:
        try:
            temps = getattr(psutil, "sensors_temperatures", lambda: {})()
            if temps:
                for _sensor_name, entries in temps.items():
                    if entries:
                        return round(entries[0].current, 1)
        except Exception:
            pass
        return 0.0
    else:
        try:
            with open("/sys/class/thermal/thermal_zone0/temp", "r") as f:
                return round(float(f.read().strip()) / 1000.0, 1)
        except Exception:
            temps = getattr(psutil, "sensors_temperatures", lambda: {})()
            if "cpu_thermal" in temps and temps["cpu_thermal"]:
                return round(temps["cpu_thermal"][0].current, 1)
            return 0.0


def query_initializer_node(endpoint: str, method: str = "GET", payload: dict = None) -> tuple[dict, int]:
    """Helper function to proxy HTTP IPC requests to the Initializer Node on port 5001."""
    url = f"{INIT_NODE_URL}{endpoint}"
    try:
        data = json.dumps(payload).encode("utf-8") if payload else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
            method=method
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return body, resp.status
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode("utf-8"))
        except Exception:
            err_body = {"error": "IPC call failed"}
        return err_body, e.code
    except Exception as e:
        return {"error": f"Initializer Node unreachable: {str(e)}"}, 503


def is_show_active() -> bool:
    """Query Initializer Node status to check if a show is actively running."""
    init_data, status_code = query_initializer_node("/api/status", method="GET")
    if status_code == 200:
        return init_data.get("system_state") == "SHOW_RUNNING"
    return False


# -------------------------------------------------------------------
# Telemetry Endpoint
# -------------------------------------------------------------------
@app.route("/api/telemetry", methods=["GET"])
def get_telemetry():
    cpu_usage = psutil.cpu_percent(interval=None)
    ram_usage = psutil.virtual_memory().percent
    cpu_temp = get_cpu_temp()

    init_data, status_code = query_initializer_node("/api/status", method="GET")

    system_state = "UNKNOWN"
    node_status = {
        "sACN Listener": False,
        "Show Control": False,
        "Scheduler": False,
        "Web Backend": True
    }
    node_details = {}

    if status_code == 200 and "nodes" in init_data:
        system_state = init_data.get("system_state", "OFF")
        nodes = init_data["nodes"]
        node_details = nodes

        node_status["sACN Listener"] = nodes.get("sacn_listener", {}).get("status") == "RUNNING"
        node_status["Show Control"] = nodes.get("show_control", {}).get("status") == "RUNNING"
        node_status["Scheduler"] = nodes.get("scheduler", {}).get("status") == "RUNNING"
        node_status["Web Backend"] = True

    return jsonify({
        "cpu_usage": cpu_usage,
        "ram_usage": ram_usage,
        "cpu_temp": cpu_temp,
        "system_state": system_state,
        "node_status": node_status,
        "node_details": node_details,
        "now_playing": init_data.get("now_playing", ""),
        "next_up": init_data.get("next_up", "")
    }), 200


# -------------------------------------------------------------------
# Node & Service Process Control Endpoints (Moonraker-style)
# -------------------------------------------------------------------
NODE_SLUG_MAP = {
    "sacn_listener": "sacn_listener",
    "sacn listener": "sacn_listener",
    "scheduler": "scheduler",
    "web_server": "web_server",
    "web backend": "web_server",
}


@app.route("/api/node/<node_name>/<action>", methods=["POST"])
def control_node(node_name: str, action: str):
    canonical = NODE_SLUG_MAP.get(node_name.strip().lower())
    if not canonical:
        return jsonify({"error": f"Node '{node_name}' does not support direct process control."}), 400

    act = action.strip().lower()
    if act not in ("start", "stop", "restart"):
        return jsonify({"error": f"Invalid action '{action}'. Options: ['start', 'stop', 'restart']"}), 400

    # Defer self-restart slightly so Flask flushes the 200 OK response before termination
    if canonical == "web_server" and act in ("stop", "restart"):
        def _async_web_action():
            gevent.sleep(0.2)
            query_initializer_node(f"/api/node/{canonical}/{act}", method="POST")

        gevent.spawn(_async_web_action)
        return jsonify({
            "status": "ok",
            "message": f"Web Backend {act} initiated..."
        }), 200

    res_body, status_code = query_initializer_node(f"/api/node/{canonical}/{act}", method="POST")
    return jsonify(res_body), status_code


@app.route("/api/service/restart", methods=["POST"])
def restart_service():
    if is_show_active():
        return jsonify({"error": "Cannot restart service while a show is running."}), 409

    def _async_service_restart():
        gevent.sleep(0.2)
        query_initializer_node("/api/service/restart", method="POST")

    gevent.spawn(_async_service_restart)
    return jsonify({
        "status": "ok",
        "message": "LightShow service restart initiated..."
    }), 200


# -------------------------------------------------------------------
# Live Log Viewer & Download Endpoints
# -------------------------------------------------------------------
ALLOWED_LOG_NODES = ("main", "web", "scheduler", "sacn_listener", "show_control", "sacn_transmitter", "audio_playback")


@app.route("/api/logs", methods=["GET"])
def list_available_logs():
    available = []
    for name in ALLOWED_LOG_NODES:
        log_path = LOGS_DIR / f"{name}.log"
        available.append({
            "name": name,
            "exists": log_path.is_file(),
            "size_bytes": log_path.stat().st_size if log_path.is_file() else 0,
        })
    return jsonify({"logs": available}), 200


@app.route("/api/logs/<node_name>", methods=["GET"])
def tail_node_log(node_name: str):
    clean_name = node_name.strip().lower()
    if clean_name not in ALLOWED_LOG_NODES:
        return jsonify({"error": f"Unknown log '{node_name}'. Options: {list(ALLOWED_LOG_NODES)}"}), 404

    try:
        line_count = max(10, min(2000, int(request.args.get("lines", 200))))
    except ValueError:
        line_count = 200

    log_path = LOGS_DIR / f"{clean_name}.log"
    if not log_path.is_file():
        return jsonify({
            "node": clean_name,
            "lines": [],
            "content": f"[No log file found at {log_path}]",
            "size_bytes": 0,
        }), 200

    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            tail_lines = list(deque(f, maxlen=line_count))
        return jsonify({
            "node": clean_name,
            "lines": [line.rstrip("\r\n") for line in tail_lines],
            "content": "".join(tail_lines),
            "size_bytes": log_path.stat().st_size,
        }), 200
    except Exception as e:
        return jsonify({"error": f"Failed to read log '{clean_name}': {str(e)}"}), 500


@app.route("/api/logs/<node_name>/download", methods=["GET"])
def download_node_log(node_name: str):
    clean_name = node_name.strip().lower()

    if clean_name == "all":
        mem_zip = io.BytesIO()
        with zipfile.ZipFile(mem_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in ALLOWED_LOG_NODES:
                for p in sorted(LOGS_DIR.glob(f"{name}.log*")):
                    if p.is_file():
                        zf.write(p, arcname=p.name)
        mem_zip.seek(0)
        return send_file(
            mem_zip,
            mimetype="application/zip",
            as_attachment=True,
            download_name="lightshow_logs.zip",
        )

    if clean_name not in ALLOWED_LOG_NODES:
        return jsonify({"error": f"Unknown log '{node_name}'"}), 404

    log_path = LOGS_DIR / f"{clean_name}.log"
    if not log_path.is_file():
        return jsonify({"error": f"Log file '{clean_name}.log' does not exist yet."}), 404

    return send_file(
        log_path,
        mimetype="text/plain",
        as_attachment=True,
        download_name=f"{clean_name}.log",
    )


# -------------------------------------------------------------------
# Show Macro Controls
# -------------------------------------------------------------------
@app.route("/api/macro", methods=["POST"])
def execute_macro():
    payload = request.get_json() or {}
    action = str(payload.get("action", "")).strip().lower()

    macro_map = {
        "on": "ON",
        "all_on": "ON",
        "off": "OFF",
        "blackout": "OFF",
        "panic": "PANIC",
        "reset": "RESET"
    }

    if action not in macro_map:
        return jsonify({"error": f"Invalid macro action '{action}'"}), 400

    target_action = macro_map[action]
    init_payload = {"action": target_action}
    if target_action == "ON" and "level" in payload:
        init_payload["level"] = payload["level"]

    res_body, status_code = query_initializer_node("/api/macro", method="POST", payload=init_payload)
    return jsonify(res_body), status_code


# -------------------------------------------------------------------
# Show Control Start Endpoint
# -------------------------------------------------------------------
@app.route("/api/show/start", methods=["POST"])
def start_show():
    payload = request.get_json() or {}
    playlist = payload.get("playlist")

    if not playlist:
        return jsonify({"error": "Missing 'playlist' parameter"}), 400

    res_body, status_code = query_initializer_node(
        "/api/show/start",
        method="POST",
        payload={"playlist": playlist}
    )
    return jsonify(res_body), status_code


# -------------------------------------------------------------------
# Host Controls (Reboot & Shutdown)
# -------------------------------------------------------------------
@app.route("/api/host/<command>", methods=["POST"])
def host_control(command):
    cmd = command.lower()
    if cmd not in ["reboot", "shutdown"]:
        return jsonify({"error": "Invalid host command. Options: ['reboot', 'shutdown']"}), 400

    def _async_host_cmd():
        gevent.sleep(0.2)
        query_initializer_node(
            "/api/host",
            method="POST",
            payload={"action": cmd}
        )

    gevent.spawn(_async_host_cmd)

    return jsonify({
        "status": "success",
        "message": f"Host {cmd} initiated..."
    }), 200


###############################################################################
#                          Config & Playlist Backend                          #
###############################################################################

SHOWFILES_DIR = PROJECT_ROOT / "showfiles"
MUSIC_DIR = SHOWFILES_DIR / "music"
SEQUENCES_DIR = SHOWFILES_DIR / "sequences"
CONFIG_DIR = PROJECT_ROOT / "config"

CONFIG_FILES = {
    "main_config": CONFIG_DIR / "main_config.json",
    "patch": CONFIG_DIR / "patch.json",
    "playlist": CONFIG_DIR / "playlist.json",
    "schedule": CONFIG_DIR / "schedule.json"
}

MUSIC_DIR.mkdir(parents=True, exist_ok=True)
SEQUENCES_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_DIR.mkdir(parents=True, exist_ok=True)


def load_playlists_data() -> dict:
    playlist_path = CONFIG_FILES["playlist"]
    if playlist_path.is_file():
        try:
            with open(playlist_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"playlists": {}}


@app.route("/api/config/<config_type>", methods=["GET"])
def get_json_config(config_type):
    """Returns raw text content of requested JSON config file."""
    if config_type not in CONFIG_FILES:
        return jsonify({"error": f"Invalid config type '{config_type}'. Options: {list(CONFIG_FILES.keys())}"}), 404

    target_file = CONFIG_FILES[config_type]

    if not target_file.is_file():
        default_content = {"playlists": {"playlist": [], "playlist 2": []}} if config_type == "playlist" else {}
        try:
            with open(target_file, "w", encoding="utf-8") as f:
                json.dump(default_content, f, indent=2)
            return jsonify({"content": json.dumps(default_content, indent=2)}), 200
        except Exception as e:
            return jsonify({"error": f"Failed to initialize default {config_type}.json: {str(e)}"}), 500

    try:
        with open(target_file, "r", encoding="utf-8") as f:
            raw_text = f.read()
        return jsonify({"content": raw_text}), 200
    except Exception as e:
        return jsonify({"error": f"Failed to read {config_type}.json: {str(e)}"}), 500


@app.route("/api/config/<config_type>", methods=["POST"])
def save_json_config(config_type):
    """Saves raw text content to JSON configuration and triggers target node reload via IPC."""
    if config_type not in CONFIG_FILES:
        return jsonify({"error": f"Invalid config type '{config_type}'. Options: {list(CONFIG_FILES.keys())}"}), 404

    if is_show_active():
        return jsonify({"error": f"Cannot modify {config_type}.json while show is running. Stop the show first."}), 409

    payload = request.get_json(silent=True) or {}
    raw_content = payload.get("content")

    if raw_content is None:
        return jsonify({"error": "Missing 'content' field in request body."}), 400

    try:
        if isinstance(raw_content, str):
            parsed_data = json.loads(raw_content)
        elif isinstance(raw_content, (dict, list)):
            parsed_data = raw_content
        else:
            return jsonify({"error": "Content must be a JSON string or valid object/array."}), 400
    except json.JSONDecodeError as e:
        return jsonify({"error": f"Invalid JSON syntax: {str(e)}"}), 400

    target_file = CONFIG_FILES[config_type]
    temp_file = target_file.with_name(f".{config_type}.json.tmp")

    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(parsed_data, f, indent=2)

        os.replace(temp_file, target_file)

        if config_type == "main_config":
            def _async_ipc_reload():
                gevent.sleep(0.2)
                query_initializer_node(
                    "/api/config/reload",
                    method="POST",
                    payload={"config_type": "main_config"}
                )

            gevent.spawn(_async_ipc_reload)

            return jsonify({
                "status": "success",
                "message": "main_config.json saved. Full system process stack reloading..."
            }), 200

        res_body, status_code = query_initializer_node(
            "/api/config/reload",
            method="POST",
            payload={"config_type": config_type}
        )

        if status_code != 200:
            return jsonify({"warning": f"Saved {config_type}.json, but IPC reload failed: {res_body.get('error')}"}), status_code

        return jsonify({
            "status": "success",
            "message": f"{config_type}.json saved. {res_body.get('message', '')}"
        }), 200

    except Exception as e:
        if temp_file.exists():
            temp_file.unlink(missing_ok=True)
        return jsonify({"error": f"Failed to write {config_type}.json: {str(e)}"}), 500


@app.route("/api/playlist/upload", methods=["POST"])
def upload_show_files():
    """Handles audio + sequence upload and updates playlist entries."""
    if "audio" not in request.files or "lights" not in request.files:
        return jsonify({"error": "Missing audio or sequence file in request"}), 400

    if is_show_active():
        return jsonify({"error": "Cannot upload files while show is running. Stop the show first."}), 409

    audio_file = request.files["audio"]
    lights_file = request.files["lights"]
    selected_playlists_raw = request.form.get("playlists", "[]")

    try:
        target_playlists = json.loads(selected_playlists_raw)
    except Exception:
        target_playlists = []

    if not audio_file.filename or not lights_file.filename:
        return jsonify({"error": "No selected file names"}), 400

    audio_name = secure_filename(audio_file.filename)
    lights_name = secure_filename(lights_file.filename)

    audio_dest = MUSIC_DIR / audio_name
    lights_dest = SEQUENCES_DIR / lights_name

    try:
        audio_file.save(audio_dest)
        lights_file.save(lights_dest)

        data = load_playlists_data()
        if "playlists" not in data or not isinstance(data["playlists"], dict):
            data["playlists"] = {}

        track_entry = {
            "title": Path(audio_name).stem.replace("_", " ").title(),
            "audio": audio_name,
            "sequence": lights_name,
            "button_hold_s": 1.5,
            "post_delay_s": 3.0,
            "audio_offset_s": 0.0,
            "light_speed": 1.0,
        }

        for pl_name in target_playlists:
            if pl_name not in data["playlists"]:
                data["playlists"][pl_name] = []

            playlist_items = data["playlists"][pl_name]
            updated = False

            for idx, item in enumerate(playlist_items):
                if item.get("audio") == audio_name or item.get("sequence") == lights_name:
                    playlist_items[idx] = track_entry
                    updated = True
                    break

            if not updated:
                playlist_items.append(track_entry)

        with open(CONFIG_FILES["playlist"], "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

        query_initializer_node(
            "/api/config/reload",
            method="POST",
            payload={"config_type": "playlist"}
        )

        return jsonify({
            "status": "success",
            "audio_saved": audio_name,
            "sequence_saved": lights_name,
            "playlists_updated": target_playlists,
        }), 200

    except Exception as e:
        return jsonify({"error": f"Failed to complete file upload operation: {str(e)}"}), 500


###############################################################################
#                    Console Backend & Multi-Device State Sync                #
###############################################################################

def _load_config():
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log.warning(f"[INIT] Failed to read {CONFIG_FILE}: {e}")
    return {}


config = _load_config()
net_cfg = config.get("system", {}).get("network", {})

# Canonical shared RFU console state across desktop & mobile clients
console_sync_state = {
    "revision": 0,
    "channelLevels": {},
    "addressLevels": {},
    "isManual": {},
    "updated_at": 0.0,
}

live_rx_universes: dict[int, tuple[str, list[int]]] = {}
sacn_receiver = None

sacn_sender = None
active_universes = set()
last_console_frame = 0.0
CONSOLE_IDLE_RELEASE_S = 600.0


def _ensure_sacn_sender():
    """Lazily starts sACNsender so boot-time NIC delays never crash app.py."""
    global sacn_sender
    if sacn_sender is not None:
        return sacn_sender
    bind_addr = net_cfg.get("bind_address", "10.101.1.10")
    try:
        sender = sacn.sACNsender(
            source_name="Web Console",
            fps=30,
            bind_address=bind_addr,
            bind_port=0,
        )
        sender.start()
        sacn_sender = sender
        log.info(f"[Flask] sACNsender bound to {bind_addr}")
    except OSError as e:
        log.warning(f"[Flask] Failed to bind sACNsender to {bind_addr} ({e}); falling back to 0.0.0.0")
        sender = sacn.sACNsender(source_name="Web Console", fps=30, bind_address="0.0.0.0", bind_port=0)
        sender.start()
        sacn_sender = sender
    return sacn_sender


live_rx_universes: dict[int, tuple[str, list[int], float]] = {}
sacn_receiver = None
RX_STALE_TIMEOUT_S = 1.5


def _start_passive_sacn_receiver():
    """Passively listens to sACN traffic on the network so Console UI displays live Show (purple) & Macro (yellow) levels."""
    global sacn_receiver
    bind_addr = net_cfg.get("bind_address", "10.101.1.10")
    try:
        rx = sacn.sACNreceiver(bind_address=bind_addr)
        rx.start()
    except OSError as e:
        log.warning(f"[Flask] Passive receiver could not bind {bind_addr} ({e}); falling back to 0.0.0.0")
        try:
            rx = sacn.sACNreceiver(bind_address="0.0.0.0")
            rx.start()
        except Exception as inner_e:
            log.warning(f"[Flask] Could not start passive sACN receiver: {inner_e}")
            return

    universes_to_watch = {int(net_cfg.get("sacn_universe", 1))}
    patch_file = CONFIG_FILES["patch"]
    if patch_file.is_file():
        try:
            with open(patch_file, "r", encoding="utf-8") as f:
                for u_str in json.load(f).get("patch", {}).keys():
                    if u_str.isdigit():
                        universes_to_watch.add(int(u_str))
        except Exception:
            pass

    for u_id in sorted(universes_to_watch):
        def _make_cb(universe_num: int):
            def _on_packet(packet):
                if getattr(packet, "sourceName", "") == "Web Console":
                    return
                if getattr(packet, "dmxStartCode", 0) != 0:
                    return
                live_rx_universes[universe_num] = (
                    getattr(packet, "sourceName", ""),
                    list(packet.dmxData),
                    time.monotonic(),
                )
            return _on_packet

        rx.register_listener("universe", _make_cb(u_id), universe=u_id)
        if net_cfg.get("multicast", True):
            rx.join_multicast(u_id)

    sacn_receiver = rx
    log.info(f"[Flask] Passive sACN receiver listening on universes {sorted(universes_to_watch)}")


_start_passive_sacn_receiver()


def _get_live_external_channel_levels() -> tuple[dict[str, int], dict[str, int]]:
    """
    Maps received network sACN frames + Initializer state through patch.json
    into (macro_levels [yellow], show_levels [purple]) on a 0-100 scale.
    """
    macro_levels: dict[str, int] = {}
    show_levels: dict[str, int] = {}

    patch_file = CONFIG_FILES["patch"]
    if not patch_file.is_file():
        return macro_levels, show_levels

    try:
        with open(patch_file, "r", encoding="utf-8") as f:
            patch_data = json.load(f).get("patch", {})
    except Exception:
        return macro_levels, show_levels

    init_data, status_code = query_initializer_node("/api/status", method="GET")
    sys_state = init_data.get("system_state", "OFF") if status_code == 200 else "OFF"

    if sys_state in ("OFF", "PANIC", "UNKNOWN"):
        return macro_levels, show_levels

    if sys_state == "STATIC_ON":
        for _u_str, u_data in patch_data.items():
            for dev_id, dev in u_data.get("devices", {}).items():
                if dev.get("parameters"):
                    macro_levels[str(dev_id)] = 100
        return macro_levels, show_levels

    now = time.monotonic()
    for u_str, u_data in patch_data.items():
        if not u_str.isdigit():
            continue
        u_id = int(u_str)
        rx_entry = live_rx_universes.get(u_id)
        if not rx_entry:
            continue

        src_name, dmx_frame, rx_ts = rx_entry
        if (now - rx_ts) > RX_STALE_TIMEOUT_S:
            continue

        is_macro_src = src_name == "Initializer_AllON"
        for dev_id, dev in u_data.get("devices", {}).items():
            max_dmx = 0
            for param in dev.get("parameters", []):
                addr = param.get("address")
                if addr is not None and 1 <= int(addr) <= len(dmx_frame):
                    max_dmx = max(max_dmx, dmx_frame[int(addr) - 1])
            if max_dmx > 0:
                pct = round((max_dmx / 255.0) * 100)
                if is_macro_src:
                    macro_levels[str(dev_id)] = pct
                elif sys_state == "SHOW_RUNNING":
                    show_levels[str(dev_id)] = pct

    return macro_levels, show_levels


def _reset_console_sync_state():
    console_sync_state["revision"] += 1
    console_sync_state["channelLevels"] = {}
    console_sync_state["addressLevels"] = {}
    console_sync_state["isManual"] = {}
    console_sync_state["updated_at"] = time.time()


def release_console_outputs() -> list:
    """Zero and deactivate every universe the console is driving."""
    released = sorted(active_universes)
    for universe in released:
        try:
            sacn_sender[universe].dmx_data = (0,) * 512
        except Exception:
            pass
    if released:
        gevent.sleep(0.1)
    for universe in released:
        try:
            sacn_sender.deactivate_output(universe)
        except Exception:
            pass
    active_universes.clear()
    _reset_console_sync_state()
    return released


def _console_idle_watchdog():
    while True:
        gevent.sleep(5.0)
        if active_universes and time.monotonic() - last_console_frame > CONSOLE_IDLE_RELEASE_S:
            log.info(f"[Flask] Console idle for {CONSOLE_IDLE_RELEASE_S:.0f}s; releasing universes {sorted(active_universes)}.")
            release_console_outputs()


gevent.spawn(_console_idle_watchdog)


@app.route("/api/sacn/state", methods=["GET"])
@app.route("/api/sacn/state", methods=["GET"])
def sacn_state_handler():
    """Returns canonical console channel/address levels plus live macro/show levels."""
    macro_levels, show_levels = _get_live_external_channel_levels()
    return jsonify({
        "revision": console_sync_state["revision"],
        "active": len(active_universes) > 0,
        "channelLevels": console_sync_state["channelLevels"],
        "addressLevels": console_sync_state["addressLevels"],
        "isManual": console_sync_state["isManual"],
        "macroLevels": macro_levels,
        "showLevels": show_levels,
        "updated_at": console_sync_state["updated_at"],
    }), 200


@app.route("/api/sacn/release", methods=["POST"])
def sacn_release_handler():
    return jsonify({
        "status": "released",
        "universes": release_console_outputs(),
        "revision": console_sync_state["revision"],
    }), 200


@app.route("/api/sacn/stream", methods=["POST"])
def sacn_stream_handler():
    global last_console_frame
    last_console_frame = time.monotonic()
    payload = request.get_json() or {}
    priority = payload.get("priority", 50)
    frame = payload.get("frame", {})

    # Store UI logical state if provided so secondary browsers stay synchronized
    ui_state = payload.get("ui_state")
    if isinstance(ui_state, dict):
        console_sync_state["revision"] += 1
        console_sync_state["channelLevels"] = dict(ui_state.get("channelLevels", {}))
        console_sync_state["addressLevels"] = dict(ui_state.get("addressLevels", {}))
        console_sync_state["isManual"] = dict(ui_state.get("isManual", {}))
        console_sync_state["updated_at"] = time.time()

    universe_buffers = {}
    for dmx_key, val in frame.items():
        try:
            u_str, a_str = dmx_key.split("/")
            universe = int(u_str)
            address = int(a_str)

            if universe not in universe_buffers:
                universe_buffers[universe] = [0] * 512

            if 1 <= address <= 512:
                universe_buffers[universe][address - 1] = max(0, min(255, int(val)))
        except Exception:
            continue

    sender = _ensure_sacn_sender()
    for universe, dmx_data in universe_buffers.items():
        if universe not in active_universes:
            sender.activate_output(universe)
            sender[universe].multicast = True
            active_universes.add(universe)

        sender[universe].priority = priority
        sender[universe].dmx_data = dmx_data

    return jsonify({
        "status": "transmitting",
        "priority": priority,
        "universes": list(universe_buffers.keys()),
        "revision": console_sync_state["revision"],
    }), 200


# -------------------------------------------------------------------
# SPA Routing
# -------------------------------------------------------------------
@app.route("/")
def serve_index():
    if (DIST_DIR / "index.html").exists():
        return send_from_directory(DIST_DIR, "index.html")
    return jsonify({"status": "API active", "note": "Vue dist build not found. Run Vite dev server."}), 200


@app.route("/<path:path>")
def serve_static(path):
    if path.startswith("api/"):
        return jsonify({"error": f"Unknown API endpoint '/{path}'"}), 404
    if (DIST_DIR / path).exists():
        return send_from_directory(DIST_DIR, path)
    elif (DIST_DIR / "index.html").exists():
        return send_from_directory(DIST_DIR, "index.html")
    return jsonify({"error": "Not found"}), 404

def _graceful_web_exit(*_args):
    release_console_outputs()
    if sacn_sender is not None:
        try:
            sacn_sender.stop()
        except Exception:
            pass
    if sacn_receiver is not None:
        try:
            sacn_receiver.stop()
        except Exception:
            pass
    sys.exit(0)

signal.signal(signal.SIGTERM, _graceful_web_exit)
signal.signal(signal.SIGINT, _graceful_web_exit)

if __name__ == "__main__":
    if os.path.exists(CERT_PATH) and os.path.exists(KEY_PATH):
        log.info("[Flask] Starting HTTPS WSGI server on port 5000...")
        ssl_args = {
            "certfile": CERT_PATH,
            "keyfile": KEY_PATH
        }
        http_server = WSGIServer(('0.0.0.0', 5000), app, **ssl_args)
    else:
        log.info("[Flask] Starting gevent WSGI server on port 5000...")
        http_server = WSGIServer(("0.0.0.0", 5000), app, handler_class=WebSocketHandler)
    http_server.serve_forever()