#!/usr/bin/env python3
import json
import struct
import sys
import time
import serial
import paho.mqtt.client as mqtt

PORT = "/dev/ttyUSB0"
BAUD = 115200
SLAVE = 1
MQTT_HOST = "127.0.0.1"
MQTT_PORT = 1883
MQTT_USER = None
MQTT_PASS = None

DEVICE_ID = "jk_bms"
DEVICE_NAME = "JK-BMS"
STATE_TOPIC = f"homeassistant/sensor/{DEVICE_ID}/state"
AVAIL_TOPIC = f"homeassistant/sensor/{DEVICE_ID}/status"
MAX_REGS = 32
GAP = 0.05
RETRIES = 3
INTERVAL = 2
SETTINGS_EVERY = 30
BATCAP_AH_FALLBACK = 314

CHG_GAIN = 1.0728
DIS_OFFSET_MA = 1000

TELEMETRY_BASE, TELEMETRY_LEN = 0x1200, 0x124
SETTINGS_BASE, SETTINGS_LEN = 0x1000, 0x80

SENSORS_META = {
    "total_voltage":      ("Total Voltage", "V", "voltage", "measurement", None, None),
    "current":            ("Current", "A", "current", "measurement", None, None),
    "power":              ("Power", "W", "power", "measurement", None, None),
    "soc":                ("SOC", "%", "battery", "measurement", None, None),
    "soh":                ("SOH", "%", None, "measurement", "diagnostic", "mdi:heart-pulse"),
    "cap_remaining":      ("Remaining Capacity", "Ah", None, "measurement", None, "mdi:battery-charging"),
    "cap_nominal":        ("Nominal Capacity", "Ah", None, "measurement", "diagnostic", "mdi:battery"),
    "cycle_count":        ("Cycle Count", None, None, "total_increasing", "diagnostic", "mdi:counter"),
    "cycle_capacity":     ("Cycle Capacity", "Ah", None, "total_increasing", "diagnostic", "mdi:battery-sync"),
    "balance_current":    ("Balance Current", "A", "current", "measurement", None, "mdi:scale-balance"),
    "alarms":             ("Alarms", None, None, None, "diagnostic", "mdi:alert-circle"),
    "cell_avg_voltage":   ("Cell Average", "V", "voltage", "measurement", None, None),
    "max_cell_voltage":   ("Max Cell Voltage", "V", "voltage", "measurement", None, None),
    "min_cell_voltage":   ("Min Cell Voltage", "V", "voltage", "measurement", None, None),
    "delta_cell_voltage": ("Delta Cell Voltage", "V", "voltage", "measurement", None, "mdi:delta"),
    "max_cell_number":    ("Max Cell Number", None, None, None, "diagnostic", "mdi:numeric"),
    "min_cell_number":    ("Min Cell Number", None, None, None, "diagnostic", "mdi:numeric"),
    "temp_mos":           ("MOS Temperature", "°C", "temperature", "measurement", None, None),
    "temp_01":            ("Temperature 1", "°C", "temperature", "measurement", None, None),
    "temp_02":            ("Temperature 2", "°C", "temperature", "measurement", None, None),
    "temp_03":            ("Temperature 3", "°C", "temperature", "measurement", None, None),
    "temp_04":            ("Temperature 4", "°C", "temperature", "measurement", None, None),
    "temp_05":            ("Temperature 5", "°C", "temperature", "measurement", None, None),
    "cell_UVP":           ("Setting UVP", "V", "voltage", None, "diagnostic", None),
    "cell_UVPR":          ("Setting UVPR", "V", "voltage", None, "diagnostic", None),
    "cell_OVP":           ("Setting OVP", "V", "voltage", None, "diagnostic", None),
    "cell_OVPR":          ("Setting OVPR", "V", "voltage", None, "diagnostic", None),
    "soc_100_v":          ("Setting 100% SOC", "V", "voltage", None, "diagnostic", None),
    "soc_0_v":            ("Setting 0% SOC", "V", "voltage", None, "diagnostic", None),
    "cell_RCV":           ("Setting RCV", "V", "voltage", None, "diagnostic", None),
    "power_off_vol":      ("Setting Power Off", "V", "voltage", None, "diagnostic", None),
    "charge_OTP":         ("Setting Charge OTP", "°C", "temperature", None, "diagnostic", None),
    "charge_OTPR":        ("Setting Charge OTPR", "°C", "temperature", None, "diagnostic", None),
    "discharge_OTP":      ("Setting Discharge OTP", "°C", "temperature", None, "diagnostic", None),
    "discharge_OTPR":     ("Setting Discharge OTPR", "°C", "temperature", None, "diagnostic", None),
    "charge_UTPR":        ("Setting Charge UTPR", "°C", "temperature", None, "diagnostic", None),
    "mos_OTP":            ("Setting MOS OTP", "°C", "temperature", None, "diagnostic", None),
    "mos_OTPR":           ("Setting MOS OTPR", "°C", "temperature", None, "diagnostic", None),
}

