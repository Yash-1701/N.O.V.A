from __future__ import annotations

import datetime
import math
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "nova_data.db"

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

def normalize_subject(subject: str) -> str:
    clean = re.sub(r"\s+", " ", (subject or "").strip(" ,.!?:;\"'"))
    if not clean:
        return ""
    if len(clean) <= 5 and clean.isalpha():
        return clean.upper()
    words = []
    for w in clean.split(" "):
        if len(w) <= 4 and w.isupper():
            words.append(w)
        elif w.lower() in ("os", "dbms", "ai", "ml", "cn", "se", "cvt", "dsa", "oop", "toc", "coa", "daa", "iot"):
            words.append(w.upper())
        else:
            words.append(w.capitalize())
    return " ".join(words)

def compute_attendance_metrics(attended: int, total: int) -> Dict[str, Any]:
    att = max(0, int(attended))
    tot = max(0, int(total))
    if att > tot:
        tot = att
    if tot == 0:
        return {
            "attended": 0,
            "total": 0,
            "percent": 0.0,
            "meets_80": True,
            "safe_skips": 0,
            "need_to_reach": 0,
        }
    pct = round((att / tot) * 100.0, 1)
    if att * 5 >= tot * 4:
        safe_skips = (5 * att - 4 * tot) // 4
        need_to_reach = 0
        meets = True
    else:
        safe_skips = 0
        need_to_reach = 4 * tot - 5 * att
        meets = False
    return {
        "attended": att,
        "total": tot,
        "percent": pct,
        "meets_80": meets,
        "safe_skips": int(max(0, safe_skips)),
        "need_to_reach": int(max(0, need_to_reach)),
    }

def parse_due_datetime(text: str, now: Optional[datetime.datetime] = None) -> Optional[datetime.datetime]:
    base = now or datetime.datetime.now()
    low = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not low:
        return None

    m_in = re.search(r"\bin\s+(\d+)\s*(day|days|d|hour|hours|hr|hrs|week|weeks)\b", low)
    if m_in:
        val = int(m_in.group(1))
        unit = m_in.group(2)
        if unit.startswith("h"):
            return base + datetime.timedelta(hours=val)
        if unit.startswith("w"):
            return (base + datetime.timedelta(days=7 * val)).replace(hour=23, minute=59, second=0, microsecond=0)
        return (base + datetime.timedelta(days=val)).replace(hour=23, minute=59, second=0, microsecond=0)

    if "tomorrow" in low or "kal" in low:
        return (base + datetime.timedelta(days=1)).replace(hour=23, minute=59, second=0, microsecond=0)
    if "today" in low or "tonight" in low or "aaj" in low:
        return base.replace(hour=23, minute=59, second=0, microsecond=0)

    m_iso = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", low)
    if m_iso:
        try:
            return datetime.datetime(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)), 23, 59)
        except ValueError:
            pass

    month_alt = "|".join(_MONTHS.keys())
    m_md = re.search(rf"\b({month_alt})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{{4}}))?\b", low)
    if m_md:
        mon = _MONTHS[m_md.group(1)]
        day = int(m_md.group(2))
        yr = int(m_md.group(3)) if m_md.group(3) else base.year
        try:
            dt = datetime.datetime(yr, mon, day, 23, 59)
            if not m_md.group(3) and dt < base - datetime.timedelta(days=1):
                dt = datetime.datetime(yr + 1, mon, day, 23, 59)
            return dt
        except ValueError:
            pass

    m_dm = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_alt})(?:\s*,?\s*(\d{{4}}))?\b", low)
    if m_dm:
        day = int(m_dm.group(1))
        mon = _MONTHS[m_dm.group(2)]
        yr = int(m_dm.group(3)) if m_dm.group(3) else base.year
        try:
            dt = datetime.datetime(yr, mon, day, 23, 59)
            if not m_dm.group(3) and dt < base - datetime.timedelta(days=1):
                dt = datetime.datetime(yr + 1, mon, day, 23, 59)
            return dt
        except ValueError:
            pass

    wd_alt = "|".join(_WEEKDAYS.keys())
    m_wd = re.search(rf"\b(?:on\s+|next\s+)?({wd_alt})\b", low)
    if m_wd:
        target_wd = _WEEKDAYS[m_wd.group(1)]
        delta = (target_wd - base.weekday()) % 7
        if delta == 0:
            delta = 7
        return (base + datetime.timedelta(days=delta)).replace(hour=23, minute=59, second=0, microsecond=0)

    return None

