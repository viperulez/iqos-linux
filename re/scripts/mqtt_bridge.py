#!/usr/bin/env python3
"""IQOS MQTT↔USB bridge — pyusb + 0x40 segmented for firmware flash.

Bridges cloud MQTT protocol to local USB HID device for firmware capture and flash.
  Linux kernel hidraw silently drops 0x40 output reports. pyusb bypasses this.
  Cloud frames (233B) are sent via 0x40 segmented exactly as Windows app does:
    Segment ctrl byte: first=0x80|remaining, others=0x00|remaining
    Each segment: [0x40][payload_len][ctrl][data: max 61B], padded to 64B.
  Small frames (identification, polling) still use 0x3F.

Flow:
  - Type=1: forward to device (identification)
  - Type=10 #1: download SBL firmware JSON
  - Type=11 (SBL phase): FORWARD to device, fake ACK to cloud
  - Type=101: forward (re-identification in SBL mode)
  - After type=101: REAL SBL FLASH via USB with 0x40 segmented cloud frames
  - After flash: device reboots to APP mode, re-trigger firmware update
  - Type=10 #2: CAPTURE APP firmware (download only, NO flash)
  - Type=11 (APP phase): BLOCKED (device keeps APP 131.7.1)
  - Type=12: BLOCKED (never flash APP)

Safety: only SBL (bootloader, 35KB) is flashed for real.
APP firmware 131.7.1 is preserved. APP 131.9.0 is captured only.
"""
import urllib.request, json, struct, sys, os, re, select, time, base64, ssl, threading
import usb.core, usb.util

sys.stdout = os.fdopen(sys.stdout.fileno(), 'w', buffering=1)

UAM = "https://api.uam.iot.iqos.com"
VENDOR_ID = "00002759"
USB_REPORT_LEN = 64
PAYLOAD_SIZES = (0, 4, 14, 24)

fake_sbl_mode = bool(os.environ.get("IQOS_FAKE_SBL", ""))
sbl_reboot_done = False
sbl_phase_done = False
_sbl_ver = os.environ.get("IQOS_SBL_VERSION", "6.1.0").split(".")
SBL_ID_PAYLOAD = bytes([0x0F, 0x00, int(_sbl_ver[0]), int(_sbl_ver[1]), int(_sbl_ver[2]),
                         0xC9, 0x84, 0x80, 0x01, 0x11, 0x04, 0x03, 0x00, 0x06])
fw_phase = 0

# Version spoofing: set via env IQOS_SPOOF_VERSION="135.4.0" to fake charger version
SPOOF_VERSION = os.environ.get("IQOS_SPOOF_VERSION")  # e.g. "135.4.0"
# Force trigger: set via env IQOS_FORCE_TRIGGER="135.6.0" to call updateFirmware directly
FORCE_TRIGGER = os.environ.get("IQOS_FORCE_TRIGGER")  # e.g. "135.6.0"

print(f"=== BRIDGE CONFIG ===", flush=True)
print(f"  fake_sbl_mode={fake_sbl_mode}, SBL_ID ver={_sbl_ver[0]}.{_sbl_ver[1]}.{_sbl_ver[2]}", flush=True)
print(f"  SPOOF_VERSION={SPOOF_VERSION}, FORCE_TRIGGER={FORCE_TRIGGER}", flush=True)
print(f"  SBL_ID_PAYLOAD={SBL_ID_PAYLOAD.hex().upper()}", flush=True)

def hex_up(d): return d.hex().upper()
def compact(obj): return json.dumps(obj, separators=(',', ':'))

def crc16_scp(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x755B) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c

_CRC8_TABLE = None
def crc8_scp(data: bytes) -> int:
    global _CRC8_TABLE
    if _CRC8_TABLE is None:
        t = bytearray()
        for byte in range(256):
            c = byte
            for _ in range(8):
                c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
            t.append(c)
        _CRC8_TABLE = bytes(t)
    c = 0
    for b in data:
        c = _CRC8_TABLE[c ^ b]
    return c

def strip_usb(raw: bytes) -> bytes:
    if len(raw) > 2 and raw[0] == 0x3F:
        return raw[2:2+raw[1]]
    return raw

def fake_write_ack(tx_hex: str) -> str:
    raw = bytes.fromhex(tx_hex)
    has_usb = raw[0] == 0x3F and len(raw) > 2
    scp = strip_usb(raw) if has_usb else raw
    if len(scp) < 3:
        return ""
    net_hdr = scp[0]
    hdr0 = scp[1]
    hdr1 = scp[2]
    resp_hdr0 = 0x80 | (hdr0 & 0x40) | (hdr0 & 0x10) | (hdr0 & 0x03)
    app = bytes([resp_hdr0, hdr1])
    crc = crc8_scp(app)
    frame = bytes([net_hdr]) + app + bytes([crc])
    if has_usb:
        frame = bytes([0x3F, len(frame)]) + frame
    return frame.hex().upper()

def spoof_charger_version(frame_hex):
    """If SPOOF_VERSION is set, replace version bytes in:
    1. Register 0x0002 extended response (payload[4:7])
    2. cmd=0x000 standard response (14-byte payload, payload[2:5])
    Skipped when fake_sbl_mode is True (SBL identity already set by spoof_sbl_identity).
    """
    if not SPOOF_VERSION or fake_sbl_mode:
        return frame_hex
    parts = SPOOF_VERSION.split(".")
    if len(parts) != 3: return frame_hex
    major, minor, patch = int(parts[0]), int(parts[1]), int(parts[2])

    raw_full = bytes.fromhex(frame_hex) if isinstance(frame_hex, str) else frame_hex
    has_usb = raw_full[0] == 0x3F and len(raw_full) > 2
    raw = bytearray(strip_usb(raw_full) if has_usb else raw_full)
    if len(raw) < 6: return frame_hex
    hdr0 = raw[1]
    if not (hdr0 & 0x80): return frame_hex  # not a response

    if hdr0 & 0x10:
        # Extended frame — check for reg 0x0002
        plen = raw[2]
        if plen < 7: return frame_hex
        payload = raw[3:3+plen]
        reg = (payload[0] << 8) | payload[1]
        if reg != 0x0002: return frame_hex
        old_ver = f"{payload[4]}.{payload[5]}.{payload[6]}"
        payload[4] = major
        payload[5] = minor
        payload[6] = patch
        body = bytes([hdr0, plen]) + bytes(payload)
        crc = crc16_scp(body)
        scp = bytes([raw[0]]) + body + struct.pack('<H', crc)
        if has_usb:
            scp = bytes([0x3F, len(scp)]) + scp
        print(f"  *** VERSION SPOOF reg 0x0002: {old_ver} → {major}.{minor}.{patch} ***", flush=True)
        return scp.hex().upper()
    else:
        # Standard frame — check for cmd=0x000, 14-byte payload (lc=2), type=0x10
        lc = (hdr0 >> 2) & 3
        if lc != 2: return frame_hex  # only 14-byte payloads
        cmd = (hdr0 & 3) | (raw[2] << 2)
        if cmd != 0x000: return frame_hex
        payload = raw[3:3+14]
        if len(payload) < 5: return frame_hex
        if payload[0] != 0x10: return frame_hex  # only charger (APP mode)
        old_ver = f"{payload[2]}.{payload[3]}.{payload[4]}"
        payload[2] = major
        payload[3] = minor
        payload[4] = patch
        raw[3:3+14] = payload
        body = raw[1:-1]  # hdr0 + cmd_byte + payload (without net_hdr and crc)
        crc = crc8_scp(body)
        scp = bytes([raw[0]]) + bytes(body) + bytes([crc])
        if has_usb:
            scp = bytes([0x3F, len(scp)]) + scp
        print(f"  *** VERSION SPOOF cmd 0x000: {old_ver} → {major}.{minor}.{patch} ***", flush=True)
        return scp.hex().upper()

