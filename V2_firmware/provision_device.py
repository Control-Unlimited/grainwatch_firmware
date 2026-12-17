# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "pyserial==3.5",
#     "mpy-cross==1.18",
# ]
# ///
"""
GrainWatch V2 provisioning tool.

Pick Cellular or Wi-Fi, type the device's serial (its Doover display name, e.g. "GW 2 1026 1133") and press
Provision. The tool:

  1. Looks the device up on Doover. A new device is created in A. GRAINWATCH TESTING with the GrainWatch V2 solution
     and the cellular or Wi-Fi device type. If it already exists you choose: do nothing, close, or pull its certfile
     and provision with that.
  2. Downloads the device's certfile from Doover (each download adds a new MQTT key; older keys keep working).
  3. Adds the broker's CA certificate (ROOT_CA), using the same checks as format_certfile.py.
  4. Flashes the device on the chosen COM port:
       Cellular: compiles the code in gwV2_cell/Code with the mpy-cross that matches the XBee's MicroPython (1.18
                 for firmware 1141x, 1.20 for 11420 and later; see MPY_CROSS) and copies it
                 plus cert/certfile.json onto the XBee through its MicroPython REPL, saves the Telstra network
                 settings (CELL_NETWORK_SETTINGS), then resets it.
       Wi-Fi:    puts the certfile in main/config/certfile.json, runs idf.py build flash, then puts the template back.

Open it by double clicking "Provision Device.bat" next to this file (or: uv run provision_device.py). Any missing
package is installed on first run.
Doover login: uses the Doover CLI's saved login. If there isn't one, the tool offers to open `doover login`.
DOOVER_PROFILE picks a profile other than "default".

The certfile holds the device's MQTT password. It is only kept in a temporary folder, and the Wi-Fi template is
restored after every build. The ESP-IDF build folder (gwV2_wifi/build, ignored by git) does hold the last device's
certfile until the next build.
"""
import binascii
import glob
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import traceback
import urllib.error
import urllib.parse
import urllib.request
from tkinter import messagebox, scrolledtext, ttk

# Packages this tool needs beyond the standard library, installed automatically on first run
REQUIRED_PACKAGES = {"serial": "pyserial==3.5", "mpy_cross": "mpy-cross==1.18"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ensure_packages():
    """Installs any missing package with pip, showing a small window while it runs. Exits if that fails."""
    missing = [pkg for module, pkg in REQUIRED_PACKAGES.items() if importlib.util.find_spec(module) is None]
    if not missing:
        return
    python = sys.executable
    if python.lower().endswith("pythonw.exe") and os.path.exists(python[:-5] + ".exe"):
        python = python[:-5] + ".exe"  # pip behaves better under python.exe; the window stays hidden either way
    command = [python, "-m", "pip", "install", "--disable-pip-version-check"]
    if sys.prefix == sys.base_prefix:  # --user is refused inside a virtual environment
        command.append("--user")

    pip_env = dict(os.environ)
    pip_env.pop("PYTHONNOUSERSITE", None)  # ESP-IDF terminals set this, and pip then refuses --user

    root = tk.Tk()
    root.title("GrainWatch V2 Provisioning")
    ttk.Label(root, text="Installing %s (first run only)..." % ", ".join(missing), padding=24).pack()
    root.update()
    result = subprocess.run(command + missing, capture_output=True, text=True, env=pip_env, creationflags=NO_WINDOW)
    if result.returncode != 0 and "No module named pip" in (result.stderr or "") and shutil.which("uv"):
        # Environments made by uv have no pip; uv can install into them directly
        result = subprocess.run(["uv", "pip", "install", "--python", sys.executable] + missing,
                                capture_output=True, text=True, env=pip_env, creationflags=NO_WINDOW)
    root.destroy()
    if result.returncode != 0:
        messagebox.showerror("GrainWatch V2 Provisioning", "Couldn't install %s:\n\n%s\n\nInstall them by hand with:"
                             "\n  python -m pip install %s" % (", ".join(missing),
                                                               (result.stderr or result.stdout)[-800:],
                                                               " ".join(missing)))
        sys.exit(1)
    import site
    importlib.invalidate_caches()
    user_site = site.getusersitepackages()
    if user_site not in sys.path:  # A brand-new user site folder isn't on sys.path until Python restarts
        sys.path.append(user_site)


ensure_packages()
import serial  # noqa: E402  (after ensure_packages so a first run can install it)
from serial.tools import list_ports  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WIFI_DIR = os.path.join(HERE, "gwV2_wifi")
CELL_DIR = os.path.join(HERE, "gwV2_cell")
WIFI_CERTFILE = os.path.join(WIFI_DIR, "main", "config", "certfile.json")

# ---------------------------------------------------------------------------------------------------------------------
# Doover setup
# ---------------------------------------------------------------------------------------------------------------------
ORGANISATION_ID = "121780874034293259"  # Control Unlimited
GROUP_ID = "169936668311178253"  # A. GRAINWATCH TESTING
GROUP_NAME = "A. GRAINWATCH TESTING"
SOLUTION_ID = "210896957642684678"  # GrainWatch V2
SOLUTION_NAME = "GrainWatch V2"
DEVICE_TYPES = {
    "cell": ("154048065399975943", "GrainWatch"),
    "wifi": ("210268932660007169", "GrainWatch (Wifi)"),
}
SERIAL_PATTERN = re.compile(r"^GW \d+ \d{4} \d{4}$")

# ---------------------------------------------------------------------------------------------------------------------
# USB IDs used to suggest a COM port
# ---------------------------------------------------------------------------------------------------------------------
VID_ESPRESSIF = 0x303A  # ESP32-S2 native USB
VID_FTDI = 0x0403  # Digi XBee development boards and many USB-serial adapters
VID_SILABS = 0x10C4  # CP210x adapters
VID_WCH = 0x1A86  # CH340 adapters

REPL_BAUDS = (115200, 9600, 230400, 57600, 38400, 19200)  # Order tried when looking for the XBee's REPL
CHUNK_BYTES = 192  # Bytes per REPL write line when copying files to the XBee
# Cellular network settings saved on every XBee (every spear uses a Telstra M2M One SIM). From Digi's XBee 3 Cellular
# LTE-M/NB-IoT user guide (90002258): N# and BM are ignored unless CP=1, all four take effect after a reset. Factory
# values (CP=0 autodetect, N#=0 LTE-M with NB-IoT fallback, BM bands 1-64, AN blank) make a new module search every band
# on both technologies, which can outlast the spear's first-connect wait.
CELL_NETWORK_SETTINGS = (
    ("CP", 1),  # No carrier profile: there is no Telstra one, and autodetect slows boot
    ("N#", 2),  # LTE-M only (no NB-IoT search, which takes up to 210 s per band)
    ("BM", 0x8000004),  # LTE-M bands 3 and 28 (bit n-1 = band n), the two Telstra LTE-M bands this module has
    ("AN", "telstra.m2m"),  # Telstra's APN for M2M/IoT plans
)


class ProvisionError(Exception):
    """A step failed in a way the operator needs to see. The message is shown as is."""


class LoginRequired(ProvisionError):
    """No usable Doover CLI login on this PC."""


class Cancelled(Exception):
    """The operator chose to stop."""


class NotOnline(ProvisionError):
    """The device was programmed fine but didn't come online while the tool was watching."""


# ---------------------------------------------------------------------------------------------------------------------
# Doover API
# ---------------------------------------------------------------------------------------------------------------------
class Doover:
    """Minimal Doover control API client using the Doover CLI's saved login (~/.doover/config)."""

    def __init__(self, profile="default"):
        path = os.path.expanduser("~/.doover/config")
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            raise LoginRequired("This PC isn't logged in to Doover.")
        marker = "[profile=%s]" % profile
        if marker not in text:
            raise LoginRequired("No Doover login called '%s' on this PC." % profile)
        block = text.split(marker, 1)[1].split("[profile=", 1)[0]
        self.cfg = dict(line.split("=", 1) for line in block.strip().splitlines() if "=" in line)
        self.base = (self.cfg.get("BASE_URL") or "https://api.doover.com").rstrip("/")
        self.token = None
        self.token_time = 0

    def _refresh(self):
        params = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "access_token": self.cfg.get("TOKEN", ""),
            "refresh_token": self.cfg.get("REFRESH_TOKEN", ""),
            "client_id": self.cfg.get("AUTH_SERVER_CLIENT_ID", ""),
        })
        url = self.cfg.get("AUTH_SERVER_URL", "https://auth.doover.com").rstrip("/") + "/oauth2/token?" + params
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=b"", method="POST"), timeout=30) as r:
                self.token = json.load(r)["access_token"]
        except urllib.error.HTTPError as e:
            raise LoginRequired("The Doover login on this PC has expired (HTTP %s)." % e.code)
        self.token_time = time.time()

    def request(self, method, path, body=None, raw=False):
        if not self.token or time.time() - self.token_time > 1800:
            self._refresh()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token,
            "X-Doover-Organisation": ORGANISATION_ID,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                content = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:400]
            raise ProvisionError("Doover %s %s failed: HTTP %s %s" % (method, path, e.code, detail))
        except urllib.error.URLError as e:
            raise ProvisionError("Could not reach Doover: %s" % e.reason)
        return content if raw else json.loads(content or b"null")

    def find_device(self, display_name):
        """Returns the device whose display name matches (ignoring case and extra spaces), or None."""
        wanted = normalise_serial(display_name).lower()
        query = urllib.parse.urlencode({"search": wanted, "per_page": 100})
        page = self.request("GET", "/devices/?" + query)
        for device in page.get("results", []):
            if normalise_serial(device.get("display_name", "")).lower() == wanted:
                return device
        return None

    def create_device(self, display_name, kind):
        type_id = DEVICE_TYPES[kind][0]
        device = self.request("POST", "/devices/", {
            "display_name": display_name,
            "name": display_name.lower().replace(" ", "-"),
            "group_id": GROUP_ID,
            "type_id": type_id,
            "solution_id": SOLUTION_ID,
        })
        return device

    def ensure_solution(self, device_id, log):
        installs = self.request("GET", "/devices/%s/solution_installs/" % device_id).get("results", [])
        if any(str((i.get("solution") or {}).get("id", i.get("solution"))) == SOLUTION_ID or
               i.get("display_name") == SOLUTION_NAME for i in installs):
            log("%s is installed" % SOLUTION_NAME)
            return
        log("Installing %s..." % SOLUTION_NAME)
        self.request("POST", "/solution_installs/", {
            "solution_id": SOLUTION_ID,
            "device_id": device_id,
            "display_name": SOLUTION_NAME,
            "deployment_config": {},
        })
        log("%s installed" % SOLUTION_NAME)

    def download_certfile(self, device_id):
        return self.request("GET", "/devices/%s/installer/download/" % device_id, raw=True)


