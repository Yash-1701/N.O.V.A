from __future__ import annotations

import argparse
import base64
import email
import imaplib
import json
import os
import re
import smtplib
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from local_checks import run_all_local
from local_composer import PIPELINE_TAG, polish_text_locally
from nova_events import event_bus

try:
    from screen_doc_helper import capture_screen_png
except Exception:
    capture_screen_png = None

BASE_DIR = Path(__file__).resolve().parent
GMAIL_URL = "https://mail.google.com"
OUTLOOK_LIVE_URL = "https://outlook.live.com/mail/"
OUTLOOK_WORK_URL = "https://outlook.office.com/mail/"
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]

def _resolve_path(raw: str, default_name: str) -> Path:
    val = (raw or "").strip() or default_name
    p = Path(val)
    return p.resolve() if p.is_absolute() else (BASE_DIR / p).resolve()

def _decode_mime(value: str) -> str:
    if not value:
        return ""
    parts: List[str] = []
    for chunk, enc in decode_header(value):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except Exception:
                parts.append(chunk.decode("latin-1", errors="replace"))
        else:
            parts.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(parts)).strip()

def _get_mail_config() -> Dict[str, Any]:
    load_dotenv(BASE_DIR / ".env", override=True)
    outlook_mode = os.getenv("OUTLOOK_MODE", "live").strip().lower()
    outlook_url = OUTLOOK_WORK_URL if outlook_mode in ("work", "office", "365", "enterprise") else OUTLOOK_LIVE_URL
    return {
        "gmail_credentials": _resolve_path(os.getenv("GMAIL_CREDENTIALS_FILE", ""), "credentials.json"),
        "gmail_token": _resolve_path(os.getenv("GMAIL_TOKEN_FILE", ""), "token_gmail.json"),
        "outlook_imap_host": os.getenv("OUTLOOK_IMAP_HOST", "outlook.office365.com").strip() or "outlook.office365.com",
        "outlook_smtp_host": os.getenv("OUTLOOK_SMTP_HOST", "smtp.office365.com").strip() or "smtp.office365.com",
        "outlook_email": os.getenv("OUTLOOK_EMAIL", "").strip(),
        "outlook_app_password": os.getenv("OUTLOOK_APP_PASSWORD", "").strip(),
        "outlook_graph_token": os.getenv("OUTLOOK_GRAPH_TOKEN", "").strip(),
        "outlook_url": outlook_url,
    }

@dataclass
class MailMessage:
    id: str
    thread_id: str
    provider: str
    sender: str
    sender_email: str
    subject: str
    snippet: str
    timestamp: str
    important: bool = False
    unread: bool = True
    url: str = GMAIL_URL

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

