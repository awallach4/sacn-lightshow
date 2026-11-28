#!/usr/bin/env python3
"""Receive sACN data and drive GPIO devices from every universe in patch.json using lgpio."""

import argparse
import json
import sys
import time
from pathlib import Path
import socket
import struct
import threading

import sacn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = Path("config/main_config.json")
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from logger_setup import get_node_logger, setup_global_exception_handler


def load_log_level() -> str:
    try:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f).get("log_level", "INFO")
    except Exception:
        pass
    return "INFO"


# Initialize node logger
log = get_node_logger("sacn_listener", load_log_level())
setup_global_exception_handler(log)

# Dynamic HAL import: Use lgpio on Linux/Raspberry Pi; fallback to dummy mock on non-Linux
IS_LINUX = sys.platform.startswith("linux")

if IS_LINUX:
    try:
        import lgpio
        log.info("[HAL] Running on Linux/Raspberry Pi: Loaded native lgpio driver.")
    except ImportError:
        lgpio = None
        log.warning("[HAL] Linux host without native lgpio package. Ensure python3-lgpio is installed.")
else:
    lgpio = None
    log.info("[HAL] Running on Non-Linux host: Mock GPIO fallback active.")


class MockGPIOChip:
    """Fallback dummy handle for local development and non-Linux OS testing."""
    def __init__(self, chip=0):
        self.chip = chip

    def gpio_claim_output(self, pin, level=0):
        pass

    def gpio_write(self, pin, level):
        pass

    def tx_pwm(self, pin, frequency, duty_cycle):
        pass

    def gpiochip_close(self):
        pass


def open_gpio_chip(chip_num: int = 0):
    """Open a handle to the primary gpiochip or return a mock chip."""
    if IS_LINUX and lgpio is not None:
        try:
            return lgpio.gpiochip_open(chip_num)
        except Exception as e:
            log.error(f"[HAL] Failed to open gpiochip{chip_num}: {e}")
            raise
    return MockGPIOChip(chip_num)


def read_patch(patch_arg: str) -> dict:
    """Load a patch file or JSON string."""
    patch_path = Path(patch_arg)
    try:
        if patch_path.is_file():
            with patch_path.open("r", encoding="utf-8") as patch_file:
                data = json.load(patch_file)
        else:
            data = json.loads(patch_arg)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not load patch '{patch_arg}': {exc}") from exc

    try:
        universes = data["patch"]
    except (TypeError, KeyError) as exc:
        raise ValueError("Patch must contain a top-level 'patch' object.") from exc
    if not isinstance(universes, dict) or not universes:
        raise ValueError("The patch contains no universes.")
    return universes


