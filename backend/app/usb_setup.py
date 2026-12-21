"""USB pairing for boards already running FreshScale provisioning firmware.

Requires a local, authenticated owner request. Does not compile/flash firmware.
Credentials are sent only over the selected USB serial port, and never logged or
persisted in the PC database (only their device-token SHA256 is stored there).
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
import socket
import time
from contextlib import contextmanager

import serial
from serial.tools import list_ports

PORT_BAUD = 115200
USB_PROTOCOL = "1"

class USBSetupError(ValueError):
    pass


def connected_ports():
    """Return existing USB/serial ports. No automatic opening or flashing."""
    return [
        {"port": port.device, "description": port.description or "Serial port",
         "vid": f"{port.vid:04x}" if port.vid is not None else None,
         "pid": f"{port.pid:04x}" if port.pid is not None else None,
         "likely_esp32": port.vid in (0x303A, 0x10C4, 0x1A86, 0x0403),
         # the two boards use different USB chips: CP210x (10C4) = scale board, CH343 (1A86) = camera board (no need to open the port)
         "role": "scale" if port.vid == 0x10C4 else ("camera" if port.vid in (0x1A86, 0x303A) else "unknown")}
        for port in list_ports.comports()
    ]


def available_lan_ip():
    """Routing hint, not guaranteed to be the correct Wi-Fi interface."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # no datagram is transmitted
        address = probe.getsockname()[0]
        if ipaddress.ip_address(address).is_private and not address.startswith("127."):
            return address
    except OSError:
        pass
    finally:
        probe.close()
    return None


def assert_lan_ipv4(address: str):
    try:
        addr = ipaddress.IPv4Address(address)
    except ipaddress.AddressValueError:
        raise USBSetupError("Enter the Windows LAN IPv4 address (example: 192.168.1.100)")
    if not addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        raise USBSetupError("Use the Windows private LAN IPv4 address, not localhost or a public address")
    return str(addr)


def validate_settings(kind: str, ssid: str, password: str, address: str, device_id: str):
    if kind not in ("camera", "scale"):
        raise USBSetupError("Choose camera or scale")
    if not (1 <= len(ssid.encode("utf-8")) <= 32):
        raise USBSetupError("Wi-Fi name must be 1 to 32 bytes")
    if not (8 <= len(password.encode("utf-8")) <= 63):
        raise USBSetupError("WPA2 Wi-Fi password must be 8 to 63 bytes")
    if not (3 <= len(device_id) <= 40) or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-" for ch in device_id):
        raise USBSetupError("Invalid device ID")
    return assert_lan_ipv4(address)


def _await_prefix(link, prefix: str, deadline_seconds: float) -> str | None:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        raw = link.readline()  # reads with configured serial timeout
        if not raw:
            continue
        line = raw.decode("utf-8", errors="replace").strip()
        if line.startswith(prefix):
            return line
        if line.startswith("FS:ERROR:"):
            raise USBSetupError("Device rejected configuration: " + line[len("FS:ERROR:"):][:100])
    return None