def spoof_sbl_identity(frame_hex):
    """In fake_sbl_mode, replace charger identity with SBL identity.
    Handles both: 1) cmd=0x000 standard (14-byte), 2) extended reg 0x0002."""
    if not fake_sbl_mode:
        return frame_hex
    raw_full = bytes.fromhex(frame_hex) if isinstance(frame_hex, str) else frame_hex
    has_usb = raw_full[0] == 0x3F and len(raw_full) > 2
    raw = bytearray(strip_usb(raw_full) if has_usb else raw_full)
    if len(raw) < 4: return frame_hex
    hdr0 = raw[1]
    if not (hdr0 & 0x80): return frame_hex

    sbl_major = SBL_ID_PAYLOAD[2]
    sbl_minor = SBL_ID_PAYLOAD[3]
    sbl_patch = SBL_ID_PAYLOAD[4]

    if hdr0 & 0x10:
        # Extended frame — check for reg 0x0002
        plen = raw[2]
        if plen < 7: return frame_hex
        payload = raw[3:3+plen]
        reg = (payload[0] << 8) | payload[1]
        if reg != 0x0002: return frame_hex
        if payload[2] != 0x10: return frame_hex
        old_ver = f"{payload[4]}.{payload[5]}.{payload[6]}"
        payload[2] = 0x0F
        payload[4] = sbl_major
        payload[5] = sbl_minor
        payload[6] = sbl_patch
        if len(payload) > 12:
            old_sbl = f"{payload[11]}.{payload[12]}"
            payload[11] = sbl_major
            payload[12] = sbl_minor
            print(f"  *** SPOOFED reg 0x0002 extended: type 0x10→0x0F, ver {old_ver}→{sbl_major}.{sbl_minor}.{sbl_patch}, SBL {old_sbl}→{sbl_major}.{sbl_minor} ***", flush=True)
        raw[3:3+plen] = payload
        body = bytes(raw[1:1+2+plen])
        crc = crc16_scp(body)
        scp = bytes([raw[0]]) + body + struct.pack('<H', crc)
        if has_usb:
            scp = bytes([0x3F, len(scp)]) + scp
        return scp.hex().upper()
    else:
        # Standard frame — cmd=0x000, 14-byte payload
        lc = (hdr0 >> 2) & 3
        cmd = (hdr0 & 3) | (raw[2] << 2)
        size = PAYLOAD_SIZES[lc]
        if cmd != 0x000 or size != 14: return frame_hex
        payload = raw[3:3+size]
        if len(payload) < 5: return frame_hex
        if payload[0] != 0x10: return frame_hex
        old_ver = f"{payload[2]}.{payload[3]}.{payload[4]}"
        new_payload = bytearray(SBL_ID_PAYLOAD)
        app = bytes([hdr0, raw[2]]) + bytes(new_payload)
        crc = crc8_scp(app)
        scp = bytes([raw[0]]) + app + bytes([crc])
        if has_usb:
            scp = bytes([0x3F, len(scp)]) + scp
        new_ver = f"{new_payload[2]}.{new_payload[3]}.{new_payload[4]}"
        print(f"  *** SPOOFED cmd 0x000: 0x10/{old_ver} → 0x0F/{new_ver} ***", flush=True)
        return scp.hex().upper()

def decode_scp_info(raw_in: bytes) -> str:
    raw = strip_usb(raw_in)
    if len(raw) < 4: return f"[too short: {len(raw)}b]"
    hdr0 = raw[1]
    resp = "R" if hdr0 & 0x80 else "W"
    write = "W" if hdr0 & 0x40 else "R"
    err = "E" if hdr0 & 0x20 else ""
    if hdr0 & 0x10:
        length = raw[2]
        payload = raw[3:3+length]
        reg = (payload[0] << 8 | payload[1]) if len(payload) >= 2 else -1
        return f"special reg=0x{reg:04X} {write}{err} {len(payload)}b data={payload[:8].hex()}"
    else:
        lc = (hdr0 >> 2) & 3
        cmd = (hdr0 & 3) | (raw[2] << 2)
        size = PAYLOAD_SIZES[lc]
        payload = raw[3:3+size]
        return f"cmd=0x{cmd:03X} {write}{err} {size}b data={payload[:8].hex()}"

# --- Auth ---
TOKEN_DIR = os.path.expanduser("~/.cache/iqos-bridge")
TOKEN_FILE = os.path.join(TOKEN_DIR, "uam_tokens.json")

def get_oauth_token():
    username = os.environ.get("IQOS_USERNAME")
    password = os.environ.get("IQOS_PASSWORD")
    client_secret = os.environ.get("IQOS_CLIENT_SECRET", "")
    if not username or not password or not client_secret:
        print("ERROR: Set IQOS_USERNAME, IQOS_PASSWORD and IQOS_CLIENT_SECRET env vars", flush=True); sys.exit(1)
    import urllib.parse
    basic = base64.b64encode(f"user-api-mobile:{client_secret}".encode()).decode()
    body = urllib.parse.urlencode({
        "grant_type": "password", "username": username, "password": password,
        "scope": "offline_access profile user-api", "client_id": "user-api-mobile"
    }).encode()
    r = urllib.request.Request("https://pmi.rrp-backend.com/auth/connect/token", data=body, method="POST")
    r.add_header("Authorization", f"Basic {basic}"); r.add_header("Content-Type", "application/x-www-form-urlencoded")
    locale = os.environ.get("IQOS_LOCALE", "it")
    market = os.environ.get("IQOS_MARKET", "IT")
    r.add_header("Accept", "application/json"); r.add_header("a", "IQOSCONNECTP1")
    r.add_header("v", "IQOS Connect 5.77.10 STORE"); r.add_header("l", locale); r.add_header("m", market)
    with urllib.request.urlopen(r) as rr: return json.loads(rr.read())

def get_uam_token(access_token, codentify):
    body = json.dumps({"assets": [{"id": codentify}]}).encode()
    r = urllib.request.Request("https://it.rrp-backend.com/consumer/v5/UamToken", data=body, method="POST")
    r.add_header("Authorization", f"Bearer {access_token}"); r.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(r) as rr: return json.loads(rr.read())

CODENTIFY = os.environ.get("IQOS_CODENTIFY", "")
if not CODENTIFY:
    print("ERROR: Set IQOS_CODENTIFY env var (device tracking code)", flush=True); sys.exit(1)

# Step 1: OAuth login
print("=== Step 1: OAuth login ===", flush=True)
tok = get_oauth_token()
print(f"  OAuth OK (expires_in={tok.get('expires_in')})", flush=True)

# Step 2: UAM token (also discovers asset UUID from JWT)
print("\n=== Step 2: UAM token ===", flush=True)
uam = get_uam_token(tok['access_token'], CODENTIFY)
at, ak = uam["AuthToken"], uam["UamApiKey"]

# Extract asset UUID from JWT claims
ASSET = os.environ.get("IQOS_ASSET_ID", "")
if not ASSET:
    for asset_info in uam.get("Assets", []):
        if asset_info.get("id") == CODENTIFY or asset_info.get("idType") == "TRACKING":
            ASSET = asset_info.get("assetId", "")
            break
if not ASSET:
    print(f"ERROR: Could not find asset UUID for codentify {CODENTIFY}", flush=True)
    print(f"UamToken Assets: {uam.get('Assets')}", flush=True)
    sys.exit(1)

print(f"  codentify={CODENTIFY}", flush=True)
print(f"  asset_id={ASSET}", flush=True)

os.makedirs(TOKEN_DIR, mode=0o700, exist_ok=True)
fd_t = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd_t, 'w') as f: json.dump({"id_token": at, "api_key": ak, "asset": ASSET}, f)
hdrs = {"id_token": at, "X-API-Key": ak, "Content-Type": "application/json"}
print(f"  UAM token OK", flush=True)

# Step 3: Check status (non-fatal — device may never have connected via UAM)
print("\n=== Step 3: Initial status ===", flush=True)
try:
    r = urllib.request.Request(f"{UAM}/asset/{ASSET}/device/connectivity/status", method="GET")
    for k,v in hdrs.items(): r.add_header(k,v)
    with urllib.request.urlopen(r) as rr: s = json.loads(rr.read())
    print(f"  Status: {json.dumps(s)}", flush=True)
