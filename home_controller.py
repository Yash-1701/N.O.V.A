from __future__ import annotations

import argparse
import difflib
import ipaddress
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from nova_events import event_bus

try:
    from samsungtvws import SamsungTVWS
except Exception:
    SamsungTVWS = None

try:
    import urllib3 as _urllib3
    _urllib3.disable_warnings(_urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

BASE_DIR = Path(__file__).resolve().parent
TOKEN_FILE = (BASE_DIR / "tv_token.txt").resolve()

load_dotenv(BASE_DIR / ".env", override=True)

_KNOWN_APP_IDS: Dict[str, List[str]] = {
    "prime video": ["3201910019365", "3201512006785", "org.tizen.primevideo"],
    "netflix": ["3201907018807", "11101200001", "org.tizen.netflix-app"],
    "youtube": ["111299001912"],
    "spotify": ["3201606009684"],
    "apple tv": ["3201807016597"],
    "jiohotstar": ["3201909019075", "3201802015830", "3201606009798", "3202006020892", "3202305031161"],
    "zee5": ["3201905018508", "3201805016341", "3201910019378"],
    "sonyliv": ["3201805016278", "3201901017640", "3202007021281"],
    "mx player": ["3202009021802"],
    "plex": ["3201512006963"],
    "internet": ["org.tizen.browser", "3201907018784"],
}

_APP_ALIASES: Dict[str, List[str]] = {
    "prime video": ["prime video", "amazon prime", "amazon prime video", "prime"],
    "netflix": ["netflix"],
    "youtube": ["youtube", "you tube"],
    "jiohotstar": ["jiohotstar", "hotstar", "disney+ hotstar", "disney hotstar", "jiocinema"],
    "zee5": ["zee5", "zee 5", "zee"],
    "sonyliv": ["sonyliv", "sony liv", "sony"],
    "spotify": ["spotify"],
    "apple tv": ["apple tv", "appletv"],
    "jiosaavn": ["jiosaavn", "saavn"],
    "mx player": ["mx player", "mxplayer"],
    "plex": ["plex"],
    "internet": ["internet", "browser", "samsung internet"],
}

_KEY_MAP: Dict[str, str] = {
    "power": "KEY_POWER",
    "home": "KEY_HOME",
    "back": "KEY_RETURN",
    "return": "KEY_RETURN",
    "exit": "KEY_EXIT",
    "enter": "KEY_ENTER",
    "ok": "KEY_ENTER",
    "select": "KEY_ENTER",
    "up": "KEY_UP",
    "down": "KEY_DOWN",
    "left": "KEY_LEFT",
    "right": "KEY_RIGHT",
    "play": "KEY_PLAY",
    "pause": "KEY_PAUSE",
    "stop": "KEY_STOP",
    "rewind": "KEY_REWIND",
    "ff": "KEY_FF",
    "fast forward": "KEY_FF",
    "mute": "KEY_MUTE",
    "unmute": "KEY_MUTE",
    "volup": "KEY_VOLUP",
    "volume up": "KEY_VOLUP",
    "voldown": "KEY_VOLDOWN",
    "volume down": "KEY_VOLDOWN",
    "source": "KEY_SOURCE",
    "search": "KEY_SEARCH",
    "menu": "KEY_MENU",
    "info": "KEY_INFO",
    "hdmi1": "KEY_HDMI1",
    "hdmi2": "KEY_HDMI2",
    "hdmi3": "KEY_HDMI3",
    "hdmi4": "KEY_HDMI4",
}

def _is_placeholder_ip(ip: str) -> bool:
    clean = (ip or "").strip().lower()
    if not clean or "xx" in clean:
        return True
    try:
        ipaddress.IPv4Address(clean)
        return False
    except ValueError:
        return True

def _clean_mac(mac: str) -> Optional[str]:
    clean = re.sub(r"[^0-9A-Fa-f]", "", (mac or "").strip())
    if len(clean) != 12:
        return None
    if clean.lower() == "aabbccddeeff":
        return None
    return clean.upper()

class HomeController:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._app_cache: Dict[str, str] = {}
        self._app_display: Dict[str, str] = {}
        self._app_cache_ts: float = 0.0
        self._tv_port: int = 8002
        self._tv_timeout: float = 8.0

    def _get_config(self) -> Dict[str, str]:
        load_dotenv(BASE_DIR / ".env", override=True)
        ip = os.getenv("SAMSUNG_TV_IP", "").strip()
        mac = os.getenv("SAMSUNG_TV_MAC", "").strip()
        hdmi_key = os.getenv("SAMSUNG_TV_TATA_PLAY_HDMI", "KEY_HDMI1").strip().upper() or "KEY_HDMI1"
        if not hdmi_key.startswith("KEY_"):
            hdmi_key = f"KEY_{hdmi_key}"
        return {"ip": ip, "mac": mac, "hdmi_key": hdmi_key}

    def _check_ready(self) -> Optional[Dict[str, Any]]:
        if SamsungTVWS is None:
            msg = "samsungtvws package is not installed. Run: pip install \"samsungtvws[async,encrypted,cli]\""
            event_bus.log("ERROR", "home_controller", msg)
            return {"ok": False, "error": msg, "message": msg}
        cfg = self._get_config()
        if _is_placeholder_ip(cfg["ip"]):
            msg = "Boss, please set SAMSUNG_TV_IP in .env to your Samsung TV's real IP address (Settings -> Network Status)."
            event_bus.log("WARNING", "home_controller", msg)
            return {"ok": False, "error": "invalid_tv_ip", "message": msg}
        return None

    def _create_tv(self) -> Any:
        cfg = self._get_config()
        return SamsungTVWS(
            host=cfg["ip"],
            port=self._tv_port,
            token_file=str(TOKEN_FILE),
            timeout=self._tv_timeout,
            key_press_delay=0.35,
            name="NovaRemote",
        )

    def _format_tv_error(self, exc: Exception, action: str) -> Dict[str, Any]:
        err_text = f"{type(exc).__name__}: {exc}"
        low = err_text.lower()
        event_bus.log("ERROR", "home_controller", f"Samsung TV {action} failed: {err_text}", exc)
        if "unauthorized" in low or "denied" in low or "token" in low:
            msg = "Boss, the Samsung TV denied pairing. Please accept the Allow popup on the TV screen and retry."
        elif "timed out" in low or "timeout" in low or "refused" in low or "unreachable" in low or "winerror" in low:
            cfg = self._get_config()
            msg = f"Boss, I couldn't reach your Samsung TV at {cfg['ip']}:{self._tv_port}. Make sure the TV is on and on the same Wi-Fi."
        else:
            msg = f"Boss, Samsung TV {action} failed: {exc}"
        return {"ok": False, "error": err_text, "message": msg}

    def _send_wol(self, mac_hex: str, target_ip: str = "") -> List[str]:
        mac_bytes = bytes.fromhex(mac_hex)
        packet = b"\xff" * 6 + mac_bytes * 16
        targets: List[Tuple[str, int]] = [
            ("255.255.255.255", 9),
            ("255.255.255.255", 7),
        ]
        if target_ip and not _is_placeholder_ip(target_ip):
            parts = target_ip.split(".")
            if len(parts) == 4:
                subnet_bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
                targets.append((subnet_bcast, 9))
        sent_to: List[str] = []
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for host, port in targets:
                try:
                    sock.sendto(packet, (host, port))
                    sent_to.append(f"{host}:{port}")
                except Exception:
                    continue
        return sent_to

    def _with_tv(self, action: str, fn: Any) -> Dict[str, Any]:
        err = self._check_ready()
        if err is not None:
            return err
        with self._lock:
            tv = None
            try:
                tv = self._create_tv()
                return fn(tv)
            except Exception as exc:
                return self._format_tv_error(exc, action)
            finally:
                if tv is not None:
                    try:
                        tv.close()
                    except Exception:
                        pass

    def tv_power(self, state: str) -> Dict[str, Any]:
        s = (state or "").lower().strip()
        cfg = self._get_config()
        if s in ("on", "wake", "chalu", "start"):
            mac_hex = _clean_mac(cfg["mac"])
            if not mac_hex:
                msg = "Boss, please set SAMSUNG_TV_MAC in .env to your TV's real MAC address to power it on."
                event_bus.log("WARNING", "home_controller", msg)
                return {"ok": False, "error": "invalid_tv_mac", "message": msg}
            try:
                sent_to = self._send_wol(mac_hex, cfg["ip"])
                if not sent_to:
                    raise RuntimeError("No Wake-on-LAN broadcast packet could be sent.")
                event_bus.log("INFO", "home_controller", f"Sent Wake-on-LAN packet to {cfg['mac']} via {', '.join(sent_to)}")
                return {
                    "ok": True,
                    "state": "on",
                    "mac": cfg["mac"],
                    "broadcasts": sent_to,
                    "message": "Sent power-on signal to your Samsung TV, Boss.",
                }
            except Exception as exc:
                return self._format_tv_error(exc, "power on")

        if s in ("off", "standby", "band", "sleep", "shutdown"):
            def _do_off(tv: Any) -> Dict[str, Any]:
                tv.send_key("KEY_POWER")
                event_bus.log("INFO", "home_controller", "Sent KEY_POWER to Samsung TV.")
                return {"ok": True, "state": "off", "key": "KEY_POWER", "message": "Turned off your Samsung TV, Boss."}
            return self._with_tv("power off", _do_off)

        return {"ok": False, "error": f"Unknown TV power state: {state}", "message": f"Unknown TV power state '{state}'."}

    def tv_volume(self, action: str, steps: int = 1) -> Dict[str, Any]:
        act = (action or "").lower().strip()
        count = max(1, min(30, int(steps or 1)))
        if act in ("up", "increase", "badhao", "louder"):
            key = "KEY_VOLUP"
            label = f"Increased TV volume by {count} step(s), Boss."
        elif act in ("down", "decrease", "kam", "quieter", "lower"):
            key = "KEY_VOLDOWN"
            label = f"Decreased TV volume by {count} step(s), Boss."
        elif act in ("mute", "unmute", "toggle_mute"):
            key = "KEY_MUTE"
            count = 1
            label = "Toggled TV mute, Boss."
        else:
            return {"ok": False, "error": f"Unknown volume action: {action}", "message": f"Unknown TV volume action '{action}'."}

        def _do_vol(tv: Any) -> Dict[str, Any]:
            for idx in range(count):
                tv.send_key(key)
                if idx + 1 < count:
                    time.sleep(0.15)
            event_bus.log("INFO", "home_controller", f"Sent {key} x{count} to Samsung TV.")
            return {"ok": True, "action": act, "key": key, "steps": count, "message": label}

        return self._with_tv(f"volume {act}", _do_vol)

    def tv_switch_source(self, target: str = "tata_play") -> Dict[str, Any]:
        t = (target or "tata_play").lower().strip()
        cfg = self._get_config()
        if t in ("", "tata_play", "tata play", "tata sky", "tatasky", "stb", "set top box", "tv", "cable"):
            key = cfg["hdmi_key"]
            label = f"Switched TV to Tata Play ({key}), Boss."
        elif re.fullmatch(r"hdmi\s*([1-4])", t):
            num = re.findall(r"[1-4]", t)[0]
            key = f"KEY_HDMI{num}"
            label = f"Switched TV to HDMI {num}, Boss."
        elif t in ("cycle", "source", "input", "next"):
            key = "KEY_SOURCE"
            label = "Opened TV source selector, Boss."
        else:
            key = "KEY_SOURCE"
            label = f"Opened TV source menu for '{target}', Boss."

        def _do_src(tv: Any) -> Dict[str, Any]:
            tv.send_key(key)
            event_bus.log("INFO", "home_controller", f"Switched TV source via {key}.")
            return {"ok": True, "target": target, "key": key, "message": label}

        return self._with_tv("switch source", _do_src)

    def tv_key(self, key_name: str) -> Dict[str, Any]:
        raw = (key_name or "").strip().lower()
        key = _KEY_MAP.get(raw)
        if not key:
            if raw.startswith("key_"):
                key = raw.upper()
            else:
                return {"ok": False, "error": f"Unsupported TV key: {key_name}", "message": f"Unsupported TV key '{key_name}'."}

        def _do_key(tv: Any) -> Dict[str, Any]:
            tv.send_key(key)
            event_bus.log("INFO", "home_controller", f"Sent remote key {key} to Samsung TV.")
            return {"ok": True, "key": key, "message": f"Sent {key} to your TV, Boss."}

        return self._with_tv(f"key {key}", _do_key)

    def _populate_cache(self, apps: Any) -> int:
        entries: List[Any] = []
        if isinstance(apps, list):
            entries = apps
        elif isinstance(apps, dict):
            nested = apps.get("data")
            if isinstance(nested, dict) and isinstance(nested.get("data"), list):
                entries = nested["data"]
            elif isinstance(nested, list):
                entries = nested
            elif apps.get("appId") or apps.get("app_id") or apps.get("id"):
                entries = [apps]
        else:
            return 0

        cache: Dict[str, str] = {}
        display: Dict[str, str] = {}
        for item in entries:
            if not isinstance(item, dict):
                continue
            app_id = str(item.get("appId") or item.get("app_id") or item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            if not app_id or not name:
                continue
            cache[name.lower()] = app_id
            display[app_id] = name
        if cache:
            self._app_cache.update(cache)
            self._app_display.update(display)
            self._app_cache_ts = time.time()
        return len(cache)

    def _canonical_app_key(self, app_name: str) -> Optional[str]:
        q = re.sub(r"\s+", " ", (app_name or "").lower()).strip()
        if not q:
            return None
        if q in _KNOWN_APP_IDS:
            return q
        for canon, aliases in _APP_ALIASES.items():
            if q == canon or q in aliases or any(a in q for a in aliases):
                return canon
        return None

    def _probe_known_app(self, tv: Any, app_name: str) -> Optional[Tuple[str, str]]:
        canon = self._canonical_app_key(app_name)
        if not canon:
            return None
        for aid in _KNOWN_APP_IDS.get(canon, []):
            try:
                st = tv.rest_app_status(aid)
                if isinstance(st, dict) and st.get("id"):
                    found_id = str(st.get("id")).strip()
                    found_name = str(st.get("name") or canon.title()).strip()
                    if found_id:
                        self._app_cache[found_name.lower()] = found_id
                        self._app_cache[canon] = found_id
                        self._app_display[found_id] = found_name
                        self._app_cache_ts = time.time()
                        return found_id, found_name
            except Exception:
                continue
        return None

    def _probe_all_known_apps(self, tv: Any) -> int:
        found = 0
        for canon in _KNOWN_APP_IDS:
            if self._probe_known_app(tv, canon) is not None:
                found += 1
        return found

    def tv_list_apps(self, refresh: bool = False) -> Dict[str, Any]:
        if not refresh and self._app_cache and (time.time() - self._app_cache_ts) < 600:
            items = [{"name": self._app_display.get(aid, n), "app_id": aid} for aid, n in sorted(self._app_display.items(), key=lambda kv: kv[1].lower())]
            return {
                "ok": True,
                "apps": items,
                "cached": True,
                "message": f"Found {len(items)} cached TV app(s), Boss.",
            }

        def _do_list(tv: Any) -> Dict[str, Any]:
            raw_apps: Any = None
            try:
                raw_apps = tv.app_list()
            except Exception as ws_exc:
                event_bus.log("INFO", "home_controller", f"WebSocket app_list unavailable ({type(ws_exc).__name__}); probing REST app IDs.")
            count = self._populate_cache(raw_apps)
            if count == 0:
                count = self._probe_all_known_apps(tv)
            if not self._app_display:
                return {
                    "ok": False,
                    "apps": [],
                    "error": "empty_app_list",
                    "message": "Boss, the TV returned no installed app list (some Samsung models restrict app listing).",
                }
            items = [{"name": n, "app_id": aid} for aid, n in sorted(self._app_display.items(), key=lambda kv: kv[1].lower())]
            names_preview = ", ".join(it["name"] for it in items[:15])
            event_bus.log("INFO", "home_controller", f"Cached {len(items)} Samsung TV apps.")
            return {
                "ok": True,
                "apps": items,
                "cached": False,
                "message": f"Found {len(items)} TV app(s): {names_preview}",
            }

        return self._with_tv("list apps", _do_list)

    def _resolve_app_id(self, app_name: str) -> Optional[Tuple[str, str]]:
        q = re.sub(r"\s+", " ", (app_name or "").lower()).strip()
        if not q or not self._app_cache:
            return None
        candidates = [q]
        for canon, aliases in _APP_ALIASES.items():
            if q == canon or q in aliases or any(a in q for a in aliases):
                candidates.append(canon)
                candidates.extend(aliases)
        candidates = list(dict.fromkeys(candidates))

        for cand in candidates:
            if cand in self._app_cache:
                aid = self._app_cache[cand]
                return aid, self._app_display.get(aid, cand)
        for cand in candidates:
            for name_low, aid in self._app_cache.items():
                if cand in name_low or name_low in cand:
                    return aid, self._app_display.get(aid, name_low)
        close = difflib.get_close_matches(q, list(self._app_cache.keys()), n=1, cutoff=0.55)
        if close:
            aid = self._app_cache[close[0]]
            return aid, self._app_display.get(aid, close[0])
        return None

    def tv_open_app(self, app_name: str) -> Dict[str, Any]:
        target = (app_name or "").strip()
        if not target:
            return {"ok": False, "error": "empty_app_name", "message": "Please tell me which TV app to open, Boss."}

        match = self._resolve_app_id(target)

        def _do_open(tv: Any) -> Dict[str, Any]:
            resolved = match or self._probe_known_app(tv, target)
            if not resolved:
                try:
                    raw_apps = tv.app_list()
                    self._populate_cache(raw_apps)
                except Exception as ws_exc:
                    event_bus.log("INFO", "home_controller", f"tv.app_list fallback failed ({type(ws_exc).__name__}).")
                resolved = self._resolve_app_id(target)
            if not resolved:
                msg = f"Boss, I couldn't find '{target}' among the installed apps on your Samsung TV."
                event_bus.log("WARNING", "home_controller", msg)
                return {"ok": False, "error": "app_not_found", "message": msg}

            app_id, display_name = resolved
            method_used = "run_app"
            try:
                tv.run_app(app_id)
            except Exception as run_exc:
                event_bus.log("INFO", "home_controller", f"tv.run_app({app_id}) failed, trying rest_app_run: {run_exc}")
                method_used = "rest_app_run"
                rest_res = tv.rest_app_run(app_id)
                if isinstance(rest_res, dict) and rest_res.get("status") == 404:
                    return {
                        "ok": False,
                        "error": "app_not_installed",
                        "message": f"Boss, '{display_name}' ({app_id}) is not installed on your TV.",
                    }
            event_bus.log("INFO", "home_controller", f"Opened {display_name} ({app_id}) on TV via {method_used}.")
            return {
                "ok": True,
                "app_name": display_name,
                "app_id": app_id,
                "method": method_used,
                "message": f"Opening {display_name} on your TV, Boss.",
            }

        return self._with_tv(f"open {target}", _do_open)

    def tv_search_and_open(
        self,
        query: str,
        app_name: Optional[str] = None,
        auto_play: bool = True,
    ) -> Dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "empty_query", "message": "Please tell me what to search on the TV, Boss."}

        steps: List[str] = []
        app_low = (app_name or "").lower().strip()
        opened_label = app_name.strip() if app_name and app_name.strip() else "current TV app"

        if app_name and app_name.strip():
            open_res = self.tv_open_app(app_name)
            if not open_res.get("ok"):
                return open_res
            opened_label = str(open_res.get("app_name") or app_name)
            app_low = opened_label.lower()
            steps.append(f"opened:{opened_label}")
            time.sleep(4.0)

        def _do_search(tv: Any) -> Dict[str, Any]:
            deep_tried = False
            if opened_label and self._app_cache:
                m_aid = self._resolve_app_id(opened_label)
                if m_aid:
                    aid_val = m_aid[0]
                    try:
                        tv.run_app(aid_val, app_type="DEEP_LINK", meta_tag=q)
                        deep_tried = True
                        steps.append(f"deep_link:{aid_val}")
                    except Exception:
                        pass

            nav_keys = ["KEY_LEFT", "KEY_UP", "KEY_ENTER"]
            for k in nav_keys:
                tv.send_key(k)
                steps.append(k)
                time.sleep(0.45)

            text_sent = False
            try:
                tv.send_text(q)
                text_sent = True
                steps.append(f"send_text:{q}")
                time.sleep(0.55)
                tv.send_key("KEY_ENTER")
                steps.append("KEY_ENTER")
            except Exception as txt_exc:
                steps.append(f"send_text_skipped:{type(txt_exc).__name__}")

            if auto_play and text_sent:
                time.sleep(1.5)
                if "youtube" in app_low:
                    tv.send_key("KEY_DOWN")
                    steps.append("KEY_DOWN")
                    time.sleep(0.35)
                tv.send_key("KEY_ENTER")
                steps.append("auto_play:KEY_ENTER")

            manual_note = (
                "TV firmware may ignore automated in-app search keys; use your TV remote if results did not populate."
            )
            event_bus.log("INFO", "home_controller", f"TV search best-effort ({opened_label}): {' -> '.join(steps)}")
            return {
                "ok": True,
                "device": "tv",
                "query": q,
                "app_name": opened_label,
                "auto_play": auto_play,
                "deep_link_attempted": deep_tried,
                "text_sent": text_sent,
                "manual_selection_needed": True,
                "fallback_reason": manual_note,
                "steps": steps,
                "message": f"Opened {opened_label} on your TV and tried searching '{q}', Boss. Manual remote selection may be needed.",
            }

        return self._with_tv(f"search '{q}'", _do_search)

    def get_status(self) -> Dict[str, Any]:
        cfg = self._get_config()
        return {
            "library_installed": SamsungTVWS is not None,
            "ip_configured": not _is_placeholder_ip(cfg["ip"]),
            "ip": cfg["ip"],
            "mac_configured": _clean_mac(cfg["mac"]) is not None,
            "tata_play_hdmi": cfg["hdmi_key"],
            "token_file_exists": TOKEN_FILE.is_file(),
            "cached_apps": len(self._app_cache),
        }

home_controller = HomeController()

def _run_cli() -> int:
    parser = argparse.ArgumentParser(description="N.O.V.A. Samsung Smart TV Controller")
    parser.add_argument("--list-apps", action="store_true", help="Connect to TV and list installed apps (triggers pairing popup if first run)")
    parser.add_argument("--status", action="store_true", help="Print TV configuration status")
    parser.add_argument("--power", choices=["on", "off"], help="Power TV on (WoL) or off")
    parser.add_argument("--open", dest="open_app", help="Open an installed app by name")
    parser.add_argument("--source", dest="source_target", help="Switch source (tata_play, hdmi1..hdmi4, cycle)")
    args = parser.parse_args()

    if args.status:
        import json
        print(json.dumps(home_controller.get_status(), indent=2))
        return 0
    if args.list_apps:
        res = home_controller.tv_list_apps(refresh=True)
        print(res.get("message", ""))
        for app in res.get("apps") or []:
            print(f"  - {app['name']} ({app['app_id']})")
        return 0 if res.get("ok") else 1
    if args.power:
        res = home_controller.tv_power(args.power)
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1
    if args.open_app:
        res = home_controller.tv_open_app(args.open_app)
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1
    if args.source_target:
        res = home_controller.tv_switch_source(args.source_target)
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1

    import json
    print(json.dumps(home_controller.get_status(), indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(_run_cli())
