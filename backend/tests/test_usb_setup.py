import pytest

from app import usb_setup


class FakePort:
    device = "COM7"
    description = "USB Serial"
    vid = 0x303A
    pid = 0x1001


class FakeSerial:
    writes = []
    kind = "scale"
    fail = False
    def __init__(self, **kwargs):
        assert kwargs["port"] == "COM7"
        self.messages = []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def reset_input_buffer(self):
        pass
    def write(self, data):
        self.writes.append(data)
        if data == b"FS?\n":
            self.messages.append(("FS:HELLO:" + self.kind + ":1\n").encode())
        elif data == b"tare\n" and not self.fail:
            self.messages.append(b"FS:TARED\n")
        elif data.startswith(b"cal ") and not self.fail:
            self.messages.append(b"FS:CALIBRATED\n")
        elif data.startswith(b"FS:CONFIG:") and not self.fail:
            import json
            body = json.loads(data[10:])
            self.messages.append(("FS:OK:" + body["device_id"] + "\n").encode())
        return len(data)
    def readline(self):
        return self.messages.pop(0) if self.messages else b""


@pytest.fixture(autouse=True)
def ports(monkeypatch):
    monkeypatch.setattr(usb_setup.list_ports, "comports", lambda: [FakePort()])
    FakeSerial.writes.clear()
    FakeSerial.kind = "scale"
    FakeSerial.fail = False


def test_detect_and_usb_config():
    ports = usb_setup.connected_ports()
    assert ports[0]["port"] == "COM7" and ports[0]["likely_esp32"]
    result = usb_setup.provision_usb("COM7","scale","TestWiFi","a-password","192.168.1.20","scale-01",serial_factory=FakeSerial)
    assert result["kind"] == "scale" and len(result["token_hash"]) == 64
    assert not any("a-password" in str(value) for value in result.values())
    assert any(b'"server":"http://192.168.1.20:8000"' in data for data in FakeSerial.writes)


def test_incorrect_firmware_is_not_provisioned():
    FakeSerial.kind = "camera"
    with pytest.raises(usb_setup.USBSetupError,match="Wrong device"):
        usb_setup.provision_usb("COM7","scale","TestWiFi","a-password","192.168.1.20","scale-01",serial_factory=FakeSerial)
    assert not any(v.startswith(b"FS:CONFIG:") for v in FakeSerial.writes)


@pytest.mark.parametrize("host", ["8.8.8.8","127.0.0.1","169.254.0.5","not-an-ip"])
def test_non_lan_address_rejected(host):
    with pytest.raises(usb_setup.USBSetupError):
        usb_setup.provision_usb("COM7","scale","TestWiFi","a-password",host,"scale-01",serial_factory=FakeSerial)


def test_port_must_exist():
    with pytest.raises(usb_setup.USBSetupError,match="not connected"):
        usb_setup.provision_usb("COM99","scale","TestWiFi","a-password","192.168.1.20","scale-01",serial_factory=FakeSerial)


def test_no_ack_rejects():
    FakeSerial.fail = True
    with pytest.raises(usb_setup.USBSetupError,match="No confirmation"):
        usb_setup.provision_usb("COM7","scale","TestWiFi","a-password","192.168.1.20","scale-01",serial_factory=FakeSerial)


def test_tare_and_calibration_from_usb():
    assert usb_setup.scale_calibration_command("COM7","tare",serial_factory=FakeSerial)=={"ok":True,"operation":"tare"}
    assert b"tare\n" in FakeSerial.writes
    assert usb_setup.scale_calibration_command("COM7","calibrate",500,serial_factory=FakeSerial)=={"ok":True,"operation":"calibrate"}
    assert b"cal 500\n" in FakeSerial.writes


def test_invalid_calibration_disallowed():
    with pytest.raises(usb_setup.USBSetupError,match="known weight"):
        usb_setup.scale_calibration_command("COM7","calibrate",0,serial_factory=FakeSerial)
    FakeSerial.kind="camera"
    with pytest.raises(usb_setup.USBSetupError,match="not a FreshScale scale"):
        usb_setup.scale_calibration_command("COM7","tare",serial_factory=FakeSerial)
