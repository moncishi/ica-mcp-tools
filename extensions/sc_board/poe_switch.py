"""TP-LINK TL-SG2206LP PoE switch HTTP client.

Ports 1-4 support PoE power on/off/cycle and live power metrics; ports 5-6 are
uplink-only (link & rate telemetry without PoE).  The switch management CPU is
weak, so all calls serialize behind a module lock with a short cooldown.
"""

from __future__ import annotations

import http.client
import re
import threading
import time
import urllib.parse
from typing import Any

POE_CAPABLE_PORTS: tuple[int, ...] = (1, 2, 3, 4)
UPLINK_PORTS: tuple[int, ...] = (5, 6)

SPEED_NAMES: dict[int, str] = {
    0: "关闭",
    1: "自动",
    2: "10M半双工",
    3: "10M全双工",
    4: "100M半双工",
    5: "100M全双工",
    6: "1000M全双工",
    7: "2.5G全双工",
}

POWER_STATUS_NAMES: dict[int, str] = {
    0: "未供电",
    1: "开启中",
    2: "供电",
    3: "过载",
    4: "短路",
    5: "非标准PD",
    6: "电压过高",
    7: "电压过低",
    8: "硬件错误",
    9: "温度过高",
}

PRIORITY_NAMES: dict[int, str] = {0: "高", 1: "中", 2: "低"}

_SECURITY_KEY = "RDpbLfCPsJZ7fiv"
_SECURITY_DICT = (
    "yLwVl0zKqws7LgKPRQ84Mdt708T1qQ3Ha7xv3H7NyU84p21BriUWBU43odz3iP4rBL3cD02KZciX"
    "TysVXiV8ngg6vL48rPJyAUw0HurW20xqxv9aYb4M9wK1Ae0wlro510qXeU07kV57fQMc8L6aLgML"
    "wygtc0F10a0Dg70TOoouyFhdysuRMO51yY5ZlOZZLEal1h0t9YQW0Ko7oBwmCAHoic4HYbUyVeU3"
    "sfQ1xtXcPcf1aT303wAQhv66qzW"
)

_switch_io_lock = threading.Lock()
_last_request_monotonic: float = 0.0
MIN_SWITCH_COOLDOWN_S = 0.4
POST_ACTION_SETTLE_S = 1.5


def security_encode(password: str) -> str:
    """Encode plaintext switch password using TP-LINK web UI ``securityEncode``."""
    len1 = len(_SECURITY_KEY)
    len2 = len(password)
    len_dict = len(_SECURITY_DICT)
    out: list[str] = []
    for idx in range(max(len1, len2)):
        cl = ord(_SECURITY_KEY[idx]) if idx < len1 else 0xBB
        cr = ord(password[idx]) if idx < len2 else 0xBB
        out.append(_SECURITY_DICT[(cl ^ cr) % len_dict])
    return "".join(out)


def _num_list(text: str) -> list[int]:
    return [int(x) for x in text.split(",") if x.strip()]


def validate_poe_ports(ports: list[int]) -> list[int]:
    """Ensure every port is a valid controllable PoE port (1-4, deduplicated)."""
    if not ports:
        raise ValueError("No PoE port specified (valid ports: 1-4)")
    cleaned: list[int] = []
    for raw in ports:
        p = int(raw)
        if p not in POE_CAPABLE_PORTS:
            if p in UPLINK_PORTS:
                raise ValueError(
                    f"Port {p} is an uplink port (5-6) and does not support PoE; "
                    "only ports 1-4 support PoE power control"
                )
            raise ValueError(f"Invalid PoE port {p}; controllable ports are 1-4")
        if p not in cleaned:
            cleaned.append(p)
    return cleaned


