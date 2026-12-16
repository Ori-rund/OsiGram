"""
Web Push: התראה על אירוע חדש למכשירים שנרשמו, גם כשהדפדפן/האתר סגורים.

איך זה עובד:
  1. בעמוד ההגדרות המשתמש מפעיל "התראות מחוץ לאתר". הדפדפן נרשם ל-Push
     (service worker, sw.js) והמנוי נשמר בטבלה push_subscriptions.
  2. כשהוורקר יוצר דיווח חדש (store.insert_report) הוא קורא ל-notify_new_report,
     ששולח הודעה מוצפנת לכל מנוי דרך שירות ה-push של הדפדפן (Google/Mozilla/Apple).
  3. sw.js מציג את ההתראה, ובלחיצה פותח את הדיווח.

דרוש ב-Railway: VAPID_PRIVATE_KEY (מפתח גולמי base64url) ו-VAPID_SUBJECT
(mailto:... של בעל האתר). בלי VAPID_PRIVATE_KEY הפיצ'ר פשוט כבוי.
"""

from __future__ import annotations

import json
import logging
import os

log = logging.getLogger("push")

_SEV = {"low": 0, "medium": 1, "high": 2, "critical": 3}
_TTL_SEC = 3600  # התראה שלא נמסרה תוך שעה (מכשיר כבוי) כבר לא רלוונטית


def _vapid():
    key = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    if not key:
        return None
    from py_vapid import Vapid
    return Vapid.from_raw(key.encode())


def push_ready() -> bool:
    return bool(os.getenv("VAPID_PRIVATE_KEY", "").strip())


def _send(sub: dict, payload: dict, vapid, subject: str) -> str:
    """'ok' | 'gone' (המנוי פג/בוטל, אפשר למחוק) | 'error'."""
    from pywebpush import WebPushException, webpush
    try:
        webpush(
            subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=vapid,
            vapid_claims={"sub": subject},
            ttl=_TTL_SEC,
            timeout=10,
        )
        return "ok"
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (404, 410):
            return "gone"
        log.warning("push נכשל · %s · %s", status, str(exc)[:120])
        return "error"
    except Exception as exc:
        log.warning("push נכשל · %s", str(exc)[:120])
        return "error"


def _first_image(report: dict) -> str | None:
    """תמונה ראשונה של הדיווח. סרטון (וגם כרטיס "סרטון בטלגרם") לא מוצג בהתראה."""
    for m in ((report.get("raw") or {}).get("media") or []):
        if m.get("type") == "image" and str(m.get("url") or "").startswith("https://"):
            return m["url"]
    return None


def build_payload(report: dict) -> dict:
    """כותרת ההתראה היא כותרת הדיווח עצמה; בשורה השנייה מיקום ומקור."""
    where = " · ".join(x for x in (report.get("location_name"), report.get("source_name")) if x)
    payload = {
        "title": (report.get("title") or "אירוע חדש")[:120],
        "body": where or "אירוע חדש",
        "tag": "osigram-" + str(report["id"]),
        "url": "/?report=" + str(report["id"]),
        "severity": report.get("severity") or "low",
    }
    image = _first_image(report)
    if image:
        payload["image"] = image
    return payload


def notify_new_report(report: dict) -> int:
    """שולח התראה על דיווח חדש. מחזיר כמה מכשירים קיבלו."""
    if not push_ready() or report.get("status") == "dismissed":
        return 0
    from store import db

    client = db()
    subs = client.table("push_subscriptions").select("id,user_id,endpoint,p256dh,auth,min_sev").execute().data or []
    if not subs:
        return 0
    # רק מי שעדיין מנהל או מאושר — משתמש שהגישה שלו בוטלה לא מקבל תוכן
    allowed = {r["user_id"] for r in (client.table("admins").select("user_id").execute().data or [])}
    allowed |= {r["user_id"] for r in (
        client.table("access_requests").select("user_id").eq("status", "approved").execute().data or [])}
    sev = _SEV.get(report.get("severity") or "low", 0)

    payload = build_payload(report)
    vapid = _vapid()
    subject = os.getenv("VAPID_SUBJECT", "mailto:admin@osinet-pro.vercel.app").strip()
    sent, gone = 0, []
    for sub in subs:
        if sub["user_id"] not in allowed or sev < _SEV.get(sub.get("min_sev") or "low", 0):
            continue
        result = _send(sub, payload, vapid, subject)
        if result == "ok":
            sent += 1
        elif result == "gone":
            gone.append(sub["id"])
    if gone:
        client.table("push_subscriptions").delete().in_("id", gone).execute()
        log.info("הוסרו %d מנויי push שפג תוקפם", len(gone))
    if sent:
        log.info("נשלחה התראת push ל-%d מכשירים · %s", sent, payload["title"][:50])
    return sent