except Exception as e:
    print(f"  Status check failed (expected for first connection): {e}", flush=True)

# --- USB via pyusb (bypass kernel HID driver for 0x40 support) ---
USB_PATH = "1-1"
USB_VENDOR = 0x2759
USB_PRODUCT = 0x0003
ep_out = None  # pyusb interrupt OUT endpoint
ep_in = None   # pyusb interrupt IN endpoint
usb_dev = None # pyusb device

def find_hidraw():
    for name in sorted(os.listdir("/sys/class/hidraw")):
        try:
            with open(f"/sys/class/hidraw/{name}/device/uevent") as f:
                if VENDOR_ID in f.read(): return f"/dev/{name}"
        except: continue

def usb_pyusb_init():
    """Initialize pyusb connection, detach kernel driver."""
    global ep_out, ep_in, usb_dev
    usb_dev = usb.core.find(idVendor=USB_VENDOR, idProduct=USB_PRODUCT)
    if usb_dev is None:
        return False
    if usb_dev.is_kernel_driver_active(0):
        usb_dev.detach_kernel_driver(0)
    try:
        usb_dev.set_configuration()
    except usb.core.USBError:
        pass
    cfg = usb_dev.get_active_configuration()
    intf = cfg[(0, 0)]
    for ep in intf:
        d = usb.util.endpoint_direction(ep.bEndpointAddress)
        if d == usb.util.ENDPOINT_OUT:
            ep_out = ep
        elif d == usb.util.ENDPOINT_IN:
            ep_in = ep
    return ep_out is not None and ep_in is not None

def usb_pyusb_cleanup():
    """Reattach kernel driver."""
    global usb_dev
    if usb_dev:
        try:
            usb.util.dispose_resources(usb_dev)
            usb_dev.attach_kernel_driver(0)
        except: pass

def reset_usb_endpoint():
    import subprocess
    auth = f"/sys/bus/usb/devices/{USB_PATH}/authorized"
    try:
        subprocess.run(["sudo", "tee", auth], input=b"0", capture_output=True, timeout=5)
        time.sleep(2)
        subprocess.run(["sudo", "tee", auth], input=b"1", capture_output=True, timeout=5)
        time.sleep(1)
        print("  USB endpoint reset via sysfs authorized toggle", flush=True)
        return True
    except Exception as e:
        print(f"  USB endpoint reset failed: {e}", flush=True)
        return False

def usb_drain_pyusb():
    while True:
        try:
            ep_in.read(64, timeout=10)
        except (usb.core.USBTimeoutError, usb.core.USBError):
            break

def usb_read_pyusb(timeout_ms=2000):
    """Read one report via pyusb interrupt IN. Returns (report_id, length, data) or None."""
    try:
        rpt = bytes(ep_in.read(64, timeout=timeout_ms))
    except usb.core.USBTimeoutError:
        return None
    except usb.core.USBError:
        return None
    if not rpt or len(rpt) < 2:
        return None
    return (rpt[0], rpt[1], rpt[2:2+min(rpt[1], len(rpt)-2)])

def usb_exchange(fd_unused, frame_hex, timeout=2.0):
    """Send SCP frame via 0x3F and read response. fd_unused kept for API compat."""
    raw = bytes.fromhex(frame_hex)
    if raw[0] == 0x3F and len(raw) >= 2:
        scp = raw[2:2+raw[1]]
    else:
        scp = raw
    report = bytes([0x3F, len(scp)]) + scp
    report = report.ljust(USB_REPORT_LEN, b'\x00')
    usb_drain_pyusb()
    try:
        ep_out.write(report)
    except usb.core.USBError as e:
        print(f"  usb_exchange: write failed: {e}", flush=True)
        return None
    result = usb_read_pyusb(int(timeout * 1000))
    if result is None:
        return None
    rid, length, data = result
    if rid == 0x3F:
        time.sleep(0.03); usb_drain_pyusb()
        full_report = bytes([0x3F, length]) + bytes(data)
        if len(full_report) >= 4 and (full_report[3] >> 4) & 1:
            return bytes(data)
        return full_report
    elif rid == 0x40:
        remaining = data[0]; buf = bytearray(data[1:])
        if remaining < 0xC0:
            for _ in range(remaining & 0x7F):
                chunk = usb_read_pyusb(2000)
                if chunk is None: break
                buf.extend(chunk[2][1:])
                if chunk[2][0] == 0: break
        time.sleep(0.03); usb_drain_pyusb()
        return bytes(buf)
    else:
        time.sleep(0.03); usb_drain_pyusb()
        return bytes([rid, length]) + bytes(data)

def usb_exchange_robust(frame_hex, timeout=2.0):
    global ep_out, ep_in, usb_dev
    result = usb_exchange(None, frame_hex, timeout)
    if result is not None:
        return result
    print("  Attempting USB reconnect via pyusb...", flush=True)
    usb_pyusb_cleanup()
    time.sleep(2)
    if usb_pyusb_init():
        print("  pyusb reconnected, retrying...", flush=True)
        return usb_exchange(None, frame_hex, timeout)
    return None

def usb_send_0x40_segmented(scp_data, timeout_ms=5000):
    """Send SCP data via 0x40 segmented writes (Windows DLL format).
    Returns response bytes or None on timeout."""
    max_data = 61  # 64 - report_id - length - ctrl
    n_segs = (len(scp_data) + max_data - 1) // max_data
    usb_drain_pyusb()
    offset = 0
    for i in range(n_segs):
        remaining = n_segs - 1 - i
        chunk = scp_data[offset:offset + max_data]
        offset += len(chunk)
        ctrl = (0x80 if i == 0 else 0x00) | remaining
        payload_len = 1 + len(chunk)
        report = bytes([0x40, payload_len, ctrl]) + chunk
        report = report.ljust(USB_REPORT_LEN, b'\x00')
        try:
            ep_out.write(report)
        except usb.core.USBError as e:
            print(f"  0x40 write error at seg {i}: {e}", flush=True)
            return None
        if i < n_segs - 1:
            time.sleep(0.002)
    # Read response (may come on 0x3F or 0x40)
    result = usb_read_pyusb(timeout_ms)
    if result is None:
        return None
    rid, length, data = result
    if rid == 0x3F:
        full = bytes([0x3F, length]) + bytes(data)
        time.sleep(0.01); usb_drain_pyusb()
        return full
    elif rid == 0x40:
        rem = data[0]; buf = bytearray(data[1:])
        if rem < 0xC0:
            for _ in range(rem & 0x7F):
                cr = usb_read_pyusb(2000)
                if cr is None: break
                buf.extend(cr[2][1:])
                if cr[2][0] == 0: break
        time.sleep(0.01); usb_drain_pyusb()
        return bytes(buf)
    return bytes([rid, length]) + bytes(data)

def usb_exchange_extended(fd_local, scp_hex, timeout=5.0):
    """Send SCP frame: use 0x3F for small frames, 0x40 segmented for large ones."""
    scp = bytes.fromhex(scp_hex)
    if len(scp) <= 62:
        # Fits in 0x3F
        report = bytes([0x3F, len(scp)]) + scp
        report = report.ljust(USB_REPORT_LEN, b'\x00')
        usb_drain_pyusb()
        try:
            ep_out.write(report)
        except usb.core.USBError as e:
            print(f"  usb_exchange_extended: write failed: {e}", flush=True)
            return None
        result = usb_read_pyusb(int(timeout * 1000))
        if result is None:
            return None
        rid, length, data = result
        if rid == 0x3F:
            full = bytes([0x3F, length]) + bytes(data)
            time.sleep(0.01); usb_drain_pyusb()
            return full
        elif rid == 0x40:
            rem = data[0]; buf = bytearray(data[1:])
            if rem < 0xC0:
                for _ in range(rem & 0x7F):
                    cr = usb_read_pyusb(2000)
                    if cr is None: break
                    buf.extend(cr[2][1:])
                    if cr[2][0] == 0: break
            time.sleep(0.01); usb_drain_pyusb()
            return bytes(buf)
        return bytes([rid, length]) + bytes(data)
    else:
        # Large frame: use 0x40 segmented
        return usb_send_0x40_segmented(scp, int(timeout * 1000))