class TPLinkSwitch:
    """Synchronous HTTP client for TP-LINK TL-SG2206LP."""

    def __init__(self, host: str, port: int = 80, timeout: float = 20.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.cookie: str | None = None
        self.tid: str | None = None

    def _req(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        ctype: str | None = None,
    ) -> tuple[int, str]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            headers: dict[str, str] = {
                "User-Agent": "Mozilla/5.0",
                "Referer": f"http://{self.host}/",
            }
            if self.cookie:
                headers["Cookie"] = self.cookie
            if body is not None:
                headers["Content-Type"] = ctype or "application/x-www-form-urlencoded"
                headers["Content-Length"] = str(len(body))
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read().decode("utf-8", "replace")
            sc = resp.getheader("Set-Cookie")
            if sc:
                self.cookie = sc.split(";")[0]
            return resp.status, data
        finally:
            conn.close()

    def login(self, user: str, password: str) -> bool:
        encoded_pw = security_encode(password)
        body = urllib.parse.urlencode(
            {
                "username": user,
                "password": encoded_pw,
                "isIe": "false",
                "btn_clear": "null",
                "logon": "Login",
            }
        ).encode("ascii")
        self._req("POST", "/logon.cgi", body)
        _, home = self._req("GET", "/")
        match = re.search(r"g_tid=([0-9]+)", home)
        self.tid = match.group(1) if match else None
        return self.tid is not None

    def logout(self) -> None:
        try:
            self._req("GET", "/Logout.htm")
        except Exception:  # noqa: BLE001 - best-effort logout
            pass

    def poe(self) -> dict[str, Any]:
        """Read ``/PoeConfigRpm.htm`` global & per-port PoE telemetry."""
        _, page = self._req("GET", "/PoeConfigRpm.htm")

        def lst(key: str) -> list[int] | None:
            m = re.search(key + r":\s*\[([^\]]*)\]", page)
            return _num_list(m.group(1)) if m else None

        def one(key: str) -> int | None:
            m = re.search(key + r":\s*([0-9]+)", page)
            return int(m.group(1)) if m else None

        return {
            "limit_01w": one("system_power_limit"),
            "used_01w": one("system_power_consumption"),
            "remain_01w": one("system_power_remain"),
            "state": lst("state"),
            "priority": lst("priority"),
            "limit": lst("powerlimit"),
            "power": lst("power"),
            "current": lst("current"),
            "voltage": lst("voltage"),
            "pdclass": lst("pdclass"),
            "pstatus": lst("powerstatus"),
        }

    def ports(self) -> dict[str, Any]:
        """Read ``/MainRpm.htm`` link state, negotiated speed, and rx/tx Mbps."""
        _, main = self._req("GET", "/MainRpm.htm")

        def lst(key: str) -> list[int] | None:
            m = re.search(key + r":\s*\[([^\]]*)\]", main)
            return _num_list(m.group(1)) if m else None

        def one_str(key: str) -> str | None:
            m = re.search(key + r':\s*\["([^"]*)"\]', main)
            return m.group(1) if m else None

        return {
            "state": lst("state"),
            "spd_cfg": lst("spd_cfg"),
            "spd_act": lst("spd_act"),
            "rx_rate": lst("rx_rate"),
            "tx_rate": lst("tx_rate"),
            "is_poe": lst("is_poe_port"),
            "worktime": one_str("workTime"),
            "firmware": one_str("firmwareStr"),
        }

    def poe_set(self, ports: list[int], enable: bool) -> tuple[int, str]:
        """Enable (``enable=True``) or disable PoE power on *ports* (1-4)."""
        valid = validate_poe_ports(ports)
        fields: dict[str, str] = {
            "name_pstate": "2" if enable else "1",
            "token": str(self.tid or ""),
        }
        for p in valid:
            fields[f"sel_{p}"] = "1"
        body = urllib.parse.urlencode(fields).encode("ascii")
        return self._req("POST", "/poe_port_config.cgi", body)

    def poe_cycle(self, port: int) -> tuple[int, str]:
        """Power-cycle a single PoE *port* (1-4)."""
        [valid] = validate_poe_ports([port])
        body = urllib.parse.urlencode(
            {
                f"reset_{valid}": "重新上电",
                "token": str(self.tid or ""),
            }
        ).encode("utf-8")
        return self._req("POST", "/poe_port_config.cgi", body)


def _format_poe_ports(
    poe_raw: dict[str, Any],
    ports_raw: dict[str, Any] | None,
    port_map: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    poe_states = poe_raw.get("state") or []
    powers = poe_raw.get("power") or []
    currents = poe_raw.get("current") or []
    voltages = poe_raw.get("voltage") or []
    pdclasses = poe_raw.get("pdclass") or []
    pstatuses = poe_raw.get("pstatus") or []
    priorities = poe_raw.get("priority") or []

    link_spd_act = (ports_raw or {}).get("spd_act") or []
    link_spd_cfg = (ports_raw or {}).get("spd_cfg") or []
    rx_rates = (ports_raw or {}).get("rx_rate") or []
    tx_rates = (ports_raw or {}).get("tx_rate") or []

    total_ports = max(len(link_spd_act), len(poe_states), 6)
    items: list[dict[str, Any]] = []
    for idx in range(total_ports):
        port_no = idx + 1
        is_poe = port_no in POE_CAPABLE_PORTS and idx < len(poe_states)
        mapping = port_map.get(port_no, {})
        entry: dict[str, Any] = {
            "port": port_no,
            "role": "poe" if port_no in POE_CAPABLE_PORTS else "uplink",
            "poe_capable": port_no in POE_CAPABLE_PORTS,
            "serial": mapping.get("serial", ""),
            "ip": mapping.get("ip", ""),
        }
        if mapping.get("name"):
            entry["name"] = mapping["name"]

        if is_poe:
            pstat_code = pstatuses[idx] if idx < len(pstatuses) else None
            prio_code = priorities[idx] if idx < len(priorities) else None
            entry["poe_enabled"] = bool(poe_states[idx])
            entry["power_w"] = round(powers[idx] / 10.0, 1) if idx < len(powers) else None
            entry["current_ma"] = currents[idx] if idx < len(currents) else None
            entry["voltage_v"] = round(voltages[idx] / 10.0, 1) if idx < len(voltages) else None
            entry["pd_class"] = pdclasses[idx] if idx < len(pdclasses) else None
            entry["power_status_code"] = pstat_code
            entry["power_status"] = POWER_STATUS_NAMES.get(pstat_code, "未知") if pstat_code is not None else None
            entry["priority"] = PRIORITY_NAMES.get(prio_code, str(prio_code)) if prio_code is not None else None

        if idx < len(link_spd_act):
            act = link_spd_act[idx]
            cfg = link_spd_cfg[idx] if idx < len(link_spd_cfg) else None
            entry["link_up"] = act != 0
            entry["speed"] = SPEED_NAMES.get(act, str(act))
            if cfg is not None:
                entry["configured_speed"] = SPEED_NAMES.get(cfg, str(cfg))
            entry["rx_mbps"] = rx_rates[idx] if idx < len(rx_rates) else 0
            entry["tx_mbps"] = tx_rates[idx] if idx < len(tx_rates) else 0

        items.append(entry)
    return items


def run_switch_action(
    *,
    host: str,
    user: str,
    password: str,
    action: str,
    target_ports: list[int] | None = None,
    port_mappings: list[dict[str, Any]] | None = None,
    switch_cls: type[TPLinkSwitch] = TPLinkSwitch,
    cooldown_s: float = MIN_SWITCH_COOLDOWN_S,
    settle_s: float = POST_ACTION_SETTLE_S,
) -> dict[str, Any]:
    """Execute one serialized PoE switch transaction (login -> action -> logout)."""
    global _last_request_monotonic

    if action in ("on", "off", "cycle"):
        validated_ports = validate_poe_ports(target_ports or [])
    else:
        validated_ports = []

    port_map = {
        int(item["port"]): item
        for item in (port_mappings or [])
        if isinstance(item, dict) and item.get("port") in POE_CAPABLE_PORTS
    }

    with _switch_io_lock:
        if cooldown_s > 0:
            elapsed = time.monotonic() - _last_request_monotonic
            if _last_request_monotonic > 0 and elapsed < cooldown_s:
                time.sleep(cooldown_s - elapsed)

        sw = switch_cls(host)
        try:
            if not sw.login(user, password):
                raise RuntimeError(
                    f"TP-LINK switch login failed on {host} "
                    "(check poe_user/poe_password or wait for active web session to expire)"
                )

            if action == "linkrate":
                ports_raw = sw.ports()
                items = _format_poe_ports({}, ports_raw, port_map)
                total_rx = sum(p.get("rx_mbps", 0) for p in items if p.get("link_up"))
                total_tx = sum(p.get("tx_mbps", 0) for p in items if p.get("link_up"))
                return {
                    "host": host,
                    "action": "linkrate",
                    "firmware": ports_raw.get("firmware"),
                    "worktime": ports_raw.get("worktime"),
                    "ports": items,
                    "total_rx_mbps": total_rx,
                    "total_tx_mbps": total_tx,
                }

            if action == "status":
                ports_raw = sw.ports()
                poe_raw = sw.poe()
                limit_01w = poe_raw.get("limit_01w")
                used_01w = poe_raw.get("used_01w")
                remain_01w = poe_raw.get("remain_01w")
                return {
                    "host": host,
                    "action": "status",
                    "firmware": ports_raw.get("firmware"),
                    "worktime": ports_raw.get("worktime"),
                    "global_power": {
                        "limit_w": round(limit_01w / 10.0, 1) if limit_01w is not None else None,
                        "used_w": round(used_01w / 10.0, 1) if used_01w is not None else None,
                        "remain_w": round(remain_01w / 10.0, 1) if remain_01w is not None else None,
                    },
                    "ports": _format_poe_ports(poe_raw, ports_raw, port_map),
                }

            if action in ("on", "off"):
                status_code, _ = sw.poe_set(validated_ports, action == "on")
                if settle_s > 0:
                    time.sleep(settle_s)
                poe_raw = sw.poe()
                return {
                    "host": host,
                    "action": action,
                    "affected_ports": validated_ports,
                    "http_status": status_code,
                    "ports": [
                        item
                        for item in _format_poe_ports(poe_raw, None, port_map)
                        if item["port"] in POE_CAPABLE_PORTS
                    ],
                }

            if action == "cycle":
                http_statuses: dict[int, int] = {}
                for port_no in validated_ports:
                    code, _ = sw.poe_cycle(port_no)
                    http_statuses[port_no] = code
                if settle_s > 0:
                    time.sleep(settle_s)
                poe_raw = sw.poe()
                return {
                    "host": host,
                    "action": "cycle",
                    "affected_ports": validated_ports,
                    "http_statuses": http_statuses,
                    "ports": [
                        item
                        for item in _format_poe_ports(poe_raw, None, port_map)
                        if item["port"] in POE_CAPABLE_PORTS
                    ],
                }

            raise ValueError(
                f"Unknown action: {action!r} (use status|on|off|cycle|linkrate)"
            )
        finally:
            sw.logout()
            _last_request_monotonic = time.monotonic()
