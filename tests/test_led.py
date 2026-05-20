import errno
import unittest
from unittest.mock import Mock, patch

from bluetooth_2_usb.evdev import ecodes
from bluetooth_2_usb.relay.gate import RelayGate
from bluetooth_2_usb.relay.led import LED_BIT_TO_EVDEV, LedRelay


class _FakeDevice:
    def __init__(self, path: str = "/dev/input/event0") -> None:
        self.path = path
        self.writes: list[tuple[int, int, int]] = []
        self._fail_write = False

    def write(self, etype: int, code: int, value: int) -> None:
        if self._fail_write:
            raise OSError("device disconnected")
        self.writes.append((etype, code, value))


class LedBitMappingTest(unittest.TestCase):
    def test_num_lock_bit(self) -> None:
        self.assertEqual(LED_BIT_TO_EVDEV[0x01], ecodes.LED_NUML)

    def test_caps_lock_bit(self) -> None:
        self.assertEqual(LED_BIT_TO_EVDEV[0x02], ecodes.LED_CAPSL)

    def test_scroll_lock_bit(self) -> None:
        self.assertEqual(LED_BIT_TO_EVDEV[0x04], ecodes.LED_SCROLLL)

    def test_three_leds_mapped(self) -> None:
        self.assertEqual(len(LED_BIT_TO_EVDEV), 3)


class LedRelayDeviceTrackingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = RelayGate()
        self.relay = LedRelay("/dev/hidg0", self.gate)

    def test_add_device(self) -> None:
        dev = _FakeDevice()
        self.relay.add_device(dev)
        self.assertIn(dev.path, self.relay._devices)

    def test_remove_device(self) -> None:
        dev = _FakeDevice()
        self.relay.add_device(dev)
        self.relay.remove_device(dev)
        self.assertNotIn(dev.path, self.relay._devices)

    def test_remove_absent_device_no_error(self) -> None:
        dev = _FakeDevice()
        self.relay.remove_device(dev)

    def test_add_device_syncs_nonzero_led_state(self) -> None:
        dev = _FakeDevice()
        self.relay._last_led_byte = 0x02  # Caps Lock on
        self.relay.add_device(dev)
        # Should have written EV_LED for all 3 LEDs + SYN_REPORT
        ev_led_writes = [w for w in dev.writes if w[0] == ecodes.EV_LED]
        self.assertEqual(len(ev_led_writes), 3)
        # Caps Lock should be on
        caps_write = [w for w in ev_led_writes if w[1] == ecodes.LED_CAPSL]
        self.assertEqual(caps_write[0][2], 1)
        # Num Lock should be off
        num_write = [w for w in ev_led_writes if w[1] == ecodes.LED_NUML]
        self.assertEqual(num_write[0][2], 0)

    def test_add_device_skips_sync_when_zero(self) -> None:
        dev = _FakeDevice()
        self.relay._last_led_byte = 0
        self.relay.add_device(dev)
        self.assertEqual(len(dev.writes), 0)


class LedRelayWriteStateTest(unittest.TestCase):
    def test_write_caps_lock_on(self) -> None:
        dev = _FakeDevice()
        LedRelay._write_led_state(dev, 0x02)
        ev_led_writes = [w for w in dev.writes if w[0] == ecodes.EV_LED]
        caps = [w for w in ev_led_writes if w[1] == ecodes.LED_CAPSL]
        self.assertEqual(caps[0][2], 1)

    def test_write_all_leds_on(self) -> None:
        dev = _FakeDevice()
        LedRelay._write_led_state(dev, 0x07)
        ev_led_writes = [w for w in dev.writes if w[0] == ecodes.EV_LED]
        for w in ev_led_writes:
            self.assertEqual(w[2], 1)

    def test_write_all_leds_off(self) -> None:
        dev = _FakeDevice()
        LedRelay._write_led_state(dev, 0x00)
        ev_led_writes = [w for w in dev.writes if w[0] == ecodes.EV_LED]
        for w in ev_led_writes:
            self.assertEqual(w[2], 0)

    def test_write_ends_with_syn_report(self) -> None:
        dev = _FakeDevice()
        LedRelay._write_led_state(dev, 0x02)
        last_write = dev.writes[-1]
        self.assertEqual(last_write, (ecodes.EV_SYN, ecodes.SYN_REPORT, 0))

    def test_write_failure_does_not_raise(self) -> None:
        dev = _FakeDevice()
        dev._fail_write = True
        LedRelay._write_led_state(dev, 0x02)


class LedRelayDrainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = RelayGate()
        self.gate.set_host_configured(True)
        self.relay = LedRelay("/dev/hidg0", self.gate)
        self.dev = _FakeDevice()
        self.relay.add_device(self.dev)

    @patch("os.read")
    def test_drain_forwards_new_state(self, mock_read: Mock) -> None:
        mock_read.side_effect = [bytes([0x02]), BlockingIOError]
        self.relay._fd = 99
        result = self.relay._drain_and_forward()
        self.assertTrue(result)
        ev_led_writes = [w for w in self.dev.writes if w[0] == ecodes.EV_LED]
        self.assertEqual(len(ev_led_writes), 3)
        self.assertEqual(self.relay._last_led_byte, 0x02)

    @patch("os.read")
    def test_drain_skips_unchanged(self, mock_read: Mock) -> None:
        self.relay._last_led_byte = 0x02
        mock_read.side_effect = [bytes([0x02]), BlockingIOError]
        self.relay._fd = 99
        self.dev.writes.clear()
        result = self.relay._drain_and_forward()
        self.assertTrue(result)
        self.assertEqual(len(self.dev.writes), 0)

    @patch("os.read")
    def test_drain_skips_write_when_gate_inactive(self, mock_read: Mock) -> None:
        self.gate.set_host_configured(False)
        mock_read.side_effect = [bytes([0x02]), BlockingIOError]
        self.relay._fd = 99
        result = self.relay._drain_and_forward()
        self.assertTrue(result)
        self.assertEqual(self.relay._last_led_byte, 0x02)
        self.assertEqual(len(self.dev.writes), 0)

    @patch("os.read")
    def test_drain_multiple_reads(self, mock_read: Mock) -> None:
        mock_read.side_effect = [bytes([0x01]), bytes([0x03]), BlockingIOError]
        self.relay._fd = 99
        result = self.relay._drain_and_forward()
        self.assertTrue(result)
        self.assertEqual(self.relay._last_led_byte, 0x03)

    @patch("os.read")
    def test_drain_returns_false_on_enodev(self, mock_read: Mock) -> None:
        mock_read.side_effect = OSError(errno.ENODEV, "No such device")
        self.relay._fd = 99
        result = self.relay._drain_and_forward()
        self.assertFalse(result)


class LedRelayGateChangeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = RelayGate()
        self.relay = LedRelay("/dev/hidg0", self.gate)
        self.dev = _FakeDevice()
        self.relay.add_device(self.dev)
        self.dev.writes.clear()

    def test_gate_activation_resyncs_nonzero_state(self) -> None:
        self.relay._last_led_byte = 0x02
        self.relay._handle_gate_change(True)
        ev_led_writes = [w for w in self.dev.writes if w[0] == ecodes.EV_LED]
        self.assertEqual(len(ev_led_writes), 3)

    def test_gate_activation_skips_zero_state(self) -> None:
        self.relay._last_led_byte = 0
        self.relay._handle_gate_change(True)
        self.assertEqual(len(self.dev.writes), 0)

    def test_gate_deactivation_no_writes(self) -> None:
        self.relay._last_led_byte = 0x02
        self.relay._handle_gate_change(False)
        self.assertEqual(len(self.dev.writes), 0)

    def test_broadcast_to_multiple_devices(self) -> None:
        dev2 = _FakeDevice("/dev/input/event1")
        self.relay.add_device(dev2)
        dev2.writes.clear()
        self.relay._last_led_byte = 0x01
        self.relay._handle_gate_change(True)
        for dev in (self.dev, dev2):
            ev_led_writes = [w for w in dev.writes if w[0] == ecodes.EV_LED]
            self.assertGreater(len(ev_led_writes), 0)
