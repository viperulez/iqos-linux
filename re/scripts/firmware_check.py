#!/usr/bin/env python3
"""
IQOS firmware check + WebSocket IoT relay logger.

Replicates the app's: OAuth2 → UAM → subscription → WebSocket.
Once connected, logs all WebSocket messages (text + binary) and
optionally checks firmware availability.

Usage:
    python3 -I re/scripts/firmware_check.py --codentify T9RP2CQ7ZSBDQT \
        --email user@example.com --password secret
"""
import argparse
import asyncio
import base64
import datetime
import getpass
import json
import os
import signal
import sys
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://pmi.rrp-backend.com/auth/connect/token"
CONSUMER_URL = "https://it.rrp-backend.com/consumer"
CLIENT_ID = os.environ.get("IQOS_CLIENT_ID", "user-api-mobile")
CLIENT_SECRET = os.environ.get("IQOS_CLIENT_SECRET", "")
SCOPES = "offline_access profile user-api"
APP_CODE = "IQOSCONNECTP1"
APP_VERSION = "IQOS Connect 5.77.10 STORE"

# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _post_json(url, payload, headers=None):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def _get_json(url, headers=None):
    req = urllib.request.Request(url, method="GET")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


# ---------------------------------------------------------------------------
# OAuth2 login
# ---------------------------------------------------------------------------

def oauth2_login(email, password):
    if not CLIENT_SECRET:
        print("ERROR: Set IQOS_CLIENT_SECRET env var (from APK decompilation)", file=sys.stderr)
        sys.exit(1)
    print(f"[1/4] OAuth2 login as {email}...")
    body_str = (
        f"grant_type=password"
        f"&username={urllib.parse.quote(email, safe='')}"
        f"&password={urllib.parse.quote(password, safe='')}"
        f"&scope={urllib.parse.quote(SCOPES, safe='')}"
        f"&client_id={CLIENT_ID}"
    )
    locale = os.environ.get("IQOS_LOCALE", "it")
    market = os.environ.get("IQOS_MARKET", "IT")
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    headers = {
        "Authorization": f"Basic {basic}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "a": APP_CODE,
        "v": APP_VERSION,
        "l": locale,
        "m": market,
    }
    req = urllib.request.Request(AUTH_URL, data=body_str.encode(), method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read())
        print(f"  ✓ access_token (expires_in={data.get('expires_in', '?')}s)")
        return data
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}", file=sys.stderr)
        raise


# ---------------------------------------------------------------------------
# UAM token
# ---------------------------------------------------------------------------

def get_uam_token(access_token, codentify):
    print(f"[2/4] UAM token for {codentify}...")
    url = f"{CONSUMER_URL}/v5/UamToken"
    headers = {"Authorization": f"Bearer {access_token}"}
    payload = {"assets": [{"id": codentify}]}
    try:
        resp = _post_json(url, payload, headers)
        print(f"  ✓ UamUrl: {resp.get('UamUrl', '?')}")
        assets = resp.get("Assets", [])
        if assets:
            a0 = assets[0]
            aid = a0.get("assetId", a0.get("AssetId", a0.get("id", "?")))
            print(f"  ✓ assetId: {aid}")
        return resp
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}", file=sys.stderr)
        raise


# ---------------------------------------------------------------------------
# UAM headers for all UAM/IoT requests
# ---------------------------------------------------------------------------

def uam_headers(uam):
    return {
        "id_token": uam["AuthToken"],
        "X-API-Key": uam["UamApiKey"],
        "Content-Type": "application/json",
        "User-Agent": "IQOS Connect/5.77.10 Android",
    }


# ---------------------------------------------------------------------------
# Subscription (get WebSocket URL)
# ---------------------------------------------------------------------------

def get_subscription_url(uam_url, asset_id, uam):
    print(f"[3/4] Subscription for asset {asset_id}...")
    url = f"{uam_url}/assets/{asset_id}/subscription"
    try:
        resp = _get_json(url, uam_headers(uam))
        ws_url = resp.get("url", "")
        print(f"  ✓ WebSocket URL: {ws_url[:80]}...")
        return ws_url
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}", file=sys.stderr)
        raise


# ---------------------------------------------------------------------------
# Firmware availability check
# ---------------------------------------------------------------------------

def check_firmware(uam_url, asset_id, uam):
    print(f"[*] Firmware availability for asset {asset_id}...")
    url = f"{uam_url}/asset/{asset_id}/device/firmwareUpdateAvailability"
    try:
        resp = _get_json(url, uam_headers(uam))
        return resp
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}", file=sys.stderr)
        return {"error": e.code, "body": body[:500]}


# ---------------------------------------------------------------------------
# WebSocket logger
# ---------------------------------------------------------------------------

def check_connectivity(uam_url, asset_id, uam):
    print(f"[*] Connectivity status for asset {asset_id}...")
    url = f"{uam_url}/asset/{asset_id}/device/connectivity/status"
    try:
        resp = _get_json(url, uam_headers(uam))
        print(f"  ✓ {json.dumps(resp)}")
        return resp
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}")
        return {"error": e.code, "body": body[:500]}


