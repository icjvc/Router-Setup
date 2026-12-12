"""Small local HiLink mock used to exercise the full setup flow safely.

It implements the endpoints, SCRAM exchange, legacy login, token headers and
the WLAN/password/net-mode/antenna payload shapes. It never contacts a router.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

TOKEN = "M" * 32
SES = "S" * 128
SALT = "00112233445566778899aabbccddeeff"
ITERATIONS = 1000
# Fixed 1024-bit RSA key used to mirror the router's whole-document encryption.
RSA_N = (
    "BABFF7B4EA229D4D0A3E1B425EBD00730E3200BE03AA6BDD6B1A315086A992042DDBC52625FF4B6E"
    "878C19322B7C980F4585574DA9318638E002DFCD8900EA4DEDF650721D4515938C18358DC3C9C08886"
    "130EB68BE8B3198571859DEC55F0160ACDC8E63D0E1437707A6B50D0F5CE8AEBE616A7D7A29A17F7"
    "289DE3B1F7231D"
)
RSA_E = "010001"
RSA_D = (
    "ABFA57227B2FCF4E802D3BAB3E55AD914734532CA9718B0E0830C1D3577FD76113DE3CCB69D895DD"
    "BEE40CDBFFE228A27FB250F8CAE439A82CDB58C10DF712CD8574183026A32F91D9792E31C7869C53"
    "BD6E0A0E0D2F8A66130D37FB7473E00568A4F4F266ECF1A2F2F8DD5E4B5ACF75F2353B38F4C33F7"
    "8EB724E98E0A96C1D"
)
MODULUS = RSA_N
EXPONENT = RSA_E


def rsa_decrypt_text(body: str) -> str | None:
    """Decrypt the client's PKCS#1 v1.5 whole-document payload."""
    try:
        key_bytes = (int(RSA_N, 16).bit_length() + 7) // 8
        block_hex = key_bytes * 2
        if not body or len(body) % block_hex:
            return None
        chunks = []
        for offset in range(0, len(body), block_hex):
            block = body[offset : offset + block_hex]
            decrypted = pow(int(block, 16), int(RSA_D, 16), int(RSA_N, 16)).to_bytes(
                key_bytes, "big"
            )
            separator = decrypted.find(b"\x00", 2)
            if separator < 0:
                return None
            chunks.append(decrypted[separator + 1 :])
        return base64.b64decode(b"".join(chunks)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None



def scram_values(password: str, first_nonce: str, server_nonce: str) -> tuple[str, str]:
    salt = bytes.fromhex(SALT)
    auth_message = f"{first_nonce},{server_nonce},{server_nonce}".encode()
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS, 32)
    client_key = hmac.new(b"Client Key", salted, hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    signature = hmac.new(auth_message, stored_key, hashlib.sha256).digest()
    proof = bytes(a ^ b for a, b in zip(client_key, signature)).hex()
    server_key = hmac.new(b"Server Key", salted, hashlib.sha256).digest()
    server_sig = hmac.new(auth_message, server_key, hashlib.sha256).hexdigest()
    return proof, server_sig


def legacy_value(username: str, password: str, token: str) -> str:
    inner = base64.b64encode(hashlib.sha256(password.encode()).hexdigest().encode()).decode()
    outer = hashlib.sha256((username + inner + token).encode()).hexdigest().encode()
    return base64.b64encode(outer).decode()


class State:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.password = "admin"
            self.scram = True
            self.logged_in = False
            self.lockout = False
            self.login_challenges = 0
            self.logins = 0
            self.challenge: dict[str, str] | None = None
            self.ssids = [
                {"WifiSsid": "OldRouter", "WifiEnable": "1", "WifiAuthmode": "WPA2-PSK", "WifiWpapsk": ""},
                {"WifiSsid": "OldRouter-Guest", "WifiEnable": "0", "WifiAuthmode": "WPA2-PSK", "WifiWpapsk": ""},
                {"WifiSsid": "OldRouter-5G", "WifiEnable": "1", "WifiAuthmode": "WPA2-PSK", "WifiWpapsk": ""},
                {"WifiSsid": "OldRouter-5G-Guest", "WifiEnable": "0", "WifiAuthmode": "WPA2-PSK", "WifiWpapsk": ""},
            ]
            self.ssid = "OldRouter"
            self.wifi_key_encrypted = ""
            self.wlan_content_type = ""
            self.wlan_posts = 0
            self.password_changes = 0
            self.password_content_type = ""
            self.password_body = ""
            self.auto_update = "0"
            self.ui_download = "0"
            self.auto_posts = 0
            self.mode = "00"
            self.network_band = "3FFFFFFF"
            self.lte_band = "7FFFFFFFFFFFFFFF"
            self.band = 1
            self.netmode_posts = 0
            self.antenna = 0
            self.antennasettype = 0
            self.antenna_posts = 0
            self.dns = {
                "connectionmode": "0",
                "pppoeuser": "",
                "pppoepwd": "********",
                "dialmode": "0",
                "maxidletime": "600",
                "pppoemtu": "1480",
                "dynamicipmtu": "1500",
                "ipaddress": "",
                "netmask": "",
                "gateway": "0.0.0.0",
                "primarydns": "0.0.0.0",
                "secondarydns": "0.0.0.0",
                "staticipmtu": "1500",
                "dynamicsetdnsmanual": "0",
                "dynamicprimarydns": "0.0.0.0",
                "dynamicsecondarydns": "0.0.0.0",
            }
            self.dns_posts = 0
            self.wlan_hosts = [
                {"ID": "1", "IpAddress": "192.168.8.101", "HostName": "Phone", "MacAddress": "AA:BB:CC:DD:EE:01", "AssociatedSsid": "OldRouter"},
                {"ID": "2", "IpAddress": "192.168.8.102", "HostName": "Tablet", "MacAddress": "AA:BB:CC:DD:EE:02", "AssociatedSsid": "OldRouter"},
            ]
            self.lan_hosts = [
                {
                    "ID": "1",
                    "IpAddress": "192.168.8.100",
                    "HostName": "PC",
                    "MacAddress": "AA:BB:CC:DD:EE:03",
                    "InterfaceType": "Ethernet",
                    "Active": "1",
                },
                {
                    "ID": "2",
                    "IpAddress": "192.168.8.103",
                    "HostName": "Laptop",
                    "MacAddress": "AA:BB:CC:DD:EE:04",
                    "InterfaceType": "Ethernet",
                    "Active": "0",
                },
            ]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: State

    def log_message(self, _format: str, *args: object) -> None:
        pass

    def _send(self, text: str, headers: dict[str, str] | None = None, status: int = 200) -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/xml; charset=UTF-8")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _error(self, code: str) -> None:
        self._send(f'<?xml version="1.0" encoding="UTF-8"?><error><code>{code}</code><message/></error>')

    def _body(self) -> str:
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length).decode("utf-8") if length else ""

    def _token_ok(self) -> bool:
        if self.headers.get("__RequestVerificationToken") != TOKEN:
            self._error("125002")
            return False
        return True

    @staticmethod
    def _root(body: str) -> ET.Element:
        return ET.fromstring(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        state = self.state
        if path == "/api/webserver/SesTokInfo":
            self._send(
                f'<?xml version="1.0" encoding="UTF-8"?><response><TokInfo>{TOKEN}</TokInfo><SesInfo>{SES}</SesInfo></response>',
                {"Set-Cookie": f"SessionID={SES}; path=/; HttpOnly"},
            )
            return
        if path == "/api/webserver/token":
            self._send(f'<?xml version="1.0" encoding="UTF-8"?><response><token>{TOKEN}</token></response>')
            return
        if not self._token_ok():
            return
        if path != "/api/user/state-login" and not state.logged_in:
            self._error("100003")
            return
        with state.lock:
            if path == "/api/user/state-login":
                value = "1" if state.logged_in else "-1"
                self._send(
                    f'<?xml version="1.0" encoding="UTF-8"?><response><State>{value}</State>'
                    f"<password_type>4</password_type><firstlogin>1</firstlogin>"
                    "<Username>admin</Username><userlevel>2</userlevel></response>"
                )
            elif path == "/api/device/information":
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response><DeviceName>B525s-65a</DeviceName>'
                    "<SoftwareVersion>MOCK-1.0</SoftwareVersion><WebUIVersion>mock</WebUIVersion>"
                    "<HardwareVersion>MOCK</HardwareVersion><Classify>cpe</Classify></response>"
                )
            elif path == "/api/wlan/multi-basic-settings":
                root = ET.Element("response")
                ssids = ET.SubElement(root, "Ssids")
                for entry in state.ssids:
                    node = ET.SubElement(ssids, "Ssid")
                    for key, value in entry.items():
                        ET.SubElement(node, key).text = value
                self._send('<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(root, encoding="unicode"))
            elif path == "/api/online-update/autoupdate-config":
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response>'
                    f"<auto_update>{state.auto_update}</auto_update><ui_download>{state.ui_download}</ui_download>"
                    "</response>"
                )
            elif path == "/api/net/net-mode":
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response>'
                    f"<NetworkMode>{state.mode}</NetworkMode><NetworkBand>{state.network_band}</NetworkBand>"
                    f"<LTEBand>{state.lte_band}</LTEBand></response>"
                )
            elif path == "/api/net/net-mode-list":
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response>'
                    "<AccessList><Access>00</Access><Access>01</Access><Access>02</Access>"
                    "<Access>03</Access></AccessList>"
                    "<BandList><Band><Name>GSM900/GSM1800/WCDMA BCI</Name>"
                    "<Value>1002000008400380</Value></Band></BandList>"
                    "<LTEBandList><LTEBand><Name>LTE BC1/LTE BC3</Name><Value>5</Value></LTEBand>"
                    "<LTEBand><Name>All bands</Name><Value>7fffffffffffffff</Value></LTEBand>"
                    "</LTEBandList></response>"
                )
            elif path == "/api/cradle/basic-info":
                fields = "".join(
                    f"<{key}>{value}</{key}>" for key, value in state.dns.items()
                )
                self._send(
                    f'<?xml version="1.0" encoding="UTF-8"?><response>{fields}</response>'
                )
            elif path == "/api/wlan/host-list":
                hosts = "".join(
                    "<Host>"
                    + "".join(f"<{key}>{value}</{key}>" for key, value in host.items())
                    + "</Host>"
                    for host in state.wlan_hosts
                )
                self._send(
                    f'<?xml version="1.0" encoding="UTF-8"?><response><Hosts>{hosts}</Hosts></response>'
                )
            elif path == "/api/lan/HostInfo":
                hosts = "".join(
                    "<Host>"
                    + "".join(f"<{key}>{value}</{key}>" for key, value in host.items())
                    + "</Host>"
                    for host in state.lan_hosts
                )
                self._send(
                    f'<?xml version="1.0" encoding="UTF-8"?><response><Hosts>{hosts}</Hosts></response>'
                )
            elif path == "/api/device/antenna_type":
                v = state.antenna
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response>'
                    f"<antenna1type>{v}</antenna1type><antenna2type>{v}</antenna2type></response>"
                )
            elif path == "/api/device/antenna_set_type":
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response>'
                    f"<antennasettype>{state.antennasettype}</antennasettype></response>"
                )
            elif path == "/api/device/signal":
                if state.band == 3:
                    values = ("-89dBm", "-55dBm", "13dB", "-7dB")
                else:
                    values = ("-105dBm", "-75dBm", "2dB", "-12dB")
                self._send(
                    '<?xml version="1.0" encoding="UTF-8"?><response>'
                    f"<rsrp>{values[0]}</rsrp><rssi>{values[1]}</rssi><sinr>{values[2]}</sinr>"
                    f"<rsrq>{values[3]}</rsrq><band>{state.band}</band><pci>373</pci></response>"
                )
            else:
                self._error("100002")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        state = self.state
        body = self._body()
        if path == "/api/user/challenge_login":
            with state.lock:
                state.login_challenges += 1
            if state.lockout:
                self._error("108010")
                return
            if not state.scram:
                self._error("100002")
                return
            try:
                root = self._root(body)
                first_nonce = root.findtext("firstnonce", "")
                username = root.findtext("username", "")
            except ET.ParseError:
                self._error("100001")
                return
            if username != "admin":
                self._error("108001")
                return
            server_nonce = secrets.token_hex(32)
            with state.lock:
                state.challenge = {"first": first_nonce, "server": server_nonce}
            self._send(
                '<?xml version="1.0" encoding="UTF-8"?><response>'
                f"<salt>{SALT}</salt><iterations>{ITERATIONS}</iterations>"
                f"<servernonce>{server_nonce}</servernonce></response>"
            )
            return
        if path == "/api/user/authentication_login":
            try:
                root = self._root(body)
                proof = root.findtext("clientproof", "")
                final_nonce = root.findtext("finalnonce", "")
            except ET.ParseError:
                self._error("100001")
                return
            challenge = state.challenge or {}
            if not challenge or final_nonce != challenge.get("server"):
                self._error("108006")
                return
            expected, server_sig = scram_values(
                state.password, challenge.get("first", ""), final_nonce
            )
            if proof.lower() != expected.lower():
                self._error("108006")
                return
            with state.lock:
                state.logged_in = True
                state.logins += 1
            self._send(
                '<?xml version="1.0" encoding="UTF-8"?><response>'
                f"<serversignature>{server_sig}</serversignature>"
                f"<rsan>{MODULUS}</rsan><rsae>{EXPONENT}</rsae></response>"
            )
            return
        if path == "/api/user/login":
            try:
                root = self._root(body)
                username = root.findtext("Username", "admin")
                encoded = root.findtext("Password", "")
                password_type = root.findtext("password_type", "4")
            except ET.ParseError:
                self._error("100001")
                return
            expected = legacy_value(username, state.password, TOKEN)
            if password_type != "4" or encoded != expected:
                self._error("108006")
                return
            with state.lock:
                state.logged_in = True
                state.logins += 1
            self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            return
        if not self._token_ok():
            return
        with state.lock:
            if path == "/api/wlan/multi-basic-settings":
                try:
                    root = self._root(body)
                    ssids_node = root.find("Ssids")
                    entries = []
                    if ssids_node is not None:
                        for node in list(ssids_node):
                            entries.append({child.tag: (child.text or "") for child in list(node)})
                except ET.ParseError:
                    self._error("100001")
                    return
                state.wlan_posts += 1
                state.wlan_content_type = self.headers.get("Content-Type", "")
                if entries:
                    state.ssid = entries[0].get("WifiSsid", state.ssid)
                    state.wifi_key_encrypted = entries[0].get("WifiWpapsk", "")
                    for entry in entries:
                        entry["WifiWpapsk"] = ""
                    state.ssids = entries
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            elif path == "/api/online-update/autoupdate-config":
                try:
                    root = self._root(body)
                    state.auto_update = root.findtext("auto_update", state.auto_update)
                    state.ui_download = root.findtext("ui_download", state.ui_download)
                    state.auto_posts += 1
                except ET.ParseError:
                    self._error("100001")
                    return
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            elif path == "/api/user/password_scram":
                state.password_changes += 1
                state.password_content_type = self.headers.get("Content-Type", "")
                state.password_body = body
                state.password = "admin1234"
                state.logged_in = False
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            elif path == "/api/net/net-mode":
                try:
                    root = self._root(body)
                    state.mode = root.findtext("NetworkMode", state.mode)
                    state.network_band = root.findtext("NetworkBand", state.network_band)
                    state.lte_band = root.findtext("LTEBand", state.lte_band)
                    state.band = 3 if (int(state.lte_band, 16) & 4) else 1
                    state.netmode_posts += 1
                except (ET.ParseError, ValueError):
                    self._error("100001")
                    return
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            elif path == "/api/device/antenna_set_type":
                try:
                    root = self._root(body)
                    state.antennasettype = int(root.findtext("antennasettype", "0"))
                except (ET.ParseError, ValueError):
                    self._error("100001")
                    return
                state.antenna = 1 if state.antennasettype == 1 else 0
                state.antenna_posts += 1
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            elif path == "/api/cradle/basic-info":
                content_type = self.headers.get("Content-Type", "")
                payload = rsa_decrypt_text(body) if ";enc" in content_type else body
                if not payload:
                    self._error("100001")
                    return
                try:
                    root = self._root(payload)
                except ET.ParseError:
                    self._error("100001")
                    return
                for key in (
                    "connectionmode",
                    "pppoeuser",
                    "dialmode",
                    "maxidletime",
                    "pppoemtu",
                    "dynamicipmtu",
                    "ipaddress",
                    "netmask",
                    "gateway",
                    "primarydns",
                    "secondarydns",
                    "staticipmtu",
                    "dynamicsetdnsmanual",
                    "dynamicprimarydns",
                    "dynamicsecondarydns",
                ):
                    value = root.findtext(key)
                    if value is not None:
                        state.dns[key] = value
                state.dns_posts += 1
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            elif path == "/api/user/logout":
                state.logged_in = False
                self._send('<?xml version="1.0" encoding="UTF-8"?><response>OK</response>')
            else:
                self._error("100002")


class MockRouter:
    def __init__(self) -> None:
        Handler.state = State()
        self.state = Handler.state
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> "MockRouter":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