BINARY_SENSORS_META = {
    "balancing_enabled":   ("Balancing Active", "running", "mdi:scale-balance"),
    "charging_enabled":    ("Charge MOS", "power", "mdi:battery-arrow-up"),
    "discharging_enabled": ("Discharge MOS", "power", "mdi:battery-arrow-down"),
}
###############################################################################################################
def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc

class Bms:
    def __init__(self):
        self.ser = serial.Serial(PORT, BAUD, bytesize=8, parity="N", stopbits=1, timeout=0.5)

    def _read_regs(self, addr: int, nregs: int) -> bytes:
        req = struct.pack(">BBHH", SLAVE, 3, addr, nregs)
        req += struct.pack("<H", crc16(req))
        time.sleep(GAP)
        self.ser.reset_input_buffer()
        self.ser.write(req)
        head = self.ser.read(3)
        if len(head) < 3:
            raise IOError(f"no response at 0x{addr:04X}")
        if head[1] & 0x80:
            self.ser.read(2)
            raise IOError(f"modbus exception 0x{head[2]:02X} at 0x{addr:04X}")
        want = 5 + 2 * nregs
        resp = head + self.ser.read(want - 3)
        if len(resp) != want or struct.unpack("<H", resp[-2:])[0] != crc16(resp[:-2]):
            raise IOError(f"invalid frame at 0x{addr:04X}")
        return resp[3:-2]

    def _read_retry(self, addr: int, nregs: int) -> bytes:
        for attempt in range(RETRIES):
            try:
                return self._read_regs(addr, nregs)
            except IOError as e:
                if attempt == RETRIES - 1:
                    raise
                print(f"retry {attempt + 1}: {e}", file=sys.stderr, flush=True)
                time.sleep(0.3)
                self.ser.reset_input_buffer()

    def read_block(self, base: int, nbytes: int) -> "Block":
        data = b""
        while len(data) < nbytes:
            nregs = min(MAX_REGS, (nbytes - len(data)) // 2)
            data += self._read_retry(base + len(data), nregs)
        return Block(base, data)

class Block:
    def __init__(self, base: int, data: bytes):
        self.base, self.d = base, data
    def u16(self, a): return struct.unpack_from(">H", self.d, a - self.base)[0]
    def s16(self, a): return struct.unpack_from(">h", self.d, a - self.base)[0]
    def u32(self, a): return struct.unpack_from(">I", self.d, a - self.base)[0]
    def s32(self, a): return struct.unpack_from(">i", self.d, a - self.base)[0]
    def u8h(self, a): return self.d[a - self.base]

SETTINGS = {
    "cell_UVP":       (4100, "u32", 1000),
    "cell_UVPR":      (4104, "u32", 1000),
    "cell_OVP":       (4108, "u32", 1000),
    "cell_OVPR":      (4112, "u32", 1000),
    "soc_100_v":      (4120, "u32", 1000),
    "soc_0_v":        (4124, "u32", 1000),
    "cell_RCV":       (4128, "u32", 1000),
    "power_off_vol":  (4136, "u32", 1000),
    "charge_OTP":     (4172, "s32", 10),
    "charge_OTPR":    (4176, "s32", 10),
    "discharge_OTP":  (4180, "s32", 10),
    "discharge_OTPR": (4184, "s32", 10),
    "charge_UTPR":    (4192, "s32", 10),
    "mos_OTP":        (4196, "s32", 10),
    "mos_OTPR":       (4200, "s32", 10),
}

def decode_settings(b: Block) -> dict:
    out = {}
    for name, (addr, typ, div) in SETTINGS.items():
        raw = b.u32(addr) if typ == "u32" else b.s32(addr)
        out[name] = round(raw / div, 3 if div == 1000 else 1)
    cap = round(b.u32(0x107C) / 1000, 1)
    out["cap_nominal"] = cap if cap > 0 else BATCAP_AH_FALLBACK
    return out

def decode_telemetry(t: Block) -> dict:
    out = {}
    mask = t.u32(0x1240)
    volts = {}
    for n in range(32):
        if mask >> n & 1:
            volts[n + 1] = t.u16(0x1200 + 2 * n) / 1000
            out[f"cell_{n + 1:02d}"] = round(volts[n + 1], 3)
    imax = max(volts, key=volts.get)
    imin = min(volts, key=volts.get)

    cur = t.s32(0x1298)
    if cur > 0:
        cur *= CHG_GAIN
    elif cur < 0:
        cur += DIS_OFFSET_MA
    soc_reg = t.u16(0x12A6)
    bal_state = soc_reg >> 8
    mos = t.u16(0x12C0)

    out.update({
        "total_voltage":       round(t.u32(0x1290) / 1000, 2),
        "power":               round(t.u32(0x1294) / 1000, 1),
        "current":             round(cur / 1000, 2),
        "temp_mos":            t.s16(0x128A) / 10,
        "temp_01":             t.s16(0x129C) / 10,
        "temp_02":             t.s16(0x129E) / 10,
        "temp_03":             t.s16(0x12F8) / 10,
        "temp_04":             t.s16(0x12FA) / 10,
        "temp_05":             t.s16(0x12FC) / 10,
        "cell_avg_voltage":    round(t.u16(0x1244) / 1000, 3),
        "balance_current":     round(t.s16(0x12A4) / 1000, 3),
        "cap_remaining":       round(t.s32(0x12A8) / 1000, 2),
        "cycle_count":         t.u32(0x12B0),
        "cycle_capacity":      round(t.u32(0x12B4) / 1000, 1),
        "soc":                 soc_reg & 0xFF,
        "soh":                 t.u8h(0x12B8),
        "max_cell_voltage":    round(volts[imax], 3),
        "max_cell_number":     imax,
        "min_cell_voltage":    round(volts[imin], 3),
        "min_cell_number":     imin,
        "delta_cell_voltage":  round(t.u16(0x1246) / 1000, 3),
        "balancing_enabled":   bal_state != 0,
        "charging_enabled":    bool(mos >> 8 & 1),
        "discharging_enabled": bool(mos & 1),
        "alarms":              t.u32(0x12A0),
    })
    return out
#########################################################################################
def publish_ha_discovery(client: mqtt.Client, data_keys: list):
    device_info = {
        "identifiers": [DEVICE_ID],
        "name": DEVICE_NAME,
        "manufacturer": "Jikong",
        "model": "JK-BMS (Modbus RTU)",
    }

    all_sensors = dict(SENSORS_META)
    for k in data_keys:
        if k.startswith("cell_") and k[5:].isdigit():
            num = k[5:]
            all_sensors[k] = (f"Cell {num}", "V", "voltage", "measurement", None, "mdi:battery-outline")

    for key, (name, unit, dev_cls, state_cls, ent_cat, icon) in all_sensors.items():
        if key not in data_keys:
            continue
        payload = {
            "name": name,
            "unique_id": f"{DEVICE_ID}_{key}",
            "state_topic": STATE_TOPIC,
            "value_template": f"{{{{ value_json.{key} }}}}",
            "availability_topic": AVAIL_TOPIC,
            "device": device_info,
        }
        if unit:      payload["unit_of_measurement"] = unit
        if dev_cls:   payload["device_class"] = dev_cls
        if state_cls: payload["state_class"] = state_cls
        if ent_cat:   payload["entity_category"] = ent_cat
        if icon:      payload["icon"] = icon
        if unit == "V":    payload["suggested_display_precision"] = 3
        elif unit == "°C": payload["suggested_display_precision"] = 1
        elif unit == "A":  payload["suggested_display_precision"] = 2

        client.publish(f"homeassistant/sensor/{DEVICE_ID}/{key}/config", json.dumps(payload), retain=True)

    for key, (name, dev_cls, icon) in BINARY_SENSORS_META.items():
        if key not in data_keys:
            continue
        payload = {
            "name": name,
            "unique_id": f"{DEVICE_ID}_{key}",
            "state_topic": STATE_TOPIC,
            "value_template": f"{{{{ 'ON' if value_json.{key} else 'OFF' }}}}",
            "availability_topic": AVAIL_TOPIC,
            "device": device_info,
            "device_class": dev_cls,
            "icon": icon,
        }
        client.publish(f"homeassistant/binary_sensor/{DEVICE_ID}/{key}/config", json.dumps(payload), retain=True)

    print("HA Discovery published.", flush=True)

def main():
    client = mqtt.Client(client_id=DEVICE_ID)
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.will_set(AVAIL_TOPIC, "offline", retain=True)
    client.connect(MQTT_HOST, MQTT_PORT, 60)
    client.loop_start()
    client.publish(AVAIL_TOPIC, "online", retain=True)

    bms = Bms()
    settings = {}
    discovery_sent = False
    n = 0

    try:
        while True:
            t0 = time.monotonic()
            try:
                if n % SETTINGS_EVERY == 0:
                    settings = decode_settings(bms.read_block(SETTINGS_BASE, SETTINGS_LEN))
                data = decode_telemetry(bms.read_block(TELEMETRY_BASE, TELEMETRY_LEN))
                data.update(settings)
                data.setdefault("cap_nominal", BATCAP_AH_FALLBACK)

                if not discovery_sent:
                    publish_ha_discovery(client, list(data.keys()))
                    discovery_sent = True

                client.publish(STATE_TOPIC, json.dumps(data))
                client.publish(AVAIL_TOPIC, "online", retain=True)
            except (IOError, serial.SerialException, struct.error) as e:
                print("Error:", e, file=sys.stderr, flush=True)
                time.sleep(1)

            n += 1
            time.sleep(max(0, INTERVAL - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(AVAIL_TOPIC, "offline", retain=True)
        client.loop_stop()
        client.disconnect()

if __name__ == "__main__":
    main()
