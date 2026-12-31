# quanta-serial

Serial ports through a persistent connection. Dependency: `pyserial` (3.5 or later).
Capability: `hardware`.

Data type: `quanta.serial.connection` (a live resource handle).

## Nodes (Hardware/Serial)

| Node | Identifier | Notes |
|---|---|---|
| List Serial Ports | `quanta.serial.list_ports` | device, description, hwid, vid, pid, serial_number, manufacturer, product, location; optionally the simulated devices |
| Serial Open | `quanta.serial.open` | port (COM3, /dev/ttyUSB0, a pyserial URL such as `loop://` or `socket://host:port`, or `sim://...`); baudrate, bytesize, parity, stopbits, xonxoff, rtscts, dsrdtr, read and write timeouts |
| Serial Configure | `quanta.serial.configure` | change settings on the open port (`settings` dict); set DTR and RTS |
| Serial Read | `quanta.serial.read` | `size` bytes within a timeout; `timed_out` when short |
| Serial Read Line | `quanta.serial.read_line` | up to a `delimiter` (escapes `\n`, `\r\n`, `\x00`) |
| Serial Receive Stream | `quanta.serial.receive` | streaming: chunks, delimiter-separated messages, or fixed frames with an optional hex sync `header` |
| Serial Write | `quanta.serial.write` | bytes, string or list of byte values; optional `line_ending`; `flush` |
| Serial Flush | `quanta.serial.flush` | wait for output, or discard input/output buffers |
| Serial Status | `quanta.serial.status` | open, close reason, in_waiting, settings, modem lines, byte counters |
| Serial Close | `quanta.serial.close` | close now |

## Behaviour

* One Serial Open keeps the port open for the whole run; reads and writes reuse it. The port
  is closed when the run stops.
* Operations hold the connection's lock, so they never interleave mid-read. Two readers on one
  port compete for the bytes; normally use either Receive Stream or Read nodes on a port.
* A device error (unplugged adapter, broken socket) closes the handle with the reason
  `device error: ...` and fails the node through the ordinary error path. Re-run Serial Open to
  reconnect.

## Simulated devices

`sim://echo` echoes writes. `sim://telemetry?interval=0.05&frequency=0.5` sends 14-byte frames
`AA 55` + `<Iff` (sequence, seconds since open, sine value); decode with Binary Unpack, format
`<Iff`, offset 2. `sim://lines?interval=0.05` sends `seq,time,value\n` text. These are used by
the automated tests and the hardware-telemetry example.

## Tested and untested

Automated tests use only the simulated devices. Physical adapters, flow-control lines and
platform-specific port names are untested here. On Linux, your user needs access to the port
(usually the `dialout` or `uucp` group). On Windows, ports above COM9 work by name.
