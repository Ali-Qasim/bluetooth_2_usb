from __future__ import annotations

import asyncio
import errno
import os

from ..evdev import ecodes
from ..evdev.types import InputDevice
from ..logging import get_logger
from .gate import RelayGate

logger = get_logger(__name__)

LED_BIT_TO_EVDEV = {
    0x01: ecodes.LED_NUML,
    0x02: ecodes.LED_CAPSL,
    0x04: ecodes.LED_SCROLLL,
}

REOPEN_DELAY_SEC = 1.0


class LedRelay:
    """Forward host keyboard LED state to Bluetooth input devices.

    Reads 1-byte LED output reports from the USB HID keyboard gadget and
    writes corresponding ``EV_LED`` events to every registered Bluetooth
    input device.  A single instance covers all connected keyboards;
    the supervisor registers and unregisters devices as they appear.
    """

    def __init__(self, gadget_path: str, relay_gate: RelayGate) -> None:
        self._gadget_path = gadget_path
        self._relay_gate = relay_gate
        self._fd: int | None = None
        self._devices: dict[str, InputDevice] = {}
        self._last_led_byte: int = 0
        self._reopen = asyncio.Event()

    def add_device(self, device: InputDevice) -> None:
        self._devices[device.path] = device
        logger.debug("LED relay: added %s (total %s)", device.path, len(self._devices))
        if self._last_led_byte != 0:
            self._write_led_state(device, self._last_led_byte)

    def remove_device(self, device: InputDevice) -> None:
        self._devices.pop(device.path, None)
        logger.debug("LED relay: removed %s (total %s)", device.path, len(self._devices))

    async def run(self) -> None:
        self._relay_gate.add_listener(self._handle_gate_change)
        try:
            while True:
                try:
                    await self._open_and_read()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("LED relay read loop failed")
                logger.debug("LED relay: waiting before reopening %s", self._gadget_path)
                self._reopen.clear()
                try:
                    await asyncio.wait_for(self._reopen.wait(), timeout=REOPEN_DELAY_SEC)
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("LED relay failed")
        finally:
            self._relay_gate.remove_listener(self._handle_gate_change)
            logger.debug("LED relay stopped")

    async def _open_and_read(self) -> None:
        try:
            self._fd = os.open(self._gadget_path, os.O_RDWR | os.O_NONBLOCK)
        except OSError as exc:
            logger.warning("Cannot open %s for LED forwarding: %s", self._gadget_path, exc)
            return

        logger.info("LED relay started on %s", self._gadget_path)
        try:
            loop = asyncio.get_running_loop()
            readable = asyncio.Event()
            loop.add_reader(self._fd, readable.set)
            try:
                while True:
                    await readable.wait()
                    readable.clear()
                    if not self._drain_and_forward():
                        return
            finally:
                loop.remove_reader(self._fd)
        finally:
            os.close(self._fd)
            self._fd = None

    def _handle_gate_change(self, active: bool) -> None:
        if active:
            self._reopen.set()
            if self._last_led_byte != 0:
                for device in list(self._devices.values()):
                    self._write_led_state(device, self._last_led_byte)

    def _drain_and_forward(self) -> bool:
        """Drain available bytes. Returns False if fd should be reopened."""
        while True:
            try:
                data = os.read(self._fd, 1)
            except BlockingIOError:
                return True
            except OSError as exc:
                if exc.errno in (errno.ENODEV, errno.EBADF):
                    logger.debug("LED relay: gadget read failed (%s), reopening", exc)
                    return False
                raise
            if not data:
                return True

            led_byte = data[0]
            if led_byte == self._last_led_byte:
                continue
            logger.debug("LED relay: 0x%02x -> 0x%02x", self._last_led_byte, led_byte)
            self._last_led_byte = led_byte

            if not self._relay_gate.active:
                continue
            for device in list(self._devices.values()):
                self._write_led_state(device, led_byte)

    @staticmethod
    def _write_led_state(device: InputDevice, led_byte: int) -> None:
        try:
            for bit, evdev_code in LED_BIT_TO_EVDEV.items():
                device.write(ecodes.EV_LED, evdev_code, 1 if (led_byte & bit) else 0)
            device.write(ecodes.EV_SYN, ecodes.SYN_REPORT, 0)
        except OSError:
            logger.debug("LED relay: failed writing to %s", device.path)