def parse_trigger_datetime(text: str, now: Optional[datetime.datetime] = None) -> Optional[datetime.datetime]:
    base = now or datetime.datetime.now()
    low = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not low:
        return None

    m_rel = re.search(r"\bin\s+(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\b", low)
    if m_rel:
        val = int(m_rel.group(1))
        unit = m_rel.group(2)
        if unit.startswith("s"):
            return base + datetime.timedelta(seconds=val)
        if unit.startswith("h"):
            return base + datetime.timedelta(hours=val)
        return base + datetime.timedelta(minutes=val)

    m_time = re.search(r"\b(?:at|for|by)?\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\b", low)
    if not m_time:
        m_time = re.search(r"\b(?:at|for)\s+(\d{1,2}):(\d{2})\b", low)
    if m_time:
        hr = int(m_time.group(1))
        mn = int(m_time.group(2) or 0)
        ampm = (m_time.group(3) or "").replace(".", "").lower() if len(m_time.groups()) >= 3 else ""
        if ampm == "pm" and hr < 12:
            hr += 12
        elif ampm == "am" and hr == 12:
            hr = 0
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            target = base.replace(hour=hr, minute=mn, second=0, microsecond=0)
            if "tomorrow" in low or "kal" in low:
                target += datetime.timedelta(days=1)
            elif target <= base:
                target += datetime.timedelta(days=1)
            return target

    return None

def derive_memory_key(fact: str) -> str:
    clean = re.sub(r"[^\w\s]", " ", (fact or "").lower())
    stop = {"that", "i", "my", "me", "the", "a", "an", "is", "are", "am", "was", "to", "in", "on", "at", "and", "between", "never", "always", "please", "boss", "nova"}
    tokens = [t for t in clean.split() if t and t not in stop]
    if not tokens:
        return re.sub(r"\s+", "_", clean.strip())[:40] or "fact"
    return "_".join(tokens[:5])[:48]