class MailAssistant:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_messages: List[MailMessage] = []

    def get_last_messages(self, provider: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._last_messages)
        if provider:
            p_low = provider.lower()
            items = [m for m in items if m.provider.lower() == p_low]
        return [m.to_dict() for m in items]

    def _store_messages(self, provider: str, msgs: List[MailMessage]) -> None:
        with self._lock:
            kept = [m for m in self._last_messages if m.provider != provider]
            self._last_messages = msgs + kept
            self._last_messages = self._last_messages[:40]
        if msgs:
            event_bus.emit("mail_cards", {"provider": provider, "messages": [m.to_dict() for m in msgs]})

    def get_status(self) -> Dict[str, Any]:
        cfg = _get_mail_config()
        gmail_pkgs = True
        try:
            import googleapiclient.discovery
            import google_auth_oauthlib.flow
        except Exception:
            gmail_pkgs = False
        return {
            "gmail_credentials_exists": cfg["gmail_credentials"].is_file(),
            "gmail_token_exists": cfg["gmail_token"].is_file(),
            "gmail_packages_installed": gmail_pkgs,
            "gmail_ready": gmail_pkgs and (cfg["gmail_token"].is_file() or cfg["gmail_credentials"].is_file()),
            "outlook_graph_configured": bool(cfg["outlook_graph_token"]),
            "outlook_imap_configured": bool(cfg["outlook_email"] and cfg["outlook_app_password"]),
            "outlook_ready": bool(cfg["outlook_graph_token"] or (cfg["outlook_email"] and cfg["outlook_app_password"])),
            "outlook_url": cfg["outlook_url"],
            "cached_messages": len(self._last_messages),
        }

    def open_inbox(self, provider: str = "gmail", url: Optional[str] = None) -> Dict[str, Any]:
        cfg = _get_mail_config()
        p_low = (provider or "gmail").lower().strip()
        target_url = url or (cfg["outlook_url"] if p_low == "outlook" else GMAIL_URL)
        try:
            opened = webbrowser.open(target_url)
            event_bus.log("INFO", "mail_assistant", f"Opened {p_low} inbox in browser: {target_url}")
            return {"ok": True, "opened": bool(opened), "provider": p_low, "url": target_url}
        except Exception as exc:
            event_bus.log("ERROR", "mail_assistant", f"Failed opening {p_low} inbox: {exc}", exc)
            return {"ok": False, "opened": False, "provider": p_low, "url": target_url, "error": str(exc)}

    def _capture_screen_summary(self, provider: str) -> str:
        if capture_screen_png is None:
            return ""
        try:
            png_res = capture_screen_png()
            png_bytes = png_res.get("png_bytes") if isinstance(png_res, dict) else None
            if not png_bytes:
                return ""
            local_res = run_all_local("screen_ocr", png_bytes)
            txt = (local_res.report.extracted_text or "").strip()
            if not txt:
                return ""
            lines = [ln.strip() for ln in txt.splitlines() if len(ln.strip()) >= 8]
            if not lines:
                return ""
            preview = "\n".join(f"- {ln[:120]}" for ln in lines[:6])
            return f"\n\n### Visible Screen Summary (OCR)\n{preview}"
        except Exception as exc:
            event_bus.log("INFO", "mail_assistant", f"Screen OCR fallback skipped for {provider}: {exc}")
            return ""

    def _load_gmail_service(self, *, interactive: bool = False) -> Tuple[Optional[Any], str]:
        cfg = _get_mail_config()
        creds_path = cfg["gmail_credentials"]
        token_path = cfg["gmail_token"]
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except Exception:
            return None, "Install Gmail packages first: pip install google-api-python-client google-auth-oauthlib"

        creds = None
        if token_path.is_file():
            try:
                creds = Credentials.from_authorized_user_file(str(token_path), GMAIL_SCOPES)
            except Exception as exc:
                event_bus.log("WARNING", "mail_assistant", f"Invalid token_gmail.json: {exc}")
                creds = None

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                token_path.write_text(creds.to_json(), encoding="utf-8")
            except Exception as exc:
                event_bus.log("WARNING", "mail_assistant", f"Gmail token refresh failed: {exc}")
                creds = None

        if not creds or not creds.valid:
            if not creds_path.is_file():
                return None, f"Place your Google OAuth file at '{creds_path}' and run: python mail_assistant.py --auth-gmail"
            if not interactive:
                return None, "One-time Gmail OAuth login needed. Run: python mail_assistant.py --auth-gmail"
            try:
                from google_auth_oauthlib.flow import InstalledAppFlow

                flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), GMAIL_SCOPES)
                creds = flow.run_local_server(port=0)
                token_path.write_text(creds.to_json(), encoding="utf-8")
            except Exception as exc:
                return None, f"Gmail OAuth flow failed: {exc}"

        try:
            service = build("gmail", "v1", credentials=creds, cache_discovery=False)
            return service, ""
        except Exception as exc:
            return None, f"Failed building Gmail API client: {exc}"

    def authenticate_gmail(self) -> Dict[str, Any]:
        svc, err = self._load_gmail_service(interactive=True)
        if svc is None:
            return {"ok": False, "error": err, "message": err}
        return {"ok": True, "message": "Gmail OAuth token saved cleanly to token_gmail.json, Boss."}

    def check_gmail(self, max_results: int = 8, open_browser: bool = True, ocr_fallback: bool = True) -> Dict[str, Any]:
        b_res = self.open_inbox("gmail") if open_browser else {"opened": False, "url": GMAIL_URL}
        svc, err = self._load_gmail_service(interactive=False)
        if svc is None:
            ocr_md = self._capture_screen_summary("gmail") if ocr_fallback else ""
            msg_md = (
                f"### Gmail Opened in Browser\n"
                f"- **Inbox:** [{GMAIL_URL}]({GMAIL_URL})\n"
                f"- **API Status:** OAuth setup pending\n"
                f"- **One-Time Setup:** {err}\n"
                f"{ocr_md}"
            )
            spoken = "I've opened Gmail in your browser, Boss. Complete the one-time OAuth setup whenever you want me to read and reply automatically."
            return {
                "ok": True,
                "provider": "gmail",
                "opened_browser": bool(b_res.get("opened")),
                "url": GMAIL_URL,
                "setup_required": True,
                "setup_hint": err,
                "messages": [],
                "markdown": msg_md,
                "spoken_summary": spoken,
                "message": spoken,
            }

        try:
            list_resp = svc.users().messages().list(
                userId="me",
                q="is:unread (is:important OR label:IMPORTANT OR category:primary)",
                maxResults=max_results,
            ).execute()
            raw_ids = list_resp.get("messages") or []
            if not raw_ids:
                list_resp = svc.users().messages().list(userId="me", q="is:unread", maxResults=max_results).execute()
                raw_ids = list_resp.get("messages") or []

            msgs: List[MailMessage] = []
            for entry in raw_ids:
                mid = str(entry.get("id") or "")
                if not mid:
                    continue
                detail = svc.users().messages().get(
                    userId="me",
                    id=mid,
                    format="metadata",
                    metadataHeaders=["From", "Subject", "Date"],
                ).execute()
                hdrs = {h.get("name", "").lower(): h.get("value", "") for h in (detail.get("payload", {}).get("headers") or [])}
                sender_raw = str(hdrs.get("from") or "Unknown Sender")
                s_name, s_email = parseaddr(sender_raw)
                labels = set(detail.get("labelIds") or [])
                tid = str(detail.get("threadId") or mid)
                msgs.append(MailMessage(
                    id=mid,
                    thread_id=tid,
                    provider="gmail",
                    sender=(s_name or s_email or sender_raw).strip(),
                    sender_email=(s_email or sender_raw).strip(),
                    subject=str(hdrs.get("subject") or "(No Subject)").strip(),
                    snippet=str(detail.get("snippet") or "").strip(),
                    timestamp=str(hdrs.get("date") or "").strip(),
                    important=("IMPORTANT" in labels or "STARRED" in labels),
                    unread=("UNREAD" in labels),
                    url=f"https://mail.google.com/mail/u/0/#inbox/{tid}",
                ))
            self._store_messages("gmail", msgs)
            imp_count = sum(1 for m in msgs if m.important)
            return self._format_check_result("gmail", msgs, imp_count, bool(b_res.get("opened")), GMAIL_URL)
        except Exception as exc:
            event_bus.log("ERROR", "mail_assistant", f"Gmail fetch failed: {exc}", exc)
            return {
                "ok": False,
                "provider": "gmail",
                "opened_browser": bool(b_res.get("opened")),
                "url": GMAIL_URL,
                "error": str(exc),
                "messages": [],
                "markdown": f"Opened Gmail in browser, but API read failed: `{exc}`",
                "spoken_summary": "I opened Gmail in your browser, Boss, but couldn't read the inbox via API right now.",
            }

    def _fetch_outlook_graph(self, token: str, max_results: int, inbox_url: str) -> List[MailMessage]:
        params = urllib.parse.urlencode({
            "$top": str(max_results),
            "$filter": "isRead eq false",
            "$select": "id,conversationId,subject,bodyPreview,from,receivedDateTime,importance,flag,isRead,webLink",
            "$orderby": "receivedDateTime desc",
        })
        req = urllib.request.Request(
            f"https://graph.microsoft.com/v1.0/me/messages?{params}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        msgs: List[MailMessage] = []
        for it in (payload.get("value") or []):
            if not isinstance(it, dict):
                continue
            frm = ((it.get("from") or {}).get("emailAddress") or {})
            flag_state = str(((it.get("flag") or {}).get("flagStatus") or "")).lower()
            is_imp = str(it.get("importance") or "").lower() == "high" or flag_state == "flagged"
            msgs.append(MailMessage(
                id=str(it.get("id") or ""),
                thread_id=str(it.get("conversationId") or it.get("id") or ""),
                provider="outlook",
                sender=str(frm.get("name") or frm.get("address") or "Unknown Sender"),
                sender_email=str(frm.get("address") or ""),
                subject=str(it.get("subject") or "(No Subject)"),
                snippet=str(it.get("bodyPreview") or "").strip(),
                timestamp=str(it.get("receivedDateTime") or ""),
                important=is_imp,
                unread=not bool(it.get("isRead")),
                url=str(it.get("webLink") or inbox_url),
            ))
        return msgs

    def _fetch_outlook_imap(self, cfg: Dict[str, Any], max_results: int) -> List[MailMessage]:
        msgs: List[MailMessage] = []
        mail = imaplib.IMAP4_SSL(cfg["outlook_imap_host"], 993)
        try:
            mail.login(cfg["outlook_email"], cfg["outlook_app_password"])
            mail.select("INBOX")
            status, data = mail.search(None, "UNSEEN")
            if status != "OK" or not data or not data[0]:
                return []
            ids = data[0].split()[-max_results:]
            for uid in reversed(ids):
                f_status, f_data = mail.fetch(uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
                if f_status != "OK" or not f_data:
                    continue
                raw_hdr = b""
                flags_txt = ""
                for part in f_data:
                    if isinstance(part, tuple):
                        flags_txt += part[0].decode("utf-8", errors="ignore")
                        raw_hdr += part[1] or b""
                parsed = email.message_from_bytes(raw_hdr)
                s_name, s_email = parseaddr(_decode_mime(parsed.get("From", "")))
                subj = _decode_mime(parsed.get("Subject", "")) or "(No Subject)"
                mid = str(parsed.get("Message-ID") or uid.decode("utf-8", errors="ignore")).strip()
                is_imp = "\\Flagged" in flags_txt
                msgs.append(MailMessage(
                    id=mid,
                    thread_id=mid,
                    provider="outlook",
                    sender=(s_name or s_email or "Unknown Sender").strip(),
                    sender_email=s_email.strip(),
                    subject=subj,
                    snippet="",
                    timestamp=str(parsed.get("Date") or "").strip(),
                    important=is_imp,
                    unread=True,
                    url=cfg["outlook_url"],
                ))
        finally:
            try:
                mail.logout()
            except Exception:
                pass
        return msgs

    def check_outlook(self, max_results: int = 8, open_browser: bool = True, ocr_fallback: bool = True) -> Dict[str, Any]:
        cfg = _get_mail_config()
        url = cfg["outlook_url"]
        b_res = self.open_inbox("outlook", url=url) if open_browser else {"opened": False, "url": url}

        if not cfg["outlook_graph_token"] and not (cfg["outlook_email"] and cfg["outlook_app_password"]):
            setup_hint = "Add OUTLOOK_GRAPH_TOKEN (recommended) or OUTLOOK_EMAIL + OUTLOOK_APP_PASSWORD in .env."
            ocr_md = self._capture_screen_summary("outlook") if ocr_fallback else ""
            msg_md = (
                f"### Outlook Opened in Browser\n"
                f"- **Inbox:** [{url}]({url})\n"
                f"- **API Status:** Credentials not configured yet\n"
                f"- **One-Time Setup:** {setup_hint}\n"
                f"{ocr_md}"
            )
            spoken = "I've opened Outlook in your browser, Boss. Add Outlook API or IMAP credentials in .env whenever you want direct reading."
            return {
                "ok": True,
                "provider": "outlook",
                "opened_browser": bool(b_res.get("opened")),
                "url": url,
                "setup_required": True,
                "setup_hint": setup_hint,
                "messages": [],
                "markdown": msg_md,
                "spoken_summary": spoken,
                "message": spoken,
            }

        try:
            if cfg["outlook_graph_token"]:
                msgs = self._fetch_outlook_graph(cfg["outlook_graph_token"], max_results, url)
            else:
                msgs = self._fetch_outlook_imap(cfg, max_results)
            self._store_messages("outlook", msgs)
            imp_count = sum(1 for m in msgs if m.important)
            return self._format_check_result("outlook", msgs, imp_count, bool(b_res.get("opened")), url)
        except Exception as exc:
            event_bus.log("ERROR", "mail_assistant", f"Outlook fetch failed: {exc}", exc)
            return {
                "ok": False,
                "provider": "outlook",
                "opened_browser": bool(b_res.get("opened")),
                "url": url,
                "error": str(exc),
                "messages": [],
                "markdown": f"Opened Outlook in browser, but mail read failed: `{exc}`",
                "spoken_summary": "I opened Outlook in your browser, Boss, but couldn't fetch emails automatically right now.",
            }

    def _format_check_result(
        self,
        provider: str,
        msgs: List[MailMessage],
        imp_count: int,
        opened_browser: bool,
        url: str,
    ) -> Dict[str, Any]:
        label = "Gmail" if provider == "gmail" else "Outlook"
        if not msgs:
            md = f"### {label} Inbox\n- No unread/important emails found right now.\n- **Inbox:** [{url}]({url})"
            spoken = f"No unread important emails in {label} right now, Boss." + (f" I've opened {label} in your browser." if opened_browser else "")
        else:
            lines = [f"### {label} Unread & Important ({len(msgs)} email{'s' if len(msgs) != 1 else ''})"]
            for idx, m in enumerate(msgs, start=1):
                tag = "[IMPORTANT]" if m.important else "[UNREAD]"
                snip = f" — {m.snippet[:110]}" if m.snippet else ""
                lines.append(f"{idx}. **{tag}** **{m.sender}** — {m.subject}{snip}")
            md = "\n".join(lines)
            if imp_count > 0:
                spoken = f"You have {imp_count} important unread email{'s' if imp_count != 1 else ''} in {label}, Boss."
            else:
                spoken = f"You have {len(msgs)} unread email{'s' if len(msgs) != 1 else ''} in {label}, Boss."
            if opened_browser:
                spoken += " I've opened it in your browser and listed them here."
        return {
            "ok": True,
            "provider": provider,
            "opened_browser": opened_browser,
            "url": url,
            "setup_required": False,
            "important_count": imp_count,
            "unread_count": len(msgs),
            "messages": [m.to_dict() for m in msgs],
            "markdown": md,
            "spoken_summary": spoken,
            "message": spoken,
        }

    def find_message(self, query: str, provider: Optional[str] = None) -> Optional[MailMessage]:
        q = re.sub(r"\s+", " ", (query or "").lower()).strip()
        if not q:
            return None
        with self._lock:
            pool = list(self._last_messages)
        if provider:
            pool = [m for m in pool if m.provider.lower() == provider.lower()]
        for m in pool:
            if q in m.sender_email.lower() or q in m.sender.lower() or q in m.subject.lower():
                return m
        tokens = [t for t in q.split() if len(t) >= 3]
        for m in pool:
            hay = f"{m.sender} {m.sender_email} {m.subject}".lower()
            if tokens and all(t in hay for t in tokens):
                return m
        return None

    def draft_reply(
        self,
        target_query: str,
        body_instruction: str,
        *,
        provider: Optional[str] = None,
    ) -> Dict[str, Any]:
        matched = self.find_message(target_query, provider=provider)
        clean_body = polish_text_locally((body_instruction or "").strip() or "Thank you for your email. I have received it and will get back to you shortly.")["polished"]

        if matched is not None:
            subj = matched.subject if matched.subject.lower().startswith("re:") else f"Re: {matched.subject}"
            draft = {
                "provider": matched.provider,
                "message_id": matched.id,
                "thread_id": matched.thread_id,
                "to_email": matched.sender_email or matched.sender,
                "to_display": matched.sender,
                "subject": subj,
                "body": clean_body,
                "original_snippet": matched.snippet,
                "url": matched.url,
                "pipeline_tag": PIPELINE_TAG,
            }
            return {"ok": True, "matched": True, "draft": draft}

        m_email = re.search(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", target_query or "")
        if m_email:
            addr = m_email.group(1)
            prov = (provider or ("outlook" if "outlook" in addr.lower() or "hotmail" in addr.lower() else "gmail")).lower()
            draft = {
                "provider": prov,
                "message_id": "",
                "thread_id": "",
                "to_email": addr,
                "to_display": addr,
                "subject": "Re: Follow-up",
                "body": clean_body,
                "original_snippet": "",
                "url": OUTLOOK_LIVE_URL if prov == "outlook" else GMAIL_URL,
                "pipeline_tag": PIPELINE_TAG,
            }
            return {"ok": True, "matched": False, "draft": draft}

        return {
            "ok": False,
            "matched": False,
            "error": "message_not_found",
            "message": f"Boss, I couldn't find a cached email matching '{target_query}'. Run 'check my mails' first or include their email address.",
        }

    def send_reply(self, draft: Dict[str, Any]) -> Dict[str, Any]:
        provider = str(draft.get("provider") or "gmail").lower()
        to_email = str(draft.get("to_email") or "").strip()
        subject = str(draft.get("subject") or "Re: Message").strip()
        body = str(draft.get("body") or "").strip()
        thread_id = str(draft.get("thread_id") or "").strip()
        message_id = str(draft.get("message_id") or "").strip()

        if not to_email or not body:
            return {"ok": False, "error": "invalid_draft", "message": "Recipient address or reply body is empty."}

        if provider == "gmail":
            svc, err = self._load_gmail_service(interactive=False)
            if svc is None:
                return {"ok": False, "error": err, "message": err}
            try:
                em = EmailMessage()
                em["To"] = to_email
                em["Subject"] = subject
                if message_id:
                    em["In-Reply-To"] = message_id
                    em["References"] = message_id
                em.set_content(body)
                raw_b64 = base64.urlsafe_b64encode(em.as_bytes()).decode("ascii")
                payload: Dict[str, Any] = {"raw": raw_b64}
                if thread_id:
                    payload["threadId"] = thread_id
                sent = svc.users().messages().send(userId="me", body=payload).execute()
                event_bus.log("INFO", "mail_assistant", f"Sent Gmail reply to {to_email} (id={sent.get('id')})")
                return {"ok": True, "provider": "gmail", "to": to_email, "subject": subject, "id": sent.get("id", ""), "message": f"Sent reply to {to_email} via Gmail, Boss."}
            except Exception as exc:
                event_bus.log("ERROR", "mail_assistant", f"Gmail send failed: {exc}", exc)
                return {"ok": False, "error": str(exc), "message": f"Gmail send failed: {exc}"}

        cfg = _get_mail_config()
        if cfg["outlook_graph_token"]:
            try:
                if message_id and not message_id.startswith("<"):
                    url = f"https://graph.microsoft.com/v1.0/me/messages/{urllib.parse.quote(message_id)}/reply"
                    data = json.dumps({"comment": body}).encode("utf-8")
                else:
                    url = "https://graph.microsoft.com/v1.0/me/sendMail"
                    data = json.dumps({
                        "message": {
                            "subject": subject,
                            "body": {"contentType": "Text", "content": body},
                            "toRecipients": [{"emailAddress": {"address": to_email}}],
                        }
                    }).encode("utf-8")
                req = urllib.request.Request(
                    url,
                    data=data,
                    method="POST",
                    headers={"Authorization": f"Bearer {cfg['outlook_graph_token']}", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=10):
                    pass
                event_bus.log("INFO", "mail_assistant", f"Sent Outlook reply via Graph API to {to_email}")
                return {"ok": True, "provider": "outlook", "to": to_email, "subject": subject, "message": f"Sent reply to {to_email} via Outlook, Boss."}
            except Exception as exc:
                event_bus.log("ERROR", "mail_assistant", f"Outlook Graph send failed: {exc}", exc)
                return {"ok": False, "error": str(exc), "message": f"Outlook Graph send failed: {exc}"}

        if cfg["outlook_email"] and cfg["outlook_app_password"]:
            try:
                em = EmailMessage()
                em["From"] = cfg["outlook_email"]
                em["To"] = to_email
                em["Subject"] = subject
                if message_id:
                    em["In-Reply-To"] = message_id
                    em["References"] = message_id
                em.set_content(body)
                with smtplib.SMTP(cfg["outlook_smtp_host"], 587, timeout=12) as server:
                    server.starttls()
                    server.login(cfg["outlook_email"], cfg["outlook_app_password"])
                    server.send_message(em)
                event_bus.log("INFO", "mail_assistant", f"Sent Outlook SMTP reply to {to_email}")
                return {"ok": True, "provider": "outlook", "to": to_email, "subject": subject, "message": f"Sent reply to {to_email} via Outlook, Boss."}
            except Exception as exc:
                event_bus.log("ERROR", "mail_assistant", f"Outlook SMTP send failed: {exc}", exc)
                return {"ok": False, "error": str(exc), "message": f"Outlook SMTP send failed: {exc}"}

        msg = "Outlook send credentials not configured in .env (need OUTLOOK_GRAPH_TOKEN or OUTLOOK_EMAIL + OUTLOOK_APP_PASSWORD)."
        return {"ok": False, "error": "not_configured", "message": msg}

mail_assistant = MailAssistant()

def _run_cli() -> int:
    parser = argparse.ArgumentParser(description="N.O.V.A. Gmail & Outlook Assistant")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--auth-gmail", action="store_true")
    parser.add_argument("--check", choices=["gmail", "outlook"])
    args = parser.parse_args()

    if args.status:
        print(json.dumps(mail_assistant.get_status(), indent=2))
        return 0
    if args.auth_gmail:
        res = mail_assistant.authenticate_gmail()
        print(res.get("message", ""))
        return 0 if res.get("ok") else 1
    if args.check == "gmail":
        res = mail_assistant.check_gmail(open_browser=False, ocr_fallback=False)
        print(res.get("markdown") or res.get("message", ""))
        return 0 if res.get("ok") else 1
    if args.check == "outlook":
        res = mail_assistant.check_outlook(open_browser=False, ocr_fallback=False)
        print(res.get("markdown") or res.get("message", ""))
        return 0 if res.get("ok") else 1

    print(json.dumps(mail_assistant.get_status(), indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(_run_cli())
