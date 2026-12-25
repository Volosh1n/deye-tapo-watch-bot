"""The home network the tests run the bot in: the Deye logger, the Tapo plugs and Telegram.

The bot's code and the libraries it uses (pysolarmanv5, python-kasa, urllib) run for real; only the network
is replaced, at its last step:
- a TCP connection (socket.create_connection, the event loop's create_connection) gets one end of a socket
  pair, and a device of this network serves the other end in a thread;
- python-kasa's UDP discovery packets reach the plugs, and their answers come back, through a stand-in for
  the event loop's datagram endpoint; the same stand-in, "connected" to an address outside the network, gives
  the bot the Pi's own address (`Home.own_ip`);
- a plug's encrypted channel: python-kasa's KLAP transport is replaced by one that hands each request to the
  plug as JSON, so the encryption itself is not exercised;
- TLS to Telegram: the HTTPS request goes over the socket pair as plain HTTP.
Waits that only pace things in real time are cut: python-kasa's pauses between discovery packets and the
half-second wake-up of the pysolarmanv5 reader thread.
"""
import asyncio
import base64
import copy
import errno
import functools
import http.server
import ipaddress
import json
import selectors
import socket
import ssl
import struct
import threading
import time
import types
import urllib.parse
import urllib.request

import kasa.device_factory
import kasa.discover
import pysolarmanv5.pysolarmanv5
from kasa import AuthenticationError, Credentials, Discover
from kasa.exceptions import SmartErrorCode, _ConnectionError
from kasa.transports.basetransport import BaseTransport
from pysolarmanv5 import PySolarmanV5
from umodbus.client.serial.redundancy_check import get_crc

import deye_tapo_watch_bot as b

# The settings the tests run with; conftest puts them into the environment and into the test's .env.
ENV = {
    "DEYE_LOGGER_SN": "1234567890",  # made up
    "TAPO_USERNAME": "user@example.com",
    "TAPO_PASSWORD": "secret",
    "TELEGRAM_BOT_TOKEN": "123:test-token",
    "TELEGRAM_CHAT_IDS": "111,222",
}
ACCOUNT = Credentials(ENV["TAPO_USERNAME"], ENV["TAPO_PASSWORD"])
# The plugs the tests run with; conftest puts them into the test's config.toml. The boiler leaves its word forms
# to the defaults (its name, is_on of the texts), the dryer gives its own.
CONFIG = """\
[[plugs]]
key = "boiler"
tapo_name = "Water heater"
name = "the water heater"

[[plugs]]
key = "dryer"
tapo_name = "Laundry dryer"
name = "the laundry dryer"
name_to_turn_off = "the dryer"
is_on = "is running"
"""
BOILER, DRYER = b.parse_config(CONFIG)[0]
# Where the Pi and the devices are in the fake home; .env has no IPs, the bot finds the devices itself.
PI_IP, LOGGER_IP, BOILER_IP, DRYER_IP = "192.168.0.2", "192.168.0.103", "192.168.0.101", "192.168.0.110"
TELEGRAM = "api.telegram.org"
BROADCAST = "255.255.255.255"
HANG_UP = object()


class Connection:
    """A TCP connection the bot opened: what it sent and whether it closed it."""

    def __init__(self, host, port, timeout):
        self.host, self.port, self.timeout = host, port, timeout
        self.received, self.closed_by_bot, self.thread = bytearray(), False, None

    def wait_closed(self):
        self.thread.join(5)
        assert not self.thread.is_alive(), f"the bot left its connection to {self.host}:{self.port} open"
        return self


class BotEnd(socket.socket):
    """The bot's end of a socket pair. A socket pair isn't TCP, so TCP options (http.client sets TCP_NODELAY)
    are taken and ignored."""

    def setsockopt(self, level, option, *value):
        if level != socket.IPPROTO_TCP:
            super().setsockopt(level, option, *value)


def serve(sock, connection, answer):
    """Serve one connection: answer(connection) returns what to send back for what has come so far,
    or HANG_UP to close the connection from the device's side."""
    with sock:
        while True:
            try:
                chunk = sock.recv(4096)
            except OSError:
                chunk = b""
            if not chunk:
                connection.closed_by_bot = True
                return
            connection.received += chunk
            reply = answer(connection)
            if reply is HANG_UP:
                return
            if reply:
                sock.sendall(reply)


# --- Deye ---------------------------------------------------------------------------------------

def v5_frames(data):
    """Split bytes into Solarman V5 frames; an incomplete tail is left out."""
    frames, start = [], 0
    while len(data) - start >= 3:
        size = 13 + int.from_bytes(data[start + 1:start + 3], "little")
        if len(data) - start < size:
            break
        frames.append(bytes(data[start:start + size]))
        start += size
    return frames