class NovaStore:

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS attendance(
                        subject TEXT PRIMARY KEY,
                        attended INTEGER,
                        total INTEGER,
                        updated_at TEXT
                    );
                    CREATE TABLE IF NOT EXISTS deadlines(
                        id INTEGER PRIMARY KEY,
                        title TEXT,
                        subject TEXT,
                        due_iso TEXT,
                        est_hours REAL,
                        status TEXT
                    );
                    CREATE TABLE IF NOT EXISTS reminders(
                        id INTEGER PRIMARY KEY,
                        kind TEXT,
                        message TEXT,
                        trigger_iso TEXT,
                        done INTEGER DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS memories(
                        id INTEGER PRIMARY KEY,
                        key TEXT,
                        value TEXT,
                        created_at TEXT
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def _now_iso(self) -> str:
        return datetime.datetime.now().replace(microsecond=0).isoformat()

    def set_attendance(self, subject: str, attended: int, total: int) -> Dict[str, Any]:
        sub = normalize_subject(subject)
        if not sub:
            return {"ok": False, "message": "Please specify a valid subject name."}
        att = max(0, int(attended))
        tot = max(0, int(total))
        if att > tot:
            return {"ok": False, "message": f"Attended ({att}) cannot exceed total ({tot}) for {sub}."}
        now_iso = self._now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO attendance(subject, attended, total, updated_at) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(subject) DO UPDATE SET attended=excluded.attended, total=excluded.total, updated_at=excluded.updated_at",
                    (sub, att, tot, now_iso),
                )
                conn.commit()
            finally:
                conn.close()
        m = compute_attendance_metrics(att, tot)
        msg = self._format_attendance_line(sub, m)
        return {"ok": True, "subject": sub, **m, "message": msg}

    def log_attendance(self, subject: str, attended_delta: int, total_delta: int) -> Dict[str, Any]:
        sub = normalize_subject(subject)
        if not sub:
            return {"ok": False, "message": "Please specify a valid subject name."}
        now_iso = self._now_iso()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT attended, total FROM attendance WHERE UPPER(subject) = UPPER(?)",
                    (sub,),
                ).fetchone()
                cur_att = int(row["attended"]) if row else 0
                cur_tot = int(row["total"]) if row else 0
                new_att = max(0, cur_att + int(attended_delta))
                new_tot = max(new_att, cur_tot + int(total_delta))
                conn.execute(
                    "INSERT INTO attendance(subject, attended, total, updated_at) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(subject) DO UPDATE SET attended=excluded.attended, total=excluded.total, updated_at=excluded.updated_at",
                    (sub, new_att, new_tot, now_iso),
                )
                conn.commit()
            finally:
                conn.close()
        m = compute_attendance_metrics(new_att, new_tot)
        action_word = "Logged attended lecture" if attended_delta > 0 else "Logged missed lecture"
        msg = f"{action_word} in {sub}. {self._format_attendance_line(sub, m)}"
        return {"ok": True, "subject": sub, **m, "message": msg}

    def _format_attendance_line(self, subject: str, m: Dict[str, Any]) -> str:
        if m["total"] == 0:
            return f"{subject}: no lectures logged yet."
        if m["meets_80"]:
            skips = m["safe_skips"]
            s_word = "lecture" if skips == 1 else "lectures"
            return f"{subject}: {m['attended']}/{m['total']} ({m['percent']}%) — you can safely skip {skips} {s_word} and stay at or above 80%."
        need = m["need_to_reach"]
        n_word = "lecture" if need == 1 else "lectures"
        return f"{subject}: {m['attended']}/{m['total']} ({m['percent']}%) — below 80%. Attend the next {need} {n_word} in a row to hit 80%."

    def get_attendance(self, subject: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                if subject:
                    sub = normalize_subject(subject)
                    row = conn.execute(
                        "SELECT subject, attended, total, updated_at FROM attendance WHERE UPPER(subject) = UPPER(?)",
                        (sub,),
                    ).fetchone()
                    if not row:
                        return {"ok": False, "subject": sub, "message": f"No attendance logged for {sub} yet, Boss."}
                    m = compute_attendance_metrics(row["attended"], row["total"])
                    return {"ok": True, "subject": row["subject"], **m, "message": self._format_attendance_line(row["subject"], m)}
                rows = conn.execute(
                    "SELECT subject, attended, total, updated_at FROM attendance ORDER BY subject ASC"
                ).fetchall()
            finally:
                conn.close()
        if not rows:
            return {"ok": True, "records": [], "message": "No attendance records saved yet, Boss."}
        recs = []
        lines = []
        for r in rows:
            m = compute_attendance_metrics(r["attended"], r["total"])
            recs.append({"subject": r["subject"], **m, "updated_at": r["updated_at"]})
            lines.append(self._format_attendance_line(r["subject"], m))
        return {"ok": True, "records": recs, "message": "\n".join(lines)}

    def add_deadline(self, title: str, subject: str = "", due_iso: str = "", est_hours: float = 2.0) -> Dict[str, Any]:
        clean_t = re.sub(r"\s+", " ", (title or "").strip(" ,.-"))
        if not clean_t:
            return {"ok": False, "message": "Deadline title cannot be empty."}
        sub = normalize_subject(subject) if subject else ""
        hrs = max(0.5, float(est_hours or 2.0))
        due_val = due_iso or (datetime.datetime.now() + datetime.timedelta(days=3)).replace(hour=23, minute=59, second=0, microsecond=0).isoformat()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO deadlines(title, subject, due_iso, est_hours, status) VALUES(?, ?, ?, ?, 'pending')",
                    (clean_t, sub, due_val, hrs),
                )
                did = int(cur.lastrowid)
                conn.commit()
            finally:
                conn.close()
        due_disp = due_val[:10]
        try:
            due_disp = datetime.datetime.fromisoformat(due_val).strftime("%b %d")
        except Exception:
            pass
        msg = f"Added deadline '{clean_t}' (due {due_disp}, est. {hrs:g}h)."
        return {"ok": True, "id": did, "title": clean_t, "subject": sub, "due_iso": due_val, "est_hours": hrs, "message": msg}

    def list_deadlines(self, include_done: bool = False) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                if include_done:
                    rows = conn.execute("SELECT * FROM deadlines ORDER BY status DESC, due_iso ASC").fetchall()
                else:
                    rows = conn.execute("SELECT * FROM deadlines WHERE status != 'done' ORDER BY due_iso ASC").fetchall()
            finally:
                conn.close()
        items = [dict(r) for r in rows]
        if not items:
            return {"ok": True, "deadlines": [], "message": "No pending deadlines logged, Boss."}
        lines = []
        for d in items:
            try:
                dd = datetime.datetime.fromisoformat(d["due_iso"]).strftime("%b %d")
            except Exception:
                dd = str(d["due_iso"])[:10]
            tag = "[DONE]" if d["status"] == "done" else f"due {dd}"
            lines.append(f"- {d['title']} ({tag}, {float(d['est_hours']):g}h)")
        return {"ok": True, "deadlines": items, "message": "Deadlines:\n" + "\n".join(lines)}

    def complete_deadline(self, title_query: str) -> Dict[str, Any]:
        q = (title_query or "").strip()
        if not q:
            return {"ok": False, "message": "Specify which deadline to mark done."}
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT id, title FROM deadlines WHERE status != 'done' AND LOWER(title) LIKE ? ORDER BY due_iso ASC LIMIT 1",
                    (f"%{q.lower()}%",),
                ).fetchone()
                if not row:
                    return {"ok": False, "message": f"No pending deadline matching '{q}', Boss."}
                conn.execute("UPDATE deadlines SET status = 'done' WHERE id = ?", (row["id"],))
                conn.commit()
            finally:
                conn.close()
        return {"ok": True, "id": int(row["id"]), "title": row["title"], "message": f"Marked '{row['title']}' as done, Boss."}

    def check_week_fit(
        self,
        *,
        daily_sleep_hours: float = 8.0,
        gaming_block_hours: float = 3.0,
        daily_class_misc_hours: float = 9.0,
        schedule_events: Optional[List[Dict[str, Any]]] = None,
        now: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        cur_now = now or datetime.datetime.now()
        horizon = cur_now + datetime.timedelta(days=7)
        daily_avail = max(1.0, round(24.0 - daily_sleep_hours - gaming_block_hours - daily_class_misc_hours, 1))
        sched_deduct = 0.0
        if schedule_events:
            sched_deduct = min(7.0, float(len(schedule_events)) * 1.0)
        weekly_available = max(1.0, round(daily_avail * 7.0 - sched_deduct, 1))

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, title, subject, due_iso, est_hours FROM deadlines WHERE status != 'done' ORDER BY due_iso ASC"
                ).fetchall()
            finally:
                conn.close()

        week_items: List[Dict[str, Any]] = []
        tight_alerts: List[str] = []
        total_needed = 0.0
        cum_needed = 0.0
        max_shortfall = 0.0
        for r in rows:
            try:
                due_dt = datetime.datetime.fromisoformat(str(r["due_iso"]))
            except Exception:
                continue
            if due_dt <= horizon:
                hrs = float(r["est_hours"] or 0.0)
                days_left = max(0.5, (due_dt - cur_now).total_seconds() / 86400.0)
                window_days = max(1.0, math.ceil(days_left))
                cap_before = round(window_days * daily_avail, 1)
                total_needed += hrs
                cum_needed += hrs
                item = {
                    "id": int(r["id"]),
                    "title": r["title"],
                    "due_iso": r["due_iso"],
                    "due_label": due_dt.strftime("%b %d"),
                    "days_left": round(days_left, 1),
                    "est_hours": hrs,
                    "capacity_before": cap_before,
                }
                week_items.append(item)
                if cum_needed > cap_before:
                    sf = round(cum_needed - cap_before, 1)
                    max_shortfall = max(max_shortfall, sf)
                    tight_alerts.append(f"{r['title']} (due {due_dt.strftime('%b %d')}, {sf:g}h tight)")

        total_needed = round(total_needed, 1)
        week_shortfall = round(max(0.0, total_needed - weekly_available), 1)
        effective_shortfall = max(week_shortfall, max_shortfall)
        fits = effective_shortfall <= 0.0

        if not week_items:
            msg = (
                f"Week fits comfortably, Boss — 0h of deadlines due in the next 7 days "
                f"({weekly_available:g}h study capacity after {daily_sleep_hours:g}h sleep & your daily 14:00–17:00 gaming/movie block)."
            )
        elif fits:
            slack = round(weekly_available - total_needed, 1)
            tightest = week_items[0]
            msg = (
                f"Your week fits! {total_needed:g}h needed vs {weekly_available:g}h available "
                f"({slack:g}h buffer, keeping {daily_sleep_hours:g}h sleep and the daily 14:00–17:00 gaming/movie block protected). "
                f"Tightest item: {tightest['title']} (due {tightest['due_label']}, {tightest['est_hours']:g}h vs {tightest['capacity_before']:g}h window)."
            )
        else:
            tight_txt = "; ".join(tight_alerts) if tight_alerts else f"{total_needed:g}h exceeds {weekly_available:g}h weekly capacity"
            msg = (
                f"Warning — your week is overbooked by {effective_shortfall:g}h! "
                f"Needed: {total_needed:g}h vs Available: {weekly_available:g}h "
                f"(respecting {daily_sleep_hours:g}h sleep and the daily 14:00–17:00 gaming/movie block). "
                f"Tightest deadline(s): {tight_txt}."
            )

        return {
            "ok": True,
            "fits": fits,
            "total_needed_hours": total_needed,
            "available_hours": weekly_available,
            "daily_study_hours": daily_avail,
            "blocked_window": "14:00-17:00",
            "shortfall_hours": effective_shortfall,
            "deadlines": week_items,
            "tight_alerts": tight_alerts,
            "message": msg,
        }

    def add_reminder(self, kind: str, message: str, trigger_dt: datetime.datetime) -> Dict[str, Any]:
        k = "alarm" if (kind or "").lower().strip() == "alarm" else "reminder"
        clean_msg = re.sub(r"\s+", " ", (message or "").strip()) or ("Alarm" if k == "alarm" else "Reminder")
        trig_iso = trigger_dt.replace(microsecond=0).isoformat()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO reminders(kind, message, trigger_iso, done) VALUES(?, ?, ?, 0)",
                    (k, clean_msg, trig_iso),
                )
                rid = int(cur.lastrowid)
                conn.commit()
            finally:
                conn.close()
        t_label = trigger_dt.strftime("%I:%M %p").lstrip("0")
        d_label = trigger_dt.strftime("%b %d")
        is_today = trigger_dt.date() == datetime.datetime.now().date()
        when_str = t_label if is_today else f"{d_label} at {t_label}"
        msg = f"{'Alarm' if k == 'alarm' else 'Reminder'} set for {when_str}: {clean_msg}."
        return {"ok": True, "id": rid, "kind": k, "message_text": clean_msg, "trigger_iso": trig_iso, "message": msg}

    def list_reminders(self, include_done: bool = False) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                if include_done:
                    rows = conn.execute("SELECT * FROM reminders ORDER BY done ASC, trigger_iso ASC").fetchall()
                else:
                    rows = conn.execute("SELECT * FROM reminders WHERE done = 0 ORDER BY trigger_iso ASC").fetchall()
            finally:
                conn.close()
        items = [dict(r) for r in rows]
        if not items:
            return {"ok": True, "reminders": [], "message": "No active alarms or reminders, Boss."}
        lines = []
        for r in items:
            try:
                dt = datetime.datetime.fromisoformat(r["trigger_iso"])
                when = dt.strftime("%b %d %I:%M %p")
            except Exception:
                when = str(r["trigger_iso"])
            lines.append(f"- [{r['kind'].upper()}] {when}: {r['message']}")
        return {"ok": True, "reminders": items, "message": "Active reminders & alarms:\n" + "\n".join(lines)}

    def cancel_reminder(self, query: str = "", kind: Optional[str] = None) -> Dict[str, Any]:
        q = (query or "").strip().lower()
        k = kind.lower().strip() if kind else None
        with self._lock:
            conn = self._connect()
            try:
                if q and k:
                    row = conn.execute(
                        "SELECT id, kind, message FROM reminders WHERE done = 0 AND kind = ? AND LOWER(message) LIKE ? ORDER BY trigger_iso ASC LIMIT 1",
                        (k, f"%{q}%"),
                    ).fetchone()
                elif q:
                    row = conn.execute(
                        "SELECT id, kind, message FROM reminders WHERE done = 0 AND LOWER(message) LIKE ? ORDER BY trigger_iso ASC LIMIT 1",
                        (f"%{q}%",),
                    ).fetchone()
                elif k:
                    row = conn.execute(
                        "SELECT id, kind, message FROM reminders WHERE done = 0 AND kind = ? ORDER BY trigger_iso ASC LIMIT 1",
                        (k,),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT id, kind, message FROM reminders WHERE done = 0 ORDER BY trigger_iso ASC LIMIT 1"
                    ).fetchone()
                if not row:
                    return {"ok": False, "message": f"No matching active {k or 'reminder'} found to cancel, Boss."}
                conn.execute("UPDATE reminders SET done = 1 WHERE id = ?", (row["id"],))
                conn.commit()
            finally:
                conn.close()
        return {"ok": True, "id": int(row["id"]), "message": f"Cancelled {row['kind']}: {row['message']}."}

    def pop_due_reminders(self, now: Optional[datetime.datetime] = None) -> List[Dict[str, Any]]:
        now_iso = (now or datetime.datetime.now()).replace(microsecond=0).isoformat()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, kind, message, trigger_iso FROM reminders WHERE done = 0 AND trigger_iso <= ? ORDER BY trigger_iso ASC",
                    (now_iso,),
                ).fetchall()
                if not rows:
                    return []
                ids = [(int(r["id"]),) for r in rows]
                conn.executemany("UPDATE reminders SET done = 1 WHERE id = ?", ids)
                conn.commit()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def clear_stale_reminders(self, grace_minutes: int = 2) -> int:
        cutoff = (datetime.datetime.now() - datetime.timedelta(minutes=max(1, grace_minutes))).replace(microsecond=0).isoformat()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE reminders SET done = 1 WHERE done = 0 AND trigger_iso < ?",
                    (cutoff,),
                )
                count = int(cur.rowcount or 0)
                conn.commit()
                return count
            finally:
                conn.close()

    def save_memory(self, value: str, key: Optional[str] = None) -> Dict[str, Any]:
        clean_val = re.sub(r"\s+", " ", (value or "").strip(" .!?"))
        if not clean_val:
            return {"ok": False, "message": "Memory content cannot be empty."}
        mem_key = (key or derive_memory_key(clean_val)).strip().lower()
        now_iso = self._now_iso()
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT id FROM memories WHERE LOWER(key) = ? OR LOWER(value) = ? LIMIT 1",
                    (mem_key, clean_val.lower()),
                ).fetchone()
                if existing:
                    mid = int(existing["id"])
                    conn.execute(
                        "UPDATE memories SET key = ?, value = ?, created_at = ? WHERE id = ?",
                        (mem_key, clean_val, now_iso, mid),
                    )
                else:
                    cur = conn.execute(
                        "INSERT INTO memories(key, value, created_at) VALUES(?, ?, ?)",
                        (mem_key, clean_val, now_iso),
                    )
                    mid = int(cur.lastrowid)
                conn.commit()
            finally:
                conn.close()
        return {"ok": True, "id": mid, "key": mem_key, "value": clean_val, "message": f"Got it, Boss — I'll remember: {clean_val}."}

    def search_memories(self, query: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        q = (query or "").strip().lower()
        with self._lock:
            conn = self._connect()
            try:
                if q:
                    rows = conn.execute(
                        "SELECT id, key, value, created_at FROM memories WHERE LOWER(key) LIKE ? OR LOWER(value) LIKE ? ORDER BY id DESC LIMIT ?",
                        (f"%{q}%", f"%{q}%", int(limit)),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT id, key, value, created_at FROM memories ORDER BY id DESC LIMIT ?",
                        (int(limit),),
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def forget_memory(self, query: str) -> Dict[str, Any]:
        q = (query or "").strip().lower()
        if not q:
            return {"ok": False, "deleted": 0, "message": "Tell me what topic to forget, Boss."}
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, value FROM memories WHERE LOWER(key) LIKE ? OR LOWER(value) LIKE ?",
                    (f"%{q}%", f"%{q}%"),
                ).fetchall()
                if not rows:
                    return {"ok": False, "deleted": 0, "message": f"I don't have any saved memory matching '{query}', Boss."}
                ids = [(int(r["id"]),) for r in rows]
                conn.executemany("DELETE FROM memories WHERE id = ?", ids)
                conn.commit()
            finally:
                conn.close()
        return {"ok": True, "deleted": len(rows), "removed": [r["value"] for r in rows], "message": f"Forgot {len(rows)} memory item(s) matching '{query}', Boss."}

    def format_memories_for_prompt(self, limit: int = 15) -> str:
        items = self.search_memories("", limit=limit)
        if not items:
            return "None saved yet."
        return "; ".join(f"{it['value']}" for it in items)

nova_store = NovaStore()
