# quanta-usb

Raw USB and HID devices. Capability: `hardware`. Both backends are optional; the extension loads
without them and its nodes explain what is missing.

| Backend | Python package | Native requirement |
|---|---|---|
| USB | `pyusb` | a libusb-1.0 library: install the `libusb-package` Python package (used automatically) or the system libusb |
| HID | `hidapi` | none beyond the operating system's HID driver |

Data types: `quanta.usb.device` and `quanta.usb.hid_device` (live resource handles).

## Nodes

USB (Hardware/USB): USB Discover (`quanta.usb.discover`), USB Device Information
(`quanta.usb.info`: configurations, interfaces, endpoints), USB Open (`quanta.usb.open`), USB Read
(`quanta.usb.read`), USB Write (`quanta.usb.write`), USB Control Transfer (`quanta.usb.control`),
USB Close (`quanta.usb.close`).

HID (Hardware/HID): HID Discover (`quanta.usb.hid_discover`), HID Open (`quanta.usb.hid_open`),
HID Read (`quanta.usb.hid_read`), HID Write (`quanta.usb.hid_write`), HID Feature Report
(`quanta.usb.hid_feature_report`, get or send), HID Close (`quanta.usb.hid_close`).

## Identification and selection

Devices are matched by `vid` and `pid` (hexadecimal, `0x2341` or `2341`), `serial_number`, and
for USB `bus` and `address`; `index` picks among several matches. HID devices can also be opened
by `path` from HID Discover and filtered by `usage_page` and `usage`. USB Open selects a
`configuration`, claims an `interface` and an `alternate_setting`. Read and Write take an
explicit `endpoint` (e.g. 129 for 0x81) or 0 for the interface's first bulk or interrupt
endpoint in that direction.

## Operating system requirements

* **Windows.** Raw USB needs a libusb-compatible driver (WinUSB) on the device. Many devices
  ship one; otherwise a tool such as Zadig can install it. QUANTA never installs or replaces
  drivers: replacing a driver can make a device stop working with its own software. HID needs
  nothing extra, but Windows does not let applications read keyboards and mice.
* **Linux.** Access to `/dev/bus/usb` and `/dev/hidraw*` needs a udev rule for your device
  (for example `SUBSYSTEM=="usb", ATTRS{idVendor}=="2341", MODE="0660", GROUP="plugdev"`).
  When a kernel driver holds the interface, USB Open can detach it (`detach_kernel_driver`)
  and reattaches it at close.
* **macOS.** Raw USB to a device claimed by a system driver is usually impossible; HID works.

## Behaviour

Transfers block in worker threads with a timeout (`timeout` per node, or the device default,
at least 1 ms because libusb treats 0 as forever). A timeout gives `timed_out` (reads) or an
error (writes, control). An invalid argument (a wrong endpoint) fails the node and keeps the
device open; any other I/O error closes the handle with `device error: ...` and fails the
node. If opening fails half way, the interface is released and a detached driver reattached. When the run stops, claimed interfaces
are released, detached kernel drivers reattached, and devices freed.

## Tested and untested

Automated tests use simulated pyusb and hidapi backends. Real devices, drivers and
permissions are untested here.