def holding_registers_response(values):
    body = bytes([1, b.MODBUS_READ_HOLDING_REGISTERS, 2 * len(values)]) + b"".join(v.to_bytes(2, "big") for v in values)
    return body + get_crc(body)


# pysolarmanv5 3.0.6 sends a request and only then starts waiting for the answer; an answer that comes in between
# is thrown away, and the read waits out its 10 s. The real logger's answer takes a Wi-Fi round trip; an instant
# one here could slip in between on a busy machine.
LOGGER_LATENCY = 0.002


class DeyeLogger:
    """The Wi-Fi logger of the station: answers Solarman V5 frames carrying Modbus requests.

    registers: address -> value; modbus_error: an exception code to answer every request with instead.
    """

    tcp_ports = {b.LOGGER_PORT}

    def __init__(self, voltage=230.0, grid_status=1, soc=97):
        self.registers, self.modbus_error, self.connections = {}, None, []
        self.show(voltage, grid_status, soc)

    def show(self, voltage, grid_status, soc):
        self.registers.update({b.REG_GRID_VOLTAGE: round(voltage * 10), b.REG_GRID_STATUS: grid_status,
                               b.REG_BATTERY_SOC: soc})

    def serve(self, sock, connection):
        self.connections.append(connection)
        answered = 0

        def answer(connection):
            nonlocal answered
            frames = v5_frames(connection.received)[answered:]
            answered += len(frames)
            if frames:
                time.sleep(LOGGER_LATENCY)
            return b"".join(self.answer(frame) for frame in frames)

        serve(sock, connection, answer)

    def answer(self, frame):
        request = frame[26:-2]
        if request[1] == b.MODBUS_READ_HOLDING_REGISTERS and self.modbus_error is None:
            start, quantity = struct.unpack(">HH", request[2:6])
            modbus = holding_registers_response([self.registers.get(a, 0) for a in range(start, start + quantity)])
        else:  # a refused request never comes while the guard works; "illegal function" makes a broken guard fail fast
            body = bytes([request[0], request[1] | 0x80, self.modbus_error or 0x01])
            modbus = body + get_crc(body)
        payload = bytes([0x02, 0x01]) + bytes(12) + modbus
        response = bytearray(b"\xa5" + struct.pack("<H", len(payload)) + struct.pack("<H", 0x1510) + frame[5:11]
                             + payload + b"\x00\x15")
        response[-2] = PySolarmanV5._calculate_v5_frame_checksum(response)
        return bytes(response)

    def requests(self):
        """Wait for the bot to close its connections; return the Modbus requests in all it sent."""
        requests = []
        for connection in self.connections:
            connection.wait_closed()
            frames = v5_frames(connection.received)
            assert b"".join(frames) == bytes(connection.received), "the bot sent the logger bytes that are not a V5 frame"
            for frame in frames:
                assert (frame[0], frame[-1]) == (0xA5, 0x15)
                assert frame[3:5] == struct.pack("<H", 0x4510)  # a request to the logger
                assert frame[7:11] == struct.pack("<I", int(ENV["DEYE_LOGGER_SN"]))  # addressed to our logger
                requests.append(frame[26:-2])
        return requests


class OpenPort:
    """A host with the port open that isn't our logger: it hangs up on whatever comes."""

    def __init__(self, port=b.LOGGER_PORT):
        self.tcp_ports = {port}

    def serve(self, sock, connection):
        def answer(connection):
            time.sleep(0.05)  # hang up once pysolarmanv5 waits for the answer, or it would wait out its 10 s
            return HANG_UP

        serve(sock, connection, answer)


class Silent:
    """A host that never completes a connection, as if it dropped the packets."""

    tcp_ports = {b.LOGGER_PORT}


# --- Tapo plugs ---------------------------------------------------------------------------------

# What both real plugs (P100, hw 2.0, fw 1.4.6) report and what python-kasa sent them, recorded from them.
P100_COMPONENTS = [
    ("device", 2), ("firmware", 2), ("quick_setup", 3), ("time", 1), ("wireless", 1), ("schedule", 2),
    ("countdown", 2), ("antitheft", 1), ("account", 1), ("synchronize", 1), ("sunrise_sunset", 1), ("led", 1),
    ("cloud_connect", 1), ("iot_cloud", 1), ("device_local_time", 1), ("default_states", 1), ("auto_off", 2),
    ("localSmart", 1), ("tpap", 1),
]
P100_READS = ["component_nego", "get_device_info", "get_connect_cloud_state",
              "get_device_time", "get_auto_off_config", "get_auto_update_info", "get_led_info"]