def provision_usb(
    port: str,
    kind: str,
    ssid: str,
    password: str,
    server_ip: str,
    device_id: str,
    *,
    serial_factory=None,
):
    """Handshake first; return the fresh token only after confirmed device save.

    Caller commits its SHA256 to DB, never the plaintext credentials.
    """
    server_ip = validate_settings(kind, ssid, password, server_ip, device_id)
    present = {p["port"] for p in connected_ports()}
    if port not in present:
        raise USBSetupError("The selected COM port is not connected; refresh the port list")
    serial_factory = serial_factory or serial.Serial
    fresh_token = secrets.token_urlsafe(36)
    body = {
        "ssid": ssid, "password": password, "server": f"http://{server_ip}:8000",
        "token": fresh_token, "device_id": device_id,
    }
    try:
        with serial_factory(port=port, baudrate=PORT_BAUD, timeout=0.25, write_timeout=2) as link:
            # Opening USB-UART may reset a board: allow its firmware time to boot.
            # Request the hello repeatedly in case a bootloader consumed the first.
            expected = f"FS:HELLO:{kind}:{USB_PROTOCOL}"
            hello = None
            for _ in range(12):
                link.write(b"FS?\n")
                hello = _await_prefix(link, "FS:HELLO:", 0.9)
                if hello:
                    break
            if not hello:
                raise USBSetupError("No FreshScale response. The board may need its first firmware upload.")
            if hello != expected:
                raise USBSetupError("Wrong device/firmware on this COM port: " + hello[:70])
            wire = ("FS:CONFIG:" + json.dumps(body, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
            if len(wire) > 1024:
                raise USBSetupError("Configuration too long")
            link.write(wire)
            answer = _await_prefix(link, "FS:OK:", 7)
            if answer != "FS:OK:" + device_id:
                raise USBSetupError("No confirmation that this ESP32 saved its configuration")
    except (serial.SerialException, OSError) as exc:
        raise USBSetupError("Unable to use selected USB port; close Serial Monitor and reconnect USB") from exc
    return {"device_id": device_id, "kind": kind,
            "token_hash": hashlib.sha256(fresh_token.encode()).hexdigest()}


def probe_port(port: str, *, serial_factory=None):
    """Identify the board on a COM port (scale/camera) and, for the scale, read its full status."""
    if port not in {p["port"] for p in connected_ports()}:
        raise USBSetupError("Selected USB port disconnected")
    serial_factory = serial_factory or serial.Serial
    try:
        with serial_factory(port=port, baudrate=PORT_BAUD, timeout=0.25, write_timeout=2) as link:
            hello = None
            for _ in range(14):
                link.write(b"FS?\n")
                hello = _await_prefix(link, "FS:HELLO:", 1)
                if hello:
                    break
            if not hello:
                return {"port": port, "kind": None, "hello": None, "status": None}
            parts = hello.split(":")
            kind = parts[2] if len(parts) > 2 else None
            status = None
            if kind == "scale":
                for _ in range(3):
                    link.write(b"status\n")
                    line = _await_prefix(link, '{"ev":"status"', 2)
                    if line:
                        try:
                            status = json.loads(line)
                        except ValueError:
                            status = None
                        break
            if status:
                status.pop("token", None)
            return {"port": port, "kind": kind, "hello": hello, "status": status}
    except (serial.SerialException, OSError) as exc:
        raise USBSetupError("Cannot access serial port (close other programs using it)") from exc


def scale_calibration_command(port: str, operation: str, known_grams: int | None = None,
                              *, serial_factory=None):
    """Tare or derive HX711 calibration factor over USB after scale firmware upload."""
    if operation not in ("tare", "calibrate"):
        raise USBSetupError("Unknown calibration operation")
    if operation == "calibrate" and (known_grams is None or not 1 <= known_grams <= 10000):
        raise USBSetupError("Enter a known weight from 1 to 10,000 grams")
    if port not in {p["port"] for p in connected_ports()}:
        raise USBSetupError("Selected USB port disconnected")
    serial_factory = serial_factory or serial.Serial
    try:
        with serial_factory(port=port, baudrate=PORT_BAUD, timeout=.25, write_timeout=2) as link:
            expected = "FS:HELLO:scale:1"
            hello = None
            for _ in range(12):
                link.write(b"FS?\n")
                hello = _await_prefix(link, "FS:HELLO:", 1)
                if hello:
                    break
            if hello != expected:
                raise USBSetupError("The selected device is not a FreshScale scale")
            cmd = "tare\n" if operation == "tare" else f"cal {known_grams}\n"
            link.reset_input_buffer()
            link.write(cmd.encode("ascii"))
            target = "FS:TARED" if operation == "tare" else "FS:CALIBRATED"
            # skip stray lines (e.g. queued FS:HELLO replies); FS:ERROR raises with the reason
            result = _await_prefix(link, target, 12)
            if result != target:
                raise USBSetupError("Calibration action was not acknowledged")
    except (serial.SerialException, OSError) as exc:
        raise USBSetupError("Cannot access scale serial port") from exc
    return {"ok": True, "operation": operation}
