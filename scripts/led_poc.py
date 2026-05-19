#!/usr/bin/env python3
"""Standalone PoC: forward host LED state from /dev/hidg0 to a BT keyboard.

Usage (on a Raspberry Pi with bluetooth_2_usb gadget configured):

    sudo /opt/bluetooth_2_usb/venv/bin/python3 scripts/led_poc.py /dev/input/event2

Press Caps Lock on the host — the BT keyboard's Caps Lock LED should toggle.
Press Ctrl-C to stop.
"""

import os
import select
import sys

from evdev import InputDevice, ecodes

LED_BIT_TO_EVDEV = {
    0x01: ecodes.LED_NUML,
    0x02: ecodes.LED_CAPSL,
    0x04: ecodes.LED_SCROLLL,
}

GADGET_PATH = "/dev/hidg0"


def main() -> None:
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} /dev/input/eventN", file=sys.stderr)
        sys.exit(1)

    device_path = sys.argv[1]
    dev = InputDevice(device_path)
    print(f"Target BT keyboard: {dev.name} ({dev.path})")

    fd = os.open(GADGET_PATH, os.O_RDWR | os.O_NONBLOCK)
    poll = select.poll()
    poll.register(fd, select.POLLIN)

    last = 0
    print(f"Reading LED reports from {GADGET_PATH} ...")
    try:
        while True:
            for _, _ in poll.poll(1000):
                data = os.read(fd, 1)
                if not data:
                    continue
                led_byte = data[0]
                if led_byte == last:
                    continue
                print(f"LED byte: 0x{led_byte:02x} (was 0x{last:02x})")
                last = led_byte
                for bit, evdev_code in LED_BIT_TO_EVDEV.items():
                    dev.write(ecodes.EV_LED, evdev_code, 1 if (led_byte & bit) else 0)
                dev.write(ecodes.EV_SYN, ecodes.SYN_REPORT, 0)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        os.close(fd)
        dev.close()


if __name__ == "__main__":
    main()