# The real plugs' answer to discovery on port 20002, recorded; identifiers made up.
P100_DISCOVERY = {
    "device_id": "80220123456789ABCDEF0123456789ABCDEF0123", "owner": "0123456789ABCDEF0123456789ABCDEF",
    "device_type": "SMART.TAPOPLUG", "device_model": "P100(EU)", "mac": "00-00-5E-00-53-01",
    "is_support_iot_cloud": True, "tpap_preferred": False, "obd_src": "tplink", "protocol_version": 1,
    "factory_default": False, "mgt_encrypt_schm": {"is_support_https": False, "http_port": 80, "encrypt_type": "KLAP",
                                                    "lv": 2},
}


def p100_answers(alias, is_on, components):
    """Answers shaped like the real plugs' ones; the values are made up."""
    return {
        "component_nego": {"component_list": [{"id": c, "ver_code": v} for c, v in components]},
        "get_device_info": {
            "device_id": "80220123456789ABCDEF0123456789ABCDEF0123", "fw_ver": "1.4.6 Build 260617 Rel.064743",
            "hw_ver": "2.0", "type": "SMART.TAPOPLUG", "model": "P100", "mac": "00-00-5E-00-53-01",
            "hw_id": "0123456789ABCDEF0123456789ABCDEF", "fw_id": "0123456789ABCDEF0123456789ABCDEF",
            "oem_id": "0123456789ABCDEF0123456789ABCDEF", "ip": "192.168.0.101", "time_diff": 120,
            "ssid": base64.b64encode(b"home").decode(), "rssi": -50, "signal_level": 3, "auto_off_status": "off",
            "auto_off_remain_time": 0, "longitude": 0, "latitude": 0, "lang": "uk_UA", "avatar": "plug",
            "region": "Europe/Kiev", "specs": "EU", "nickname": base64.b64encode(alias.encode()).decode(),
            "has_set_location_info": False, "device_on": is_on, "on_time": 0, "default_states": {"type": "last_states"},
        },
        "get_connect_cloud_state": {"status": 0},
        "get_device_time": {"time_diff": 120, "timestamp": 1_800_000_000, "region": "Europe/Kiev"},
        "get_auto_off_config": {"enable": False, "delay_min": 120},
        "get_auto_update_info": {"enable": False, "time": 180, "random_range": 120},
        "get_led_info": {"night_mode": {"night_mode_type": "sunrise_sunset", "start_time": 1200, "end_time": 420},
                         "led_status": True, "led_rule": "always"},
    }


class TapoPlug:
    """A P100: answers discovery like the real ones, and the requests on its channel like a P100.

    account: the Tapo account it is bound to; channels: python-kasa's channels to it, one per device object;
    changes: what each set_device_info asked of it; stuck: it takes a command and stays as it was; refuses: it
    answers a command with an error.
    """

    tcp_ports = set()  # its channel stands in for python-kasa's transport, see PlugChannel

    def __init__(self, alias, is_on=False, account=ACCOUNT, components=P100_COMPONENTS):
        self.alias, self.is_on, self.account, self.components = alias, is_on, account, components
        self.channels, self.changes, self.stuck, self.refuses = [], [], False, False

    @property
    def requests(self):
        return [method for channel in self.channels for method in channel.requests]

    def discovery_answer(self, ip, port):
        if port != Discover.DISCOVERY_PORT_2:  # P100s answer only the newer discovery
            return None
        payload = json.dumps({"result": {**P100_DISCOVERY, "ip": ip}, "error_code": 0}).encode()
        return struct.pack(">BBHHBBII", 2, 0, 1, len(payload), 0x11, 0, 0, 0) + payload

    def answer(self, method, params=None):
        if method == "set_device_info" and not self.refuses:
            self.changes.append(params)
            if not self.stuck:
                self.is_on = params.get("device_on", self.is_on)
            return {"method": method, "error_code": 0}
        answers = p100_answers(self.alias, self.is_on, self.components)
        if method in answers:
            return {"method": method, "error_code": 0, "result": copy.deepcopy(answers[method])}
        return {"method": method, "error_code": SmartErrorCode.UNKNOWN_METHOD_ERROR.value}