def trigger_synchronize(uam_url, asset_id, uam):
    print(f"[*] Synchronize for asset {asset_id}...")
    url = f"{uam_url}/asset/{asset_id}/device/actions/synchronize"
    hdrs = uam_headers(uam)
    body = b""
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in hdrs.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req) as resp:
            data = resp.read()
            try:
                return json.loads(data)
            except json.JSONDecodeError:
                return {"raw": data.decode(errors="replace")}
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}")
        return {"error": e.code, "body": body[:500]}


def trigger_fw_update(uam_url, asset_id, uam, fw_version=None):
    print(f"[*] Trigger firmware update for asset {asset_id}...")
    url = f"{uam_url}/asset/{asset_id}/device/actions/updateFirmware"
    hdrs = uam_headers(uam)
    payload = {}
    if fw_version:
        payload["firmwareVersion"] = fw_version
    body = json.dumps(payload).encode() if payload else b"{}"
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in hdrs.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req) as resp:
            data = resp.read()
            try:
                return json.loads(data)
            except json.JSONDecodeError:
                return {"raw": data.decode(errors="replace")}
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ HTTP {e.code}: {body[:500]}")
        return {"error": e.code, "body": body[:500]}


async def ws_logger(ws_url, uam_url, asset_id, uam, log_file, timeout,
                    trigger_sync=False, trigger_fw=False):
    import websockets

    ts = lambda: datetime.datetime.now().isoformat(timespec="milliseconds")

    print(f"[4/4] Connecting WebSocket...")
    print(f"  Logging to: {log_file}")
    print(f"  Timeout: {timeout}s (Ctrl+C to stop early)")

    with open(log_file, "w") as flog:
        flog.write(f"# IQOS IoT WebSocket log — {ts()}\n")
        flog.write(f"# asset_id: {asset_id}\n")
        flog.write(f"# ws_url: {ws_url}\n\n")

        try:
            async with websockets.connect(
                ws_url,
                additional_headers={
                    "User-Agent": "IQOS Connect/5.77.10 Android",
                },
                ping_interval=20,
                ping_timeout=10,
                close_timeout=5,
            ) as ws:
                print(f"  ✓ WebSocket connected")
                flog.write(f"[{ts()}] CONNECTED\n\n")

                conn = check_connectivity(uam_url, asset_id, uam)
                flog.write(f"[{ts()}] CONNECTIVITY: {json.dumps(conn)}\n\n")

                fw = check_firmware(uam_url, asset_id, uam)
                fw_line = json.dumps(fw)
                print(f"  Firmware check: {fw_line[:200]}")
                flog.write(f"[{ts()}] FIRMWARE_CHECK: {fw_line}\n\n")

                if trigger_sync:
                    sync = trigger_synchronize(uam_url, asset_id, uam)
                    flog.write(f"[{ts()}] SYNC: {json.dumps(sync)}\n\n")

                if trigger_fw:
                    fwu = trigger_fw_update(uam_url, asset_id, uam)
                    flog.write(f"[{ts()}] FW_UPDATE: {json.dumps(fwu)}\n\n")

                try:
                    while True:
                        msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        if isinstance(msg, bytes):
                            tag = "BIN"
                            display = msg.hex()
                            try:
                                text = msg.decode("utf-8")
                                parsed = json.loads(text)
                                display = json.dumps(parsed, indent=2)
                                tag = "BIN/JSON"
                            except (UnicodeDecodeError, json.JSONDecodeError):
                                pass
                        else:
                            tag = "TXT"
                            display = msg
                            try:
                                parsed = json.loads(msg)
                                display = json.dumps(parsed, indent=2)
                                tag = "JSON"
                            except json.JSONDecodeError:
                                pass

                        line = f"[{ts()}] {tag} ({len(msg)} bytes)"
                        print(f"  << {line}")
                        print(f"     {display[:300]}")
                        flog.write(f"{line}\n{display}\n\n")
                        flog.flush()

                except asyncio.TimeoutError:
                    print(f"\n  ○ Timeout ({timeout}s) — no more messages")
                    flog.write(f"[{ts()}] TIMEOUT after {timeout}s\n")

        except Exception as exc:
            print(f"  ✗ WebSocket error: {exc}", file=sys.stderr)
            flog.write(f"[{ts()}] ERROR: {exc}\n")
            raise


# ---------------------------------------------------------------------------
# USB codentify reader
# ---------------------------------------------------------------------------