def normalise_serial(text):
    return " ".join(text.split())


# ---------------------------------------------------------------------------------------------------------------------
# Certfile
# ---------------------------------------------------------------------------------------------------------------------
def load_format_certfile():
    """Imports gwV2_wifi/format_certfile.py so the certfile checks stay in one place."""
    path = os.path.join(WIFI_DIR, "format_certfile.py")
    spec = importlib.util.spec_from_file_location("format_certfile", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_certfile(raw_bytes, expected_name, log):
    """Checks the downloaded certfile, adds ROOT_CA and returns it as a dict."""
    fmt = load_format_certfile()
    text = raw_bytes.decode("utf-8-sig")
    data = None
    # strict=False accepts raw newlines inside strings, which older templates put in their PEM fields
    for candidate in (text, "{%s}" % text.strip().rstrip(",")):
        try:
            data = json.loads(candidate, strict=False)
            break
        except ValueError:
            pass
    if not isinstance(data, dict):
        raise ProvisionError("The file Doover returned isn't a JSON certfile. Check the device's type uses the "
                             "GrainWatch V2 install template.\n\nStart of the file:\n%s" % text[:200])

    problems = fmt.check(data)
    if problems:
        hint = ""
        if "PASSWORD" not in data:
            hint = "\n\nThis device's type still uses the old AWS certfile. Change it to a GrainWatch V2 type first."
        raise ProvisionError("The certfile from Doover is not usable:\n  - " + "\n  - ".join(problems) + hint)
    if normalise_serial(data["DEVICE_NAME"]).lower() != normalise_serial(expected_name).lower():
        raise ProvisionError("The certfile is for %r, not %r." % (data["DEVICE_NAME"], expected_name))

    log("Downloading CA bundle from %s" % data["ROOT_CA_URL"])
    try:
        with urllib.request.urlopen(data["ROOT_CA_URL"], timeout=30) as r:
            root_ca = r.read().decode("utf-8")
    except Exception as e:
        raise ProvisionError("Could not download the root CA: %s" % e)
    if "-----BEGIN CERTIFICATE-----" not in root_ca:
        raise ProvisionError("ROOT_CA_URL did not return a PEM certificate.")
    data["ROOT_CA"] = fmt.certificates_only(root_ca)
    log("Certfile ready: %s as %s, publishing to %s" % (data["BROKER_ENDPOINT"], data["USERNAME"],
                                                        data["MQTT_TOPIC_TO_PUBLISH_TO"]))
    return data


BROKER_LOGIN_WAIT_SECONDS = 180  # How long to keep retrying while Doover activates a freshly downloaded password
BROKER_RETRY_SECONDS = 10
CONNACK_MEANING = {1: "unsupported protocol version", 2: "client ID rejected", 3: "broker unavailable",
                   4: "bad username or password", 5: "not authorised"}


def try_broker_login(certfile):
    """
    One MQTT login to the broker exactly as the device will make it: TLS checked against the certfile's ROOT_CA, then
    MQTT 3.1.1 CONNECT with its CLIENT_ID, USERNAME and PASSWORD. Returns (ok, reason). Raises ProvisionError if the
    broker's certificate doesn't check out against ROOT_CA, since the device would fail on that too, every time.
    """
    host, port = certfile["BROKER_ENDPOINT"], int(certfile.get("BROKER_PORT", 8883))
    try:
        context = ssl.create_default_context(cadata=certfile["ROOT_CA"])
    except ssl.SSLError as e:
        raise ProvisionError("The ROOT_CA in the certfile isn't a usable certificate: %s" % e)

    def field(text):
        data = text.encode("utf-8")
        return struct.pack("!H", len(data)) + data

    body = field("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 60)  # Level 4, username + password + clean session
    body += field(certfile["CLIENT_ID"]) + field(certfile["USERNAME"]) + field(certfile["PASSWORD"])
    length, remaining = len(body), b""
    while True:
        byte, length = length % 128, length // 128
        remaining += bytes([byte | (0x80 if length else 0)])
        if not length:
            break
    try:
        with socket.create_connection((host, port), timeout=20) as raw:
            with context.wrap_socket(raw, server_hostname=host) as tls:
                tls.sendall(b"\x10" + remaining + body)
                reply = b""
                while len(reply) < 4:
                    chunk = tls.recv(4 - len(reply))
                    if not chunk:
                        return False, "the broker closed the connection after the login (it refused it)"
                    reply += chunk
                if reply[0] != 0x20:
                    return False, "unexpected reply from the broker (%s)" % binascii.hexlify(reply).decode()
                if reply[3] != 0:
                    return False, "refused: %s" % CONNACK_MEANING.get(reply[3], "code %d" % reply[3])
                tls.sendall(b"\xe0\x00")  # DISCONNECT, so the device's own first login isn't affected
                return True, "accepted"
    except ssl.SSLCertVerificationError as e:
        raise ProvisionError("The broker's certificate (%s) doesn't check out against the certfile's ROOT_CA, so the "
                             "device would be refused too:\n%s" % (host, e.verify_message or e))
    except (OSError, ssl.SSLError) as e:
        return False, "couldn't connect to %s:%d: %s" % (host, port, e)


def check_broker_login(certfile, log, cancelled, progress=lambda text: None):
    """
    Logs in to the broker as the device, from this PC, before anything is flashed. Each certfile download makes a new
    MQTT password, and the device's very first send must succeed (the cell firmware sleeps until power-cycled if it
    fails), so this waits until the broker accepts the new password.
    """
    deadline = time.time() + BROKER_LOGIN_WAIT_SECONDS
    attempt = 0
    while True:
        attempt += 1
        ok, reason = try_broker_login(certfile)
        if ok:
            log("Broker login checked from this PC: %s accepted %s's password%s"
                % (certfile["BROKER_ENDPOINT"], certfile["USERNAME"],
                   "" if attempt == 1 else " (after %d tries)" % attempt))
            return
        log("Broker login attempt %d: %s" % (attempt, reason))
        if time.time() + BROKER_RETRY_SECONDS > deadline:
            raise ProvisionError("The Doover broker didn't accept this device's login, tested from this PC, within %d "
                                 "minutes (%s). Nothing was flashed.\n\nCheck the device on Doover, then try again."
                                 % (BROKER_LOGIN_WAIT_SECONDS // 60, reason))
        progress("Waiting for Doover to activate the new password (try %d: %s)..." % (attempt, reason))
        for _ in range(BROKER_RETRY_SECONDS):
            if cancelled():
                raise Cancelled()
            time.sleep(1)


def certfile_text(data):
    return json.dumps(data, indent=4) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# COM ports
# ---------------------------------------------------------------------------------------------------------------------
def list_serial_ports(kind):
    """Returns [(device, label)] with the most likely port for this kind first."""
    def score(p):
        text = " ".join(filter(None, [p.description, p.manufacturer, p.product])).lower()
        if kind == "cell":
            if "xbee" in text or "digi" in text:
                return 0
            if p.vid == VID_FTDI:
                return 1
            if p.vid in (VID_SILABS, VID_WCH):
                return 2
        else:
            if p.vid == VID_ESPRESSIF or "esp32" in text:
                return 0
            if p.vid in (VID_SILABS, VID_WCH):
                return 1
            if p.vid == VID_FTDI:
                return 2
        return 3 if p.vid else 4  # Bluetooth and other virtual ports last

    ports = sorted(list_ports.comports(), key=lambda p: (score(p), p.device))
    return [(p.device, "%s - %s" % (p.device, p.description)) for p in ports]


# ---------------------------------------------------------------------------------------------------------------------
# Cellular: XBee 3 over its MicroPython REPL
# ---------------------------------------------------------------------------------------------------------------------
# The XBee only loads .mpy files in the format of its own MicroPython. Loading the wrong one stops main.py at once with
# "ValueError: incompatible .mpy file". The tool reads the format from the XBee and builds to match:
#   v3  MicroPython 1.9.x-1.10   (oldest XBee 3 Cellular firmware)
#   v4  MicroPython 1.11
#   v5  MicroPython 1.12-1.18    (1141A, 1141B: 1.18)
#   v6  MicroPython 1.19 onwards (1141C to 1141F and 11420: 1.20; v6 has no unicode option)
# mpy version: (mpy-cross version, extra options)
MPY_CROSS = {
    3: ("1.9.4", ["-mno-unicode"]),
    4: ("1.11", ["-mno-unicode"]),
    5: ("1.18", ["-mno-unicode"]),
    6: ("1.20.0", []),
}


def mpy_cross_exe(version):
    """
    Returns the mpy-cross program for this version. 1.18 comes with the tool (REQUIRED_PACKAGES); any other version
    is installed once into its own folder in the temp directory, with pip, or uv where there is no pip.
    """
    import mpy_cross
    bundled = glob.glob(os.path.join(os.path.dirname(mpy_cross.__file__), "mpy-cross*"))
    if version == MPY_CROSS[5][0] and bundled:
        return bundled[0]
    folder = os.path.join(tempfile.gettempdir(), "gw_mpy_cross_" + version)
    found = glob.glob(os.path.join(folder, "mpy_cross", "mpy-cross*"))
    if not found:
        package = "mpy-cross==" + version
        python = sys.executable
        if python.lower().endswith("pythonw.exe") and os.path.exists(python[:-5] + ".exe"):
            python = python[:-5] + ".exe"
        result = subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check", "--target", folder,
                                 package], capture_output=True, text=True, creationflags=NO_WINDOW)
        if result.returncode != 0 and shutil.which("uv"):
            result = subprocess.run(["uv", "pip", "install", "--target", folder, package],
                                    capture_output=True, text=True, creationflags=NO_WINDOW)
        found = glob.glob(os.path.join(folder, "mpy_cross", "mpy-cross*"))
        if not found:
            raise ProvisionError("Couldn't install %s, which this XBee's firmware needs:\n\n%s"
                                 % (package, (result.stderr or result.stdout)[-800:]))
    return found[0]


def build_cell_files(log, mpy_version=5):
    """
    Compiles gwV2_cell/Code into a temp folder as build_mpy.py does, in the .mpy format the XBee loads (mpy_version,
    from xbee_mpy_version). Returns (folder, [(local, /flash path)]).
    """
    spec = importlib.util.spec_from_file_location("build_mpy", os.path.join(CELL_DIR, "build_mpy.py"))
    build_mpy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_mpy)
    if mpy_version not in MPY_CROSS:
        raise ProvisionError("This XBee's MicroPython loads .mpy version %s, which the tool can't build yet (it knows "
                             "versions %s)." % (mpy_version, ", ".join(str(v) for v in MPY_CROSS)))
    version, options = MPY_CROSS[mpy_version]
    exe = mpy_cross_exe(version)

    out_dir = tempfile.mkdtemp(prefix="gw_mpy_")
    files = []
    for module in build_mpy.MODULES:
        source = os.path.join(build_mpy.CODE_DIR, module + ".py")
        target = os.path.join(out_dir, module + ".mpy")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        process = subprocess.run([exe] + options + ["-s", "/flash/%s.py" % module, "-o", target, source],
                                 capture_output=True, text=True, creationflags=NO_WINDOW)
        output = (process.stdout + process.stderr).strip()
        if process.returncode != 0 or output:
            raise ProvisionError("mpy-cross failed on %s.py:\n%s" % (module, output))
        files.append((target, "/flash/%s.mpy" % module))
        log("Compiled %s.mpy (%d bytes, mpy-cross %s)" % (module, os.path.getsize(target), version))
    return out_dir, files


def xbee_mpy_version(repl):
    """
    Returns (.mpy version the XBee loads, MicroPython version text). Digi's build gives sys.implementation as a plain
    tuple, e.g. ('micropython', (1, 20, 0), 'XBC LTE-M/NB-IoT Global with EFR32MG', 262) on firmware 11420, so it is
    read by position. The 4th item (_mpy) holds the .mpy version in its low byte; 1.18 (.mpy v5) doesn't have it.
    """
    reply = repl.run("import sys; v = sys.implementation; print(v[3] & 0xff if len(v) > 3 else 0, "
                     "'.'.join(str(n) for n in v[1]))").split()
    mpy, micropython = int(reply[0]), reply[1]
    if not mpy:  # Before _mpy existed: work it out from the MicroPython version
        release = tuple(int(n) for n in micropython.split(".")[:2])
        mpy = 3 if release < (1, 11) else 4 if release < (1, 12) else 5 if release < (1, 19) else 6
    return mpy, micropython


def quiet(statement):
    """One REPL line that runs statement and ignores OSError (folder already exists, file missing)."""
    return 'exec("try:\\n %s\\nexcept OSError:\\n pass")' % statement


class XBeeRepl:
    """Talks to the XBee's MicroPython REPL (AP=4) over the serial port."""

    PROMPT = b">>> "

    def __init__(self, port, log):
        self.port = port
        self.log = log
        self.ser = None
        self.firmware = None  # (VR, HV) as XCTU shows them, e.g. ("11415", "4A4B"), once read

    def connect(self, wait_seconds=60, cancelled=lambda: False):
        """
        Puts the XBee in MicroPython mode, then finds the REPL and stops any running program. Units arrive factory
        fresh (AP=0, transparent mode, 9600 baud), so the AT command mode switch always runs first. Keeps trying
        while the module wakes.
        """
        deadline = time.time() + wait_seconds
        attempt = 0
        baud_found = self.enable_micropython()
        if not baud_found:
            self.log("The XBee didn't answer +++. Looking for a MicroPython prompt instead...")
        while time.time() < deadline:
            if cancelled():
                raise Cancelled()
            bauds = sorted(REPL_BAUDS, key=lambda b: b != baud_found)  # The baud command mode answered at first
            for baud in bauds:
                try:
                    self.ser = serial.Serial(self.port, baud, timeout=0.2, write_timeout=5)
                except serial.SerialException as e:
                    raise ProvisionError("Could not open %s: %s" % (self.port, e))
                self.ser.reset_input_buffer()
                self.ser.write(b"\x03\x03\r\n")  # Ctrl-C stops main.py and returns to the prompt
                if self._read_until(self.PROMPT, 1.0).endswith(self.PROMPT):
                    self.log("XBee MicroPython REPL found at %d baud" % baud)
                    return
                self.ser.close()
                self.ser = None
            attempt += 1
            if attempt == 1:
                self.log("No REPL yet. If the spear is asleep, power-cycle it or press reset on the dev board...")
            if not baud_found:  # Asleep or still booting: try the mode switch again on each round
                baud_found = self.enable_micropython()
        raise ProvisionError("No MicroPython prompt on %s, and the XBee didn't answer +++ either.\n\nCheck the XBee "
                             "is on the dev board and powered, and that this is the right COM port. If it was asleep, "
                             "power-cycle it and try again." % self.port)

    def enable_micropython(self):
        """
        Enters AT command mode (+++) and sets AP=4 (MicroPython REPL) and PS=1 (MicroPython runs main.py at power-up),
        saves them with WR and reads both back. New XBees ship with AP=0 and PS=0, so this is what makes a factory
        fresh unit provision without XCTU. Returns the baud rate it answered at, or None if it never answered +++.
        """
        for baud in sorted(REPL_BAUDS, key=lambda b: b != 9600):  # 9600 is the factory default
            try:
                ser = serial.Serial(self.port, baud, timeout=0.2, write_timeout=5)
            except serial.SerialException as e:
                raise ProvisionError("Could not open %s: %s" % (self.port, e))
            try:
                time.sleep(1.2)  # Guard time (GT, 1 s default) of silence before +++
                ser.reset_input_buffer()
                ser.write(b"+++")
                self.ser = ser
                if not self._read_until(b"OK\r", 2.5).endswith(b"OK\r"):
                    continue

                def at(command):
                    ser.write(b"AT" + command + b"\r")
                    return self._read_until(b"\r", 2.0).strip().decode("ascii", "replace")

                self.firmware = (at(b"VR").upper(), at(b"HV").upper())
                self.log("XBee in AT command mode at %d baud (AP=%s, PS=%s)" % (baud, at(b"AP"), at(b"PS")))
                # D44: buzzer pin (D4) as a low output, so the buzzer stays quiet whenever main.py isn't driving it
                # (it floats high on the default pull-up and buzzes non-stop while the tool has main.py stopped)
                for command in (b"AP4", b"PS1", b"D44", b"WR"):
                    reply = at(command)
                    if reply != "OK":
                        raise ProvisionError("The XBee refused AT%s (replied %r)." % (command.decode(), reply))
                mode, autostart = at(b"AP"), at(b"PS")
                if mode != "4" or autostart != "1":
                    raise ProvisionError("The XBee didn't keep its settings: AP=%s (needs 4), PS=%s (needs 1)."
                                         % (mode, autostart))
                at(b"CN")
                self.log("MicroPython enabled and saved: AP=4 (REPL), PS=1 (run main.py at power-up), buzzer pin low")
                time.sleep(1.0)
                return baud
            finally:
                ser.close()
                self.ser = None
        return None

    def _read_until(self, marker, timeout):
        buf = b""
        end = time.time() + timeout
        while time.time() < end:
            chunk = self.ser.read(256)
            if chunk:
                buf += chunk
                if buf.endswith(marker):
                    break
        return buf

    def run(self, line, timeout=10.0):
        """Runs one line at the prompt and returns its output. Raises on a Python error."""
        self.ser.write(line.encode() + b"\r")
        out = self._read_until(self.PROMPT, timeout)
        if not out.endswith(self.PROMPT):
            raise ProvisionError("XBee stopped responding while running: %s" % line[:60])
        text = out[:-len(self.PROMPT)].decode("utf-8", "replace")
        # Drop the echoed command
        text = text.split("\r\n", 1)[1] if "\r\n" in text else ""
        if "Traceback" in text:
            raise ProvisionError("XBee error running %s:\n%s" % (line[:60], text.strip()))
        return text.strip()

    def put_file(self, data, remote):
        folder = remote.rsplit("/", 1)[0]
        parts = folder.strip("/").split("/")
        for i in range(2, len(parts) + 1):  # /flash already exists
            self.run(quiet("os.mkdir('/%s')" % "/".join(parts[:i])))
        self.run("f = open('%s', 'wb')" % remote)
        for i in range(0, len(data), CHUNK_BYTES):
            self.run("w(u('%s'))" % binascii.hexlify(data[i:i + CHUNK_BYTES]).decode())
        self.run("f.close()")
        # XBee 3 cellular MicroPython has no os.stat; seeking to the end gives the size
        size = self.run("f = open('%s', 'rb'); print(f.seek(0, 2)); f.close()" % remote)
        if size != str(len(data)):
            raise ProvisionError("%s is %s bytes on the XBee, expected %d" % (remote, size, len(data)))

    def reopen_without_dtr(self, baud):
        """
        Reopens the port with DTR off from the start (a plain open asserts it). For when the reset drops the port.
        Returns True if it opened.
        """
        self.close()
        ser = serial.Serial()
        ser.port, ser.baudrate, ser.timeout, ser.write_timeout = self.port, baud, 0.2, 5
        ser.dtr = False  # Applied as the port opens
        try:
            ser.open()
        except serial.SerialException:
            return False
        self.ser = ser
        return True

    def close(self):
        if self.ser:
            self.ser.close()
            self.ser = None


# What the cell firmware (gwV2_cell/Code main.py and DataTransmitter.py) prints on the way to its first reading. The
# firmware isn't changed by this tool, so these follow its print() calls.
BOOT_WATCH_SECONDS = 22 * 60  # initialise_network() tries for up to 240 x 5 s before it gives up
UNPLUGGED_SECONDS = 8  # COM port gone this long after the reset = the operator unplugged the device
BOOT_PROGRESS = (  # (console text, status shown), in the order main.py gets there
    ("Configured Analog Digital Reference", "Spear restarted and running main.py..."),
    ("[NETWORK] Waiting", "Spear connecting to the cellular network (LED flashes red/white, can take minutes)..."),
    ("[I2C]", "Spear on the cellular network (LED green). Reading sensors..."),
    ("[DEBUG] Connecting to ", "Spear connecting to the Doover broker..."),
    ("[DEBUG] Publishing to ", "Spear sending its first reading..."),
)
BOOT_SENT = "[OK] Transmit Success!"  # DataTransmitter.run_session() once the broker has the reading
BOOT_DEBUG_PROMPT = "Enter Command:"  # main.py's debug mode, entered when the DTR pin (D8) reads low
BOOT_NO_CERTFILE = "No usable cert/certfile.json"
BOOT_FAILURES = (  # Each ends in sleep_until_power_cycled() or stops main.py: the spear does nothing more
    ("incompatible .mpy file",
     "The XBee rejected the spear code (\"incompatible .mpy file\"): it was compiled for a different MicroPython than "
     "this XBee's firmware has, so main.py never started.\n\nThe log shows the XBee firmware. Report it, with the "
     "log, so the tool can be updated."),
    ("Initial connection failed",
     "The files were copied fine, but the spear couldn't connect to the cellular network (it tries for about 20 "
     "minutes) and has gone to sleep until it's power-cycled.\n\nCheck the antenna and SIM, and that there is LTE-M "
     "coverage here, then power-cycle the spear or provision it again."),
    ("Initial transmission to cloud failed",
     "The files were copied fine and the spear got onto the cellular network, but its first send to Doover failed, so "
     "it has gone to sleep until it's power-cycled.\n\nCheck the device and its certfile on Doover (the log shows the "
     "broker and topic it used), then provision it again."),
    ("Power Cycle required",
     "The files were copied fine, but the spear stopped while starting up and needs a power cycle. The log shows the "
     "spear's own messages."),
)


def watch_cell_boot(repl, log, cancelled, progress):
    """
    Follows the spear's start-up after the reset until its first reading reaches the broker. DTR stays off the whole
    time: once main.py is online it checks the DTR pin (D8) and, if that reads low, sits in debug mode at "Enter
    Command:" instead of sending. If it ends up there anyway, this types "break" to start normal operation.
    Returns "sent", "stopped" (the operator pressed Cancel; the spear is already programmed and carries on by itself),
    "unplugged" or "timeout". Raises NotOnline if the spear reports it gave up.
    """
    baud = repl.ser.baudrate
    deadline = time.time() + BOOT_WATCH_SECONDS
    log("Watching the spear start up (up to %d minutes). Cancel only stops the watching: the spear is already "
        "programmed." % (BOOT_WATCH_SECONDS // 60))
    progress("Spear restarting...")
    window, line, reported = "", "", set()
    broke_debug = cert_problem = port_dropped = False
    missing_since = None  # When the COM port disappeared from Windows' list (the device was unplugged)
    while time.time() < deadline:
        if cancelled():
            log("Stopped watching. The spear is programmed and carries on starting up by itself.")
            return "stopped"
        try:
            chunk = repl.ser.read(256).decode("utf-8", "replace") if repl.ser else ""
        except (serial.SerialException, OSError):
            chunk = ""
            if not port_dropped:
                port_dropped = True
                log("The serial port dropped during the reset. Reopening it...")
            repl.close()
        if not repl.ser:
            if repl.reopen_without_dtr(baud):
                missing_since = None
                continue
            if repl.port in [p.device for p in list_ports.comports()]:
                missing_since = None
            elif missing_since is None:
                missing_since = time.time()
            elif time.time() - missing_since > UNPLUGGED_SECONDS:  # Longer than a reset takes: it was unplugged
                log("The device was unplugged. Stopped watching: it is programmed and starts up by itself.")
                return "unplugged"
            time.sleep(1)
            continue
        if not chunk:
            continue

        line += chunk.replace("\r", "")
        while "\n" in line:
            text, line = line.split("\n", 1)
            if text.strip():
                log("  spear: " + text.strip(), verbose=True)
        window = (window + chunk)[-4000:]  # Markers can arrive split across reads

        for marker, text in BOOT_PROGRESS:
            if marker in window and marker not in reported:
                reported.add(marker)
                progress(text)
        cert_problem = cert_problem or BOOT_NO_CERTFILE in window
        if BOOT_DEBUG_PROMPT in window and not broke_debug:
            broke_debug = True
            repl.ser.write(b"break\r")
            log("The spear started in debug mode (its DTR pin read low). Typed 'break' to start normal operation.")
        if BOOT_SENT in window:
            log("Confirmed: the spear connected to Doover and sent its first reading.")
            return "sent"
        for marker, message in BOOT_FAILURES:
            if marker in window:
                if line.strip():
                    log("  spear: " + line.strip(), verbose=True)
                if cert_problem:
                    message += "\n\nIt also reported no usable cert/certfile.json."
                raise NotOnline(message)
    log("Didn't see the first reading within %d minutes. The spear is programmed; the spear's messages above show how "
        "far it got." % (BOOT_WATCH_SECONDS // 60))
    return "timeout"


SIM_WAIT_SECONDS = 30  # How long the modem gets to read the SIM after its cellular side is switched on


def check_sim(repl, log, cancelled):
    """
    Stops provisioning if the modem can't read a SIM. Without one the spear never registers: it sits at AI=0xFF
    with no signal and the LED flashes red/white for the whole first-connect wait, which looks the same as no
    coverage. The SIM is read through its ICCID (S#), which stays blank until the modem has found the card.
    """
    repl.run("import network; network.Cellular().active(True); xbee.atcmd('AM', 0)")  # S# needs the modem awake
    deadline = time.time() + SIM_WAIT_SECONDS
    while True:
        if cancelled():
            raise Cancelled()
        iccid = repl.run("print(xbee.atcmd('S#') or '')").strip()
        if iccid:
            log("SIM found (ICCID %s)" % iccid)
            return iccid
        if time.time() > deadline:
            raise ProvisionError("No SIM detected: the modem can't read a SIM card.\n\nPower the spear off, check the "
                                 "SIM is fitted, pushed fully into its holder and the right way round, then power it "
                                 "on and provision again.")
        time.sleep(2)


def flash_cell(port, certfile, log, cancelled, progress=lambda text: None, on_flashed=lambda: None, info=None):
    """
    Copies the compiled code and certfile onto the XBee, resets it and follows its start-up (watch_cell_boot).
    Returns watch_cell_boot()'s result: "sent", "stopped" or "timeout". info (a dict) gets "firmware", the XBee's
    firmware, MicroPython and hardware versions, as soon as they are read.
    """
    info = {} if info is None else info
    out_dir = None
    repl = XBeeRepl(port, log)
    try:
        repl.connect(cancelled=cancelled)
        repl.run("from machine import Pin; Pin('D4', Pin.OUT).value(0)")  # Silence the buzzer while main.py is stopped
        repl.run("import os, xbee, ubinascii")
        if not repl.firmware:  # AT mode didn't answer, so read it here (atcmd gives ints; XCTU shows them in hex)
            reply = repl.run("print('%X %X' % (xbee.atcmd('VR'), xbee.atcmd('HV')))").split()
            repl.firmware = tuple((reply + ["?", "?"])[:2])
        # The spear code's own version can't be read back (the compiled .mpy files carry none), so only the XBee's
        mpy_version, micropython = xbee_mpy_version(repl)
        info["firmware"] = "%s (MicroPython %s, hardware %s)" % (repl.firmware[0], micropython, repl.firmware[1])
        firmware = "XBee firmware: %s" % info["firmware"]
        log(firmware)
        progress("%s. Checking the SIM..." % firmware)
        check_sim(repl, log, cancelled)
        out_dir, files = build_cell_files(log, mpy_version)
        progress("%s. Copying the spear code..." % firmware)
        repl.run("u = ubinascii.unhexlify")
        repl.run("w = lambda b: f.write(b)")
        # Stale source copies would run instead of, or alongside, the compiled files
        for _, remote in files:
            repl.run(quiet("os.remove('%s.py')" % remote[:-len(".mpy")]))
        uploads = [(open(local, "rb").read(), remote) for local, remote in files]
        uploads.append((certfile_text(certfile).encode(), "/flash/cert/certfile.json"))
        total = sum(len(d) for d, _ in uploads)
        sent = 0
        for data, remote in uploads:
            if cancelled():
                raise Cancelled()
            log("Copying %s (%d bytes)" % (remote, len(data)))
            repl.put_file(data, remote)
            sent += len(data)
            log("  %d%% copied" % (100 * sent // total))
        repl.run("xbee.atcmd('PS', 1)")  # Run main at power-up
        repl.run("xbee.atcmd('D4', 4)")  # Buzzer pin low output by default (quiet until main.py takes over)
        for command, value in CELL_NETWORK_SETTINGS:
            repl.run("xbee.atcmd(%r, %r)" % (command, value))
        repl.run("xbee.atcmd('WR')")
        settings = repl.run("print(xbee.atcmd('AP'), xbee.atcmd('PS'))")
        if settings.split() != ["4", "1"]:
            raise ProvisionError("MicroPython isn't fully enabled on the XBee (AP PS = %s, needs 4 1)." % settings)
        log("Checked: MicroPython enabled (AP=4) and set to run main.py at power-up (PS=1)")
        for command, value in CELL_NETWORK_SETTINGS:
            # atcmd gives ints for numbers and bytes for the APN and the 128-bit band mask
            reply = repl.run("r = xbee.atcmd(%r); print(r.decode() if %r and isinstance(r, bytes) else "
                             "int.from_bytes(r, 'big') if isinstance(r, bytes) else r)"
                             % (command, isinstance(value, str))).strip()
            if reply != str(value):
                raise ProvisionError("The XBee didn't keep AT%s: it reads %r, needs %r." % (command, reply, value))
        log("Checked: Telstra network settings saved (%s)"
            % ", ".join("%s=%s" % (c, hex(v) if c == "BM" else v) for c, v in CELL_NETWORK_SETTINGS))
        log("Files copied. Resetting the XBee...")
        repl.ser.dtr = False  # DTR off (D8 high) so main.py starts normally rather than in debug mode
        repl.ser.write(b"xbee.atcmd('FR')\r")  # Resets the module, so there is no prompt to wait for
        on_flashed()  # Provisioning is done here; what follows only checks that the spear comes online
        return watch_cell_boot(repl, log, cancelled, progress)
    finally:
        repl.close()
        if out_dir:
            shutil.rmtree(out_dir, ignore_errors=True)


# ---------------------------------------------------------------------------------------------------------------------
# Wi-Fi: ESP-IDF build and flash
# ---------------------------------------------------------------------------------------------------------------------
def find_idf():
    """
    Returns (idf_path, python) for the ESP-IDF install. python is ESP-IDF's own virtual environment, which has click,
    esptool and the rest of what idf.py needs. Never the Python running this window: it doesn't have them, and idf.py
    then fails with "No module named 'click'".
    """
    candidates = []  # (idf_path, python it recorded, or None)
    if os.environ.get("IDF_PATH"):  # Started from an ESP-IDF terminal
        env_python = os.environ.get("IDF_PYTHON_ENV_PATH")
        candidates.append((os.environ["IDF_PATH"], os.path.join(env_python, "Scripts", "python.exe") if env_python else None))
    # The ESP-IDF Installation Manager records its installs in one of these, depending on its version
    tools_dirs = [os.environ.get("IDF_TOOLS_PATH"), r"C:\Espressif\tools", os.path.expanduser("~/.espressif")]
    for manifest in [os.path.join(d, "eim_idf.json") for d in tools_dirs if d]:
        try:
            info = json.load(open(manifest, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        installs = sorted(info.get("idfInstalled", []), key=lambda i: i.get("id") != info.get("idfSelectedId"))
        candidates += [(i.get("path"), i.get("python")) for i in installs]  # The selected install first

    for idf_path, python in candidates:
        if idf_path and os.path.isdir(idf_path):
            for guess in [python] + idf_python_guesses(idf_path):
                guess = idf_python_exe(guess)
                if guess and idf_python_works(guess):
                    return idf_path, guess
    if candidates:
        raise ProvisionError("Found ESP-IDF (%s) but not its Python environment. Run the ESP-IDF installer again "
                             "and repair the install." % candidates[0][0])
    raise ProvisionError("ESP-IDF not found. Install ESP-IDF v5.5 (the Wi-Fi firmware's version) or set IDF_PATH.")


def idf_python_guesses(idf_path):
    """Where ESP-IDF installers put their Python environments: ~/.espressif/python_env (classic), tools/python (EIM)."""
    roots = [os.environ.get("IDF_TOOLS_PATH"), r"C:\Espressif", r"C:\Espressif\tools", os.path.expanduser("~/.espressif"),
             os.path.dirname(os.path.dirname(idf_path))]
    found = []
    for root in [r for r in roots if r]:
        for pattern in ("python_env/idf*_env/Scripts/python.exe", "python/*/venv/Scripts/python.exe",
                        "tools/python/*/venv/Scripts/python.exe"):
            found += glob.glob(os.path.join(root, pattern))
    version = re.search(r"v?(\d+\.\d+)", os.path.basename(os.path.normpath(idf_path)))
    found = sorted(set(found), reverse=True)  # Newest first
    if version:  # Prefer an environment made for this ESP-IDF version (idf5.5_py3.11_env, python/v5.5.3/venv)
        found.sort(key=lambda path: version.group(1) not in path)
    return found


def idf_python_exe(path):
    """A recorded Python may be the exe or its environment folder."""
    if path and os.path.isdir(path):
        path = os.path.join(path, "Scripts", "python.exe")
    return path if path and os.path.isfile(path) else None


def idf_python_works(python):
    """True if this Python can run idf.py (click is the first thing idf.py imports)."""
    try:
        return subprocess.run([python, "-c", "import click"], capture_output=True, timeout=30,
                              creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def idf_environment(idf_path, python):
    env = dict(os.environ)
    env.pop("MSYSTEM", None)  # idf_tools.py refuses to run when it thinks it is inside Git Bash / MSYS
    env["IDF_PATH"] = idf_path
    result = subprocess.run([python, os.path.join(idf_path, "tools", "idf_tools.py"), "export", "--format",
                             "key-value"], capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise ProvisionError("Could not set up the ESP-IDF environment:\n%s" % (result.stderr or result.stdout))
    for line in result.stdout.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.upper() == "PATH":
            value = value.replace("%PATH%", env.get("PATH", ""))
            if env.get("PATH", "") not in value:
                value = value + os.pathsep + env.get("PATH", "")
        env[key] = value
    # idf_tools.py guesses the environment's folder from its own defaults, which is wrong for some installs
    # (e.g. C:\Espressif\python_env\... when the installer put it elsewhere). idf.py refuses to run if that folder
    # is missing, so point it at the Python find_idf() actually checked.
    venv = os.path.dirname(os.path.dirname(python))  # ...\<env>\Scripts\python.exe -> ...\<env>
    env["IDF_PYTHON_ENV_PATH"] = venv
    env["PATH"] = os.path.join(venv, "Scripts") + os.pathsep + env.get("PATH", "")
    return env


BUILD_STEP = re.compile(r"^\[(\d+)/(\d+)\]")  # ninja: [123/1500] Building C object ...
# esptool 4: "Writing at 0x00010000... (42 %)"   esptool 5: "Writing at 0x00010000 [====>    ]  42.1% ..."
WRITE_PROGRESS = re.compile(r"Writing at 0x[0-9a-f]+\D*?(\d+)(?:\.\d+)? ?%")


def clear_moved_build_dir(log, python=None):
    """
    Deletes gwV2_wifi/build if any of its CMake caches was made in another folder (e.g. copied from an older project).
    CMake refuses to build with such a cache. The folder is generated and ignored by git, so it is safe to remove.
    """
    build_dir = os.path.join(WIFI_DIR, "build")
    reason = moved_build_dir_reason(build_dir) or other_python_reason(build_dir, python)
    if reason:
        log("%s. Clearing gwV2_wifi/build for a clean build (takes a few minutes, once)." % reason)
        shutil.rmtree(build_dir)


def other_python_reason(build_dir, python):
    """
    Why build_dir was configured with a different Python than the one we'll run idf.py with, or None. idf.py refuses
    such a folder ("Run idf.py fullclean"). Happens when the ESP-IDF terminal and this tool pick different ESP-IDF
    Python environments, e.g. on a PC with both the classic installer and the Installation Manager.
    """
    cache = os.path.join(build_dir, "CMakeCache.txt")
    if not python or not os.path.exists(cache):
        return None
    with open(cache, encoding="utf-8", errors="replace") as f:
        made_with = next((line.split("=", 1)[1].strip() for line in f if line.startswith("PYTHON:")), None)
    if made_with and os.path.normcase(os.path.normpath(made_with)) != os.path.normcase(os.path.normpath(python)):
        return "The build folder was set up with another Python (%s)" % made_with
    return None


def moved_build_dir_reason(build_dir):
    """Why build_dir belongs to another folder, or None if it is fine (or doesn't exist yet)."""
    here = WIFI_DIR.replace("\\", "/").lower()
    for sub in ("", "bootloader"):
        folder = os.path.join(build_dir, sub)
        cache = os.path.join(folder, "CMakeCache.txt")
        if os.path.exists(cache):
            with open(cache, encoding="utf-8", errors="replace") as f:
                made_in = next((line.split("=", 1)[1].strip() for line in f
                                if line.startswith("CMAKE_CACHEFILE_DIR:")), None)
            if made_in and os.path.normcase(os.path.normpath(made_in)) != os.path.normcase(os.path.normpath(folder)):
                return "The build folder was made in %s" % made_in
        # A failed configure can rewrite the cache but leave build.ninja pointing at the old folder
        ninja = os.path.join(folder, "build.ninja")
        if os.path.exists(ninja):
            with open(ninja, encoding="utf-8", errors="replace") as f:
                if here not in f.read().replace("\\", "/").lower():
                    return "The build folder was made for another copy of this project"
    return None


def flash_wifi(port, certfile, log, cancelled, progress=lambda text: None):
    idf_path, python = find_idf()
    log("ESP-IDF: %s" % idf_path)
    env = idf_environment(idf_path, python)
    clear_moved_build_dir(log, python)

    template = open(WIFI_CERTFILE, "rb").read()
    try:
        with open(WIFI_CERTFILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(certfile_text(certfile))
        command = [python, os.path.join(idf_path, "tools", "idf.py"), "-p", port, "build", "flash"]
        log("Running idf.py -p %s build flash (the first build can take a few minutes)" % port)
        process = subprocess.Popen(command, cwd=WIFI_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace",
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        tail = []
        for line in process.stdout:
            line = line.rstrip()
            tail = (tail + [line])[-40:]
            if line:
                log("  " + line, verbose=True)
            built = BUILD_STEP.match(line)
            written = WRITE_PROGRESS.search(line)
            if built:
                done, total = int(built.group(1)), int(built.group(2))
                progress("Building firmware... %d%% (%d of %d)" % (100 * done // total, done, total))
            elif "Connecting..." in line or line.startswith("esptool"):
                progress("Connecting to the ESP32-S2 on %s..." % port)
            elif written:
                progress("Writing firmware... %s%%" % written.group(1))
            if cancelled():
                process.kill()
                raise Cancelled()
        if process.wait() != 0:
            raise ProvisionError("idf.py build flash failed. Last output:\n" + "\n".join(tail[-15:]) +
                                 "\n\nIf it could not connect, hold BOOT, tap RESET, release BOOT and try again.")
    finally:
        with open(WIFI_CERTFILE, "wb") as f:  # Never leave a device's password in the tracked template
            f.write(template)
        log("Restored the certfile template in main/config")


# ---------------------------------------------------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------------------------------------------------
STEPS = ["Find device", "Create", "Certfile", "Root CA", "Flash"]
STEP_DETAIL = ["Find device on Doover", "Create device", "Download certfile", "Add root CA", "Flash device"]

# Palette
BG = "#f3f5f4"
CARD = "#ffffff"
BORDER = "#d9dedb"
TEXT = "#1d2421"
MUTED = "#66706b"
PRIMARY = "#1f6f50"  # GrainWatch green
PRIMARY_HOVER = "#185a41"
PRIMARY_TINT = "#e6f2ec"
DISABLED = "#b8c2bd"
STATE_COLOURS = {  # (accent, tint) for the status banner and stepper
    "idle": ("#8a948f", "#eef1ef"),
    "run": ("#1f6feb", "#e8f0fe"),
    "ok": ("#1a7f37", "#e6f4ea"),
    "warn": ("#9a6700", "#fff5d6"),
    "fail": ("#cf222e", "#fdecee"),
    "skip": ("#8a948f", "#eef1ef"),
    "todo": ("#c3cbc7", CARD),
}
FONT = "Segoe UI"
ICON_FONT = "Segoe MDL2 Assets"  # Built into Windows 10 and 11
ICON_CELL = ""  # Cellular bars
ICON_WIFI = ""  # Wi-Fi


class FlatButton(tk.Label):
    """A flat, coloured button with a hover state (ttk buttons can't be coloured with the native theme)."""

    def __init__(self, parent, text, command, primary=True, **kw):
        self.colours = (PRIMARY, PRIMARY_HOVER, "#ffffff") if primary else (CARD, "#eef1ef", TEXT)
        super().__init__(parent, text=text, cursor="hand2", padx=22 if primary else 16, pady=9 if primary else 7,
                         font=(FONT, 11, "bold") if primary else (FONT, 10), bg=self.colours[0], fg=self.colours[2],
                         highlightthickness=0 if primary else 1, highlightbackground=BORDER, **kw)
        self.command = command
        self.enabled = True
        self.bind("<Enter>", lambda e: self.enabled and self.config(bg=self.colours[1]))
        self.bind("<Leave>", lambda e: self.enabled and self.config(bg=self.colours[0]))
        self.bind("<Button-1>", lambda e: self.enabled and self.command())

    def set_enabled(self, enabled):
        self.enabled = enabled
        if enabled:
            self.config(bg=self.colours[0], fg=self.colours[2], cursor="hand2")
        else:
            self.config(bg=DISABLED if self.colours[0] == PRIMARY else CARD,
                        fg="#ffffff" if self.colours[0] == PRIMARY else DISABLED, cursor="arrow")


class DeviceCard(tk.Frame):
    """One of the two Cellular / Wi-Fi choices. Click anywhere on it to select it."""

    def __init__(self, parent, value, variable, icon, title, subtitle, on_change, has_icons):
        super().__init__(parent, bg=CARD, highlightthickness=2, highlightbackground=BORDER, cursor="hand2")
        self.value, self.variable, self.on_change = value, variable, on_change
        inner = tk.Frame(self, bg=CARD, padx=14, pady=10)
        inner.pack(fill="both", expand=True)
        self.parts = [self, inner]
        if has_icons:
            glyph = tk.Label(inner, text=icon, font=(ICON_FONT, 20), bg=CARD, fg=PRIMARY)
            glyph.pack(side="left", padx=(0, 12))
            self.parts.append(glyph)
            self.glyph = glyph
        else:
            self.glyph = None
        words = tk.Frame(inner, bg=CARD)
        words.pack(side="left", fill="x")
        self.title = tk.Label(words, text=title, font=(FONT, 11, "bold"), bg=CARD, fg=TEXT, anchor="w")
        self.title.pack(anchor="w")
        self.subtitle = tk.Label(words, text=subtitle, font=(FONT, 9), bg=CARD, fg=MUTED, anchor="w")
        self.subtitle.pack(anchor="w")
        self.parts += [words, self.title, self.subtitle]
        for widget in self.parts:
            widget.bind("<Button-1>", self.select)
        variable.trace_add("write", lambda *a: self.refresh())
        self.refresh()

    def select(self, _event=None):
        if str(self.cget("cursor")) == "arrow":  # Locked while provisioning
            return
        self.variable.set(self.value)
        self.on_change()

    def refresh(self):
        selected = self.variable.get() == self.value
        bg = PRIMARY_TINT if selected else CARD
        self.config(highlightbackground=PRIMARY if selected else BORDER)
        for widget in self.parts[1:]:
            widget.config(bg=bg)

    def set_enabled(self, enabled):
        for widget in self.parts:
            widget.config(cursor="hand2" if enabled else "arrow")


class Stepper(tk.Canvas):
    """Horizontal progress: a numbered circle per step joined by a line, with the step name underneath."""

    def __init__(self, parent):
        super().__init__(parent, height=70, bg=CARD, highlightthickness=0)
        self.states = ["todo"] * len(STEPS)
        self.bind("<Configure>", lambda e: self.draw())

    def set(self, index, state):
        self.states[index] = state
        self.draw()

    def reset(self):
        self.states = ["todo"] * len(STEPS)
        self.draw()

    def draw(self):
        self.delete("all")
        width = max(self.winfo_width(), 200)
        count = len(STEPS)
        margin = 44
        gap = (width - 2 * margin) / (count - 1)
        y, r = 22, 13
        for i in range(count - 1):
            done = self.states[i] in ("ok", "skip")
            self.create_line(margin + i * gap + r + 4, y, margin + (i + 1) * gap - r - 4, y, width=2,
                             fill=STATE_COLOURS["ok"][0] if done else BORDER)
        for i, (name, state) in enumerate(zip(STEPS, self.states)):
            x = margin + i * gap
            accent = STATE_COLOURS[state][0]
            if state == "todo":
                self.create_oval(x - r, y - r, x + r, y + r, outline=accent, width=2, fill=CARD)
                self.create_text(x, y, text=str(i + 1), fill=MUTED, font=(FONT, 9, "bold"))
            else:
                symbol = {"ok": "✓", "fail": "✕", "skip": "–", "run": str(i + 1)}[state]
                if state == "run":
                    halo = r + 4
                    self.create_oval(x - halo, y - halo, x + halo, y + halo, outline="", fill=STATE_COLOURS["run"][1])
                self.create_oval(x - r, y - r, x + r, y + r, outline=accent, width=2, fill=accent)
                self.create_text(x, y, text=symbol, fill="#ffffff", font=(FONT, 10, "bold"))
            self.create_text(x, y + r + 14, text=name, font=(FONT, 9, "bold" if state == "run" else "normal"),
                             fill=TEXT if state in ("run", "ok", "fail") else MUTED)


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.worker = None
        self.cancel_flag = threading.Event()
        self.details_open = False
        has_icons = ICON_FONT in tkfont.families()

        root.title("GrainWatch V2 Provisioning")
        root.configure(bg=BG)
        root.minsize(680, 540)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TEntry", fieldbackground=CARD, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                        padding=(10, 7))
        style.map("TEntry", bordercolor=[("focus", PRIMARY)], lightcolor=[("focus", PRIMARY)])
        style.configure("TCombobox", fieldbackground=CARD, background=CARD, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, arrowcolor=MUTED, padding=(8, 5))
        style.map("TCombobox", fieldbackground=[("readonly", CARD)], selectbackground=[("readonly", CARD)],
                  selectforeground=[("readonly", TEXT)], bordercolor=[("focus", PRIMARY)])
        style.configure("Card.TCheckbutton", background=CARD, foreground=MUTED, font=(FONT, 9))
        style.map("Card.TCheckbutton", background=[("active", CARD)])
        root.option_add("*TCombobox*Listbox.font", (FONT, 10))

        # Header band
        header = tk.Frame(root, bg=PRIMARY, padx=24, pady=16)
        header.pack(fill="x")
        tk.Label(header, text="GrainWatch V2 Provisioning", font=(FONT, 16, "bold"), bg=PRIMARY,
                 fg="#ffffff").pack(anchor="w")
        tk.Label(header, text="Set up a spear on Doover and flash it, in one go", font=(FONT, 10), bg=PRIMARY,
                 fg="#cfe6db").pack(anchor="w")

        body = tk.Frame(root, bg=BG, padx=24, pady=18)
        body.pack(fill="both", expand=True)

        # Device type
        self.section(body, "1  Device type")
        self.kind = tk.StringVar(value="cell")
        cards = tk.Frame(body, bg=BG)
        cards.pack(fill="x", pady=(0, 14))
        cards.columnconfigure((0, 1), weight=1, uniform="cards")
        self.cards = [
            DeviceCard(cards, "cell", self.kind, ICON_CELL, "Cellular", "XBee 3 LTE-M", self.refresh_ports,
                       has_icons),
            DeviceCard(cards, "wifi", self.kind, ICON_WIFI, "Wi-Fi", "ESP32-S2", self.refresh_ports, has_icons),
        ]
        self.cards[0].grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.cards[1].grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # Serial and port
        fields = tk.Frame(body, bg=BG)
        fields.pack(fill="x")
        fields.columnconfigure(0, weight=3, uniform="f")
        fields.columnconfigure(1, weight=2, uniform="f")

        left = tk.Frame(fields, bg=BG)
        left.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.section(left, "2  Serial number")
        self.serial = tk.StringVar()
        self.entry = ttk.Entry(left, textvariable=self.serial, font=(FONT, 12))
        self.entry.pack(fill="x")
        self.entry.focus_set()
        self.entry.bind("<Return>", lambda e: self.start())
        tk.Label(left, text="As on Doover, e.g. GW 2 1026 1133", font=(FONT, 9), bg=BG, fg=MUTED).pack(
            anchor="w", pady=(3, 0))

        right = tk.Frame(fields, bg=BG)
        right.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        self.section(right, "3  COM port")
        port_row = tk.Frame(right, bg=BG)
        port_row.pack(fill="x")
        self.port_choice = tk.StringVar()
        self.port_box = ttk.Combobox(port_row, textvariable=self.port_choice, state="readonly", font=(FONT, 10),
                                     width=22)
        self.port_box.pack(side="left", fill="x", expand=True)
        refresh = tk.Label(port_row, text="↻", font=(FONT, 13), bg=BG, fg=PRIMARY, cursor="hand2", padx=6)
        refresh.pack(side="left")
        refresh.bind("<Button-1>", lambda e: self.refresh_ports())
        self.port_hint = tk.Label(right, text="", font=(FONT, 9), bg=BG, fg=MUTED, anchor="w", justify="left")
        self.port_hint.pack(anchor="w", pady=(3, 0))

        # Actions
        actions = tk.Frame(body, bg=BG)
        actions.pack(fill="x", pady=(16, 14))
        self.go = FlatButton(actions, "Provision", self.start)
        self.go.pack(side="left")
        self.stop = FlatButton(actions, "Cancel", self.cancel, primary=False)
        self.stop.pack(side="left", padx=10)
        self.stop.set_enabled(False)

        # Progress card: stepper, status banner, collapsible details
        card = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER, padx=16, pady=12)
        card.pack(fill="both", expand=True)
        self.stepper = Stepper(card)
        self.stepper.pack(fill="x")

        self.banner = tk.Frame(card, bg=STATE_COLOURS["idle"][1])
        self.banner.pack(fill="x", pady=(6, 0))
        self.banner_bar = tk.Frame(self.banner, bg=STATE_COLOURS["idle"][0], width=4)
        self.banner_bar.pack(side="left", fill="y")
        self.status = tk.Label(self.banner, text="Ready", font=(FONT, 10, "bold"), bg=STATE_COLOURS["idle"][1],
                               fg=TEXT, anchor="w", justify="left", padx=10, pady=8, wraplength=560)
        self.status.pack(side="left", fill="x", expand=True)

        toggles = tk.Frame(card, bg=CARD)
        toggles.pack(fill="x", pady=(8, 0))
        self.details_link = tk.Label(toggles, text="▸ Show details", font=(FONT, 9), bg=CARD, fg=PRIMARY,
                                     cursor="hand2")
        self.details_link.pack(side="left")
        self.details_link.bind("<Button-1>", lambda e: self.toggle_details())

        self.log_box = scrolledtext.ScrolledText(card, height=10, font=("Consolas", 9), state="disabled",
                                                 wrap="word", bg="#f7f8f7", fg=TEXT, relief="flat",
                                                 highlightthickness=1, highlightbackground=BORDER, padx=8, pady=6)

        self.toggle_details(True)  # Output always visible; the link can still hide it
        self.refresh_ports()
        root.after(100, self.pump)

    def section(self, parent, text):
        tk.Label(parent, text=text.upper(), font=(FONT, 8, "bold"), bg=BG, fg=MUTED).pack(anchor="w", pady=(0, 5))

    def toggle_details(self, show=None):
        self.details_open = (not self.details_open) if show is None else show
        if self.details_open:
            self.log_box.pack(fill="both", expand=True, pady=(6, 0))
            self.details_link.config(text="▾ Hide details")
        else:
            self.log_box.pack_forget()
            self.details_link.config(text="▸ Show details")

    def set_status(self, text, state="idle"):
        accent, tint = STATE_COLOURS[state]
        self.banner.config(bg=tint)
        self.banner_bar.config(bg=accent)
        self.status.config(text=text, bg=tint, fg=accent if state in ("ok", "fail", "warn") else TEXT)

    def set_busy(self, busy):
        self.go.set_enabled(not busy)
        self.stop.set_enabled(busy)
        for card in self.cards:
            card.set_enabled(not busy)
        self.entry.config(state="disabled" if busy else "normal")
        self.port_box.config(state="disabled" if busy else "readonly")

    # Port list -------------------------------------------------------------------------------------------------------
    def refresh_ports(self):
        kind = self.kind.get()
        ports = list_serial_ports(kind)
        self.ports = ports
        self.port_box["values"] = [label for _, label in ports]
        if ports:
            if self.port_choice.get() not in self.port_box["values"]:
                self.port_box.current(0)
        else:
            self.port_choice.set("")
        if not ports:
            self.port_hint.config(text="No COM ports found. Plug the device in and press ↻.")
        elif kind == "cell":
            self.port_hint.config(text="XBee in MicroPython REPL mode (AP=4)")
        else:
            self.port_hint.config(text="ESP32-S2 USB or USB-serial adapter")

    def selected_port(self):
        label = self.port_choice.get()
        for device, text in self.ports:
            if text == label:
                return device
        return None

    # Worker plumbing -------------------------------------------------------------------------------------------------
    def post(self, *event):
        self.events.put(event)

    def pump(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "log":
                    self._append(event[1])
                elif kind == "step":
                    self.stepper.set(event[1], event[2])
                elif kind == "status":
                    self.set_status(event[1], event[2])
                    if event[2] == "fail":
                        self.toggle_details(True)
                elif kind == "ask":
                    _, fn, box = event
                    box["answer"] = fn()
                    box["done"].set()
                elif kind == "notice":
                    show_notice(self.root, event[1], event[2])
                elif kind == "close":
                    self.root.destroy()
                    return
                elif kind == "done":
                    self.set_busy(False)
        except queue.Empty:
            pass
        self.root.after(80, self.pump)

    def _append(self, text):
        self.log_box.config(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def ask(self, fn):
        """Runs a dialog on the UI thread from the worker and returns its answer."""
        box = {"done": threading.Event()}
        self.post("ask", fn, box)
        box["done"].wait()
        return box["answer"]

    def log(self, text, verbose=False):
        self.post("log", text)  # Everything is shown, build output included

    # Run -------------------------------------------------------------------------------------------------------------
    def start(self):
        if self.worker and self.worker.is_alive():
            return
        serial_number = normalise_serial(self.serial.get())
        port = self.selected_port()
        if not serial_number:
            messagebox.showwarning("Serial number", "Type the device's serial number.")
            return
        if not SERIAL_PATTERN.match(serial_number):
            if not messagebox.askyesno("Serial number", "%r doesn't look like a GrainWatch serial "
                                       "(GW 2 1026 1133).\n\nUse it anyway?" % serial_number):
                return
        if not port:
            messagebox.showwarning("COM port", "Connect the device and pick its COM port.")
            return
        self.serial.set(serial_number)
        self.cancel_flag.clear()
        self.stepper.reset()
        self.log_box.config(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.config(state="disabled")
        self.set_busy(True)
        self.worker = threading.Thread(target=self.run, args=(self.kind.get(), serial_number, port), daemon=True)
        self.worker.start()

    def cancel(self):
        self.cancel_flag.set()
        self.set_status("Cancelling...", "warn")

    def run(self, kind, serial_number, port):
        current = [0]

        def step(index, state="run"):
            current[0] = index
            self.post("step", index, state)

        def status(text, state="run"):
            self.post("status", text, state)

        try:
            type_id, type_name = DEVICE_TYPES[kind]
            self.log("%s, %s on %s" % (serial_number, type_name, port))

            step(0)
            status("Looking up %s on Doover..." % serial_number)
            doover = Doover(os.environ.get("DOOVER_PROFILE", "default"))
            device = doover.find_device(serial_number)
            step(0, "ok")

            if device:
                status("%s is already on Doover" % serial_number, "warn")
                choice = self.ask(lambda: ExistsDialog(self.root, device, type_id).result)
                if choice == "close":
                    self.post("close")
                    return
                if choice != "provision":
                    raise Cancelled()
                step(1, "skip")
                self.log("Using existing device %s (agent %s)" % (device["display_name"], device["id"]))
            else:
                step(1)
                if not self.ask(lambda: messagebox.askyesno(
                        "Create device", "%s isn't on Doover.\n\nCreate it in %s as %s with the %s solution?"
                        % (serial_number, GROUP_NAME, type_name, SOLUTION_NAME))):
                    raise Cancelled()
                status("Creating %s..." % serial_number)
                device = doover.create_device(serial_number, kind)
                self.log("Created %s (agent %s)" % (device.get("display_name"), device["id"]))
                doover.ensure_solution(device["id"], self.log)
                step(1, "ok")

            step(2)
            status("Downloading certfile...")
            raw = doover.download_certfile(device["id"])
            step(2, "ok")

            step(3)
            status("Adding root CA...")
            certfile = build_certfile(raw, serial_number, self.log)
            status("Checking the device can log in to %s..." % certfile["BROKER_ENDPOINT"])
            check_broker_login(certfile, self.log, self.cancel_flag.is_set, progress=status)
            step(3, "ok")

            step(4)
            status("Flashing on %s..." % port)
            cancelled = self.cancel_flag.is_set
            outcome = None
            flashed = [False]
            xbee_info = {}  # flash_cell fills in "firmware"

            def done(text, state):  # The result banner, with the XBee firmware under it for cellular spears
                if xbee_info.get("firmware"):
                    text += "\nXBee firmware: %s" % xbee_info["firmware"]
                status(text, state)

            def on_flashed():
                flashed[0] = True
                step(4, "ok")
                self.log("PROVISIONING COMPLETE. Now only checking that %s comes online." % serial_number)
                self.post("notice", "Provisioning complete",
                          "%s is provisioned. You can unplug it and move on to the next device.\n\n"
                          "The tool is now just checking that it comes online (this can take a few minutes while it "
                          "finds the cellular network). Unplugging it or pressing Cancel only stops that check."
                          % serial_number)

            if kind == "cell":
                outcome = flash_cell(port, certfile, self.log, cancelled, progress=status, on_flashed=on_flashed,
                                     info=xbee_info)
            else:
                flash_wifi(port, certfile, self.log, cancelled, progress=status)
                self.post("notice", "Provisioning complete",
                          "%s is provisioned. You can move on to the next device." % serial_number)
            step(4, "ok")
            if outcome == "sent":
                done("✓  %s provisioned and online: it sent its first reading to Doover." % serial_number, "ok")
                self.log("Done. %s is online on %s." % (serial_number, certfile["BROKER_ENDPOINT"]))
            elif outcome in ("stopped", "unplugged", "timeout"):
                done("✓  %s provisioned. Didn't see it come online (check stopped)." % serial_number, "ok")
                self.log("Done. The spear is programmed; the online check stopped before its first reading.")
            else:
                done("✓  %s provisioned. It connects to Doover on its next wake." % serial_number, "ok")
                self.log("Done. The device connects to %s on its next wake." % certfile["BROKER_ENDPOINT"])
        except Cancelled:
            self.post("step", current[0], "fail")
            status("Stopped. Nothing more was done.", "warn")
            self.log("Stopped by the operator.")
        except NotOnline as e:  # Programmed fine; it just didn't come online while we watched
            done("✓  %s provisioned, but it didn't come online. See the popup." % serial_number, "warn")
            self.log("PROVISIONED, BUT NOT ONLINE: %s" % e)
            self.ask(lambda: messagebox.showwarning("Provisioned, but not online", str(e)))
        except LoginRequired as e:
            self.post("step", current[0], "fail")
            status("Not logged in to Doover", "fail")
            self.log("ERROR: %s" % e)
            if self.ask(lambda: messagebox.askyesno(
                    "Doover login", "%s\n\nLog in now? A window opens for the Doover login; approve it in the "
                    "browser, then press Provision again." % e)):
                self.ask(start_doover_login)
        except ProvisionError as e:
            self.post("step", current[0], "fail")
            status("Failed at: %s" % STEP_DETAIL[current[0]], "fail")
            self.log("ERROR: %s" % e)
            self.ask(lambda: messagebox.showerror("Provisioning failed", str(e)))
        except Exception as e:
            self.post("step", current[0], "fail")
            status("Failed at: %s" % STEP_DETAIL[current[0]], "fail")
            self.log(traceback.format_exc())
            self.ask(lambda: messagebox.showerror("Provisioning failed", "%s: %s" % (type(e).__name__, e)))
        finally:
            self.post("done")


def show_notice(root, title, text):
    """A popup that doesn't block: the tool keeps working (e.g. the online check) while it is open."""
    win = tk.Toplevel(root)
    win.title(title)
    win.transient(root)
    win.resizable(False, False)
    frame = ttk.Frame(win, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="✓  " + title, font=("Segoe UI", 13, "bold"), foreground="#2e7d32").pack(anchor="w")
    ttk.Label(frame, text=text, wraplength=380, justify="left").pack(anchor="w", pady=(10, 16))
    ok = ttk.Button(frame, text="OK", command=win.destroy)
    ok.pack(anchor="e")
    win.bind("<Return>", lambda e: win.destroy())
    win.bind("<Escape>", lambda e: win.destroy())
    win.update_idletasks()
    x = root.winfo_rootx() + (root.winfo_width() - win.winfo_width()) // 2
    y = root.winfo_rooty() + (root.winfo_height() - win.winfo_height()) // 3
    win.geometry("+%d+%d" % (max(x, 0), max(y, 0)))
    win.lift()
    ok.focus_set()


def start_doover_login():
    """Opens `doover login` in its own console window. Runs on the UI thread."""
    doover = shutil.which("doover")
    uv_tool_exe = os.path.expanduser(r"~\.local\bin\doover.exe")  # uv tool install's default location
    if not doover and os.path.exists(uv_tool_exe):
        doover = uv_tool_exe
    if not doover:
        messagebox.showerror("Doover login", "The Doover CLI isn't installed on this PC. Install it once with:\n\n"
                             "  uv tool install doover-cli\n\nor\n\n  python -m pip install doover-cli\n\n"
                             "then press Provision again.")
        return
    subprocess.Popen([doover, "login"], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))


class ExistsDialog:
    """Device already exists: do nothing, close the program, or pull its certfile and provision."""

    def __init__(self, parent, device, expected_type_id):
        self.result = "nothing"
        top = self.top = tk.Toplevel(parent, bg=CARD)
        top.title("Device already exists")
        top.transient(parent)
        top.resizable(False, False)

        band = tk.Frame(top, bg=STATE_COLOURS["warn"][1], padx=20, pady=14)
        band.pack(fill="x")
        tk.Label(band, text="%s is already on Doover" % device.get("display_name"), font=(FONT, 12, "bold"),
                 bg=STATE_COLOURS["warn"][1], fg=TEXT).pack(anchor="w")

        frame = tk.Frame(top, bg=CARD, padx=20, pady=14)
        frame.pack(fill="both", expand=True)
        device_type = device.get("type") or {}
        group = device.get("group") or {}
        grid = tk.Frame(frame, bg=CARD)
        grid.pack(anchor="w")
        for row, (label, value) in enumerate((("Group", group.get("name", "?")), ("Type", device_type.get("name", "?")),
                                              ("Agent ID", device.get("id")))):
            tk.Label(grid, text=label, font=(FONT, 9), bg=CARD, fg=MUTED).grid(row=row, column=0, sticky="w",
                                                                              padx=(0, 16), pady=1)
            tk.Label(grid, text=value, font=(FONT, 10), bg=CARD, fg=TEXT).grid(row=row, column=1, sticky="w", pady=1)
        if str(device_type.get("id")) != str(expected_type_id):
            tk.Label(frame, text="⚠  Its device type doesn't match the one you selected. Check it's the right "
                     "device.", font=(FONT, 9, "bold"), bg=CARD, fg=STATE_COLOURS["warn"][0], wraplength=440,
                     justify="left").pack(anchor="w", pady=(10, 0))
        tk.Label(frame, text="Pulling its certfile adds a new MQTT key to the device. Spears already using an "
                 "older key keep working.", font=(FONT, 9), bg=CARD, fg=MUTED, wraplength=440,
                 justify="left").pack(anchor="w", pady=(10, 14))

        buttons = tk.Frame(frame, bg=CARD)
        buttons.pack(fill="x")
        FlatButton(buttons, "Pull certfile and provision", lambda: self.pick("provision")).pack(side="left")
        FlatButton(buttons, "Do nothing", lambda: self.pick("nothing"), primary=False).pack(side="left", padx=8)
        FlatButton(buttons, "Close program", lambda: self.pick("close"), primary=False).pack(side="left")

        top.protocol("WM_DELETE_WINDOW", lambda: self.pick("nothing"))
        top.bind("<Escape>", lambda e: self.pick("nothing"))
        top.grab_set()
        top.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - top.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - top.winfo_height()) // 3
        top.geometry("+%d+%d" % (max(x, 0), max(y, 0)))
        parent.wait_window(top)

    def pick(self, value):
        self.result = value
        self.top.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # Sharp text on high-DPI screens
    except Exception:
        pass
    root = tk.Tk()
    # Opened by double click there is no console, so errors from UI callbacks would otherwise vanish
    root.report_callback_exception = lambda *exc: messagebox.showerror(
        "GrainWatch V2 Provisioning", "".join(traceback.format_exception(*exc))[-1500:])
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