class PlugChannel(BaseTransport):
    """Stands in for python-kasa's KLAP transport: records each request and hands it to the plug as JSON."""

    default_port = 80
    credentials_hash = None

    def __init__(self, *, config, home):
        super().__init__(config=config)
        self.home, self.host, self.requests, self.closed = home, config.host, [], False
        plug = home.hosts.get(config.host)
        if isinstance(plug, TapoPlug):
            plug.channels.append(self)

    @property
    def credentials(self):
        return self._credentials

    async def send(self, request):
        plug = self.home.hosts.get(self.host)
        if not isinstance(plug, TapoPlug):
            raise _ConnectionError(f"Unable to connect to the device: {self.host}")
        if self._credentials != plug.account:  # how a KLAP handshake with another account ends
            raise AuthenticationError(f"Server response doesn't match our challenge on ip {self.host}")
        request = json.loads(request)
        if request["method"] == "multipleRequest":
            asked = request["params"]["requests"]
            self.requests += [r["method"] for r in asked]
            return {"error_code": 0, "result": {"responses": [plug.answer(r["method"], r.get("params")) for r in asked]}}
        self.requests.append(request["method"])
        answer = plug.answer(request["method"], request.get("params"))
        return {"error_code": answer["error_code"], "result": answer.get("result")}

    async def close(self):
        self.closed = True

    async def reset(self):
        pass


class Datagrams(asyncio.DatagramTransport):
    """Stands in for the UDP socket python-kasa discovers plugs with."""

    def __init__(self, home, loop, protocol, sockname=None):
        super().__init__()
        self.home, self.loop, self.protocol, self.target, self.sockname = home, loop, protocol, None, sockname

    def sendto(self, data, addr):
        host, port = addr
        self.home.datagrams.append((bytes(data), addr))
        if self.target is None:
            self.target = host
            self.home.discoveries.append(host)
        for ip in list(self.home.hosts) if host == BROADCAST else [host]:
            answer = getattr(self.home.hosts.get(ip), "discovery_answer", None)
            reply = answer(ip, port) if answer else None
            if reply is not None:
                self.loop.call_soon(self.protocol.datagram_received, reply, (ip, port))

    def get_extra_info(self, name, default=None):
        if name == "socket":
            return types.SimpleNamespace(setsockopt=lambda *args: None)
        return self.sockname if name == "sockname" and self.sockname else default

    def close(self):
        pass


# --- Telegram -----------------------------------------------------------------------------------