def usb_reconnect(timeout_s=30, expect_app_mode=False):
    """Wait for USB HID device to reconnect after reboot via pyusb.
    If expect_app_mode=True, waits for type=0x10 (APP mode), retries USB reset if SBL.
    Returns (True, type_byte) on success, (False, None) on timeout."""
    global fd, ep_out, ep_in, usb_dev
    usb_pyusb_cleanup()

    print(f"  USB reconnect: waiting up to {timeout_s}s (expect_app={expect_app_mode})...", flush=True)
    detected_type = None
    for sec in range(timeout_s):
        time.sleep(1)
        if usb_pyusb_init():
            try:
                time.sleep(0.5)
                test = usb_exchange(fd, "3F04C0000000", timeout=2.0)
                if test is not None:
                    scp_test = strip_usb(test)
                    type_byte = 0xFF
                    ver = "?"
                    if len(scp_test) > 3:
                        hdr0 = scp_test[1]
                        lc = (hdr0 >> 2) & 3
                        payload = scp_test[3:3+PAYLOAD_SIZES[lc]] if not (hdr0 & 0x10) else scp_test[3:]
                        type_byte = payload[0] if payload else 0xFF
                        ver = f"{payload[2]}.{payload[3]}.{payload[4]}" if len(payload) >= 5 else "?"
                    detected_type = type_byte
                    print(f"  USB reconnect: type=0x{type_byte:02X} ver={ver} after {sec+1}s", flush=True)

                    if expect_app_mode and type_byte == 0x0F:
                        print(f"  Device still in SBL mode — forcing USB reset to trigger APP boot...", flush=True)
                        usb_pyusb_cleanup()
                        reset_usb_endpoint()
                        time.sleep(3)
                        continue

                    return (True, type_byte)
            except Exception:
                usb_pyusb_cleanup()
        if sec % 5 == 4:
            print(f"  USB reconnect: {sec+1}s elapsed, trying reset...", flush=True)
            usb_pyusb_cleanup()
            reset_usb_endpoint()

    print(f"  USB reconnect FAILED after {timeout_s}s! (last type=0x{detected_type:02X})" if detected_type is not None
          else f"  USB reconnect FAILED after {timeout_s}s! (device never appeared)", flush=True)
    return (False, detected_type)


