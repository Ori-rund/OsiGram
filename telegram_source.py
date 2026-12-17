"""
קליטת ערוצי טלגרם ציבוריים דרך MTProto (Telethon).

למה לא Bot API: בוט רואה רק ערוצים שהוא אדמין בהם. לקריאת ערוץ
ציבורי שלא שלך צריך חשבון משתמש — וזה MTProto.

שני מצבים:
  live    — מאזין בזמן אמת, הודעה נכנסת לאתר תוך שניות
  backfill — מושך את ההודעות האחרונות מכל ערוץ בעלייה, כדי
             שהפיד לא יהיה ריק אחרי ריסטארט

אזהרה תפעולית: חשבון שמצטרף להרבה ערוצים במכה אחת נתפס כספאם
ועלול לחטוף הגבלה. ההצטרפות מדורגת בכוונה — אל תוריד את ההשהיה.
"""

from __future__ import annotations

import asyncio
import os
import logging
import re
from datetime import timezone

from telethon import TelegramClient, events, utils
from telethon.errors import (
    ChannelPrivateError,
    FloodWaitError,
    UsernameNotOccupiedError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.channels import JoinChannelRequest

from config import settings
from enrich import enrich
from relevance import screen
from store import (already_ingested, active_sources, attach_media_only, find_latest_report,
                    find_report_by_external_id, log_run, mark_fetched, mark_seen, save,
                    set_telegram_status, upload_media)

log = logging.getLogger("telegram")

OREF_HANDLE = "tzevaadomm"  # "צופר - צבע אדום" — היחיד שבו תקף הדפוס של _try_attach_standalone_media
JOIN_DELAY_SEC = 4          # השהיה בין ערוצים — הגנה מפני הגבלת ספאם
RESUBSCRIBE_SEC = 300       # רענון רשימת הערוצים — ערוץ שנוסף באתר נקלט תוך כ-5 דקות
POLL_SEC = 180              # סריקה יזומה של הערוצים, ראה הערה ב-periodic_poll
POLL_LIMIT = 8              # הודעות אחרונות לערוץ בכל סריקה
AI_CALL_SPACING_SEC = 1.5   # השהיה בין קריאות סינון רצופות בסריקה יזומה
# עד 25MB — זו גם תקרת הקובץ של ה-bucket "report-media" ב-Supabase (26214400
# בייט). לפני זה היה 8MB, וסרטוני חדשות רבים (10-25MB) נחסמו ("מדיה חסומה").
# סרטון גדול מזה לא מועלה: נשמר "כרטיס סרטון" עם קישור לפוסט בטלגרם.
# MEDIA_MAX_MB מאפשר לשנות; אל תעלה מעל תקרת ה-bucket.
MEDIA_MAX_BYTES = int(os.getenv("MEDIA_MAX_MB", "25")) * 1024 * 1024

# "חדשות ישראל בטלגרם" (newsil) מצרף לכל הודעה קריאות קבועות
# ("| לפרסום בערוץ חדשות ישראל בטלגרם", "לשליחת תיעוד מהשטח") —
# לא חלק מהתוכן, רק נספחות לפי בקשת אורי. מוסרות בכוונה רק מהערוץ
# הזה. סדר הרשימה קובע: מסירים קודם את הסיומת החיצונית ביותר, כדי
# שהביטוי הבא יתפוס את מה שנחשף בסוף אחרי ההסרה הקודמת.
NEWSIL_HANDLE = "newsil"
_NEWSIL_BOILERPLATE_RE = [
    re.compile(r"\s*\|\s*לפרסום בערוץ חדשות ישראל בטלגרם\s*$"),
    re.compile(r"\s*\|?\s*לשליחת תיעוד מהשטח\s*$"),
]

# כפתור "להגיב" של טלגרם (קישור לדיון מתחת לפוסט) בסוף הודעות ב"אבו עלי
# אקספרס" — לא תוכן, רק UI. דלף בפועל: דיווח אמיתי על ירי לעבר עובדי
# חברת חשמל בחברון נחסם ב-relevance כ"הצהרה או פרשנות" רק כי השורה הזו
# מכילה את "הגיב". לפי בקשת אורי מוגבל לערוץ הזה בלבד (לא גלובלי).
ABUALIEXPRESS_HANDLE = "abualiexpress"
_ABUALIEXPRESS_BOILERPLATE_RE = [
    re.compile(r"\s*כדי להגיב ל(כתבה|פוסט|ידיעה)\s*,?\s*לחצו כאן\.?\s*$"),
]

# "אהרון ידיעות" מצרף לכל ידיעה שלו קריאה קבועה לקהל לשלוח תוכן —
# "* לפרסום בערוץ או העברת מידע שאתם רוצים שנפרסם *" — לא חלק
# מהתוכן, לפי בקשת אורי.
AHARONYEDIOT_HANDLE = "aharonyediotnews"
_AHARONYEDIOT_BOILERPLATE_RE = [
    re.compile(r"\s*\*\s*לפרסום בערוץ או העברת מידע שאתם רוצים שנפרסם\s*\*\s*$"),
]


# טלגרם מוסיף לעיתים תווי בקרת כיווניות בלתי-נראים (RLM/LRM ודומיהם)
# סביב שורות/סימני "|" — בלתי נראים בתצוגה, אבל לא נתפסים ע"י \s
# ברגקס, ולכן שוברים את העוגן \s*$ של כל חוקי ה-boilerplate למעלה.
# דלף בפועל: סיומת newsil ("לשליחת תיעוד מהשטח | לפרסום בערוץ...")
# לא הוסרה כי RLM הופיע בין השורות, ודיווח פלילי (שהיה אמור להיחסם
# ע"י is_criminal_context, ראה relevance.py) עלה לאתר עם הסיומת
# המלאה. מוסרים תווי הבקרה *לפני* חוקי ה-boilerplate, לא רק בניקוי
# הסופי (enrich.clean_text) — אחרת העוגן כבר נכשל עד שמגיעים לשם.
_BIDI_CONTROL_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def _strip_source_boilerplate(text: str, handle: str | None) -> str:
    text = _BIDI_CONTROL_RE.sub("", text)
    if handle == NEWSIL_HANDLE:
        for pattern in _NEWSIL_BOILERPLATE_RE:
            text = pattern.sub("", text).rstrip()
    elif handle == ABUALIEXPRESS_HANDLE:
        for pattern in _ABUALIEXPRESS_BOILERPLATE_RE:
            text = pattern.sub("", text).rstrip()
    elif handle == AHARONYEDIOT_HANDLE:
        for pattern in _AHARONYEDIOT_BOILERPLATE_RE:
            text = pattern.sub("", text).rstrip()
    return text


def _handle(source: dict) -> str | None:
    """מחלץ שם ערוץ מ-url או מ-handle. מחזיר None אם אי אפשר."""
    raw = (source.get("handle") or source.get("url") or "").strip()
    if not raw:
        return None
    for prefix in ("https://t.me/", "http://t.me/", "https://telegram.me/", "t.me/"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    raw = raw.removeprefix("s/").removeprefix("@").split("/")[0].split("?")[0]
    return raw or None


def _build_item(source: dict, message) -> dict | None:
    handle = _handle(source)
    text = _strip_source_boilerplate((message.message or "").strip(), handle)
    if len(text) < 12:
        return None  # תמונה בלי כיתוב, סטיקר, "👍" — אין מה לעשות עם זה

    when = message.date.astimezone(timezone.utc) if message.date else None
    published = when.isoformat() if when else None
    enriched = enrich(
        text,
        default_severity=source.get("default_severity") or "low",
        when=when,
    )

    return enriched | {
        "source_id": source["id"],
        "source_name": source.get("name"),
        "source_type": "telegram",
        "source_url": f"https://t.me/{handle}/{message.id}" if handle else None,
        "external_id": message.id,
        "published_at": published,
        "raw": {"channel": handle, "message_id": message.id},
    }


async def _video_link_card(message, item: dict) -> dict:
    """סרטון שאי אפשר להעלות (גדול מדי / נכשל): כרטיס עם קישור לפוסט בטלגרם.

    נשמרת רק תמונה ממוזערת קטנה (עשרות KB) כדי שהכרטיס יראה כמו סרטון,
    והצפייה עצמה נפתחת בטלגרם. אין עלות אחסון לסרטון, ואין הורדה כבדה.
    """
    href = item.get("source_url")
    if not href:
        return item
    entry = {"type": "video_link", "href": href}
    try:
        thumb = await message.client.download_media(message, file=bytes, thumb=-1)
        if thumb:
            thumb_url = upload_media(thumb, f"{item['source_id']}/{item['external_id']}_thumb.jpg", "image/jpeg")
            if thumb_url:
                entry["url"] = thumb_url
    except Exception as exc:
        log.debug("תמונה ממוזערת לסרטון נכשלה · %s · %s", item.get("external_id"), exc)
    item["raw"] = (item.get("raw") or {}) | {"media": [entry]}
    return item


async def _attach_media(message, item: dict) -> dict:
    """מוריד תמונה/סרטון מהודעה שכבר עברה את הסינון, מעלה ל-Storage.

    רץ רק אחרי screen() — לא שווה לבזבז רוחב פס ואחסון על מדיה
    מהודעות שנחסמות ממילא. כשל בהורדה/העלאה לא מפיל את הקליטה:
    דיווח טקסטואלי בלי מדיה עדיף על שום דיווח. סרטון שלא הועלה
    (גדול מדי או נכשל) הופך לכרטיס קישור לטלגרם.
    """
    file = getattr(message, "file", None)
    if not file or not file.mime_type:
        return item
    if not (file.mime_type.startswith("image/") or file.mime_type.startswith("video/")):
        return item
    is_video = file.mime_type.startswith("video/")
    if file.size and file.size > MEDIA_MAX_BYTES:
        # ברמת INFO (לא debug) — אחרת אין שום עקבה בלוג להסביר
        # למה דיווח הגיע בלי מדיה, בדיוק המקרה שהיה קשה לאבחן בפועל.
        log.info("מדיה גדולה מ-%dMB (%.1fMB) · %s%s", MEDIA_MAX_BYTES // (1024 * 1024),
                 file.size / (1024 * 1024), item.get("external_id"),
                 " · כרטיס קישור לטלגרם" if is_video else "")
        return await _video_link_card(message, item) if is_video else item
    try:
        client = message.client
        data = await client.download_media(message, file=bytes)
    except Exception as exc:
        log.warning("הורדת מדיה נכשלה · %s · %s", item.get("external_id"), exc)
        return await _video_link_card(message, item) if is_video else item
    if not data:
        return item
    ext = (file.ext or "").lstrip(".") or ("jpg" if file.mime_type.startswith("image/") else "mp4")
    path = f"{item['source_id']}/{item['external_id']}.{ext}"
    url = upload_media(data, path, file.mime_type)
    if url:
        # "media" היא רשימה, לא שדה יחיד — attach_source (store.py)
        # מצרף לגלריה הקיימת של האירוע במקום להחליף אותה, כשמקורות
        # נוספים מצרפים תמונה/סרטון משלהם לאותו אירוע ממוזג.
        kind = "image" if file.mime_type.startswith("image/") else "video"
        item["raw"] = (item.get("raw") or {}) | {"media": [{"type": kind, "url": url}]}
    elif is_video:
        return await _video_link_card(message, item)
    return item


async def _try_attach_standalone_media(source: dict, message) -> None:
    """הודעת תמונה/סרטון בלי כיתוב מספיק כדי להיחשב תוכן (ראה
    _build_item — פחות מ-12 תווים) עדיין מטופלת, לא נזרקת בשקט.

    שני מסלולים לזהות לאיזה דיווח המדיה שייכת:

    1. תגובת טלגרם מפורשת (reply_to_msg_id) להודעה קודמת שכבר הפכה
       לדיווח — מדויק וחד-משמעי, לא תלוי בערוץ או בזמן שעבר: טלגרם
       עצמו אומר לאיזו הודעה זו תגובה (ראה store.find_report_by_
       external_id). דלף בפועל שהוביל לפיצ'ר: "חדר מצב יו״ש" הגיב
       עם תמונה להודעה קודמת שעות אחרי שפורסמה.
    2. גיבוי: "הדיווח האחרון מאותו ערוץ" (store.find_latest_report),
       מוגבל בכוונה לערוץ צופר בלבד (OREF_HANDLE), שתמיד שולח את
       התמונה בהודעה נפרדת מיד אחרי התרעת צבע אדום, בלי reply אמיתי.
       דלף בפועל שהגביל את זה לצופר: ערוץ אחר ("שמחה רז") פרסם
       וידאו/תמונה של הפגנה בלי כיתוב כמה דקות אחרי דיווח לגמרי לא
       קשור (זריקת אבנים) מאותו ערוץ, וקרבה בזמן בלבד (בלי reply)
       הדביקה אותם בטעות — לכן מסלול 2 לא מורחב לכל הערוצים.
    """
    file = getattr(message, "file", None)
    if not file or not file.mime_type:
        return
    if not (file.mime_type.startswith("image/") or file.mime_type.startswith("video/")):
        return
    target = None
    reply_to = getattr(message, "reply_to", None)
    reply_id = getattr(reply_to, "reply_to_msg_id", None) if reply_to else None
    if reply_id:
        target = find_report_by_external_id(source["id"], str(reply_id))
    if not target and _handle(source) == OREF_HANDLE:
        when = message.date.astimezone(timezone.utc) if message.date else None
        target = find_latest_report(source_id=source["id"], reference_time=when)
    if not target:
        return
    stub = await _attach_media(message, {"source_id": source["id"], "external_id": message.id})
    media = (stub.get("raw") or {}).get("media") or []
    if media:
        attach_media_only(target["id"], media)


async def backfill(client: TelegramClient, sources: list[dict]) -> None:
    """מושך הודעות אחרונות מכל ערוץ — ממלא את הפיד בעלייה."""
    for source in sources:
        handle = _handle(source)
        if not handle:
            continue
        counts: dict = {"inserted": 0, "deduped": 0, "skipped": 0, "filtered": 0}
        reasons: dict[str, int] = {}
        try:
            async for message in client.iter_messages(handle, limit=settings.backfill_limit):
                item = _build_item(source, message)
                if not item:
                    continue
                # use_ai=False: היסטוריה שכבר נסרקה בעבר, לא שווה
                # לשרוף עליה מכסת AI יומית בכל דיפלוי (ראו screen()).
                keep, reason, item = screen(item, use_ai=False)
                if not keep:
                    counts["filtered"] = counts.get("filtered", 0) + 1
                    # אבחון: "filtered: 7" בלוג לא אומר למה — ערוץ
                    # שחוסם כמעט 100% מהתוכן שלו צריך שיהיה אפשר
                    # לראות אם זו חסימה אמיתית (ספורט/פוליטיקה) או
                    # שההיוריסטיקה הזולה (use_ai=False) פשוט לא
                    # מזהה את הניסוח שלו כביטחוני, בעוד ה-AI
                    # (periodic_poll) כן היה מזהה.
                    reasons[reason] = reasons.get(reason, 0) + 1
                    continue
                # מדיה רק להודעות שבאמת עוד לא נקלטו — אחרת כל
                # דיפלוי מוריד ומעלה מחדש את אותה תמונה מההיסטוריה,
                # שממילא תיחסם ב-save() כ-already_ingested.
                if item.get("source_id") and item.get("external_id") and \
                   not already_ingested(item["source_id"], str(item["external_id"])):
                    item = await _attach_media(message, item)
                outcome = save(item)
                counts[outcome] = counts.get(outcome, 0) + 1
        except FloodWaitError as exc:
            log.warning("FloodWait %ss · %s — ממתין", exc.seconds, handle)
            await asyncio.sleep(exc.seconds + 2)
            continue
        except (ChannelPrivateError, UsernameNotOccupiedError, ValueError) as exc:
            log.warning("ערוץ לא נגיש · %s · %s", handle, exc)
            mark_fetched(source["id"], ok=False, error=str(exc))
            log_run(source["id"], ok=False, error=str(exc))
            continue
        except Exception as exc:
            log.error("backfill נכשל · %s · %s", handle, exc)
            continue

        mark_fetched(source["id"], ok=True)
        log.info("backfill · %-20s · %s", handle[:20], counts)
        if reasons:
            log.info("backfill סיבות חסימה · %-20s · %s", handle[:20], reasons)
        await asyncio.sleep(JOIN_DELAY_SEC)


async def run() -> None:
    """מאזין חי. חוסם לנצח — זה התהליך הראשי של הוורקר."""
    if not settings.telegram_ready:
        log.warning("טלגרם לא מוגדר (חסר API_ID/API_HASH/SESSION) — מדלג")
        return

    # "Incorrect padding" הוא שגיאת base64 של Telethon, והוא לא מסגיר
    # מה באמת קרה. כמעט תמיד המחרוזת נחתכה בהעתקה או שנדבק בה רווח.
    # עדיף לזהות את זה כאן ולומר מה לבדוק, מאשר להחזיר traceback.
    raw = (settings.telegram_session or "").strip()
    cleaned = "".join(raw.split())        # מסיר רווחים ושורות חדשות
    if cleaned != raw:
        log.warning("ב-TELEGRAM_SESSION היו רווחים או שורות — נוקו")
    if len(cleaned) < 200:
        log.error(
            "TELEGRAM_SESSION קצר מדי (%d תווים). מחרוזת תקינה היא "
            "כ-350 תווים — כנראה נחתכה בהעתקה. העתק אותה מחדש במלואה.",
            len(cleaned))
        return
    try:
        session = StringSession(cleaned)
    except Exception as exc:
        log.error(
            "TELEGRAM_SESSION לא ניתנת לפענוח (%s). המחרוזת פגומה — "
            "הרץ שוב את שלב ההתחברות והעתק את הפלט במלואו, בלי "
            "רווחים ובלי לחתוך את הסוף.", exc)
        return

    client = TelegramClient(
        session,
        settings.telegram_api_id,
        settings.telegram_api_hash,
    )
    try:
        await client.start()
    except Exception:
        # client.start() קורס לפני ה-try/finally למטה (שעוטף רק את
        # run_until_disconnected) — בלי הניקוי כאן, אובייקט ה-client
        # וה-tasks הפנימיים שלו ננטשים בלי disconnect() ("Task was
        # destroyed but it is pending!" בלוגים). אם זה קרה בגלל
        # AuthKeyDuplicatedError, ניסיון החיבור הבא (backoff שניות
        # אחר כך, main.telegram_loop) עלול להתנגש בחיבור הישן שעדיין
        # לא נסגר באמת ברמת הרשת — ולשחזר את אותה שגיאה שוב, בלולאה
        # שמזינה את עצמה מכשל חד-פעמי אחד.
        try:
            if client.is_connected():
                await client.disconnect()
        except Exception:
            pass
        raise
    me = await client.get_me()
    log.info("טלגרם מחובר כ-%s", me.username or me.phone or me.id)
    set_telegram_status(True, f"מחובר כ-{me.username or me.phone or me.id}")

    # ערוצים שכבר ניסינו להצטרף אליהם בהרצה הזו — כדי לא לחזור על זה
    # בכל רענון (כל 5 דק'). לא נטען מ-get_dialogs(): לחשבון הזה כבר
    # יש דיאלוגים רבים (ראה "In-memory entity cache" בלוגים), ו-
    # get_dialogs() המלא (מתפרס על כמה בקשות) נתקל בפועל ב-FloodWait
    # חוזר ומוסיף כמה דקות לכל עלייה. JoinChannelRequest על ערוץ
    # שכבר הצטרפת אליו זול ובטוח (מחזיר הצלחה בלי פעולה בפועל), אז
    # במקום לבדוק קודם, פשוט מנסים להצטרף לכל ערוץ פעם אחת בהרצה.
    joined_ids: set[int] = set()

    # ממופה מחדש בכל רענון, כדי שכיבוי מקור באתר ייכנס לתוקף
    channel_map: dict[int, dict] = {}

    async def refresh() -> list[str]:
        nonlocal channel_map, joined_ids
        sources = [s for s in active_sources("telegram")]
        handles, new_map = [], {}
        for source in sources:
            handle = _handle(source)
            if not handle:
                continue
            try:
                entity = await client.get_entity(handle)
                # get_peer_id נותן את אותו מזהה ש-event.chat_id יחזיר
                # (הצורה -100xxxxxxxxx לערוצים). התאמה ידנית כאן שוברת.
                new_map[utils.get_peer_id(entity)] = source
                handles.append(handle)
                if entity.id not in joined_ids:
                    try:
                        await client(JoinChannelRequest(entity))
                        joined_ids.add(entity.id)
                        log.info("הצטרף לערוץ · %s", handle)
                    except FloodWaitError as exc:
                        log.warning("FloodWait %ss בהצטרפות · %s", exc.seconds, handle)
                        await asyncio.sleep(exc.seconds + 2)
                    except Exception as exc:
                        log.warning("הצטרפות לערוץ נכשלה · %s · %s", handle, exc)
                    await asyncio.sleep(JOIN_DELAY_SEC)
            except FloodWaitError as exc:
                log.warning("FloodWait %ss בפתרון %s", exc.seconds, handle)
                await asyncio.sleep(exc.seconds + 2)
            except Exception as exc:
                text = str(exc)
                log.warning("לא ניתן לפתור ערוץ · %s · %s", handle, text)
                # ניתוק הוא תקלה שלנו, לא של הערוץ. לסמן אותו על
                # המקור מטעה — הוא נראה שבור בזמן שהוא תקין לגמרי.
                if "disconnected" in text.lower() or "not connected" in text.lower():
                    return handles
                mark_fetched(source["id"], ok=False, error=text)
            await asyncio.sleep(0.6)
        channel_map = new_map
        return handles

    handles = await refresh()
    if not handles:
        log.warning("אין ערוצי טלגרם פעילים בטבלת sources")
        return
    log.info("מאזין ל-%d ערוצים", len(handles))

    await backfill(client, list(channel_map.values()))

    @client.on(events.NewMessage())
    async def on_message(event):
        source = channel_map.get(event.chat_id)
        if not source:
            return
        item = _build_item(source, event.message)
        if not item:
            try:
                await _try_attach_standalone_media(source, event.message)
            except Exception as exc:
                log.debug("צירוף מדיה עצמאית נכשל · %s", exc)
            return
        try:
            keep, reason, item = screen(item)
            if not keep:
                log.info("נחסם  %-22s %s", reason[:22], item["title"][:50])
                return
            item = await _attach_media(event.message, item)
            outcome = save(item)
            log.info("%-6s %-9s %-12s %s", outcome, item["severity"],
                     (item.get("location_name") or "—")[:12], item["title"][:60])
        except Exception as exc:
            log.error("שמירה נכשלה · %s", exc)

    async def periodic_refresh():
        while True:
            await asyncio.sleep(RESUBSCRIBE_SEC)
            if not client.is_connected():
                # החיבור נפל; ההרצה החדשה תיצור משימת רענון משלה
                log.info("רענון מדלג — הלקוח מנותק")
                return
            try:
                await refresh()
            except Exception as exc:
                log.warning("רענון מקורות נכשל · %s", exc)

    # דליפת משימות: הגרסה הקודמת יצרה משימת רענון ולא ביטלה אותה.
    # בכל ניתוק והתחברות מחדש נוצרה משימה נוספת, בעוד הישנות
    # המשיכו לרוץ מול לקוח מת — וכל אחת מהן כתבה
    # "Cannot send requests while disconnected" לשדה last_error של
    # *כל* ערוצי הטלגרם. זה מה שהמשתמש ראה באתר אחרי רבע שעה.
    async def periodic_poll():
        """סריקה יזומה של הערוצים, במקביל להאזנה החיה.

        למה גם וגם: טלגרם דוחף עדכונים בזמן אמת עבור צ'אטים
        שהחשבון חבר בהם. לגבי ערוץ ציבורי שלא הצטרפת אליו,
        קריאה יזומה (iter_messages) עובדת בוודאות, אבל דחיפה
        חיה — לא בהכרח. לא מצאתי לכך תיעוד חד־משמעי, והמחיר
        של טעות הוא פיד ששותק בלי להודיע.

        לכן הסריקה הזו רצה בכל מקרה. אם ההאזנה החיה עובדת,
        ההודעה כבר נקלטה והדה-דופליקציה תדלג עליה בזול. אם לא,
        היא נקלטת כאן תוך שלוש דקות לכל היותר.
        """
        while True:
            await asyncio.sleep(POLL_SEC)
            if not client.is_connected():
                return
            picked = 0
            for source in list(channel_map.values()):
                handle = _handle(source)
                if not handle:
                    continue
                try:
                    async for message in client.iter_messages(handle, limit=POLL_LIMIT):
                        item = _build_item(source, message)
                        if not item:
                            if source.get("id") and \
                               not already_ingested(source["id"], str(message.id)):
                                await _try_attach_standalone_media(source, message)
                                mark_seen(source["id"], str(message.id))
                            continue
                        # נבדק *לפני* screen(): אלה שמונה ההודעות
                        # האחרונות, סטטי, נסרקות מחדש בכל סבב (כל 3
                        # דק') — רובן כבר נקלטו בסבב קודם. בלי הבדיקה
                        # הזו כל סבב שורף קריאת AI בתשלום/במכסה על
                        # אותן הודעות ישנות שוב ושוב, בלי שום סיבה.
                        if item.get("source_id") and item.get("external_id") and \
                           already_ingested(item["source_id"], str(item["external_id"])):
                            continue
                        keep, _reason, item = screen(item)
                        if keep:
                            item = await _attach_media(message, item)
                            if save(item) == "inserted":
                                picked += 1
                        else:
                            # דלף בפועל: הודעה שנפסלה (במיוחד ע"י ה-AI,
                            # לא רק היוריסטיקה זולה) לא נרשמת ב-save()
                            # כי הוא נקרא רק ב-keep=True — אז אותה הודעה
                            # ממש נסרקת ונשלחת ל-AI שוב בכל סבב (כל 3
                            # דק') כל עוד היא נשארת בתוך שמונה ההודעות
                            # האחרונות, בזבוז מכסה טהור על תוצאה שכבר
                            # ידועה.
                            if item.get("source_id") and item.get("external_id"):
                                mark_seen(item["source_id"], str(item["external_id"]))
                            # אבחון: ערוץ שחוסם כמעט הכל צריך שיהיה
                            # אפשר לראות אם זו החלטת AI אמיתית (מתחיל
                            # ב-"AI ·") או נפילה להיוריסטיקה זולה בגלל
                            # 429/תקלת ספק (ראה heuristic_relevance).
                            log.info("נחסם AI/סבב · %-22s · %s", handle[:22], _reason[:60])
                        # הודעות חדשות אחרי ניתוק מגיעות כאן בפרץ אחד,
                        # וקריאות AI רצופות בלי שום המתנה ביניהן הן
                        # בדיוק מה שמפיל את Groq/Gemini ב-429 (יותר מדי
                        # בקשות) — לא נפח אמיתי, קצב. השהיה קטנה מפזרת
                        # את הפרץ במקום לירות הכל תוך פחות משנייה.
                        await asyncio.sleep(AI_CALL_SPACING_SEC)
                except FloodWaitError as exc:
                    log.warning("FloodWait %ss בסריקה · %s", exc.seconds, handle)
                    await asyncio.sleep(exc.seconds + 2)
                except Exception as exc:
                    # הועלה מ-debug לזמנית warning לאבחון ערוצים
                    # ש"שותקים" לגמרי (newsil) — חריגה כאן נבלעת בשקט
                    # ועוצרת את כל הסבב עבור הערוץ הזה בלי שום סימן.
                    log.warning("סריקה נכשלה · %s · %s: %s", handle, type(exc).__name__, exc)
                await asyncio.sleep(1.2)
            if picked:
                log.info("סריקה יזומה · %d הודעות חדשות", picked)
            # לב פועם — לא רק "התחברנו פעם" אלא "עדיין חי עכשיו".
            # תהליך שנתקע (לא קרס, פשוט לא מגיב) לא היה מזוהה בלי
            # זה: updated_at ישן מדי באתר נחשב מנותק, גם אם connected
            # עדיין רשום True מההתחברות המקורית.
            set_telegram_status(True, f"מאזין ל-{len(channel_map)} ערוצים")

    refresh_task = asyncio.create_task(periodic_refresh())
    poll_task = asyncio.create_task(periodic_poll())
    graceful_shutdown = False
    try:
        await client.run_until_disconnected()
    except asyncio.CancelledError:
        # ביטול (SIGTERM/main.py) הוא מעבר מסודר בין דיפלוי לדיפלוי —
        # הקונטיינר החדש כבר כתב "מחובר" לפני שהישן הספיק להיסגר.
        # לכתוב כאן "מנותק" זה מרוץ שדורס את הכתיבה הנכונה של החדש
        # ומראה באתר "מנותק" שווא לכמה דקות, עד הלב הפועם הבא.
        graceful_shutdown = True
        raise
    finally:
        if not graceful_shutdown:
            set_telegram_status(False, "המאזין נסגר")
        for task in (refresh_task, poll_task):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            if client.is_connected():
                await client.disconnect()
        except Exception:
            pass
        log.info("מאזין הטלגרם נסגר, המשימות נוקו")