def parse_patch(patch_arg: str, default_nondim: bool = False) -> dict:
    """Return {universe: {DMX address: GPIO config}} for GPIO devices only."""
    raw_universes = read_patch(patch_arg)
    result = {}

    for raw_universe, universe_config in raw_universes.items():
        try:
            universe = int(raw_universe)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid sACN universe ID {raw_universe!r}.") from exc
        if universe < 1:
            raise ValueError(f"Invalid sACN universe {universe}; universe IDs must be positive.")

        if not isinstance(universe_config, dict):
            raise ValueError(f"Configuration for universe {universe} must be an object.")
        devices = universe_config.get("devices", {})
        if not isinstance(devices, dict):
            raise ValueError(f"'devices' for universe {universe} must be an object.")

        channels = {}
        for device_id, device in devices.items():
            # This receiver intentionally ignores every non-GPIO device.
            if not isinstance(device, dict) or str(device.get("type", "")).upper() != "GPIO":
                continue

            if "pin" not in device:
                raise ValueError(
                    f"GPIO device {device_id!r} in universe {universe} is missing its BCM pin."
                )
            try:
                pin = int(device["pin"])
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"GPIO device {device_id!r} in universe {universe} has invalid pin "
                    f"{device.get('pin')!r}."
                ) from exc

            parameters = device.get("parameters", [])
            if not isinstance(parameters, list):
                raise ValueError(
                    f"GPIO device {device_id!r} in universe {universe}: "
                    "'parameters' must be a list."
                )

            for parameter in parameters:
                if not isinstance(parameter, dict) or "address" not in parameter:
                    raise ValueError(
                        f"GPIO device {device_id!r} in universe {universe} has a "
                        "parameter without a DMX address."
                    )
                try:
                    address = int(parameter["address"])
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"Invalid DMX address {parameter.get('address')!r} on "
                        f"GPIO device {device_id!r} in universe {universe}."
                    ) from exc
                if not 1 <= address <= 512:
                    raise ValueError(
                        f"DMX address {address} on GPIO device {device_id!r} "
                        "is outside the valid range 1-512."
                    )
                if address in channels:
                    previous = channels[address]["device_id"]
                    raise ValueError(
                        f"DMX address {address} is assigned more than once in universe "
                        f"{universe} (devices {previous!r} and {device_id!r})."
                    )

                channels[address] = {
                    "pin": pin,
                    "nondim": bool(parameter.get("nondim", default_nondim)),
                    "device_id": str(device_id),
                    "device_label": device.get("label", str(device_id)),
                    "parameter_label": parameter.get("label", f"DMX {address}"),
                }

        if channels:
            result[universe] = channels

    if not result:
        raise ValueError("No GPIO parameters were found in any patched universe.")

    # A physical GPIO pin cannot independently represent multiple patched channels.
    pin_owners = {}
    for universe, channels in result.items():
        for address, config in channels.items():
            pin = config["pin"]
            owner = (universe, address)
            if pin in pin_owners:
                old_universe, old_address = pin_owners[pin]
                raise ValueError(
                    f"BCM pin {pin} is assigned to multiple channels: "
                    f"universe {old_universe} DMX {old_address} and "
                    f"universe {universe} DMX {address}."
                )
            pin_owners[pin] = owner

    return result


def parse_args():
    parser = argparse.ArgumentParser(
        description="sACN GPIO receiver driven by every GPIO device in patch.json."
    )
    parser.add_argument(
        "-p", "--patch", required=True,
        help="Path to patch.json, or a JSON string using the project patch schema.",
    )
    parser.add_argument(
        "--nondim", action="store_true",
        help="Use non-dim mode only when a GPIO parameter omits its 'nondim' setting.",
    )
    return parser.parse_args()


def create_drivers(chip, patch_map: dict) -> dict:
    """Configure GPIO outputs on the lgpio chip handle; index drivers by universe and address."""
    drivers = {}
    try:
        for universe, channels in patch_map.items():
            drivers[universe] = {}
            for address, config in channels.items():
                pin = config["pin"]
                
                # Claim pin as output, initialized to LOW (0)
                if IS_LINUX and lgpio is not None:
                    lgpio.gpio_claim_output(chip, pin, 0)
                else:
                    chip.gpio_claim_output(pin, 0)

                if config["nondim"]:
                    driver = {"type": "nondim", "pin": pin}
                else:
                    # Initialize 100Hz PWM at 0.0% duty cycle
                    if IS_LINUX and lgpio is not None:
                        lgpio.tx_pwm(chip, pin, 100, 0.0)
                    else:
                        chip.tx_pwm(pin, 100, 0.0)
                    driver = {"type": "pwm", "pin": pin}

                drivers[universe][address] = driver
    except Exception as exc:
        log.error(f"[HAL] Error setting up GPIO pins: {exc}")
        cleanup_drivers(chip, drivers)
        raise
    return drivers


def set_universe_off(chip, universe_drivers: dict):
    """Set all GPIO outputs belonging to an unavailable universe to zero."""
    for driver in universe_drivers.values():
        pin = driver["pin"]
        if driver["type"] == "nondim":
            if IS_LINUX and lgpio is not None:
                lgpio.gpio_write(chip, pin, 0)
            else:
                chip.gpio_write(pin, 0)
        else:
            if IS_LINUX and lgpio is not None:
                lgpio.tx_pwm(chip, pin, 100, 0.0)
            else:
                chip.tx_pwm(pin, 0.0)