def real_sbl_flash(fw_json, rid, token_val, client_mqtt, topic):
    """Perform real SBL flash on device via USB.
    Device must already be in SBL mode.
    Returns True on success, False on failure (device stays in SBL mode)."""
    global fd

    sp = fw_json.get('start_programming', {})
    ep = fw_json.get('end_programming', {})
    pblocks = fw_json.get('program_blocks', [])
    polling = fw_json.get('status_polling', {})

    poll_read = polling.get('read', '')
    poll_busy = polling.get('busy', '').upper()
    poll_success = polling.get('success', '').upper()
    poll_max = polling.get('counter', 25)
    poll_delay_s = polling.get('delay', 200) / 1000.0

    total_steps = len(pblocks) + 2

    # --- Pre-flight checks ---
    if not sp.get('f'):
        print("  [FLASH] ABORT: missing start_programming frame", flush=True); return False
    if not ep.get('f'):
        print("  [FLASH] ABORT: missing end_programming frame", flush=True); return False
    if not pblocks:
        print("  [FLASH] ABORT: no program_blocks", flush=True); return False
    for idx, pb in enumerate(pblocks):
        if not pb.get('f'):
            print(f"  [FLASH] ABORT: program_block[{idx}] missing 'f' frame", flush=True); return False

    total_bytes = sum(len(pb['f']) // 2 for pb in pblocks)
    print(f"  [FLASH] Pre-flight OK: {len(pblocks)} blocks, {total_bytes} bytes SCP data", flush=True)

    def publish_progress(n_data):
        if n_data:
            msg = compact({"request_id": rid, "token": token_val, "type": 12,
                           "communication_interface": "usb", "data": n_data})
            client_mqtt.publish(topic, msg.encode(), qos=0)

    def check_response(resp_bytes, expected_v_hex, label):
        """Check USB response for errors. Returns 'OK', 'ERROR', or 'MISMATCH'."""
        if resp_bytes is None:
            print(f"  [FLASH] {label}: TIMEOUT", flush=True)
            return "TIMEOUT"
        resp_scp = strip_usb(resp_bytes) if (len(resp_bytes) > 2 and resp_bytes[0] == 0x3F) else resp_bytes
        resp_hex = resp_scp.hex().upper()
        if len(resp_scp) > 1 and resp_scp[1] & 0x20:
            print(f"  [FLASH] {label}: ERROR bit set → {resp_hex}", flush=True)
            return "ERROR"
        if expected_v_hex and resp_hex != expected_v_hex.upper():
            return "MISMATCH"
        return "OK"

    def poll_status():
        if not poll_read:
            return True
        for attempt in range(poll_max):
            resp = usb_exchange_extended(fd, poll_read, timeout=2.0)
            if resp is None:
                time.sleep(poll_delay_s); continue
            resp_scp = strip_usb(resp) if (len(resp) > 2 and resp[0] == 0x3F) else resp
            resp_hex = resp_scp.hex().upper()
            if resp_hex == poll_success:
                return True
            if resp_hex == poll_busy:
                time.sleep(poll_delay_s); continue
            print(f"    Poll unexpected: {resp_hex}", flush=True)
            time.sleep(poll_delay_s)
        return False

    # --- 1. start_programming ---
    print(f"\n  [FLASH] === start_programming ===", flush=True)
    resp = usb_exchange_extended(fd, sp['f'], timeout=5.0)
    status = check_response(resp, sp.get('v'), "start_programming")
    if status in ("TIMEOUT", "ERROR"):
        print(f"  [FLASH] ABORT at start_programming ({status})", flush=True)
        return False
    if status == "MISMATCH":
        resp_scp = strip_usb(resp) if (len(resp) > 2 and resp[0] == 0x3F) else resp
        print(f"  [FLASH] start_programming response: {resp_scp.hex().upper()}", flush=True)
        print(f"  [FLASH] expected:                   {sp.get('v', '?').upper()}", flush=True)
    publish_progress(sp.get('n'))
    print(f"  [1/{total_steps}] START_PROGRAMMING sent", flush=True)

    # --- 1b. Poll until device is ready for programming ---
    if status == "MISMATCH":
        resp_scp = strip_usb(resp) if (len(resp) > 2 and resp[0] == 0x3F) else resp
        if resp_scp.hex().upper()[6:-4] == poll_busy[6:-4]:
            print(f"  [FLASH] Device BUSY after start_programming — polling until ready...", flush=True)
            if not poll_status():
                print(f"  [FLASH] ABORT: device never became ready after start_programming", flush=True)
                return False
            print(f"  [FLASH] Device ready for programming ✓", flush=True)
        else:
            print(f"  [FLASH] MISMATCH but not BUSY — continuing anyway", flush=True)

    # --- 2. program_blocks (v18: original cloud frames via 0x40 segmented) ---
    print(f"  [FLASH] sending {len(pblocks)} cloud frames via 0x40 segmented", flush=True)
    errors = 0
    for i, pb in enumerate(pblocks):
        frame = bytes.fromhex(pb['f'])
        for retry in range(4):
            if retry > 0:
                time.sleep(0.1 * retry)
            resp = usb_exchange_extended(fd, pb['f'], timeout=5.0)
            if resp is None:
                if retry < 3: continue
                errors += 1
                print(f"  [FLASH] Block {i}: TIMEOUT after retries (errors: {errors})", flush=True)
                break
            resp_scp = strip_usb(resp) if (len(resp) > 2 and resp[0] == 0x3F) else resp
            if len(resp_scp) > 1 and resp_scp[1] & 0x20:
                if retry < 3: continue
                errors += 1
                print(f"  [FLASH] Block {i}: ERROR {resp_scp.hex().upper()} (errors: {errors})", flush=True)
                break
            if i == 0:
                print(f"  [FLASH] ✓ Block 0 ACCEPTED via 0x40: {resp_scp.hex().upper()}", flush=True)
            break

        if errors > 10:
            print(f"  [FLASH] ABORT: too many errors ({errors})", flush=True)
            return False

        if i % 20 == 0 or i == len(pblocks) - 1:
            pct = (i + 1) * 100 // len(pblocks)
            print(f"  [FLASH] Block {i+1}/{len(pblocks)} ({pct}%)", flush=True)

        if 'n' in pb:
            publish_progress(pb['n'])

    # --- 3. end_programming ---
    print(f"\n  [FLASH] === end_programming ===", flush=True)
    resp = usb_exchange_extended(fd, ep['f'], timeout=10.0)
    status = check_response(resp, ep.get('v'), "end_programming")
    if status in ("TIMEOUT", "ERROR"):
        print(f"  [FLASH] ABORT at end_programming ({status})", flush=True)
        return False
    if status == "MISMATCH":
        resp_scp = strip_usb(resp) if (len(resp) > 2 and resp[0] == 0x3F) else resp
        print(f"  [FLASH] end_programming response: {resp_scp.hex().upper()}", flush=True)
    publish_progress(ep.get('n'))
    print(f"  [{total_steps}/{total_steps}] END_PROGRAMMING 100%", flush=True)

    # --- 4. Final status poll ---
    print(f"  [FLASH] Polling final status...", flush=True)
    if poll_status():
        print(f"  [FLASH] Final status: SUCCESS", flush=True)
    else:
        print(f"  [FLASH] WARNING: final status poll did not confirm success", flush=True)

    print(f"\n  [FLASH] *** SBL FLASH COMPLETE: {len(pblocks)} blocks, {errors} errors ***\n", flush=True)
    return errors == 0


def check_status():
    r = urllib.request.Request(f"{UAM}/asset/{ASSET}/device/connectivity/status", method="GET")
    for k,v in hdrs.items(): r.add_header(k,v)
    with urllib.request.urlopen(r) as rr: return json.loads(rr.read())

def check_firmware_update():
    r = urllib.request.Request(f"{UAM}/asset/{ASSET}/device/firmwareUpdateAvailability", method="GET")
    for k,v in hdrs.items(): r.add_header(k,v)
    with urllib.request.urlopen(r) as rr: return json.loads(rr.read())

def trigger_firmware_update(fw_version, engine_ver=None, ble_ver=None):
    body = {"firmwareVersion": fw_version}
    assoc = {}
    if engine_ver: assoc["engine"] = {"firmwareVersion": engine_ver}
    if ble_ver: assoc["BLE"] = {"firmwareVersion": ble_ver}
    if assoc: body["associatedFirmwareVersions"] = assoc
    data = json.dumps(body).encode()
    r = urllib.request.Request(f"{UAM}/asset/{ASSET}/device/actions/updateFirmware",
                               data=data, method="POST")
    for k,v in hdrs.items(): r.add_header(k,v)
    r.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(r) as rr: return json.loads(rr.read())

# Step 4: MQTT credentials
print("\n=== Step 4: MQTT credentials ===", flush=True)
r = urllib.request.Request(f"{UAM}/asset/{ASSET}/device/connectivity/connect", method="GET")
for k,v in hdrs.items(): r.add_header(k,v)
with urllib.request.urlopen(r) as rr: creds = json.loads(rr.read())

print(f"  serialNumber: '{creds.get('serialNumber')}'", flush=True)
print(f"  endpoint: {creds.get('endpoint')}", flush=True)
print(f"  topicPub: {creds.get('topicPublish')}", flush=True)
print(f"  topicSub: {creds.get('topicSubscribe')}", flush=True)

# Step 5: USB via pyusb (bypass kernel HID driver for 0x40 support)
print("\n=== Step 5: USB device (pyusb) ===", flush=True)
fd = None  # kept for API compat — pyusb uses global ep_out/ep_in
if not usb_pyusb_init():
    print("ERROR: no USB device via pyusb"); sys.exit(1)
print(f"  pyusb: EP OUT=0x{ep_out.bEndpointAddress:02X} EP IN=0x{ep_in.bEndpointAddress:02X}", flush=True)

scp_test = usb_exchange(fd, "3F04C0000000")
if scp_test is not None:
    print(f"  USB test OK: {hex_up(scp_test)}", flush=True)
else:
    print("WARNING: device not responding — press button to wake! Continuing...", flush=True)

# Step 6: MQTT connect
print("\n=== Step 6: MQTT connect ===", flush=True)
import paho.mqtt.client as mqtt

topic_pub = creds['topicPublish']
topic_sub = creds['topicSubscribe']
api_serial = creds.get('serialNumber', '')
endpoint = creds['endpoint']
token = creds['authToken']['token']

print(f"  client_id='{api_serial}', transport=websockets", flush=True)

client = mqtt.Client(
    callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
    client_id=api_serial,
    transport="websockets",
    protocol=mqtt.MQTTv311,
    clean_session=True
)
client.tls_set(cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS_CLIENT)
client.ws_set_options(path=f"/mqtt?{token}", headers={})

msg_queue = []
connected_event = threading.Event()
subscribed_event = threading.Event()

def on_connect(client, userdata, flags, rc, properties=None):
    print(f"CONNACK rc={rc}", flush=True)
    if rc == 0:
        connected_event.set()
        client.subscribe(topic_sub, qos=1)

def on_subscribe(client, userdata, mid, reason_codes, properties=None):
    print(f"SUBACK OK", flush=True)
    subscribed_event.set()

def on_message(client, userdata, msg):
    msg_queue.append(msg.payload)

def on_disconnect(client, userdata, flags, rc, properties=None):
    print(f"DISCONNECTED rc={rc}", flush=True)

client.on_connect = on_connect
client.on_subscribe = on_subscribe
client.on_message = on_message
client.on_disconnect = on_disconnect

client.connect(endpoint, port=443, keepalive=900)
client.loop_start()

if not connected_event.wait(timeout=10):
    print("ERROR: connection timeout!", flush=True); client.loop_stop(); usb_pyusb_cleanup(); sys.exit(1)
if not subscribed_event.wait(timeout=10):
    print("ERROR: subscribe timeout!", flush=True); client.loop_stop(); usb_pyusb_cleanup(); sys.exit(1)

time.sleep(1.0)

# Wait for device to wake
print("\n*** PRESS THE DEVICE BUTTON NOW! Waiting for USB response... ***", flush=True)
for _wait in range(60):
    _test = usb_exchange(fd, "3F04C0000000")
    if _test is not None:
        print(f"Device awake! ({hex_up(_test)[:40]}...)", flush=True)
        break
    if _wait % 10 == 9:
        print(f"  Still waiting... ({_wait+1}s) — press button!", flush=True)
        usb_pyusb_cleanup()
        reset_usb_endpoint()
        time.sleep(1)
        usb_pyusb_init()
    time.sleep(1)
else:
    print("WARNING: device never responded after 60s — publishing CONNECTED anyway", flush=True)

# Publish CONNECTED with ALL fields from DLL analysis (fcn.6cf64ca0 in scp_cloud_sdk_core.dll)
connected_msg = compact({
    "request_id": None, "token": None, "type": 0,
    "communication_interface": "usb",
    "success": True,
    "cm_version": "1.9.0",
    "MW_version": "1.25.1",
    "data": {"frames": []},
    "SDKcapabilities": {"supportExtended": True, "supportPriority": True, "supportCancellation": True}
})
client.publish(topic_pub, connected_msg.encode(), qos=0)
print(f"Published CONNECTED (type=0) — cm_version=1.9.0, success=true, MW_version=1.25.1", flush=True)

time.sleep(1.0)
try:
    st = check_status()
    print(f"Status: {st.get('status')}", flush=True)
except Exception as e:
    print(f"Status check failed: {e}", flush=True)

# Main loop — CAPTURE ONLY
start = time.time()
fw_checked = False
fw_retry_at = 0
fw_captured = []
print("\n" + "="*60, flush=True)
print("CAPTURE-ONLY MODE — no flashing, no rebooting", flush=True)
print("="*60, flush=True)
print("Waiting for cloud messages...\n", flush=True)

while time.time() - start < 900:
    if msg_queue:
        payload = msg_queue.pop(0)
        try: cloud = json.loads(payload)
        except: print(f"Binary payload ({len(payload)}b)", flush=True); continue

        mtype = cloud.get("type")
        rid = cloud.get("request_id", "?")
        elapsed = time.time() - start
        print(f"\n<<< Cloud type={mtype} (t={elapsed:.1f}s) rid={rid}", flush=True)

        if mtype == 1:
            # Type=1: probe/identification — forward to device (reads only)
            cf = cloud.get("conditional_frames")
            if cf:
                initial = cf["initial_frame"]
                mc = cf.get("mask_check", {})
                offset = mc.get("offset", 0)
                mask = int(mc.get("mask", "0x00"), 16)

                print(f"  TX initial: {initial} [{decode_scp_info(bytes.fromhex(initial))}]", flush=True)
                scp_i = usb_exchange_robust(initial, timeout=2.0)
                if scp_i is None:
                    print("  ERROR: no response!", flush=True); continue
                print(f"  RX: {hex_up(scp_i)} [{decode_scp_info(scp_i)}]", flush=True)

                check_byte = scp_i[offset] if offset < len(scp_i) else 0
                matched = bool(check_byte & mask)
                print(f"  Mask: scp[{offset}]=0x{check_byte:02X} & 0x{mask:02X} → {'MATCH' if matched else 'NO MATCH'}", flush=True)

                if matched:
                    frames = cf.get("if_match_frames", [])
                    branch = "match_frames"
                else:
                    frames = cf.get("if_no_match_frames", [])
                    branch = "no_match_frames"

                print(f"  Branch: {branch} ({len(frames)} frames)", flush=True)
                responses = [""] * len(frames)
                for i, fhex in enumerate(frames):
                    print(f"  [{i+1}/{len(frames)}] TX: {fhex} [{decode_scp_info(bytes.fromhex(fhex))}]", flush=True)
                    scp_resp = usb_exchange_robust(fhex, timeout=2.0)
                    if scp_resp is not None:
                        resp_hex = hex_up(scp_resp)
                        print(f"           RX: {resp_hex} [{decode_scp_info(scp_resp)}]", flush=True)
                        resp_hex = spoof_sbl_identity(resp_hex)
                        resp_hex = spoof_charger_version(resp_hex)
                        responses[i] = resp_hex
                    else:
                        print(f"           TIMEOUT", flush=True)

                response = {
                    "request_id": rid, "token": cloud.get("token"), "type": 1,
                    "communication_interface": "usb",
                    "data": {"MW_version": "1.25.1"},
                    "initial_frame": initial,
                    branch: responses
                }
                rjson = compact(response)
                print(f">>> Published type=1 response ({len(rjson)} chars)", flush=True)
                time.sleep(0.5)
                client.publish(topic_pub, rjson.encode(), qos=0)

            elif "frames" in cloud:
                frames = cloud["frames"]
                print(f"  Simple frames ({len(frames)})", flush=True)
                responses = [""] * len(frames)
                for i, fhex in enumerate(frames):
                    print(f"  [{i+1}/{len(frames)}] TX: {fhex} [{decode_scp_info(bytes.fromhex(fhex))}]", flush=True)
                    scp_resp = usb_exchange_robust(fhex, timeout=2.0)
                    if scp_resp is not None:
                        resp_hex = hex_up(scp_resp)
                        print(f"           RX: {resp_hex} [{decode_scp_info(scp_resp)}]", flush=True)
                        resp_hex = spoof_sbl_identity(resp_hex)
                        resp_hex = spoof_charger_version(resp_hex)
                        responses[i] = resp_hex
                    else:
                        print(f"           TIMEOUT", flush=True)
                response = {
                    "request_id": rid, "token": cloud.get("token"), "type": mtype,
                    "communication_interface": "usb",
                    "data": {"MW_version": "1.25.1"},
                    "frames": responses
                }
                rjson = compact(response)
                print(f">>> Published type={mtype} response ({len(rjson)} chars)", flush=True)
                client.publish(topic_pub, rjson.encode(), qos=0)
            else:
                print(f"  type=1 no frames/cf: keys={list(cloud.keys())}", flush=True)
                print(f"  Full: {json.dumps(cloud)[:500]}", flush=True)

        elif mtype == 10:
            # Type=10: FIRMWARE DELIVERY — capture URL + download, do NOT flash
            d = cloud.get("data", {})
            dl_url = d.get("download_url")
            blocks = d.get("blocks_count")
            target = d.get("target")
            pkg = d.get("package_type")
            retry = d.get("retry")
            print(f"  *** FIRMWARE DELIVERY #{len(fw_captured)+1}! ***", flush=True)
            print(f"  download_url: {dl_url}", flush=True)
            print(f"  blocks_count: {blocks}, target: {target}, package_type: {pkg}, retry: {retry}", flush=True)
            print(f"  Full type=10 data: {json.dumps(d)[:500]}", flush=True)
            print(f"  Full cloud msg: {json.dumps(cloud)[:800]}", flush=True)
            if dl_url:
                print(f"  Downloading firmware JSON...", flush=True)
                try:
                    r_fw = urllib.request.Request(dl_url, method="GET")
                    r_fw.add_header("Accept", "*/*")
                    with urllib.request.urlopen(r_fw) as rr_fw:
                        fw_data = rr_fw.read()
                    safe_target = re.sub(r'[^A-Za-z0-9_.-]', '_', str(target or 'unknown'))
                    captures_dir = os.path.join(os.path.dirname(__file__), "..", "work", "captures")
                    fw_save = os.path.join(captures_dir, f"firmware_{safe_target}_{time.strftime('%Y%m%d_%H%M%S')}.json")
                    os.makedirs(os.path.dirname(fw_save), exist_ok=True)
                    with open(fw_save, 'wb') as f: f.write(fw_data)
                    print(f"  SAVED firmware ({len(fw_data)} bytes) → {fw_save}", flush=True)
                    fw_captured.append({"target": target, "pkg": pkg, "file": fw_save, "url": dl_url})
                    try:
                        fw_json = json.loads(fw_data)
                        pblocks = fw_json.get("program_blocks", [])
                        print(f"  program_blocks: {len(pblocks)}", flush=True)
                    except: pass
                except Exception as e:
                    print(f"  Download ERROR: {e}", flush=True)
                    import traceback; traceback.print_exc()
            # Respond success but do NOT forward any frames to device
            if "frames" in cloud:
                print(f"  Also has frames ({len(cloud['frames'])}) — NOT forwarding to device (capture only)", flush=True)
            response_fw = {
                "request_id": rid, "token": cloud.get("token"), "type": 10,
                "communication_interface": "usb",
                "data": {"success": True, "cm_version": "1.9.0"}
            }
            rjson = compact(response_fw)
            print(f">>> Published type=10 response (success — CAPTURE ONLY, no flash)", flush=True)
            client.publish(topic_pub, rjson.encode(), qos=0)
            print(f"  Total firmwares captured: {len(fw_captured)}", flush=True)

        elif mtype == 11:
            # CAPTURE-ONLY: ALWAYS fake type=11 — never reboot the device
            phase_label = "APP phase" if sbl_phase_done else "SBL phase"
            print(f"  *** TYPE=11 — FAKED ({phase_label}, capture-only) ***", flush=True)
            responses_11 = []
            if "frames" in cloud:
                for i, fhex in enumerate(cloud["frames"]):
                    responses_11.append(fake_write_ack(fhex))
                    print(f"  [{i+1}/{len(cloud['frames'])}] FAKED: {fhex[:40]}...", flush=True)
            response = {
                "request_id": rid, "token": cloud.get("token"), "type": 11,
                "communication_interface": "usb",
                "success": True,
                "cm_version": "1.9.0",
                "data": {"MW_version": "1.25.1"},
                "frames": responses_11
            }
            client.publish(topic_pub, compact(response).encode(), qos=0)
            print(f">>> Published type=11 response (FAKED — device NOT rebooted)", flush=True)
            sbl_reboot_done = True
            if fake_sbl_mode:
                fake_sbl_mode = False
                fw_phase = max(fw_phase, 1)
                print(f"  SBL→APP transition: fake_sbl_mode=False, fw_phase={fw_phase} (now reports APP identity with SPOOF_VERSION)", flush=True)
            else:
                fake_sbl_mode = True
                fw_phase = max(fw_phase, 2)
                print(f"  APP→SBL transition: fake_sbl_mode=True, fw_phase={fw_phase} (now reports SBL identity)", flush=True)

        elif mtype == 12:
            # Type=12: FLASH — always BLOCKED (flash is bridge-driven, not cloud-driven)
            print(f"  *** TYPE=12 (FLASH) — BLOCKED (bridge handles flash internally) ***", flush=True)
            flash_responses = []
            if "frames" in cloud:
                frames_data = cloud["frames"]
                n_frames = len(frames_data)
                print(f"  Flash frames: {n_frames} (all fake ack — NOT sent to device)", flush=True)
                for i, fhex in enumerate(frames_data):
                    ack = fake_write_ack(fhex) if fhex else ""
                    flash_responses.append(ack)
                    if i % 20 == 0 or i == n_frames - 1:
                        print(f"  [{i+1}/{n_frames}] FAKE ACK", flush=True)
            response_fw = {
                "request_id": rid, "token": cloud.get("token"), "type": 12,
                "communication_interface": "usb",
                "success": True,
                "cm_version": "1.9.0",
                "data": {"status": {"success": True, "step": "FWU_REBOOT"}},
                "frames": flash_responses
            }
            rjson = compact(response_fw)
            print(f">>> Published type=12 response (FAKED)", flush=True)
            client.publish(topic_pub, rjson.encode(), qos=0)
            if fake_sbl_mode and fw_captured:
                fake_sbl_mode = False
                sbl_reboot_done = True
                fw_phase = max(fw_phase, 1)
                print(f"  SBL→APP transition via type=12: fake_sbl_mode=False, fw_phase={fw_phase}", flush=True)

        elif mtype == 30:
            # Type=30: system status — forward (read-only)
            d = cloud.get("data", {})
            ss = d.get("system_status", {})
            fhex = ss.get("frame")
            if fhex:
                print(f"  system_status frame: {fhex}", flush=True)
                scp_resp = usb_exchange_robust(fhex)
                if scp_resp is not None:
                    resp = {
                        "request_id": rid, "token": cloud.get("token"), "type": 30,
                        "communication_interface": "usb",
                        "data": {"system_status": {"frame": hex_up(scp_resp)}}
                    }
                    rjson = compact(resp)
                    print(f">>> Published type=30 response ({len(rjson)} chars)", flush=True)
                    client.publish(topic_pub, rjson.encode(), qos=0)
                else:
                    print(f"  system_status frame TIMEOUT", flush=True)
            else:
                print(f"  type=30 data (no frame): {json.dumps(d)[:200]}", flush=True)

        elif "frames" in cloud:
            # Other types with frames — forward reads, block writes
            frames = cloud["frames"]
            print(f"  Generic type={mtype} with {len(frames)} frames", flush=True)
            responses = [""] * len(frames)
            for i, fhex in enumerate(frames):
                # Check if it's a write command — if so, fake it
                raw_check = bytes.fromhex(fhex)
                scp_check = strip_usb(raw_check)
                is_write = bool(scp_check[1] & 0x40) if len(scp_check) > 1 else False
                if is_write:
                    print(f"  [{i+1}/{len(frames)}] WRITE BLOCKED: {fhex} [{decode_scp_info(bytes.fromhex(fhex))}]", flush=True)
                    responses[i] = fake_write_ack(fhex)
                else:
                    print(f"  [{i+1}/{len(frames)}] TX: {fhex} [{decode_scp_info(bytes.fromhex(fhex))}]", flush=True)
                    scp_resp = usb_exchange_robust(fhex, timeout=2.0)
                    if scp_resp is not None:
                        resp_hex = hex_up(scp_resp)
                        print(f"           RX: {resp_hex} [{decode_scp_info(scp_resp)}]", flush=True)
                        resp_hex = spoof_sbl_identity(resp_hex)
                        resp_hex = spoof_charger_version(resp_hex)
                        responses[i] = resp_hex
                    else:
                        print(f"           TIMEOUT", flush=True)

            response = {
                "request_id": rid, "token": cloud.get("token"), "type": mtype,
                "communication_interface": "usb",
                "success": True,
                "cm_version": "1.9.0",
                "data": {"MW_version": "1.25.1"},
                "frames": responses
            }
            rjson = compact(response)
            print(f">>> Published type={mtype} response ({len(rjson)} chars)", flush=True)
            time.sleep(0.3)
            client.publish(topic_pub, rjson.encode(), qos=0)

            if False and mtype == 101 and sbl_reboot_done and not sbl_phase_done and fw_captured and not fake_sbl_mode:
                print(f"\n  *** REAL SBL FLASH (after type=101 re-identification) ***", flush=True)
                fw_file = fw_captured[-1]["file"]
                try:
                    with open(fw_file) as fj:
                        fw_json = json.load(fj)
                    token_val = cloud.get("token")
                    print(f"  Firmware: {fw_file}", flush=True)
                    print(f"  Blocks: {len(fw_json.get('program_blocks', []))}", flush=True)
                    success = real_sbl_flash(fw_json, rid, token_val, client, topic_pub)
                    if success:
                        sbl_phase_done = True
                        print(f"\n  *** SBL FLASH SUCCESS — sbl_phase_done=True ***", flush=True)
                        time.sleep(2.0)
                        reboot_msg = compact({
                            "request_id": rid, "token": token_val, "type": 12,
                            "communication_interface": "usb",
                            "data": {"status": {"success": True, "step": "FWU_REBOOT"}}
                        })
                        client.publish(topic_pub, reboot_msg.encode(), qos=0)
                        print(f"  Published FWU_REBOOT (type=12 final)", flush=True)
                        time.sleep(5.0)
                        ok, dev_type = usb_reconnect(30, expect_app_mode=True)
                        if not ok:
                            print(f"  WARNING: USB reconnect failed after flash reboot", flush=True)
                        elif dev_type == 0x10:
                            print(f"  Device back in APP mode (0x10) — SBL flash activated ✓", flush=True)
                        elif dev_type == 0x0F:
                            print(f"  WARNING: Device still in SBL mode after flash", flush=True)
                        reconnect_msg = compact({
                            "request_id": None, "token": None, "type": 0,
                            "communication_interface": "usb",
                            "success": True,
                            "cm_version": "1.9.0",
                            "MW_version": "1.25.1",
                            "data": {"frames": []},
                            "SDKcapabilities": {"supportExtended": True, "supportPriority": True, "supportCancellation": True}
                        })
                        client.publish(topic_pub, reconnect_msg.encode(), qos=0)
                        print(f"  Published new CONNECTED (type=0, cm_version=1.9.0)", flush=True)
                        fw_checked = False
                        fw_retry_at = time.time() + 10
                        print(f"  Reset fw_checked — will re-trigger for APP phase in 10s", flush=True)
                    else:
                        print(f"\n  *** SBL FLASH FAILED ***", flush=True)
                except Exception as e:
                    print(f"  REAL SBL FLASH ERROR: {e}", flush=True)
                    import traceback; traceback.print_exc()

        elif "conditional_frames" in cloud:
            cf = cloud["conditional_frames"]
            initial = cf.get("initial_frame", "")
            mc = cf.get("mask_check", {})
            offset = mc.get("offset", 0)
            mask = int(mc.get("mask", "0x00"), 16)

            print(f"  Conditional frames (type={mtype})", flush=True)
            print(f"  TX initial: {initial} [{decode_scp_info(bytes.fromhex(initial))}]", flush=True)
            scp_i = usb_exchange_robust(initial, timeout=2.0)
            if scp_i is None:
                print("  ERROR: no response to initial!", flush=True); continue
            print(f"  RX initial: {hex_up(scp_i)} [{decode_scp_info(scp_i)}]", flush=True)

            check_byte = scp_i[offset] if offset < len(scp_i) else 0
            matched = bool(check_byte & mask)
            if matched:
                frames = cf.get("if_match_frames", [])
                branch = "match_frames"
            else:
                frames = cf.get("if_no_match_frames", [])
                branch = "no_match_frames"
            print(f"  Branch: {branch} ({len(frames)} frames)", flush=True)

            responses = [""] * len(frames)
            for i, fhex in enumerate(frames):
                print(f"  [{i+1}/{len(frames)}] TX: {fhex} [{decode_scp_info(bytes.fromhex(fhex))}]", flush=True)
                scp_resp = usb_exchange_robust(fhex, timeout=2.0)
                if scp_resp is not None:
                    resp_hex = hex_up(scp_resp)
                    print(f"           RX: {resp_hex} [{decode_scp_info(scp_resp)}]", flush=True)
                    resp_hex = spoof_sbl_identity(resp_hex)
                    resp_hex = spoof_charger_version(resp_hex)
                    responses[i] = resp_hex
                else:
                    print(f"           TIMEOUT", flush=True)

            response = {
                "request_id": rid, "token": cloud.get("token"), "type": mtype,
                "communication_interface": "usb",
                "data": {"MW_version": "1.25.1"},
                "initial_frame": initial,
                branch: responses
            }
            rjson = compact(response)
            print(f">>> Published type={mtype} response ({len(rjson)} chars)", flush=True)
            time.sleep(0.3)
            client.publish(topic_pub, rjson.encode(), qos=0)

        else:
            print(f"  Unhandled type={mtype}, keys: {list(cloud.keys())}", flush=True)
            print(f"  Full: {json.dumps(cloud)[:500]}", flush=True)

        time.sleep(2.0)
        try:
            st = check_status()
            status = st.get('status', '?')
            hb = st.get('lastHeartbeatTime')
            print(f"  Status: {status} (heartbeat: {hb})", flush=True)
            if sbl_reboot_done and not sbl_phase_done:
                pass  # Block fw re-trigger during SBL flash phase
            elif status == "CONNECTED" and not fw_checked and time.time() >= fw_retry_at:
                print(f"\n*** CONNECTED! Checking firmware availability... ***\n", flush=True)
                fw_checked = True
                # Drain pending messages
                pend_start = time.time()
                requeue = []
                while time.time() - pend_start < 5:
                    if msg_queue:
                        p2 = msg_queue.pop(0)
                        try:
                            pend = json.loads(p2)
                            pend_type = pend.get("type")
                            print(f"  <<< Pending message type={pend_type}", flush=True)
                            if pend_type in (1, 8, 9, 10, 11, 12, 30, 41, 101):
                                requeue.append(p2)
                        except: pass
                    else:
                        time.sleep(0.2)
                for rq in requeue:
                    msg_queue.insert(0, rq)
                if FORCE_TRIGGER:
                    print(f"=== FORCE TRIGGER: updateFirmware({FORCE_TRIGGER}) ===", flush=True)
                    try:
                        uf = trigger_firmware_update(FORCE_TRIGGER)
                        print(f"  Response: {json.dumps(uf, indent=2)}", flush=True)
                    except urllib.error.HTTPError as e2:
                        print(f"  HTTP ERROR {e2.code}: {e2.read().decode()}", flush=True)
                    except Exception as e2:
                        print(f"  Error: {e2}", flush=True)
                else:
                    print("=== Checking firmwareUpdateAvailability ===", flush=True)
                try:
                    fw = check_firmware_update()
                    print(f"  FW update response:", flush=True)
                    print(json.dumps(fw, indent=2), flush=True)
                    fw_path = os.path.join(os.path.dirname(__file__), "..", "work", "captures",
                                           f"fw_update_availability_iluma.json")
                    os.makedirs(os.path.dirname(fw_path), exist_ok=True)
                    with open(fw_path, 'w') as f: json.dump(fw, f, indent=2)
                    print(f"  Saved to {fw_path}", flush=True)
                    avail = fw.get("availableFirmwares", [])
                    assoc = fw.get("availableAssociatedFirmwares", {})
                    if avail:
                        target = avail[0]
                        tv = target["version"]
                        engine_v = assoc.get("engine", [{}])[0].get("version") if assoc.get("engine") else None
                        ble_v = assoc.get("BLE", [{}])[0].get("version") if assoc.get("BLE") else None
                        print(f"\n  *** Firmware available: {tv} (engine={engine_v}, BLE={ble_v}) ***", flush=True)
                        print(f"  Triggering updateFirmware to capture download URL...", flush=True)
                        try:
                            uf = trigger_firmware_update(tv, engine_v, ble_v)
                            print(f"  updateFirmware response: {json.dumps(uf)}", flush=True)
                        except Exception as e2:
                            print(f"  updateFirmware error: {e2}", flush=True)
                    else:
                        print(f"  No firmware available yet — will retry in 30s...", flush=True)
                        fw_retry_at = time.time() + 30
                        fw_checked = False
                except Exception as e:
                    print(f"  FW check error: {e}", flush=True)
                    import traceback; traceback.print_exc()
                print("\nContinuing to listen for cloud messages (15 min)...\n", flush=True)
        except Exception as e:
            print(f"  Status check error: {e}", flush=True)
    else:
        time.sleep(2.0)
        try:
            st = check_status()
            status = st.get('status', '?')
            if sbl_reboot_done and not sbl_phase_done:
                pass  # Block fw re-trigger during SBL flash phase
            elif status == "CONNECTED" and not fw_checked and time.time() >= fw_retry_at:
                print(f"\n*** CONNECTED (idle check)! ***\n", flush=True)
                fw_checked = True
                pend_start = time.time()
                requeue = []
                while time.time() - pend_start < 5:
                    if msg_queue:
                        p2 = msg_queue.pop(0)
                        try:
                            pend = json.loads(p2)
                            pend_type = pend.get("type")
                            if pend_type in (1, 8, 9, 10, 11, 12, 30, 41, 101):
                                requeue.append(p2)
                        except: pass
                    else:
                        time.sleep(0.2)
                for rq in requeue:
                    msg_queue.insert(0, rq)
                print("=== Checking firmwareUpdateAvailability (idle) ===", flush=True)
                try:
                    fw = check_firmware_update()
                    print(json.dumps(fw, indent=2), flush=True)
                    avail = fw.get("availableFirmwares", [])
                    assoc = fw.get("availableAssociatedFirmwares", {})
                    if avail:
                        target = avail[0]
                        tv = target["version"]
                        engine_v = assoc.get("engine", [{}])[0].get("version") if assoc.get("engine") else None
                        ble_v = assoc.get("BLE", [{}])[0].get("version") if assoc.get("BLE") else None
                        print(f"\n  *** Firmware available: {tv} (engine={engine_v}, BLE={ble_v}) ***", flush=True)
                        print(f"  Triggering updateFirmware...", flush=True)
                        try:
                            uf = trigger_firmware_update(tv, engine_v, ble_v)
                            print(f"  updateFirmware response: {json.dumps(uf)}", flush=True)
                        except Exception as e2:
                            print(f"  updateFirmware error: {e2}", flush=True)
                    else:
                        print(f"  No firmware available", flush=True)
                        fw_retry_at = time.time() + 30
                        fw_checked = False
                except Exception as e:
                    print(f"  FW check error (idle): {e}", flush=True)
                print("\nContinuing to listen...\n", flush=True)
        except: pass

print(f"\n{'='*60}", flush=True)
print(f"Done. Total firmwares captured: {len(fw_captured)}", flush=True)
for fc in fw_captured:
    print(f"  {fc['target']}/{fc['pkg']} → {fc['file']}", flush=True)
print(f"{'='*60}", flush=True)
client.loop_stop()
client.disconnect()
usb_pyusb_cleanup()
