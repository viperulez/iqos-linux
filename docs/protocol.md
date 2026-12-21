# IQOS SCP Protocol

Reverse engineered from the IQOS Connect APK (5.77.10) native libraries and the IQOS Windows app DLLs. Cross-referenced with [V-VX/iqos](https://github.com/V-VX/iqos) (Rust) and [hauntedfail/Sphere](https://github.com/hauntedfail/Sphere) (TypeScript).

---

## 1. Framing

### 1.1 Transport

```
BLE:  [chunk_remaining] [≤19 bytes of network frame]     (max 20 bytes/write)
USB:  [0x3F] [len] [network frame]                        (HID report, 64 bytes padded)
USB:  [0x40] [len] [ctrl] [data]                          (segmented, for large frames)
```

BLE chunks: frames >19 bytes are split into chunks of 19. Each chunk is prefixed with a remaining-chunks counter (first chunk = N-1, last = 0). Frames ≤19 bytes have counter 0x00.

USB 0x40 segmented: first segment ctrl = `0x80 | remaining_segments`, subsequent ctrl = `0x00 | remaining_segments`. Max 61 bytes data per segment. The Linux kernel HID driver silently drops 0x40 output reports (not in the HID descriptor); pyusb interrupt OUT endpoint bypasses this.

### 1.2 Network header

```
net_hdr = NET_HDR_TABLE[v] | v
v = (hop & 7) << 3 | (is_response ? 0 : hop & 7)
```

| Hop | Target | Request | Response |
|---|---|---|---|
| 0 | Charger / device | 0xC0 | 0xC0 |
| 1 | Holder | 0xC9 | 0x08 |
| 2 | Engine (FlexPuff) | 0xD2 | 0x90 |

### 1.3 Application frame (standard)

```
[net_hdr] [hdr0] [hdr1] [payload: 0|4|14|24 bytes] [CRC-8]
```

- `hdr0 = A<<7 | B<<6 | E<<5 | L<<2 | (cmd & 3)`
- `hdr1 = cmd >> 2`
- `cmd`: 10-bit command ID
- `A`: response flag (1 in responses)
- `B`: write flag (1 for SET commands)
- `E`: error flag (response only; bytes 0-1 of payload = error info)
- `L`: payload length class: 0→0B, 1→4B, 2→14B, 3→24B (zero-padded)
- CRC-8: poly 0x07, init 0, no reflect, no xorout (CRC-8/SMBUS), computed over hdr0..end of payload

### 1.4 Extended frame

When hdr0 bit 4 is set, the frame uses a different format:

```
[net_hdr] [hdr0: 0x10|flags] [payload_len] [payload] [CRC-16 LE]
```

- CRC-16: poly 0x755B, init 0, no reflect, no xorout
- Used for: telemetry reads, register-based firmware operations, diagnostics

### 1.5 CRC verification

CRC-8 table at core offset 0x10c006, CRC-16 poly 0x755B confirmed on hardware (two independent test vectors matched with probability ~1e-4 of coincidence).

---

## 2. Device identification

### 2.1 DUSN

Command 0x001 READ (hop 0 for charger, hop 1 for holder) returns:

| Offset | Type | Field |
|---|---|---|
| 0 | u16 LE | platform_id |
| 2 | u16 LE | product_id |
| 4 | u16 LE | field_3 (discriminates holder subtypes) |
| 6 | u32 LE | serial_number |
| 10 | u16 LE | extra |

DUSN = `sprintf("0x%04X%04X%04X%08X", platform, product, field_3, serial_number)`

### 2.2 Model table

| Codename | {plat, prod} | Commercial name | Form |
|---|---|---|---|
| ORDINARY_2_4 | 35/67, 46/76, 36/69, 26/67 | IQOS 2.4 PLUS | charger+holder |
| CORTEZ | 40/71 | IQOS 3 | charger+holder |
| SOYUZ | 40/83, 40/96, 55/97, 55/98 | IQOS 3 DUO | charger+holder |
| VESPUCCI | 45/73 | IQOS 3 MULTI | mono |
| P1V31 | (SOYUZ + ConfigCode=1) | ORIGINALS DUO | charger+holder |
| P1V31M | 54/94 | ORIGINALS ONE | mono |
| P1V40M | 51/90 | ILUMA | charger+holder |
| P1V40 | 51/87 | ILUMA PRIME | charger+holder |
| P1V40D | 52/92 | ILUMA ONE | mono |
| P1V41M | 51/106 | ILUMA i | charger+holder |
| P1V41P | 51/105 | ILUMA i PRIME | charger+holder |
| P1V41J | 52/104 | ILUMA i ONE | mono |

Platform 51 = ILUMA charger, 52 = ILUMA ONE, 40 = gen 3 charger, 39 = gen 3 holder.

---

## 3. Command table

### 3.1 Generic commands (0x000–0x016)

| Cmd | R/W | Name | Hop | Payload | Notes |
|---|---|---|---|---|---|
| 0x000 | R | Firmware version | 0, 1 | — | Response byte 4-7: major.minor.patch.build |
| 0x001 | R | Serial / DUSN | 0, 1 | — | See §2.1 |
| 0x004 | R/W | Device time | 0 | R: —, W: u32 LE epoch | Epoch: 2010-01-01 UTC |
| 0x005 | R/W | Lock status | param | R: [type], W: [type, value] | |
| 0x007 | R | Self-test | param | — | **Dangerous** |
| 0x009 | R/W | Error log | param | index | W clears log |
| 0x00C | R | Codentify | 0, 1 | — | 14 bytes ASCII |
| 0x00D | R/W | Puff/event record | param | index | W resets |
| 0x010 | R/W | Parental lock | 1 | Lock: [02,FF,00,00], Unlock: [00,00,00,00] | |

### 3.2 Holder commands (hop 1)

| Cmd | R/W | Name | Payload | Notes |
|---|---|---|---|---|
| 0x081 | R | Holder status | — | Bitfield response |
| 0x082 | R | Detailed error | — | u32 LE bitmask |
| 0x084 | R | Working environment | — | u16 LE battery mV |
| 0x085 | R | Usage data | — | Multi-field |
| 0x087 | R | Availability status | — | |
| 0x089 | R/W | Heating profile | varies | **Dangerous** |
| 0x08A | R/W | Heater resistance | | **Dangerous** |
| 0x08C | R/W | Vibration settings | R: —, W: [0x10,0,reg_hi,reg_lo] | Bitmask: 0x0100=heat start, 0x1000=use start, 0x0010=manual end, 0x0001=puff end |
| 0x08D | R | Battery charging | — | |
| 0x08E | R/W | Brightness (charger, hop 0) | R: —, W: [level,0,0,0] | 0x64=high, 0x3C=medium, 0x1E=low |
| 0x090 | R/W | Brightness (holder, hop 1) | Same as 0x08E | |
| 0x093 | R/W | Features | R: [id,0,0,0], W: [id,val,0,0] | id 1=autostart, 2=pause, 4=smart gesture |
| 0x094 | R/W | FlexBattery | R: —, W: [mode,0,0,0] | 0=performance, 1=eco. ILUMA i only |

### 3.3 Multi-hop commands

| Cmd | Hop | Name | Payload |
|---|---|---|---|
| 0x084 | 0 | Charger voltage | — (u16 LE, typically ~22V boost) |
| 0x084 | 1 | Holder battery | — (u16 LE mV) |
| 0x089 | 0 | Find My IQOS | W: [01,1E,0,0] start, [00,1E,0,0] stop |
| 0x089 | 2 | FlexPuff | R: [03,0,0,0], W: [03,on,0,0]. ILUMA i only |
| 0x013 | 1 | Charge vibration | R: [04,0,0,0] / [05,0,0,0], W: multi-frame |

### 3.4 Known CRC bugs in V-VX/iqos crate

- `FLEXPUFF_DISABLE`: CRC copied from ENABLE (0x0A), correct value is 0x61
- `SMARTGESTURE`, `CONFIRMATION`: CRC doesn't match CRC-8/0x07; verified on hardware that device accepts the corrected CRC

---

## 4. BLE

Service UUID: `daebb240-b041-11e4-9e45-0002a5d5c51b`

| UUID | Name | Use |
|---|---|---|
| `e16c6e20-b041-11e4-a4c3-0002a5d5c51b` | SCP Control | Write+Notify: SCP frames (chunked) |
| `f8a54120-b041-11e4-9be7-0002a5d5c51b` | Battery | Notify: byte[2] = level % |
| `ecdfa4c0-b041-11e4-8b67-0002a5d5c51b` | Device Status | Notify |
| `fe272aa0-b041-11e4-87cb-0002a5d5c51b` | FW Upgrade Control | Firmware flash |
| `04941060-b042-11e4-8bf6-0002a5d5c51b` | FW Upgrade Data | Firmware flash |
| `15c32c40-b042-11e4-a643-0002a5d5c51b` | FW Upgrade Status | Firmware flash |

ILUMA i requires Just Works bonding before GATT discovery. BLE advertising window is brief (~5s after power cycle).

Firmware version: DIS characteristic 0x2a28 (Software Revision), e.g. `"IQOS 4.1 SW Charger v135.6.0"`.

---

## 5. Firmware update protocol

### 5.1 Cloud authentication

```
1. OAuth2: POST https://pmi.rrp-backend.com/auth/connect/token
   grant_type=password, client_id=user-api-mobile
   Basic auth: base64(user-api-mobile:21B5F798-BE55-42BC-8AA8-0025B903DC3B)
   Headers: a=IQOSCONNECTP1, v=IQOS Connect 5.77.10 STORE, l=it, m=IT

2. UAM token: POST https://it.rrp-backend.com/consumer/v5/UamToken
   Body: {"assets": [{"id": "<codentify>"}]}
   → AuthToken, UamUrl, UamApiKey, Assets[].assetId

3. Connectivity: GET {UamUrl}/asset/{assetId}/device/connectivity/connect
   → serialNumber, endpoint, authToken (AWS SigV4 presigned), topics
```

### 5.2 MQTT protocol

```
4. Connect: wss://{endpoint}:443/mqtt?{authToken.token}
   Client ID = serialNumber (DUSN only)
   Keepalive = 900s, clean session, MQTTv3.1.1

5. Subscribe: QoS 1 to outbound topic only

6. Publish CONNECTED (type=0):
   {"type":0, "communication_interface":"usb",
    "success":true, "cm_version":"1.9.0", "MW_version":"1.25.1",
    "SDKcapabilities":{"supportExtended":true,"supportPriority":true,"supportCancellation":true},
    "data":{"frames":[]}}
```

### 5.3 Message types

| Type | Name | Direction | Description |
|---|---|---|---|
| 0 | CONNECTED | client→cloud | Initial handshake |
| 1 | identification | cloud↔client | Conditional SCP frame exchange |
| 3 | DISCONNECTED | client→cloud | |
| 8 | pre-flash check | cloud↔client | |
| 9 | device re-id | cloud↔client | Reads reg 0x000 + 0x001 |
| 10 | FW_LOAD_PACKAGE | cloud→client | download_url, blocks_count, target, package_type |
| 11 | reboot | cloud→client | SBL mode transition |
| 12 | FW_FLASH | cloud↔client | Flash progress |
| 30 | system_status | bidirectional | |
| 41 | data_sync | cloud↔client | Required for CONNECTED transition |
| 101 | re-identification | cloud↔client | Post-reboot identity check |

**Key discovery**: the WAITINGCONNECTION→CONNECTED transition requires responding to **type=41** (data_sync), not just type=1. Type=41 arrives ~48s after the type=1 response.

### 5.4 Firmware flash sequence

```
Cloud: type=9 (re-id) → type=8 (pre-flash) → type=10 (FW_LOAD_PACKAGE)
Client: respond type=10, download JSON from download_url
Cloud: type=11 (reboot to SBL mode)
Client: fake write acks, toggle SBL identity spoof
Cloud: type=101 (re-identification in SBL)
Client: respond with SBL identity, then flash:
  - Publish type=12 for each step:
    start_programming (1%), program_blocks (5%→97%), end_programming (100%)
  - Publish type=12 FWU_REBOOT
  - Re-publish CONNECTED (type=0)
Cloud: type=1 (simplified) → type=30 → done
```

### 5.5 Firmware JSON format

Downloaded from S3 via the URL in type=10. Structure:

```json
{
  "authentication": null,
  "start_programming": {"f":"<hex>", "v":"<hex>", "n":{"status":{"success":true,"step":"START_PROGRAMMING","progress":1}}},
  "program_blocks": [{"f":"<hex>", "v":"<hex>"}, ...],
  "end_programming": {"f":"<hex>", "v":"<hex>"},
  "status_polling": {"success":"<hex>", "busy":"<hex>", "counter":25, "delay":200},
  "suspend_master_communication": null
}
```

Each `f` is the SCP frame to send (hex), `v` is the expected response.

### 5.6 SCP flash registers (extended frames)

| Register | Direction | Payload | Purpose |
|---|---|---|---|
| 0x0102 | Write | `00` + 16 bytes IV/nonce | start_programming |
| 0x0103 | Write | 2B LE16 address + 224B data | program_block |
| 0x0102 | Write | `01` + 20 bytes SHA-1 | end_programming |
| 0x0102 | Read | 1 byte status | status_polling |

Block address increments by 14 (0x0E) per block.

---

## 6. Firmware encryption

Both SBL and APP firmware are encrypted. Analysis of captured firmware (SBL 6.2.0, 156 blocks; APP 131.9.0, 801 blocks):

| Property | Result |
|---|---|
| Entropy | 7.989–7.993 bits/byte |
| ECB detection | Zero repeated 16/32/8-byte blocks |
| Mode | NOT ECB. Likely AES-128-CBC or AES-128-CTR |
| Block independence | XOR of consecutive blocks has entropy ~4.0 |

### 6.1 Crypto structure

**start_programming** (register 0x0102 write, 17 bytes):
- Byte 0: `0x00` (subcommand)
- Bytes 1-16: 16-byte random IV/nonce, different per firmware package

**end_programming** (register 0x0102 write, 21 bytes):
- Byte 0: `0x01` (subcommand)
- Bytes 1-20: 20-byte SHA-1 hash of decrypted plaintext (integrity verification)

The AES key does not travel over the wire — it is burned into the MCU (OTP/fuse). Decryption of captured firmware requires physical key extraction.

---

## 7. SBL versions

Three bootloader protocol versions exist:

| Version | Devices | Block size | Auth | Source |
|---|---|---|---|---|
| SBL V1 | Gen 2.4/3 | 16 bytes | Challenge-response | firmware_api_v1.c |
| SBL V2 | ILUMA | 16 bytes | None (direct start) | firmware_api_v2.c |
| SBL V6 | ILUMA i | 224 bytes | None | firmware_logic.c (JNI) |

V6 uses the JSON firmware format (§5.5) with extended register frames (§5.6). V1/V2 use standard SCP commands with 16-byte blocks.

### 7.1 Cloud OTA firmware map (ILUMA i)

| Spoofed version | Cloud offers |
|---|---|
| 130.0.0 | APP 131.9.0 |
| 131.9.0 | Nothing (latest) |
| 135.4.0–135.6.0 | Nothing (factory versions, not in OTA) |
| SBL 6.1.0 | SBL 6.2.0 → then APP 131.9.0 |

**131.9.0 is the only APP firmware available via cloud OTA.** The 135.x.x versions are factory builds not distributed over-the-air. SBL 6.2.0 is the only bootloader update.