def cleanup_drivers(chip, drivers: dict):
    """Set all outputs off and close the lgpio chip handle."""
    for universe_drivers in drivers.values():
        set_universe_off(chip, universe_drivers)
    
    if IS_LINUX and lgpio is not None:
        try:
            lgpio.gpiochip_close(chip)
        except Exception:
            pass

def _join_universe_on_interface(receiver, universe: int, bind_ip: str):
    """Pin multicast group membership explicitly to bind_ip (with fallback to python-sacn default)."""
    mcast_ip = f"239.255.{(universe >> 8) & 0xFF}.{universe & 0xFF}"
    sock = getattr(receiver, "_socket", None)
    if sock is None and hasattr(receiver, "_listener"):
        sock = getattr(receiver._listener, "_socket", None)

    if sock is not None and bind_ip and bind_ip != "0.0.0.0":
        try:
            mreq = socket.inet_aton(mcast_ip) + socket.inet_aton(bind_ip)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            return ("explicit", mreq)
        except OSError as exc:
            log.warning(
                f"[sACN] Explicit IP_ADD_MEMBERSHIP on {bind_ip} failed ({exc}); "
                f"falling back to default join_multicast({universe})."
            )

    receiver.join_multicast(universe)
    return ("default", universe)


def _leave_universe_on_interface(receiver, handle):
    """Leave multicast group using the matching handle returned by _join_universe_on_interface."""
    mode, payload = handle
    if mode == "explicit":
        sock = getattr(receiver, "_socket", None)
        if sock is None and hasattr(receiver, "_listener"):
            sock = getattr(receiver._listener, "_socket", None)
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, payload)
    else:
        receiver.leave_multicast(payload)

SOURCE_TIMEOUT_S = 3.0  # E1.31 specifies 2.5s network data loss timeout; 3.0s safely covers 1Hz keep-alives
E131_PORT = 5568
E131_PACKET_IDENTIFIER = b"ASC-E1.17\x00\x00\x00"


def parse_e131_packet(data: bytes):
    """Parse raw E1.31 UDP payload into (universe, cid, terminated, dmx_data) or None."""
    if len(data) < 126:
        return None
    if data[4:16] != E131_PACKET_IDENTIFIER:
        return None
    # Root vector 0x00000004 (E1.31 Data Packet) and Framing vector 0x00000002
    if data[18:22] != b"\x00\x00\x00\x04" or data[40:44] != b"\x00\x00\x00\x02":
        return None
    # Start code 0x00 (standard DMX512 levels; ignore RDM/alternate start codes)
    if data[125] != 0x00:
        return None

    cid = data[22:38]
    options = data[112]
    if options & 0x80:  # Ignore Preview_Data frames
        return None
    terminated = bool(options & 0x40)
    universe = struct.unpack("!H", data[113:115])[0]
    dmx_data = data[126:]
    return universe, cid, terminated, dmx_data