def read_codentify_usb():
    try:
        from iqos.transport.usb import UsbTransport
        from iqos.protocol.commands import read_codentify
        print("[0] Reading codentify from USB device...")
        with UsbTransport() as t:
            cod = read_codentify(t)
            print(f"  ✓ Codentify: {cod.charger}")
            return cod.charger
    except Exception as e:
        print(f"  ✗ USB read failed: {e}", file=sys.stderr)
        raise


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="IQOS firmware check + IoT WebSocket logger"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--codentify", help="Device codentify string")
    group.add_argument("--usb", action="store_true", help="Read codentify from USB")
    parser.add_argument("--email", help="IQOS account email")
    parser.add_argument("--password", help="IQOS account password")
    parser.add_argument(
        "--log",
        default="/tmp/iqos_ws.log",
        help="WebSocket log file path",
    )
    parser.add_argument(
        "--timeout", type=int, default=120,
        help="WebSocket receive timeout in seconds (default 120)",
    )
    parser.add_argument("--dusn", help="Device DUSN for firmware gateway queries")
    parser.add_argument("--dump", help="Dump JSON responses to file")
    parser.add_argument("--sync", action="store_true", help="Trigger sync action")
    parser.add_argument("--fw-update", action="store_true", help="Trigger firmware update")
    args = parser.parse_args()

    codentify = args.codentify
    if args.usb:
        codentify = read_codentify_usb()

    email = args.email or os.environ.get("IQOS_EMAIL") or input("Email IQOS: ")
    password = args.password or os.environ.get("IQOS_PASSWORD") or getpass.getpass("Password IQOS: ")

    # 1. OAuth2
    try:
        auth = oauth2_login(email, password)
    except Exception:
        sys.exit(1)
    access_token = auth["access_token"]

    # 2. UAM
    try:
        uam = get_uam_token(access_token, codentify)
    except Exception:
        sys.exit(1)

    uam_url = uam.get("UamUrl", "")
    assets = uam.get("Assets", [])
    asset_id = ""
    if assets:
        a0 = assets[0]
        asset_id = a0.get("assetId", a0.get("AssetId", a0.get("id", "")))

    if not uam_url or not asset_id:
        print(f"✗ Missing UamUrl or AssetId\n{json.dumps(uam, indent=2)}", file=sys.stderr)
        sys.exit(1)

    # 3. Subscription URL
    try:
        ws_url = get_subscription_url(uam_url, asset_id, uam)
    except Exception:
        sys.exit(1)

    if not ws_url:
        print("✗ No WebSocket URL returned", file=sys.stderr)
        sys.exit(1)

    # 3.5. Firmware gateway (direct download)
    print("\n--- Firmware Gateway ---")
    dusn = os.environ.get("IQOS_DUSN", args.dusn if hasattr(args, 'dusn') and args.dusn else "")
    fw_ver = os.environ.get("IQOS_FW_VERSION", "135.5.0")
    gw_url = f"{CONSUMER_URL}/FirmwareUpdateGateway"
    gw_body = json.dumps({
        "UrlAction": f"/devices/{dusn}/firmware?version={fw_ver}",
        "HttpMethod": "GET",
        "RequestBody": None,
    })
    gw_req = urllib.request.Request(gw_url, data=gw_body.encode(), method="POST")
    for k, v in {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "okhttp/4.9.3",
        "a": APP_CODE,
        "v": APP_VERSION,
        "l": "it",
        "m": "IT",
    }.items():
        gw_req.add_header(k, v)
    try:
        with urllib.request.urlopen(gw_req) as resp:
            gw_data = json.loads(resp.read())
        gw_path = os.path.join(os.path.dirname(args.log), "firmware_gateway.json")
        with open(gw_path, "w") as fp:
            json.dump(gw_data, fp, indent=2)
        print(f"  ✓ Gateway response → {gw_path}")
        print(json.dumps(gw_data, indent=2)[:1000])
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"  ✗ Gateway HTTP {e.code}: {body[:500]}")

    # 3.6. Extra API probes
    print("\n--- Extra API probes ---")
    hdrs = uam_headers(uam)

    for label, path in [
        ("Assets list", f"{uam_url}/assets"),
        ("Activation status", f"{uam_url}/asset/device/activation-status"),
        ("Connectivity", f"{uam_url}/asset/{asset_id}/device/connectivity/status"),
    ]:
        req = urllib.request.Request(path, method="GET")
        for k, v in hdrs.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req) as resp:
                data = json.loads(resp.read())
            dump_path = os.path.join(os.path.dirname(args.log),
                                     f"probe_{label.lower().replace(' ', '_')}.json")
            with open(dump_path, "w") as fp:
                json.dump(data, fp, indent=2)
            print(f"  [{label}] → {dump_path}")
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            print(f"  [{label}] HTTP {e.code}: {body[:300]}")

    print("--- end probes ---\n")

    # 4. WebSocket logger
    os.makedirs(os.path.dirname(args.log), exist_ok=True)
    try:
        asyncio.run(ws_logger(
            ws_url, uam_url, asset_id, uam, args.log, args.timeout,
            trigger_sync=args.sync, trigger_fw=args.fw_update,
        ))
    except KeyboardInterrupt:
        print("\nInterrupted.")

    # Optional dump
    if args.dump:
        dump = {
            "codentify": codentify,
            "uam_response": uam,
            "ws_url": ws_url,
        }
        with open(args.dump, "w") as f:
            json.dump(dump, f, indent=2)
        print(f"Dump saved to {args.dump}")


if __name__ == "__main__":
    main()
