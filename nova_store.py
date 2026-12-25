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
DEFAULT_MEMORY_TTL_DAYS = 5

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

def parse_memory_ttl_timedelta(text: str) -> Optional[datetime.timedelta]:
    low = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not low:
        return None
    m = re.search(
        r"\b(?:for\s+)?(\d+(?:\.\d+)?)\s*(min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|din|week|weeks|hafte)\b",
        low,
    )
    if not m:
        return None
    val = float(m.group(1))
    if val <= 0:
        return None
    unit = m.group(2)
    if unit.startswith("min"):
        return datetime.timedelta(minutes=val)
    if unit.startswith("h"):
        return datetime.timedelta(hours=val)
    if unit.startswith("w") or unit == "hafte":
        return datetime.timedelta(weeks=val)
    return datetime.timedelta(days=val)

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
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        key TEXT,
                        value TEXT,
                        tier TEXT NOT NULL DEFAULT 'ttl',
                        expires_at TEXT NULL,
                        source TEXT DEFAULT 'explicit',
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS uploads(
                        id INTEGER PRIMARY KEY,
                        filename TEXT,
                        mime_type TEXT,
                        path TEXT,
                        local_path TEXT,
                        gemini_file_uri TEXT,
                        uploaded_at TEXT
                    );
                    """
                )
                existing_mem_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
                if "tier" not in existing_mem_cols:
                    conn.execute("ALTER TABLE memories ADD COLUMN tier TEXT NOT NULL DEFAULT 'ttl'")
                if "expires_at" not in existing_mem_cols:
                    conn.execute("ALTER TABLE memories ADD COLUMN expires_at TEXT")
                if "source" not in existing_mem_cols:
                    conn.execute("ALTER TABLE memories ADD COLUMN source TEXT DEFAULT 'explicit'")
                stale_ttl_rows = conn.execute(
                    "SELECT id, created_at FROM memories WHERE tier = 'ttl' AND (expires_at IS NULL OR expires_at = '')"
                ).fetchall()
                for mr in stale_ttl_rows:
                    try:
                        base_dt = datetime.datetime.fromisoformat(str(mr["created_at"]))
                    except Exception:
                        base_dt = datetime.datetime.now()
                    exp_iso = (base_dt + datetime.timedelta(days=DEFAULT_MEMORY_TTL_DAYS)).replace(microsecond=0).isoformat()
                    conn.execute("UPDATE memories SET expires_at = ? WHERE id = ?", (exp_iso, int(mr["id"])))
                existing_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(uploads)").fetchall()}
                if "local_path" not in existing_cols:
                    conn.execute("ALTER TABLE uploads ADD COLUMN local_path TEXT")
                    conn.execute("UPDATE uploads SET local_path = path WHERE local_path IS NULL")
                if "gemini_file_uri" not in existing_cols:
                    conn.execute("ALTER TABLE uploads ADD COLUMN gemini_file_uri TEXT DEFAULT ''")
                conn.commit()
            finally:
                conn.close()
        self.purge_expired_memories()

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

    def purge_expired_memories(self, now: Optional[datetime.datetime] = None) -> int:
        now_iso = (now or datetime.datetime.now()).replace(microsecond=0).isoformat()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM memories WHERE tier = 'ttl' AND expires_at IS NOT NULL AND expires_at != '' AND expires_at <= ?",
                    (now_iso,),
                )
                deleted = int(cur.rowcount or 0)
                conn.commit()
                return deleted
            finally:
                conn.close()

    def _normalize_memory_tier(self, tier: Optional[str]) -> str:
        t = str(tier or "ttl").lower().strip()
        if t in ("forever", "permanent", "perm", "always"):
            return "forever"
        return "ttl"

    def _normalize_memory_source(self, source: Optional[str]) -> str:
        s = str(source or "explicit").lower().strip()
        if s in ("explicit", "auto_context", "upload"):
            return s
        return "explicit"

    def _format_expiry_label(self, expires_at: Optional[str]) -> str:
        if not expires_at:
            return "forever"
        try:
            exp_dt = datetime.datetime.fromisoformat(str(expires_at))
            delta_s = (exp_dt - datetime.datetime.now()).total_seconds()
            if delta_s <= 0:
                return "expiring now"
            if delta_s < 3600:
                mins = max(1, int(round(delta_s / 60.0)))
                return f"expires in {mins}m"
            if delta_s < 86400:
                hrs = max(1, int(round(delta_s / 3600.0)))
                return f"expires in {hrs}h"
            return f"expires {exp_dt.strftime('%b %d')}"
        except Exception:
            return f"expires {str(expires_at)[:10]}"

    def save_memory(
        self,
        value: str,
        key: Optional[str] = None,
        *,
        tier: str = "ttl",
        ttl_days: Optional[float] = None,
        ttl_delta: Optional[datetime.timedelta] = None,
        expires_at: Optional[str] = None,
        source: str = "explicit",
    ) -> Dict[str, Any]:
        clean_val = re.sub(r"\s+", " ", (value or "").strip(" .!?"))
        if not clean_val:
            return {"ok": False, "message": "Memory content cannot be empty."}
        self.purge_expired_memories()
        mem_key = (key or derive_memory_key(clean_val)).strip().lower()
        mem_tier = self._normalize_memory_tier(tier)
        mem_source = self._normalize_memory_source(source)
        now_dt = datetime.datetime.now().replace(microsecond=0)
        now_iso = now_dt.isoformat()
        if mem_tier == "forever":
            exp_iso: Optional[str] = None
        elif expires_at:
            try:
                exp_iso = datetime.datetime.fromisoformat(str(expires_at)).replace(microsecond=0).isoformat()
            except Exception:
                exp_iso = (now_dt + datetime.timedelta(days=DEFAULT_MEMORY_TTL_DAYS)).isoformat()
        elif ttl_delta is not None:
            exp_iso = (now_dt + ttl_delta).replace(microsecond=0).isoformat()
        else:
            days = float(DEFAULT_MEMORY_TTL_DAYS if ttl_days is None else ttl_days)
            days = max(0.01, days)
            exp_iso = (now_dt + datetime.timedelta(days=days)).replace(microsecond=0).isoformat()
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
                        "UPDATE memories SET key = ?, value = ?, tier = ?, expires_at = ?, source = ?, created_at = ? WHERE id = ?",
                        (mem_key, clean_val, mem_tier, exp_iso, mem_source, now_iso, mid),
                    )
                else:
                    cur = conn.execute(
                        "INSERT INTO memories(key, value, tier, expires_at, source, created_at) VALUES(?, ?, ?, ?, ?, ?)",
                        (mem_key, clean_val, mem_tier, exp_iso, mem_source, now_iso),
                    )
                    mid = int(cur.lastrowid)
                conn.commit()
            finally:
                conn.close()
        if mem_tier == "forever":
            msg = f"Got it, Boss — I'll remember forever: {clean_val}."
        else:
            msg = f"Got it, Boss — saved temporarily ({self._format_expiry_label(exp_iso)}): {clean_val}."
        return {
            "ok": True,
            "id": mid,
            "key": mem_key,
            "value": clean_val,
            "tier": mem_tier,
            "expires_at": exp_iso,
            "source": mem_source,
            "created_at": now_iso,
            "message": msg,
        }

    def promote_memory_to_forever(self, query: str) -> Dict[str, Any]:
        q = (query or "").strip().lower()
        if not q:
            return {"ok": False, "updated": 0, "message": "Tell me which memory to keep forever, Boss."}
        self.purge_expired_memories()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, value, tier FROM memories WHERE LOWER(key) LIKE ? OR LOWER(value) LIKE ?",
                    (f"%{q}%", f"%{q}%"),
                ).fetchall()
                if not rows:
                    return {"ok": False, "updated": 0, "message": f"No active memory matching '{query}' found, Boss."}
                ids = [(int(r["id"]),) for r in rows]
                conn.executemany("UPDATE memories SET tier = 'forever', expires_at = NULL WHERE id = ?", ids)
                conn.commit()
            finally:
                conn.close()
        vals = [str(r["value"]) for r in rows]
        return {
            "ok": True,
            "updated": len(vals),
            "promoted": vals,
            "message": f"Promoted {len(vals)} memory item(s) to forever: {'; '.join(vals)}.",
        }

    def search_memories(self, query: str = "", limit: int = 20, tier: Optional[str] = None) -> List[Dict[str, Any]]:
        self.purge_expired_memories()
        q = (query or "").strip().lower()
        tier_filter = ""
        if tier:
            t_low = str(tier).lower().strip()
            if t_low in ("forever", "permanent", "perm"):
                tier_filter = "forever"
            elif t_low in ("ttl", "temp", "temporary", "expiring"):
                tier_filter = "ttl"
        sql = "SELECT id, key, value, tier, expires_at, source, created_at FROM memories WHERE 1=1"
        params: List[Any] = []
        if tier_filter:
            sql += " AND tier = ?"
            params.append(tier_filter)
        if q:
            sql += " AND (LOWER(key) LIKE ? OR LOWER(value) LIKE ?)"
            params.extend([f"%{q}%", f"%{q}%"])
        sql += " ORDER BY CASE WHEN tier = 'forever' THEN 0 ELSE 1 END ASC, id DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def forget_memory(self, query: str) -> Dict[str, Any]:
        q = (query or "").strip().lower()
        if not q:
            return {"ok": False, "deleted": 0, "message": "Tell me what topic to forget, Boss."}
        self.purge_expired_memories()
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

    def format_memories_list(self, rows: List[Dict[str, Any]]) -> str:
        forever_rows = [r for r in rows if r.get("tier") == "forever"]
        ttl_rows = [r for r in rows if r.get("tier") != "forever"]
        sections: List[str] = []
        if forever_rows:
            sections.append(
                "Permanent (Forever):\n" + "\n".join(f"- [FOREVER] {r['value']}" for r in forever_rows)
            )
        if ttl_rows:
            sections.append(
                "Temporary (Auto-Expiring):\n"
                + "\n".join(
                    f"- [{self._format_expiry_label(r.get('expires_at'))}, {r.get('source') or 'explicit'}] {r['value']}"
                    for r in ttl_rows
                )
            )
        return "\n\n".join(sections) if sections else "I don't have any saved memories yet, Boss."

    def format_memories_for_prompt(self, limit: int = 15) -> str:
        forever_items = self.search_memories("", limit=limit, tier="forever")
        ttl_limit = max(5, limit - len(forever_items)) if len(forever_items) < limit else 5
        ttl_items = self.search_memories("", limit=ttl_limit, tier="ttl")
        if not forever_items and not ttl_items:
            return "None saved yet."
        parts: List[str] = []
        if forever_items:
            parts.append("Permanent: " + "; ".join(str(it["value"]) for it in forever_items))
        if ttl_items:
            parts.append(
                "Temporary: "
                + "; ".join(
                    f"{it['value']} ({self._format_expiry_label(it.get('expires_at'))})" for it in ttl_items
                )
            )
        return " | ".join(parts)

    def _upload_row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        mime = str(d.get("mime_type") or "")
        d["local_path"] = str(d.get("local_path") or d.get("path") or "")
        d["gemini_file_uri"] = str(d.get("gemini_file_uri") or "")
        d["is_image"] = mime.startswith("image/")
        d["url"] = f"/api/uploads/{d['id']}/file"
        return d

    def save_upload(self, filename: str, mime_type: str, path: str, gemini_file_uri: str = "") -> Dict[str, Any]:
        now_iso = self._now_iso()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO uploads(filename, mime_type, path, local_path, gemini_file_uri, uploaded_at) VALUES(?, ?, ?, ?, ?, ?)",
                    (filename, mime_type, path, path, gemini_file_uri or "", now_iso),
                )
                uid = int(cur.lastrowid)
                conn.commit()
                row = conn.execute("SELECT * FROM uploads WHERE id = ?", (uid,)).fetchone()
            finally:
                conn.close()
        return {"ok": True, **self._upload_row_to_dict(row)}

    def update_upload_gemini_uri(self, upload_id: int, gemini_file_uri: str) -> None:
        if not gemini_file_uri:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE uploads SET gemini_file_uri = ? WHERE id = ?",
                    (gemini_file_uri, int(upload_id)),
                )
                conn.commit()
            finally:
                conn.close()

    def get_upload(self, upload_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM uploads WHERE id = ?", (int(upload_id),)).fetchone()
            finally:
                conn.close()
        return self._upload_row_to_dict(row) if row else None

    def get_latest_upload(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM uploads ORDER BY id DESC LIMIT 1").fetchone()
            finally:
                conn.close()
        return self._upload_row_to_dict(row) if row else None

    def get_uploads_by_ids(self, ids: List[int]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for raw_id in ids:
            try:
                uid = int(raw_id)
            except Exception:
                continue
            item = self.get_upload(uid)
            if item and Path(str(item.get("path") or "")).is_file():
                out.append(item)
        return out

    def list_uploads(self, limit: int = 25) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM uploads ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            finally:
                conn.close()
        items = [self._upload_row_to_dict(r) for r in rows]
        if not items:
            return {"ok": True, "uploads": [], "message": "No files have been uploaded yet, Boss."}
        lines = [f"- {u['filename']} ({u['mime_type']}, {str(u['uploaded_at'])[:16].replace('T', ' ')})" for u in items]
        return {"ok": True, "uploads": items, "message": "Uploaded files:\n" + "\n".join(lines)}

    def delete_upload(self, query_or_id: Any, uploads_root: Optional[Path] = None) -> Dict[str, Any]:
        q_str = str(query_or_id or "").strip()
        if not q_str:
            return {"ok": False, "deleted": 0, "message": "Specify which uploaded file to remove, Boss."}
        with self._lock:
            conn = self._connect()
            try:
                if q_str.isdigit():
                    rows = conn.execute("SELECT * FROM uploads WHERE id = ?", (int(q_str),)).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM uploads WHERE LOWER(filename) LIKE ? ORDER BY id DESC",
                        (f"%{q_str.lower()}%",),
                    ).fetchall()
                if not rows:
                    return {"ok": False, "deleted": 0, "message": f"No uploaded file matching '{q_str}', Boss."}
                ids = [(int(r["id"]),) for r in rows]
                conn.executemany("DELETE FROM uploads WHERE id = ?", ids)
                conn.commit()
            finally:
                conn.close()
        removed_names: List[str] = []
        root_resolved = uploads_root.resolve() if uploads_root else (BASE_DIR / "uploads").resolve()
        for r in rows:
            removed_names.append(str(r["filename"]))
            try:
                p = Path(str(r["path"])).resolve()
                if p.is_file() and p.is_relative_to(root_resolved):
                    p.unlink(missing_ok=True)
            except Exception:
                pass
        return {
            "ok": True,
            "deleted": len(removed_names),
            "removed": removed_names,
            "removed_ids": [int(r["id"]) for r in rows],
            "message": f"Removed uploaded file(s): {', '.join(removed_names)}.",
        }

nova_store = NovaStore()
