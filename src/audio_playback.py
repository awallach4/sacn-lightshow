#!/usr/bin/env python3
"""
Audio Playback Node
-------------------
Handles synchronized audio playback to the system audio output
(e.g., USB FM transmitter) on both Windows and Linux.

Sync protocol (with show_control.py):
  1. Pre-loads the audio file into pygame.mixer.
  2. Prints READY_TOKEN on stdout.
  3. Reads shared start time T0 (time.monotonic() clock) from stdin.
  4. Starts playback at T0 + offset.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import sys
import time
import shutil
import subprocess

SRC_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
if sys.platform.startswith("linux"):
    os.environ.setdefault("SDL_AUDIODRIVER", "alsa")

import pygame

from logger_setup import get_node_logger, setup_global_exception_handler

READY_TOKEN = "@@READY@@"


def resolve_config_path() -> Path:
    cwd_cfg = Path("config/main_config.json")
    if cwd_cfg.exists():
        return cwd_cfg
    return PROJECT_ROOT / "config" / "main_config.json"


CONFIG_FILE = resolve_config_path()


def load_config() -> dict:
    try:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def load_log_level() -> str:
    cfg = load_config()
    return cfg.get("system", {}).get("log_level") or cfg.get("log_level", "INFO")


log = get_node_logger("audio", load_log_level())
setup_global_exception_handler(log)


def parse_args():
    parser = argparse.ArgumentParser(description="Synchronized Audio Playback Node")
    parser.add_argument("audio_file", type=str, help="Path to the audio file (.wav, .mp3, .ogg, .flac)")
    parser.add_argument(
        "--offset",
        type=float,
        default=0.0,
        help="Seconds to shift playback relative to T0 (default: 0.0)",
    )
    parser.add_argument(
        "--device",
        type=str,
        default=None,
        help="Optional SDL audio output device name (overrides config/default)",
    )
    return parser.parse_args()


def sleep_until(deadline: float):
    """Sleep until a time.monotonic() deadline (coarse sleep, then a short spin)."""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if remaining > 0.004:
            time.sleep(remaining - 0.003)


def signal_ready_and_get_t0() -> float:
    """Tell the controller we're ready, then block until it sends the shared T0."""
    print(READY_TOKEN, flush=True)
    line = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.readline().strip()
    return float(line) if line else time.monotonic()


def audio_duration_s(path: str):
    """Audio length in seconds via ffprobe (zero device lock), falling back to pygame."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            out = subprocess.check_output(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", path],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3.0,
            ).strip()
            if out and out != "N/A":
                return float(out)
        except Exception:
            pass

    did_init = False
    try:
        if not pygame.mixer.get_init():
            pygame.mixer.init()
            did_init = True
        snd = pygame.mixer.Sound(path)
        length = float(snd.get_length())
        del snd
        return length
    except Exception:
        return None
    finally:
        if did_init and pygame.mixer.get_init():
            pygame.mixer.quit()


def _handle_sigterm(*_):
    raise KeyboardInterrupt


def play_audio(audio_file: str, offset: float = 0.0, device: str | None = None):
    abs_path = os.path.abspath(audio_file)
    if not os.path.isfile(abs_path):
        log.error(f"[AUDIO] Audio file not found: {abs_path}")
        sys.exit(1)

    signal.signal(signal.SIGTERM, _handle_sigterm)

    cfg = load_config()
    configured_device = device or cfg.get("system", {}).get("audio", {}).get("device")

    pygame.mixer.pre_init(44100, -16, 2, 512)
    last_exc = None
    for attempt in range(5):
        try:
            if configured_device:
                pygame.mixer.init(devicename=configured_device)
            else:
                pygame.mixer.init()
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(0.05)

    if last_exc is not None:
        log.error(f"[AUDIO] Failed to initialize audio mixer after retries (device={configured_device!r}): {last_exc}")
        sys.exit(1)

    driver = pygame.mixer.get_driver() if hasattr(pygame.mixer, "get_driver") else os.environ.get("SDL_AUDIODRIVER", "unknown")
    log.info(f"[AUDIO] Mixer initialized: {pygame.mixer.get_init()} (driver={driver}, device={configured_device or 'default'})")
    if driver == "dummy":
        log.warning("[AUDIO] SDL audio driver fell back to 'dummy' — no physical audio will be output!")

    pygame.mixer.music.load(abs_path)

    log.info(f"[AUDIO] Ready to play: {abs_path}")
    t0 = signal_ready_and_get_t0()
    sleep_until(t0 + offset)

    pygame.mixer.music.play()

    # Wait up to 150ms for the async audio thread to spin up before checking get_busy()
    start_deadline = time.monotonic() + 0.15
    while not pygame.mixer.music.get_busy() and time.monotonic() < start_deadline:
        time.sleep(0.005)

    clock = pygame.time.Clock()
    try:
        while pygame.mixer.music.get_busy():
            clock.tick(30)
    except KeyboardInterrupt:
        log.warning("[AUDIO] Playback interrupted. Stopping...")
    finally:
        pygame.mixer.music.stop()
        pygame.mixer.quit()


def main():
    args = parse_args()
    play_audio(audio_file=args.audio_file, offset=args.offset, device=args.device)


if __name__ == "__main__":
    main()