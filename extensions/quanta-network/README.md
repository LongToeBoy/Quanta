# quanta-network

TCP, UDP, WebSockets, an HTTP listener and MQTT, all on the engine's event loop (no worker
threads per socket). Dependencies: `websockets` (13+), `h11` (0.14+), `paho-mqtt` (2.0+).
Capability: `network`.

Handle types (live resources, never serialized): `quanta.network.tcp_connection`,
`tcp_server`, `udp_socket`, `websocket`, `websocket_server`, `http_request`, `http_server`,
`mqtt_client`.

## Nodes

| Node | Identifier | Notes |
|---|---|---|
| TCP Connect | `quanta.network.tcp_connect` | host, port, timeout, optional TLS (verify, CA file, client certificate) |
| TCP Listen | `quanta.network.tcp_listen` | streaming; outputs the server, then each client's `connection` and fires `accepted`; `max_clients`; TLS with certificate and key |
| TCP Receive Stream | `quanta.network.tcp_receive` | streaming; one reader per connection it is given; outputs `data`, `text` and the `connection` it came from |
| TCP Read | `quanta.network.tcp_read` | one message with a timeout (request/response style) |
| TCP Send | `quanta.network.tcp_send` | bytes, text, byte list or JSON; adds the delimiter or length prefix of its framing |
| TCP Close | `quanta.network.tcp_close` | a connection or a server |
| UDP Open | `quanta.network.udp_open` | bind host and port (0 = any), default destination, broadcast, bounded receive queue |
| UDP Send | `quanta.network.udp_send` | to host:port or the default destination; max 65507 bytes |
| UDP Receive Stream | `quanta.network.udp_receive` | streaming; data, text, sender |
| UDP Close | `quanta.network.udp_close` | |
| WebSocket Connect | `quanta.network.websocket_connect` | ws:// or wss://; headers, bearer `token` (secret), subprotocols, keepalive, max message size |
| WebSocket Listen | `quanta.network.websocket_listen` | streaming; per client `connection`, `path`; optional required bearer `token`; `max_clients` |
| WebSocket Receive Stream | `quanta.network.websocket_receive` | streaming; text or binary messages, optional JSON parsing, and the `connection` |
| WebSocket Send | `quanta.network.websocket_send` | bytes as binary, everything else as text (dict and list as JSON); `mode` forces one |
| WebSocket Close | `quanta.network.websocket_close` | close code and reason; or a server |
| HTTP Listener | `quanta.network.http_listener` | streaming; per request method, path, query, headers, body, text, json, client and a `request` handle |
| HTTP Response | `quanta.network.http_response` | answers the `request` it receives: status, headers, body (JSON for dict and list) |
| MQTT Connect | `quanta.network.mqtt_connect` | host, port, client id, username, `password` (secret), keepalive, MQTT 3.1.1 or 5, TCP or WebSocket transport, TLS |
| MQTT Publish | `quanta.network.mqtt_publish` | topic, payload, QoS 0/1/2 (waits for the acknowledgement), retain |
| MQTT Receive Stream | `quanta.network.mqtt_receive` | streaming; subscribes to its `topic` filter (`+`, `#`) and emits topic, payload, text, json |
| MQTT Disconnect | `quanta.network.mqtt_disconnect` | |

There is no separate Subscribe or Accept node: each MQTT Receive Stream subscribes to its own
filter, and the Listen nodes emit accepted connections themselves.

## Framing (TCP)

TCP is a byte stream; `framing` decides what one message is, on Receive, Read and Send alike:

* `chunks`: whatever arrived (Send adds nothing).
* `delimiter`: split on `delimiter` (escapes such as `\n`, `\r\n`, `\x00`); Send appends it.
  A partial last line is emitted when the peer closes.
* `frames`: fixed `frame_size` bytes.
* `length_prefixed`: a 1, 2 or 4-byte big or little-endian length before each message; Send
  prepends it. A length above `max_message` fails the node.

WebSocket and UDP messages are framed by the protocol.

## Ownership and concurrency

* The node that opens a handle owns it; it closes when the run ends. Connections accepted by a
  Listen node are owned by that node and also close with their server.
* One Receive Stream node serves any number of connections: each connection it is given gets
  its own background reader. Because every message is output together with its `connection`,
  a Send node wired to both `connection` and `data` of a Receive replies to the right client.
* A connection can have one reader at a time (a Receive Stream or a Read); a second fails with
  "already being read".
* HTTP: every request has its own `request` handle. HTTP Response answers exactly that request,
  so concurrent requests answered out of order never mix. Set the processing nodes between
  them to `timing.busy = parallel` when answers may take time and should not queue.
* Sends on one connection are serialized; a peer that stops reading makes Send time out
  (`timeout`) instead of growing memory.
* Receive queues are bounded (UDP and MQTT `queue_size`): when the workflow is slower than the
  input, the oldest messages are dropped and counted.

## Timeouts and failures

Connect, read and send have timeouts. A lost connection closes its handle with the reason and
fires `closed` on the Receive Stream; a later Send fails through the ordinary error path. An
unanswered HTTP request gets `504` after the listener's `timeout`; a request arriving while
`max_pending` requests wait gets `503`; bodies over `max_body` get `413`.

## Security

* Every listener binds to `127.0.0.1` by default, reachable only from this computer. Another
  `host` (for instance `0.0.0.0`) must be set explicitly on the node; it is logged and counted
  as `exposed_listeners`.
* The HTTP Listener is its own server on its own port. It never serves or proxies the QUANTA
  API, and it only answers what the workflow answers.
* Authentication: the HTTP and WebSocket listeners accept an optional bearer `token` (a secret
  parameter, compared in constant time). Without TLS the token travels in clear text; on a
  network use TLS (`tls`, `certificate`, `private_key`).
* Client TLS verifies certificates and host names by default; `verify = false` is for test
  setups only.
* Received data is untrusted input. Nothing here executes it.

## Tested and untested

Automated tests run over loopback: TCP echo with each framing and two clients, TCP Connect,
Send and Read, UDP round trip, WebSocket server with token and client nodes, two concurrent HTTP
requests answered out of order, HTTP 401/405/413/504, MQTT with a fake paho client, localhost
defaults and cleanup when the run ends. Not tested automatically: TLS handshakes, a real MQTT
broker, MQTT over WebSockets, IPv6, and non-loopback interfaces.