class UniverseMerger:
    """Per-universe, per-CID HTP merger with E1.31 stream_terminated and timeout handling."""

    def __init__(self, chip, drivers: dict):
        self.chip = chip
        self.drivers = drivers  # {universe: {address: driver}}
        self._lock = threading.Lock()
        # {universe: {cid_bytes: {"last_seen": float, "dmx": bytes}}}
        self._sources = {u: {} for u in drivers}
        self._timed_out = {u: True for u in drivers}

    def handle_frame(self, universe: int, cid: bytes, terminated: bool, dmx_data: bytes) -> None:
        if universe not in self.drivers:
            return

        now = time.monotonic()
        with self._lock:
            u_sources = self._sources[universe]
            if terminated:
                u_sources.pop(cid, None)
            else:
                u_sources[cid] = {
                    "last_seen": now,
                    "dmx": dmx_data,
                }
                self._timed_out[universe] = False

            self._apply_htp_locked(universe)

    def check_timeouts(self) -> None:
        now = time.monotonic()
        with self._lock:
            for universe in self.drivers:
                u_sources = self._sources[universe]
                expired = [
                    cid for cid, entry in u_sources.items()
                    if (now - entry["last_seen"]) > SOURCE_TIMEOUT_S
                ]
                for cid in expired:
                    u_sources.pop(cid, None)

                if expired:
                    self._apply_htp_locked(universe)

    def _apply_htp_locked(self, universe: int) -> None:
        u_sources = self._sources[universe]
        universe_drivers = self.drivers[universe]

        if not u_sources:
            if not self._timed_out[universe]:
                self._timed_out[universe] = True
                log.info(f"[sACN] Universe {universe} has no active sources; setting its GPIO outputs off.")
                set_universe_off(self.chip, universe_drivers)
            return

        active_buffers = [entry["dmx"] for entry in u_sources.values()]
        for address, driver in universe_drivers.items():
            index = address - 1
            level = 0
            for buf in active_buffers:
                if index < len(buf) and buf[index] > level:
                    level = buf[index]

            pin = driver["pin"]
            if driver["type"] == "nondim":
                state = 1 if level >= 128 else 0
                if IS_LINUX and lgpio is not None:
                    lgpio.gpio_write(self.chip, pin, state)
                else:
                    self.chip.gpio_write(pin, state)
            else:
                duty_cycle = (level / 255.0) * 100.0
                if IS_LINUX and lgpio is not None:
                    lgpio.tx_pwm(self.chip, pin, 100, duty_cycle)
                else:
                    self.chip.tx_pwm(pin, 100, duty_cycle)


def open_sacn_socket(universes, bind_ip: str):
    """Bind UDP 5568 and pin multicast group membership for each universe to bind_ip."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass

    # Linux requires binding 0.0.0.0 to receive multicast; Windows requires binding the interface IP
    listen_addr = "0.0.0.0" if IS_LINUX else bind_ip
    sock.bind((listen_addr, E131_PORT))
    sock.settimeout(0.25)

    memberships = []
    for universe in sorted(universes):
        mcast_ip = f"239.255.{(universe >> 8) & 0xFF}.{universe & 0xFF}"
        iface_bytes = socket.inet_aton(bind_ip) if (bind_ip and bind_ip != "0.0.0.0") else socket.inet_aton("0.0.0.0")
        mreq = socket.inet_aton(mcast_ip) + iface_bytes
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        memberships.append(mreq)

    return sock, memberships

def main():
    args = parse_args()
    try:
        patch_map = parse_patch(args.patch, args.nondim)
    except ValueError as exc:
        raise SystemExit(f"[Error] {exc}") from exc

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
    bind_ip = net_cfg.get("bind_address", "10.101.1.10")

    chip = open_gpio_chip(0)
    drivers = create_drivers(chip, patch_map)
    merger = UniverseMerger(chip, drivers)
    sock, memberships = open_sacn_socket(drivers.keys(), bind_ip)

    try:
        log.info("sACN GPIO listener active on patched universes:")
        for universe in sorted(patch_map):
            channels = patch_map[universe]
            log.info(f"  Universe {universe}:")
            for address, config in sorted(channels.items()):
                mode = "NON-DIM" if config["nondim"] else "PWM"
                log.info(
                    f"    DMX {address:3d} -> BCM {config['pin']:2d} "
                    f"[{mode}] {config['device_label']}"
                )

        while True:
            try:
                data, _addr = sock.recvfrom(2048)
                parsed = parse_e131_packet(data)
                if parsed is not None:
                    universe, cid, terminated, dmx_data = parsed
                    merger.handle_frame(universe, cid, terminated, dmx_data)
            except socket.timeout:
                pass
            except Exception:
                log.exception("[sACN] Error processing incoming UDP packet")

            merger.check_timeouts()
    except KeyboardInterrupt:
        log.info("\nShutting down sACN GPIO listener...")
    finally:
        try:
            for mreq in memberships:
                try:
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, mreq)
                except Exception:
                    pass
            sock.close()
        finally:
            cleanup_drivers(chip, drivers)
        log.info("sACN GPIO listener stopped.")


if __name__ == "__main__":
    main()