class Telegram:
    """api.telegram.org: answers sendMessage like the Bot API.

    requests: every sendMessage (url, chat_id, text, silent, timeout); failing: chats it answers "chat not found".
    """

    tcp_ports = {443}

    def __init__(self):
        self.requests, self.failing = [], set()

    def delivered(self, chat_id):
        return [r.text for r in self.requests if r.chat_id == chat_id and chat_id not in r.failed]

    def serve(self, sock, connection):
        telegram = self

        class BotApi(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                fields = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                chat_id, text = fields["chat_id"][0], fields["text"][0]
                failed = {chat_id} & telegram.failing
                telegram.requests.append(types.SimpleNamespace(
                    url=f"https://{self.headers['Host']}{self.path}", chat_id=chat_id, text=text,
                    silent=fields.get("disable_notification") == ["true"], timeout=connection.timeout, failed=failed))
                if failed:
                    status, answer = 400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
                else:
                    status, answer = 200, {"ok": True, "result": {"message_id": len(telegram.requests), "text": text}}
                body = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        with sock:
            BotApi(sock, ("192.168.0.2", 50000), None)
        connection.closed_by_bot = True


class NoTLS:
    """Stands in for the TLS context: the bot's HTTPS request goes over the socket pair as plain HTTP."""

    post_handshake_auth = None
    check_hostname = True
    verify_mode = ssl.CERT_REQUIRED  # Python 3.11 checks it: verifying hosts needs a verifying context

    def __init__(self, home):
        self.home = home

    def set_alpn_protocols(self, protocols):
        pass

    def wrap_socket(self, sock, server_hostname=None):
        self.home.tls_server_names.append(server_hostname)
        return sock


# --- the network --------------------------------------------------------------------------------

class QuickPollSelector(selectors.PollSelector):
    """The pysolarmanv5 reader thread wakes every 0.5 s to see if it should stop; here every 5 ms."""

    def select(self, timeout=None):
        return super().select(0.005 if timeout is None else min(timeout, 0.005))


async def no_pause(delay, result=None):
    return await asyncio.sleep(0, result)


class Home:
    """hosts: IP or name -> device. Records every TCP connection tried and made and every UDP packet sent."""

    def __init__(self):
        self.hosts = {}
        self.attempts = []  # (host, port) of every TCP connection the bot tried with socket.create_connection
        self.loop_attempts = []  # (host, port) of every TCP connection tried on an event loop: the port scan
        self.connections = []  # Connection of every TCP connection made
        self.datagrams = []  # (data, (host, port)) of every UDP packet
        self.discoveries = []  # the target of each discovery: a plug's IP or the broadcast address
        self.tls_server_names = []
        self.own_ip = PI_IP  # the Pi's address; None: the Pi has no network
        self.route_probes = []  # where the bot "connected" a UDP socket to learn the Pi's address
        self.connect_delay = 0  # seconds a connection takes to be refused or accepted on the event loop
        self.connecting = self.most_connecting = 0
        self.telegram = self.add(TELEGRAM, Telegram())

    def add(self, host, device):
        self.hosts[host] = device
        return device

    def furnish(self):
        """The home: the logger and both plugs at their usual IPs."""
        self.logger = self.add(LOGGER_IP, DeyeLogger())
        self.boiler = self.add(BOILER_IP, TapoPlug(BOILER.tapo_name))
        self.dryer = self.add(DRYER_IP, TapoPlug(DRYER.tapo_name))
        return self

    def reach(self, host, port):
        """The device that takes a connection to host:port, or the error a real network gives."""
        device = self.hosts.get(host)
        if device is None:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known") from None
            raise OSError(errno.EHOSTUNREACH, "No route to host")
        if isinstance(device, Silent):
            raise TimeoutError("timed out")
        if port not in device.tcp_ports:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
        return device

    def open(self, device, host, port, timeout):
        pair_end, device_end = socket.socketpair()
        bot_end = BotEnd(pair_end.family, pair_end.type, fileno=pair_end.detach())
        if isinstance(timeout, (int, float)):
            bot_end.settimeout(timeout)
        connection = Connection(host, port, timeout)
        connection.thread = threading.Thread(target=device.serve, args=(device_end, connection), daemon=True)
        self.connections.append(connection)
        connection.thread.start()
        return bot_end

    def connect(self, address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *, all_errors=False):
        """socket.create_connection on this network."""
        host, port = address
        self.attempts.append((host, port))
        return self.open(self.reach(host, port), host, port, timeout)

    async def connect_on_loop(self, host, port):
        self.loop_attempts.append((host, port))
        self.connecting += 1
        self.most_connecting = max(self.most_connecting, self.connecting)
        try:
            if self.connect_delay:
                await asyncio.sleep(self.connect_delay)
            if isinstance(self.hosts.get(host), Silent):
                await asyncio.Event().wait()  # until the caller gives up
            return self.open(self.reach(host, port), host, port, None)
        finally:
            self.connecting -= 1

    def connections_to(self, port):
        return [c for c in self.connections if c.port == port]

    def install(self, monkeypatch):
        home = self
        loop_class = asyncio.base_events.BaseEventLoop
        create_connection = loop_class.create_connection

        async def create_connection_here(loop, protocol_factory, host=None, port=None, **kwargs):
            if host is None:  # given a socket already
                return await create_connection(loop, protocol_factory, **kwargs)
            sock = await home.connect_on_loop(host, port)
            return await create_connection(loop, protocol_factory, sock=sock)

        async def create_datagram_endpoint(loop, protocol_factory, remote_addr=None, **kwargs):
            if remote_addr is not None:  # the bot asking for the Pi's own address
                home.route_probes.append(remote_addr)
                if home.own_ip is None:
                    raise OSError(errno.ENETUNREACH, "Network is unreachable")
            protocol = protocol_factory()
            transport = Datagrams(home, loop, protocol, sockname=(home.own_ip, 54321) if remote_addr else None)
            protocol.connection_made(transport)
            return transport, protocol

        monkeypatch.setattr(socket, "create_connection", self.connect)
        monkeypatch.setattr(loop_class, "create_connection", create_connection_here)
        monkeypatch.setattr(loop_class, "create_datagram_endpoint", create_datagram_endpoint)
        monkeypatch.setattr(kasa.device_factory, "KlapTransportV2", functools.partial(PlugChannel, home=self))
        # The default context of http.client's HTTPS: taken from here directly on Python 3.11, through
        # http.client._create_https_context (which 3.11 lacks) on 3.12 and later.
        monkeypatch.setattr(ssl, "_create_default_https_context", lambda: NoTLS(home))
        monkeypatch.setattr(urllib.request, "_opener", None)  # urlopen builds it anew, with the context above
        monkeypatch.setattr(kasa.discover, "asyncio", types.SimpleNamespace(**{**vars(asyncio), "sleep": no_pause}))
        monkeypatch.setattr(pysolarmanv5.pysolarmanv5, "selectors",
                            types.SimpleNamespace(**{**vars(selectors), "PollSelector": QuickPollSelector}))
        return self
