"""
שכבת הסינון — מה נכנס לאתר ומה נזרק.

המבנה הוא שני מסננים בשרשרת, וההפרדה ביניהם מכוונת:

  1. מסנן זול (חינם, מיידי) — שפה וחסימות ברורות.
     תוכן ממומן, מזג אוויר, ספורט, הורוסקופ. אין כאן שיקול דעת,
     רק התאמת דפוסים, ולכן הוא רץ ראשון וחוסך קריאות API.

  2. מסנן AI (עולה אגורות) — שיקול דעת עריכתי + סיכום.
     רק על מה ששרד את השלב הראשון.

למה צריך את השני: הקו העריכתי כאן לא ניתן לביטוי במילות מפתח.
"תקיפת צה״ל בעזה" נזרק, אבל "ירי רקטות מעזה לעבר שדרות" נשמר —
שתיהן מכילות "עזה". ההבדל הוא מי מותקף, וזו הבנה ולא התאמת מחרוזת.
בלי מפתח API המערכת נופלת להיוריסטיקה שמנסה לקרב את זה; היא
סבירה, אבל תפספס בדיוק במקרים הגבוליים.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from datetime import datetime, timezone

import httpx

from enrich import normalize_for_match

log = logging.getLogger("filter")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
MODEL = os.getenv("FILTER_MODEL", "claude-haiku-4-5-20251001")
API_URL = "https://api.anthropic.com/v1/messages"

def _csv_env(name: str, default: str) -> list[str]:
    """רשימת מודלים מ-env מופרדת בפסיקים, בסדר עדיפות; כפילויות מוסרות."""
    raw = os.getenv(name, "").strip() or default
    seen: list[str] = []
    for part in raw.split(","):
        part = part.strip()
        if part and part not in seen:
            seen.append(part)
    return seen


# ── מאגרי מודלים לכל ספק ──
# מכסות חינמיות נספרות *לכל מודל בנפרד* (Groq: 200K טוקנים ליום למודל,
# ארגון אחד; Gemini: לפי מודל, מתאפס בחצות Pacific). לכן במקום מודל אחד
# לכל ספק יש רשימה: כשמודל מגיע למכסה עוברים לבא, והמכסה הכוללת פי כמה.
# מודל שמחזיר 400/404 (שם לא תקף / לא נתמך) מושתק לשעה ולא פוגע בשאר.

# Gemini — מפתח מ-aistudio.google.com/apikey. Flash-Lite קודם: זול יותר
# ובדרך כלל מכסה יומית גדולה יותר, ומספיק למשימת סיווג קצרה.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
GEMINI_MODELS = _csv_env("GEMINI_MODELS", f"gemini-3.5-flash-lite,{GEMINI_MODEL}")

# איור AI לאירועים בלי מדיה (ראה generate_event_illustration) — מודל נפרד,
# שימוש ב-GEMINI_API_KEY הקיים. כבוי כברירת מחדל: פיצ'ר במחקר, לא להריץ
# מול מכסה אמיתית בלי שיוגדר ENABLE_AI_ILLUSTRATIONS=true במפורש ב-Railway.
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3-flash-image")
ENABLE_AI_ILLUSTRATIONS = os.getenv("ENABLE_AI_ILLUSTRATIONS", "false").strip().lower() in ("1", "true", "yes")

# מודל התמונות של Gemini (מעלה) דורש חיוב מופעל בפרויקט Google Cloud — אין
# מכסה חינמית בכלל, 429 קבוע (ראה CLAUDE.md, "משימות פתוחות"). Cloudflare
# Workers AI מציע מכסה חינמית אמיתית (10,000 Neurons/יום, ~50+ תמונות
# ב-flux-1-schnell) בלי כרטיס אשראי — ננסה אותו קודם, Gemini רק כגיבוי
# אם מתישהו יופעל חיוב. account_id/API token מ-dash.cloudflare.com.
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID", "").strip()
CF_API_TOKEN = os.getenv("CF_API_TOKEN", "").strip()
CF_IMAGE_MODEL = os.getenv("CF_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell")


def _gemini_url(model: str) -> str:
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


# Groq — מפתח מ-console.groq.com/keys, API תואם-OpenAI. לפי טבלת המגבלות
# הרשמית (console.groq.com/docs/rate-limits) לכל אחד משלושת המודלים
# החינמיים 200K טוקנים ליום ו-8K טוקנים לדקה, כל אחד בנפרד.
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_MODELS = _csv_env("GROQ_MODELS", f"{GROQ_MODEL},openai/gpt-oss-20b,qwen/qwen3.8-27b")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

# OpenRouter — ספק אחרון ואופציונלי (מודלים ":free", בלי כרטיס אשראי).
# פעיל רק אם יש OPENROUTER_API_KEY. מכסה חינמית צנועה, לכן רק רשת ביטחון.
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
# "openrouter/free" הוא הראוטר הרשמי: בוחר בעצמו מודל חינמי זמין שתומך
# בפלט מובנה. שמות ספציפיים (X:free) מתחלפים ונעלמים — gpt-oss-120b:free
# כבר חזר 404 "unavailable for free". הקורא משתנה לפי חוסר-יציבות המודלים,
# ולכן זו רשת ביטחון אחרונה, לא ספק ראשי.
OPENROUTER_MODELS = _csv_env("OPENROUTER_MODELS", "openrouter/free")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Mistral הוסר: ה-API החזיר 402 (billing_no_api_budget_configured).
MIN_HEBREW_RATIO = 0.25   # מתחת לזה — לא באמת טקסט עברי
SUMMARY_MAX_CHARS = 750   # עד כ-15 שורות בעמוד פרטי הדיווח


# ─────────────────────────────────────────────────────────────
# מסנן 1 · שפה
# ─────────────────────────────────────────────────────────────
_HEBREW = re.compile(r"[֐-׿]")
_LETTERS = re.compile(r"[^\W\d_]", re.UNICODE)
_ARABIC = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
_ARABIC_MAX_CHARS = 3  # יותר מזה — לא ציטוט בודד, זה תוכן בערבית


def has_arabic(text: str) -> bool:
    """True אם יש ערבית משמעותית בטקסט, לא רק שם/ציטוט בודד."""
    return len(_ARABIC.findall(text or "")) > _ARABIC_MAX_CHARS


def is_hebrew(text: str) -> bool:
    """יחס אותיות עבריות מכלל האותיות.

    בדיקה של 'יש אות עברית אחת' לא מספיקה — כתבה באנגלית עם שם
    ישראלי אחד תעבור. יחס מינימלי הוא מה שבאמת מפריד.
    """
    letters = _LETTERS.findall(text or "")
    if len(letters) < 10:
        return False
    hebrew = sum(1 for ch in letters if _HEBREW.match(ch))
    return (hebrew / len(letters)) >= MIN_HEBREW_RATIO


# ─────────────────────────────────────────────────────────────
# מסנן 1 · חסימות ברורות
# ─────────────────────────────────────────────────────────────
BLOCK_RULES: dict[str, list[str]] = {
    "ממומן": [
        "בשיתוף מאסטר", "תוכן שיווקי", "תוכן מקודם", "בחסות חברת", "פרסומת",
        "כתבה ממומנת", "בשיתוף פעולה עם", "sponsored",
        "מבצע בלעדי", "קוד קופון", "הנחה בלעדית", "לרכישה באתר",
        "מוגש מטעם", "שיתוף פעולה מסחרי", "תוכן ממומן", "ממומן על ידי",
        "המלצת המערכת", "הדיל היומי", "בלעדי לגולשים",
    ],
    "מזג אוויר": [
        "מזג האוויר", "תחזית", "גשם", "שלג", "שרב", "התחממות",
        "הטמפרטורות", "מעונן", "בהיר", "סופה", "גל חום", "משקעים",
        "התקררות", "רוחות", "ערפל", "חמסין", "מפולת שלגים",
    ],
    "תאונות דרכים": [
        "תאונת דרכים", "תאונה קטלנית", "נהרג בתאונה", "נפגע בתאונה",
        "התנגשות בין רכבים", "רכב התהפך", "הולך רגל נפגע",
        "תאונת שרשרת", "פגע וברח", "אופנוען נפגע", "נדרס למוות",
        "תאונת עבודה", "נפל מגובה", "טבע בים", "טביעה בבריכה",
        "קורקינט", "רוכב קורקינט", "אופניים חשמליים", "רוכב אופניים",
        "קטנוע", "נפצע קל בתאונה", "פונה לבית החולים לאחר שנפגע",
        # אסון אישי/משפחתי — נפילה, טביעה וכו' — לא קשור לביטחון,
        # גם כשהניסוח לא "נפל מגובה" אלא "נהרג/נפטר מנפילה".
        "נהרג מנפילה", "נהרגה מנפילה", "נפטר מנפילה", "נפטרה מנפילה",
        "נפל למוות", "נפלה למוות",
    ],
    "ספורט": [
        "מכבי תל אביב", "הפועל", "ליגת העל", "הפרמייר ליג", "שער בדקה",
        "הנבחרת", "אליפות", "משחק הגמר", "היורוליג", "כדורגל",
        "כדורסל", "אולימפיאדה", "מונדיאל", "בית'ר", "מכבי חיפה",
        "אצטדיון", "המאמן", "השחקן", "עונת המשחקים", "פלייאוף",
        "הליגה הלאומית", "גביע המדינה", "צהוב", "כרטיס אדום",
        "הרכב פותח", "טורניר", "מדליה", "אלוף", "יורו 20", "ניצחון בליגה",
    ],
    "בידור ולייפסטייל": [
        "האח הגדול", "הישרדות", "כוכב נולד", "רייטינג", "זוכה התוכנית",
        "הורוסקופ", "מזל בתולה", "מזל טלה", "מזל שור", "מזל תאומים",
        "מזל סרטן", "מזל אריה", "מזל מאזניים", "מזל עקרב", "מזל קשת",
        "מזל גדי", "מזל דלי", "מזל דגים", "אסטרולוג", "קלפי טארוט",
        "מתכון", "דיאטה", "טיפים ל", "אופנה", "איפור", "עיצוב הבית",
        "סלבריטי", "הזמר", "הזמרת", "השחקנית", "ריאליטי", "רומן חדש",
        "חתונה של", "התארסו", "נפרדו", "בהריון", "קליפ חדש",
        "אלבום חדש", "פודקאסט", "נטפליקס", "סדרה חדשה", "ביקורת סרט",
        "פרשת השבוע", "בדיחה", "ויראלי", "טיקטוק", "אינסטגרם של",
    ],
    "כלכלה שוטפת": [
        "מדד המחירים", "שער הדולר", "הבורסה ננעלה", "מניית",
        "דוחות כספיים", "הנפקה", "ריבית בנק ישראל", "אינפלציה",
        "מחירי הדירות", "משכנתא", "קרן פנסיה", "השקעות", "ביטקוין",
        "קריפטו", "הייטק גייס", "אקזיט", "רבעון", "תשואה",
    ],
    "פשיעה אזרחית": [
        "רצח", "נרצח", "נרצחה", "חשד לרצח", "מקרה רצח", "גופה",
        "חיסול פלילי", "רקע פלילי", "סכסוך עסקים", "ארגון פשיעה",
        "עבריין", "עבריינים", "שוד", "שודד", "פריצה לדירה",
        "סחיטה באיומים", "הצתת רכב", "אלימות במשפחה", "תקיפה מינית",
        "הטרדה מינית", "גניבת רכב", "הונאה", "מרמה", "סמים",
        "מעצר חשוד ברצח", "כתב אישום",
        # דקירה, ירי ואלימות ללא הקשר ביטחוני — סכסוך, שכונה, משפחה,
        # "הפשיעה הערבית" וכו'. עם הקשר ביטחוני הן עוברות; ראה
        # _SECURITY_CONTEXT. בלי זה "X נורה למוות" תמיד נשמר, כי
        # "נורה למוות" הוא סימן פגיעה חזק ב-_ISRAEL_IMPACT.
        "דקירה", "נדקר", "נדקרה", "דקר", "אירוע דקירה", "קטטה",
        "תגרה", "אלימות", "תקיפה חמורה", "איומים",
        "נורה למוות", "נורה", "פשיעה ערבית", "פשיעה יהודית",
        "חיסול על רקע פלילי",
        # עבירות מין
        "עבירות מין", "עבירת מין", "מעשה מגונה", "אונס", "אנס",
        "פדופיל", "ניצול מיני", "פגיעה מינית", "הטרדות",
    ],
    # פוליטיקה היא רוב הרעש בפיד חדשות ישראלי. קטגוריה עמומה
    # בכוונה: פגיעה בפוליטיקאי היא אירוע ביטחוני מהמעלה הראשונה,
    # ו-_SECURITY_CONTEXT מחזיר אותה פנימה.
    "פוליטיקה": [
        "נתניהו", "ביבי", "ראש הממשלה", "לפיד", "בנט", "גנץ", "סמוטריץ",
        "בן גביר", "ליברמן", "גולן", "דרעי", "כנסת", "חבר הכנסת",
        "חכ", "ועדת", "הצבעה", "קואליציה", "אופוזיציה", "מפלגה",
        "בחירות", "סקר", "מנדטים", "שר האוצר", "שר הביטחון",
        "שר החוץ", "היועצת המשפטית", "בגץ", "בית המשפט העליון",
        "כתב אישום נגד", "ועדת חקירה", "פיזור הכנסת", "אי אמון",
        "מסיבת עיתונאים", "נאום", "הצהרה מדינית", "משא ומתן מדיני",
        "ממשלת ישראל אישרה", "הקבינט", "ישיבת ממשלה",
    ],
    "בריאות וצרכנות": [
        "מחקר חדש מגלה", "תסמינים", "חיסון שפעת", "קופת חולים",
        "המלצות תזונה", "כושר", "אימון", "שינה טובה", "ויטמין",
        "מוצר חדש", "השוואת מחירים", "ריקול", "חופשה מושלמת",
        "יעד תיירותי", "טיסות זולות",
    ],
}

# חוקים נוספים שנטענים מטבלת filter_rules ב-DB, כדי שתוכל
# לחסום נושא חדש בלי לחכות לעדכון קוד.
_DB_RULES: dict[str, list[str]] = {}


# שלושת סוגי החוקים שהטבלה מתירה. הסכמה תוכננה נכון מלכתחילה:
# לא רק חסימה, אלא גם קידום ודגל לבדיקה.
_PROMOTE: list[str] = []   # התאמה → נשמר ומקודם לראש הפיד
_REVIEW: list[str] = []    # התאמה → נשמר אך מסומן כדורש בדיקה


def load_db_rules() -> None:
    """טוען את שלושת סוגי החוקים מטבלת filter_rules.

      suppress — חוסם. מצטרף לרשימות שבקוד.
      promote  — מבטיח שהדיווח נשמר, ומסמן אותו לקידום בדירוג.
      review   — נשמר, אך מקבל status='reviewing' לבדיקה ידנית.

    נכשל בשקט: אם הטבלה חסרה, חוקי הקוד ממשיכים לעבוד.
    """
    global _DB_RULES, _COMPILED_BLOCKS, _PROMOTE, _REVIEW
    try:
        from store import db
        rows = (db().table("filter_rules").select("*")
                .eq("is_active", True).execute().data or [])
    except Exception as exc:
        log.debug("filter_rules לא נטענו: %s", exc)
        return

    def words_of(row: dict) -> list[str]:
        raw = row.get("keywords")
        if isinstance(raw, list):
            return [str(w).strip() for w in raw if str(w).strip()]
        if isinstance(raw, str) and raw.strip():
            return [w.strip() for w in raw.split(",") if w.strip()]
        return []

    suppress: dict[str, list[str]] = {}
    promote, review = [], []
    for row in rows:
        kind = str(row.get("rule_type") or "suppress").strip().lower()
        words = words_of(row)
        if not words:
            continue
        if kind == "promote":
            promote += words
        elif kind == "review":
            review += words
        else:
            label = str(row.get("name") or "מותאם אישית").strip()
            suppress.setdefault(label, []).extend(words)

    _PROMOTE = [normalize_for_match(w) for w in promote]
    _REVIEW = [normalize_for_match(w) for w in review]
    if suppress:
        _DB_RULES = suppress
        _COMPILED_BLOCKS = _compile_blocks()
    log.info("חוקי סינון: %d חסימה · %d קידום · %d בדיקה",
             sum(len(v) for v in suppress.values()), len(_PROMOTE), len(_REVIEW))


def matches_promote(text: str) -> bool:
    haystack = normalize_for_match(text)
    return any(w and w in haystack for w in _PROMOTE)


def matches_review(text: str) -> bool:
    haystack = normalize_for_match(text)
    return any(w and w in haystack for w in _REVIEW)


def _compile_blocks() -> dict[str, list[str]]:
    merged: dict[str, list[str]] = {k: list(v) for k, v in BLOCK_RULES.items()}
    for cat, kws in _DB_RULES.items():
        merged.setdefault(cat, []).extend(kws)
    return {c: [normalize_for_match(k) for k in kws] for c, kws in merged.items()}


_COMPILED_BLOCKS = _compile_blocks()


# קטגוריות שבהן מילת החסימה עמומה: "ירי" ו"רצח" מופיעים גם
# בפיגוע וגם בסכסוך פלילי. בהן נדרש לוודא שאין הקשר ביטחוני
# לפני שזורקים — אחרת פיגוע ירי ייחסם כאירוע פלילי.
_AMBIGUOUS = {"פשיעה אזרחית", "תאונות דרכים", "פוליטיקה"}

_SECURITY_CONTEXT = [
    "מחבל", "מחבלים", "פיגוע", "טרור", "חוליית טרור", "שבכ", "שב\"כ",
    "כוחות הביטחון", "צהל", "צה\"ל", "מגב", "מג\"ב", "לוחמים",
    "כתת כוננות", "התארגנות עוינת", "לאומני", "רקע לאומני",
    "יידוי אבנים", "יידוי אבן", "בקבוק תבערה", "מטען", "חדירה",
    "התנחלות", "יהודה ושומרון", "יו\"ש", "בשומרון", "בבנימין",
    "מאחז", "צומת",
    # פגיעה בדמות ציבורית היא אירוע ביטחוני, לא פוליטיקה
    "התנקשות", "חיסול", "הותקף", "תקיפה על", "שיירה",
    "כטבם", "כטב\"מ", "רחפן", "ירי לעבר", "פיצוץ", "התפוצץ",
]


_PRISON_CONTEXT = ("בכלא", "בבית הסוהר", "בבית סוהר", "בכלא איילון", "בכלא השרון")


def hard_block(text: str) -> str | None:
    """מחזיר את שם הקטגוריה החסומה, או None אם עבר."""
    # "כנסת" ברשימת "פוליטיקה" נועד לתפוס את הפרלמנט, לא "בית כנסת"/
    # "בתי כנסת" (בית תפילה) — בלי ההסרה, "ירי בבית כנסת בבני ברק"
    # היה נחסם כרעש פוליטי במקום להיבדק כאירוע ביטחוני אמיתי.
    haystack = normalize_for_match(text).replace("בית כנסת", "").replace(
        "בתי כנסת", ""
    )
    security = any(normalize_for_match(k) in haystack for k in _SECURITY_CONTEXT)
    # אירוע בתוך כלא — גם "הותקף"/"נדקר" לא הופך אותו לאירוע ביטחוני
    # שדה. "עצור מנהלי הותקף בכלא" הוא סיפור פנים-כלא (או תגובת
    # משפחה עליו), לא פיגוע נגד ישראלים — ה-override לא חל שם.
    prison = any(normalize_for_match(k) in haystack for k in _PRISON_CONTEXT)
    for category, keywords in _COMPILED_BLOCKS.items():
        for keyword in keywords:
            if keyword and keyword in haystack:
                if category in _AMBIGUOUS and security and not prison:
                    # "ירי ברכב, החשוד נעצר" נחסם.
                    # "פיגוע ירי, המחבל נוטרל" עובר.
                    continue
                return category
    return None


# ─────────────────────────────────────────────────────────────
# מסנן 2 · שיקול דעת עריכתי
# ─────────────────────────────────────────────────────────────
SYSTEM_PROMPT_FULL = """אתה עורך חדשות בטחוני במערכת OSINT ישראלית.
תפקידך להחליט אילו ידיעות מגיעות ללוח המחוונים, ולסכם אותן.

הקו העריכתי: הלוח מציג אירועים שמשפיעים ישירות על ישראלים.

לכלול (relevant=true), לפי סדר חשיבות יורד:
1. שיגורים לעבר ישראל: טילים בליסטיים, רקטות, כטב"מים ורחפנים
   מאיראן, תימן, לבנון, עזה או סוריה. זו העדיפות הראשונה.
2. פיגועים, ובמיוחד ביהודה ושומרון: ירי, דקירה, דריסה, מטענים,
   יידוי אבנים ובקבוקי תבערה לעבר ישראלים — אבל יידוי אבנים בודד
   וללא נפגעים (למשל "נזק לרכב, בבדיקה אם מדובר ביידוי אבן, אין
   נפגעים") הוא שגרה יומיומית ביו"ש, לא אירוע: relevant=false אלא
   אם יש נפגעים, או שזה חלק מפיגוע/ירי ממשי
3. אירועי ירי מתפרצים ברקע ביטחוני או לאומני
4. אזעקות, צבע אדום והנחיות פיקוד העורף — אבל דיווח יחיד על
   "פיצוץ שנשמע" בלי אימות ממקור נוסף ובלי שום זיהוי של הגורם
   (למשל "נשמע פיצוץ עז ברחבי השומרון, מקור הפיצוץ לא ידוע בשלב
   זה") הוא שמועה לא מאומתת, לא אירוע: relevant=false אלא אם יש
   נפגעים או שהגורם מזוהה (מטען, רקטה, תקיפה)
5. אירועי גבול הנוגעים לישראל: חדירות, ניסיונות חטיפה, כוננות
6. פשיטות ומבצעים דרמטיים לסיכול פיגועים: כוחות מיוחדים, השתלשלות
   ממסוק, פריצה לבית מבוקש, עימות אש בזמן המעצר. לא מעצר שגרתי של
   מבוקש בודד המדווח כידיעה יבשה בסגנון "מבזק פלילי" — "כוחות
   עצרו את X, שנפצע מירי במהלך הפשיטה" בלי שום פירוט דרמטי נוסף
   הוא שגרת אכיפה, לא אירוע שמצדיק כרטיס בפיד. ההבדל הוא היקף
   ודרמטיות התיאור, לא עצם קיומו של מעצר. וגם לא מעצר של חשודים
   באירוע ישן בן חודשים, גם אם האירוע המקורי היה דרמטי מאוד —
   "עדיף מאוחר: המשטרה עצרה 2 מהמחבלים מהלינץ' הנורא... זוכרים
   את האירוע הזה מאוגוסט האחרון?... 2 נעצרו באיחור של חודשים"
   הוא סגירת תיק ישנה, לא אירוע מתפרץ: relevant=false. הסימן הוא
   הפער הזמני בין האירוע המקורי למעצר, לא דרמטיות התיאור
7. החלטות מדיניות־ביטחוניות עם השפעה ישירה ומיידית על ביטחון
   ישראלים — למשל סגירת מעבר גבול בעקבות איום, הכרזת כוננות. לא
   כולל החלטות מנהליות/ועדתיות שגרתיות על סמכויות, תקציבים או
   מנגנוני אבטחה פנימיים (למשל ועדת שרים שמסמיכה גוף ביטחוני
   לקבוע בעצמו קריטריונים) — אלה תהליך ממשל, לא אירוע מתפרץ, גם
   כשהם "נוגעים לביטחון" במובן הרחב

לא לכלול (relevant=false):
- פעילות צה"ל בחו"ל כשלעצמה: תקיפות בעזה, לבנון או סוריה שאין בהן
  פגיעה בישראלים או איום עליהם. זה עיקר ההבדל — "צה״ל תקף בעזה"
  נזרק, אבל "ירי רקטות מעזה לעבר שדרות" נשמר
- תאונות דרכים, מזג אוויר, תוכן ממומן או שיווקי
- תקלה טכנית בציוד שלנו: "כטב״ם של חיל האוויר נפל מוקדם יותר היום
  בים מול חוף פלמחים כתוצאה מתקלה טכנית... נסיבות התקלה נמצאות
  בבדיקה ומתוחקרות" הוא תאונה תפעולית פנימית, לא איום או תקיפה —
  בדיוק כמו תרגיל צבאי. relevant=false גם כשמדובר בכלי נשק/כטב״ם
  (שמילת המפתח שלו בדרך כלל כן שומרת ידיעה), כל עוד הסיבה המוצהרת
  היא תקלה ולא אויב
- אסונות אישיים/משפחתיים בלי זיקה ביטחונית: נפילה, טביעה, מחלה,
  תאונת בית — "טרגדיה בקריות: בן שנתיים נהרג מנפילה" הוא אסון קשה
  אבל לא אירוע מתפרץ ביטחוני, בדיוק כמו תאונת דרכים. עצוב לא שווה
  ערך ל"מסוכן לישראלים"
- ספורט, בידור, לייפסטייל, בריאות, מתכונים
- כלכלה ושוק ההון שלא קשורים לביטחון
- חדשות חוץ בלי זיקה לישראל. זה כולל אירועים צבאיים בחו"ל
  שאין להם נגיעה לישראל — "נאט״ו הפילה כטב״ם מעל ליטא" נזרק
  למרות שמדובר בכטב״ם, וכך גם פוליטיקה אמריקאית או אירופית (כולל
  ידיעות על ה-FBI, CIA וכו' בלי שום זיקה לישראל בטקסט עצמו). זה
  נכון גם לגבי איראן עצמה, למרות שאיראן היא בדרך כלל בעדיפות
  ראשונה (סעיף 1) — "אדרי: באיראן יש 440 ק״ג אורניום מועשר" הוא
  עובדה, לא אירוע, ו"תמונות לווין חושפות: איראן מאיצה בנייה
  ושיקום במתקן הגרעיני טלקאן 2 בפרצ׳ין" הוא ניתוח מודיעיני על
  מצב תשתית לאורך זמן, לא שיגור או תקיפה שקורים עכשיו.
  ההבדל מסעיף 1: שם מדובר בפעולה שקורית עכשיו לעבר ישראל
  (שיגור, ירי) — כאן זו עובדה/הערכה על המצב הפנימי באיראן
- פוליטיקה פנימית, בחירות, קואליציה — אלא אם יש אירוע ביטחוני ממשי.
  זה כולל החלטות ועדות ממשלתיות על נהלים וסמכויות (ראה סעיף 7) —
  "ועדת השרים לענייני שב״כ החליטה להסמיך את השב״כ לקבוע בעצמו את
  המענה האבטחתי" הוא תהליך מנהלי, נזרק, גם שהנושא עצמו ביטחוני
- פשיעה אזרחית: רצח על רקע פלילי, סכסוכי עבריינים, שוד, אלימות
  במשפחה, עבירות מין, סמים. שים לב להבחנה — "ירי ברכב על רקע
  פלילי" נזרק, אבל "פיגוע ירי" או "אירוע ירי על רקע לאומני" נשמר.
  הרקע הוא שקובע, לא סוג האירוע. זה נכון גם כשאוצר המילים נשמע
  ביטחוני — "גל הטרור הפלילי בחברה הערבית: טיל כתף שוגר לעבר
  בית" מזכיר "טרור" ונשק "צבאי", אבל הידיעה עצמה אומרת "פלילי"
  במפורש. ברגע שהרקע מוצהר כפלילי (רקע פלילי, טרור פלילי, סכסוך
  פלילי), relevant=false תמיד — גם אם יש מילת שיגור/ירי/טיל
- מעשה שנאה או ונדליזם על "רקע לאומני" בלי איום ביטחוני ממשי —
  בלי נשק, בלי פיצוץ, בלי נפגעים אמיתיים. "מנקות ערביות הכניסו
  חומר ניקוי מסוכן למתקן סבון בשירותי בית ספר, תלמידים פיתחו
  גירוד" תויג "אירוע חמור על רקע לאומני", אבל זה מעשה שנאה מכעיס,
  לא תקיפה: אין נשק, אין נפצע של ממש. "רקע לאומני" קובע רק כשיש
  גם מעשה אלים בפועל (ירי, דקירה, מטען, תקיפה פיזית) — בלעדיו,
  relevant=false, כמו כל פשיעה אזרחית אחרת

הפיד הוא לאירועים מתפרצים בלבד. גם ידיעה ביטחונית לגמרי נזרקת אם:
- היא מדווחת על אירוע מאמש, משלשום או מלפני ימים — גם אם פורסמה היום
- היא הצהרה, הכחשה, תגובה, פרשנות, ניתוח, תחקיר או ראיון.
  "איראן מכחישה שהיו אנשי משמרות המהפכה במנהרות" הוא טקסט על
  אירוע, לא אירוע. relevant=false
- היא סיכום, מבט לאחור או הערכה לגבי העתיד. זה כולל הודעות דובר
  בסגנון סיכום מבצעי מצטבר: "במהלך פעילות מבצעית של חטיבת הנח״ל
  ביהודה ושומרון נעצרו כ-230 חשודים... נתפסו למעלה ממאה כלי נשק...
  המבצע נועד למנוע... האירוע מדגיש את המאמץ המתמשך של צה״ל" —
  מספרים מצטברים מתקופה לא מוגדרת וניסוח סיכום/דוברות, לא אירוע
  ספציפי שקרה עכשיו. relevant=false גם כשהפעילות עצמה (מעצרים,
  תפיסת נשק) אמיתית וממשית — הסימן הוא הצורה המצטברת-מסכמת, לא
  התוכן. השוו לסעיף 6 למעלה: פשיטה דרמטית בודדת ("הוצנחו ממסוק,
  פרצו לבית מבוקש") נשמרת, כי היא אירוע ספציפי אחד, לא סיכום תקופה
- היא טור דעה או פוסט רטורי שמשתמש באוצר מילים ביטחוני ("מחבלים",
  "תקיפות") כדי לקדם עמדה פוליטית, בלי לתאר אירוע חדש וספציפי.
  "כאילו לא קרה שם כלום: מי מפקיר את המתיישבים החלוצים?... כשרואים
  את התקפות המחבלים על החוות... הגיע הזמן שכולנו נבין את החשיבות
  הקריטית" הוא פרשנות פוליטית, לא אירוע. relevant=false — גם אם
  אותו ערוץ מפרסם גם אירועים אמיתיים. תהיה קפדן: היעדר תיאור של מה
  קרה, איפה ומתי הוא הסימן שזו דעה, לא דיווח. אותו דפוס גם בפורמט
  שאלה רטורית + "נקודה למחשבה": "הטרדות רגילות או נסיונות ריגול?
  האם יכול להיות שכמו שמחבלי החמאס ביימו הפרות סדר על הגדר לפני
  השביעי באוקטובר, כך נוהגים היום ערביי יו״ש?... בסרטון חדש עם
  הנקודה למחשבה" — משער השערה כללית באמצעות שאלה, בלי לתאר אירוע
  ספציפי שקרה, ומפנה לסרטון דעה. relevant=false

אירוע שאין בו סמן זמן כלל נחשב מתפרץ. "פיגוע בצומת, המחבל נוטרל"
הוא אירוע חי גם בלי המילה "עכשיו".

severity:
  critical — הרוגים, פיגוע מתמשך, מטח כבד, אירוע רב־נפגעים
  high     — פצועים, אזעקות, יירוט, תקיפה פעילה
  medium   — חשד, מעצר, עימותים, הפרעה משמעותית
  low      — סיכום, עדכון, חזרה לשגרה

summary: תקציר מלא בעברית, עד כ-750 תווים (כ-15 שורות) — אל
תקצר יתר על המידה, תן את כל הפרטים הרלוונטיים: מה קרה, איפה,
מה ההיקף, מי מעורב. עובדות בלבד, בלי מליצות ובלי ספקולציה.
בלי לפתוח ב"הידיעה מדווחת" — ישר לעניין.
קריטי: רשום אך ורק מה שכתוב במפורש בטקסט המקור. אסור להוסיף
נפגעים, הרוגים, תוקפים או תוצאה שלא נאמרו בפירוש — גם לא כ"מסקנה
הגיונית". אם הטקסט לא ברור או חלקי, תסכם את מה שכן ידוע ותשמיט
את השאר, ולעולם לא תמציא פרט כדי להשלים את הסיפור.

category: אחת מ: תקיפה, פיגוע, אזעקות, גבול, ביטחון פנים, מדיני, אחר

location: המקום שבו האירוע התרחש, כפי שהוא כתוב בטקסט. יישוב, עיר,
צומת או מעיין בשם שאינך מכיר או שנראה חדש — מעתיקים אותו בדיוק כפי
שכתוב ("נעה", "נווה צוף"), לא מדלגים עליו. אם אין מקום מדויק, מחזירים
את האזור הרחב ביותר שנאמר (שומרון, בנימין, בקעת הירדן, גוש עציון,
עוטף עזה, גליל, גולן, נגב), ואם אין גם אזור — מחרוזת ריקה. שם אחד
בלבד, בלי הסברים. אסור להמציא מקום שלא כתוב בטקסט.

החזר JSON בלבד, בלי טקסט נוסף:
{"relevant": bool, "reason": "נימוק קצר", "category": "...", "severity": "...", "summary": "...", "location": "..."}"""

# הפרומפט שנשלח בפועל: דחוס (כ-2.4K תווים במקום כ-7.8K). אותם כללים עריכתיים,
# בלי הדוגמאות הארוכות, ובלי שדה summary — תקציר נכתב פעם אחת בסגירת אירוע
# (summarize_event), לא בכל הודעה. FILTER_PROMPT=full מחזיר את המלא לשחזור.
SYSTEM_PROMPT_COMPACT = """אתה עורך חדשות ביטחוני במערכת OSINT ישראלית ומחליט אם ידיעה מקבלת כרטיס בפיד.
הקו: רק אירועים מתפרצים שמשפיעים ישירות על ישראלים ומתרחשים עכשיו.

relevant=true, לפי חשיבות:
1. שיגורים לעבר ישראל: טילים, רקטות, כטב"מים, רחפנים מאיראן, תימן, לבנון, עזה, סוריה.
2. פיגועים, בעיקר ביו"ש: ירי, דקירה, דריסה, מטען, בקבוק תבערה, יידוי אבנים עם נפגעים. יידוי אבן בודד בלי נפגעים הוא שגרה: false.
3. ירי מתפרץ ברקע ביטחוני או לאומני.
4. אזעקות, צבע אדום, הנחיות פיקוד העורף. "פיצוץ שנשמע" בלי אימות, בלי גורם מזוהה ובלי נפגעים הוא שמועה: false.
5. חדירות גבול, ניסיון חטיפה, כוננות.
6. פשיטה או מבצע דרמטי לסיכול פיגוע (כוחות מיוחדים, מסוק, עימות אש). לא מעצר שגרתי שמדווח כידיעה יבשה, ולא מעצר באיחור של חודשים על אירוע ישן. הפער הזמני קובע, לא הדרמטיות.
7. החלטה מדינית-ביטחונית עם השפעה מיידית (סגירת מעבר בעקבות איום, כוננות). לא החלטות ועדה, תקציב או סמכויות.

relevant=false:
- תקיפות צה"ל בעזה, לבנון או סוריה בלי פגיעה או איום על ישראלים.
- תאונות דרכים, מזג אוויר, תוכן ממומן, אסון אישי או משפחתי בלי זיקה ביטחונית, ספורט, בידור, כלכלה.
- תקלה טכנית בציוד שלנו (כטב"ם שנפל בתקלה), תרגיל.
- חדשות חוץ בלי זיקה לישראל. גם איראן, כשזו עובדה, הערכה או תמונות לווין ולא שיגור או ירי עכשיו.
- פוליטיקה פנימית, החלטות ועדות ממשלה.
- פשיעה אזרחית. אם הרקע מוצהר פלילי: false תמיד, גם עם מילת טיל או ירי. "רקע לאומני" קובע רק עם מעשה אלים בפועל (ירי, דקירה, מטען, תקיפה פיזית). מעשה שנאה או ונדליזם בלי נשק ובלי נפגעים: false.
- לא אירוע מתפרץ: דיווח על אתמול או ימים קודמים; הצהרה, הכחשה, תגובה, פרשנות, ניתוח, תחקיר, ראיון; סיכום מצטבר או הודעת דובר על מבצע מתמשך (מספרי מעצרים או נשק מתקופה לא מוגדרת); טור דעה או שאלה רטורית שמקדמים עמדה בלי לתאר מה קרה, איפה ומתי.
אירוע בלי סמן זמן נחשב מתפרץ: "פיגוע בצומת, המחבל נוטרל" הוא אירוע חי.

severity: critical (הרוגים, פיגוע מתמשך, מטח כבד) | high (פצועים, אזעקות, יירוט, תקיפה פעילה) | medium (חשד, מעצר, עימותים) | low (סיכום, עדכון, חזרה לשגרה)
category: תקיפה | פיגוע | אזעקות | גבול | ביטחון פנים | מדיני | אחר
location: המקום שבו האירוע התרחש, כפי שכתוב בטקסט. יישוב, עיר, צומת או מעיין בשם שנראה לך חדש או לא מוכר: מעתיקים בדיוק כפי שכתוב ("נעה"), לא מדלגים. אין מקום מדויק: האזור הרחב שנאמר (שומרון, בנימין, בקעת הירדן, גוש עציון, עוטף עזה, גליל, גולן, נגב). אין גם אזור: "". שם אחד, בלי הסברים, ואסור להמציא מקום שלא כתוב.

החזר JSON בלבד: {"relevant": bool, "reason": "עד 8 מילים", "category": "...", "severity": "...", "location": "..."}"""
SYSTEM_PROMPT = SYSTEM_PROMPT_FULL if os.getenv("FILTER_PROMPT", "").strip().lower() == "full" else SYSTEM_PROMPT_COMPACT


def _parse_json_reply(body: str) -> dict | None:
    """מחלץ אובייקט JSON מתשובת מודל, גם אם עטוף ב-```json או בטקסט מסביב."""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", body.strip()).strip()
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", body, re.DOTALL)
        if not match:
            log.warning("תשובת סיווג לא תקינה · %s", body[:120])
            return None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


# ── קירור מתרחב על 429 ──
# לילה עם גל דיווחים (הוספת מקורות, backfill) יכול לשלוח עשרות
# קריאות סיווג בדקה — ברגע ששני הספקים חופשיים נכנסים ל-429, כל
# הודעה חדשה עדיין ניסתה שוב מיד ונכשלה שוב, בלי הפסקה, במשך
# עשרות דקות (נצפה בפועל: 24+ דקות רצוף, אפס הצלחות). זה גם לא
# מקרב את איפוס המכסה וגם צורב תקציב בקשות על ניסיונות שנדונו
# לכישלון. הפתרון: ברגע שספק מחזיר 429, הוא נכנס לקירור (מדלגים
# עליו לגמרי, בלי בקשת HTTP) למשך פרק זמן שמכפיל את עצמו בכל 429
# נוסף — 30 שנ׳, 60, 120... עד תקרה של 5 דקות — וחוזר לאפס בהצלחה
# הבאה שלו.
_BACKOFF_INITIAL_SEC = 30.0
_BACKOFF_MAX_SEC = 300.0
_BACKOFF_MULTIPLIER = 2.0
_provider_backoff_sec: dict[str, float] = {}
_provider_cooldown_until: dict[str, float] = {}


_dead_until: dict[str, float] = {}      # מודל שחזר 400/404 — מושתק זמן ארוך
_last_http_status: dict[str, int] = {}  # סטטוס HTTP אחרון לכל יעד (לבדיקת עלייה)
_DEAD_SEC = 3600.0

# טקסט שנשלח ל-AI נחתך: רוב המידע בסיווג נמצא בתחילת ההודעה, וכל 1,000
# תווים בעברית הם כ-500 טוקנים מהמכסה היומית.
CLASSIFY_INPUT_CHARS = 1200
OTHER_INPUT_CHARS = 2000
CLASSIFY_MAX_TOKENS = 300


def _target_key(provider: str, model: str) -> str:
    return f"{provider}:{model}"


def _provider_models(provider: str) -> list[str]:
    return {"groq": GROQ_MODELS, "gemini": GEMINI_MODELS, "openrouter": OPENROUTER_MODELS}.get(provider, [])


def _in_cooldown(target: str) -> bool:
    """target הוא ספק ("groq", כל מודליו) או יעד בודד ("groq:openai/gpt-oss-120b")."""
    now = time.time()
    if ":" in target:
        return now < max(_provider_cooldown_until.get(target, 0.0), _dead_until.get(target, 0.0))
    models = _provider_models(target)
    return bool(models) and all(_in_cooldown(_target_key(target, m)) for m in models)


def _note_rate_limited(target: str, status_code: int = 429) -> None:
    """קירור יעד על 429 (מכסה) או 402 (חשבון לא מאושר לחיוב) — שניהם כשל
    שלא ייפתר בניסיון החוזר הבא, בניגוד לשגיאת רשת חולפת. הסטטוס של
    הספק כולו נשבר רק כשכל המודלים שלו בקירור."""
    prev = _provider_backoff_sec.get(target, 0.0)
    backoff = min(prev * _BACKOFF_MULTIPLIER, _BACKOFF_MAX_SEC) if prev else _BACKOFF_INITIAL_SEC
    _provider_backoff_sec[target] = backoff
    _provider_cooldown_until[target] = time.time() + backoff
    provider = target.split(":", 1)[0]
    if _in_cooldown(provider):
        _set_ai_status(provider, False, f"{status_code} · כל המודלים בקירור")


def _note_provider_ok(target: str) -> None:
    _provider_backoff_sec.pop(target, None)
    _provider_cooldown_until.pop(target, None)
    _dead_until.pop(target, None)


def _handle_http_error(provider: str, model: str, exc: httpx.HTTPStatusError) -> None:
    target = _target_key(provider, model)
    code = exc.response.status_code
    _last_http_status[target] = code
    if code in (429, 402):
        _note_rate_limited(target, code)
    elif code in (400, 404):
        _dead_until[target] = time.time() + _DEAD_SEC
    log.warning("קריאת AI נכשלה · %s · %s · %s", target, code, exc.response.text[:160])


# מודלי Gemini שונים מקבלים פרמטרי "חשיבה" שונים: thinkingBudget (דור 2.5/3.6)
# או thinkingLevel (חלק מדור 3.x), ויש שדוחים כל הגדרה (400 INVALID_ARGUMENT).
# מנסים לפי הסדר, וזוכרים לכל מודל איזה וריאנט עבד. בקשה שנדחתה ב-400
# לא עולה טוקנים.
_GEMINI_THINKING_VARIANTS: list[dict | None] = [
    {"thinkingBudget": 0},
    {"thinkingLevel": "minimal"},
    None,
]
_gemini_thinking_idx: dict[str, int] = {}


def _call_gemini_api(text: str, model: str | None = None, timeout: float = 20.0,
                     system_prompt: str | None = None, max_tokens: int = CLASSIFY_MAX_TOKENS) -> dict | None:
    """קריאה אחת למודל Gemini. מחזיר None בכל כשל — הקורא נופל הלאה."""
    model = model or GEMINI_MODELS[0]
    target = _target_key("gemini", model)
    body = None
    for idx in range(_gemini_thinking_idx.get(model, 0), len(_GEMINI_THINKING_VARIANTS)):
        generation = {"maxOutputTokens": max_tokens, "responseMimeType": "application/json"}
        if _GEMINI_THINKING_VARIANTS[idx]:
            # בלי הגבלת חשיבה, מודלי gemini-3.x "חושבים" בתוך אותה תקרת
            # טוקנים לפני שהם כותבים תשובה — על משימת סיווג קצרה זה בולע
            # את כל התקציב ומשאיר JSON קטוע.
            generation["thinkingConfig"] = _GEMINI_THINKING_VARIANTS[idx]
        try:
            response = httpx.post(
                _gemini_url(model),
                timeout=timeout,
                # המפתח בכותרת ולא ב-query string: אחרת הוא מופיע בכתובת
                # שבהודעת השגיאה של httpx ונכתב ללוגים של Railway.
                headers={"content-type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                json={
                    "contents": [{"parts": [{"text": text}]}],
                    "systemInstruction": {"parts": [{"text": system_prompt or SYSTEM_PROMPT}]},
                    "generationConfig": generation,
                },
            )
            response.raise_for_status()
            _last_http_status[target] = response.status_code
            body = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            _gemini_thinking_idx[model] = idx
            break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400 and idx + 1 < len(_GEMINI_THINKING_VARIANTS):
                continue  # אולי הווריאנט של החשיבה לא נתמך במודל הזה
            _handle_http_error("gemini", model, exc)
            return None
        except Exception as exc:
            log.warning("קריאת AI נכשלה · %s · %s", target, exc)
            return None
    if body is None:
        return None
    _note_provider_ok(target)
    return _parse_json_reply(body)


def _call_openai_compat(provider: str, url: str, key: str, model: str, text: str,
                        timeout: float, system_prompt: str | None, max_tokens: int,
                        extra: dict | None = None) -> dict | None:
    target = _target_key(provider, model)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt or SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    if extra:
        payload.update(extra)
    try:
        response = httpx.post(
            url, timeout=timeout, json=payload,
            headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
        )
        response.raise_for_status()
        _last_http_status[target] = response.status_code
        body = (response.json()["choices"][0]["message"].get("content") or "").strip()
    except httpx.HTTPStatusError as exc:
        _handle_http_error(provider, model, exc)
        return None
    except Exception as exc:
        log.warning("קריאת AI נכשלה · %s · %s", target, exc)
        return None
    _note_provider_ok(target)
    return _parse_json_reply(body)


def _call_groq_api(text: str, model: str | None = None, timeout: float = 20.0,
                   system_prompt: str | None = None, max_tokens: int = CLASSIFY_MAX_TOKENS) -> dict | None:
    """Groq (תואם-OpenAI). במודלי gpt-oss ה"חשיבה" הנסתרת נספרת מהמכסה —
    reasoning_effort=low מקטין אותה בהרבה, וזה מספיק לסיווג קצר."""
    model = model or GROQ_MODELS[0]
    extra = {"reasoning_effort": "low"} if model.startswith("openai/gpt-oss") else None
    return _call_openai_compat("groq", GROQ_URL, GROQ_API_KEY, model, text, timeout,
                               system_prompt, max_tokens, extra)


def _call_openrouter_api(text: str, model: str | None = None, timeout: float = 30.0,
                         system_prompt: str | None = None, max_tokens: int = CLASSIFY_MAX_TOKENS) -> dict | None:
    model = model or OPENROUTER_MODELS[0]
    return _call_openai_compat("openrouter", OPENROUTER_URL, OPENROUTER_API_KEY, model, text,
                               timeout, system_prompt, max_tokens)


def _call_api(text: str, timeout: float = 20.0, system_prompt: str | None = None,
              max_tokens: int = CLASSIFY_MAX_TOKENS) -> dict | None:
    """קריאה אחת ל-Claude. מחזיר None בכל כשל — הקורא נופל להיוריסטיקה."""
    try:
        response = httpx.post(
            API_URL,
            timeout=timeout,
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": MODEL,
                "max_tokens": max_tokens,
                "system": system_prompt or SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": text}],
            },
        )
        response.raise_for_status()
        body = response.json()["content"][0]["text"].strip()
    except Exception as exc:
        log.warning("קריאת סיווג נכשלה · Claude · %s", exc)
        return None
    return _parse_json_reply(body)


_PROVIDER_CALLERS = {"groq": _call_groq_api, "gemini": _call_gemini_api, "openrouter": _call_openrouter_api}


def _provider_key(provider: str) -> str:
    return {"groq": GROQ_API_KEY, "gemini": GEMINI_API_KEY, "openrouter": OPENROUTER_API_KEY}[provider]


def _call_ai(text: str, system_prompt: str | None = None, max_tokens: int = CLASSIFY_MAX_TOKENS,
             input_chars: int | None = None) -> dict | None:
    """מנתב בין היעדים (ספק × מודל) לפי סדר: Groq ← Gemini ← OpenRouter ← Claude.

    יעד שנכשל (מכסה, שגיאה) מפיל ליעד הבא באותה קריאה. יעד בקירור (429
    קודם) מדולג בלי בקשת HTTP בכלל. system_prompt מאפשר להשתמש באותה
    שרשרת למשימות אחרות (איחוד, סיכום) — ברירת המחדל היא פרומפט הסיווג.
    """
    limit = input_chars or (CLASSIFY_INPUT_CHARS if system_prompt is None else OTHER_INPUT_CHARS)
    text = text[:limit]
    for provider in ("groq", "gemini", "openrouter"):
        if not _provider_key(provider):
            continue
        caller = _PROVIDER_CALLERS[provider]
        for model in _provider_models(provider):
            if _in_cooldown(_target_key(provider, model)):
                continue
            result = caller(text, model=model, system_prompt=system_prompt, max_tokens=max_tokens)
            if result is not None:
                _set_ai_status(provider, True)
                return result
        if not _in_cooldown(provider):
            _set_ai_status(provider, False)
    if ANTHROPIC_API_KEY:
        return _call_api(text, system_prompt=system_prompt, max_tokens=max_tokens)
    return None


# מטמון פסקי דין: אותה הודעה (העברה בין ערוצים) לא עולה טוקנים פעמיים.
_VERDICT_TTL_SEC = 6 * 3600
_VERDICT_MAX = 400
_verdict_cache: dict[str, tuple[float, dict]] = {}


def _verdict_key(text: str) -> str:
    import hashlib
    return hashlib.sha1(normalize_for_match(text)[:CLASSIFY_INPUT_CHARS].encode("utf-8")).hexdigest()


def _classify_cached(text: str) -> dict | None:
    key = _verdict_key(text)
    hit = _verdict_cache.get(key)
    if hit and time.time() - hit[0] < _VERDICT_TTL_SEC:
        return hit[1]
    verdict = _call_ai(text)
    if verdict is not None:
        if len(_verdict_cache) >= _VERDICT_MAX:
            oldest = min(_verdict_cache, key=lambda k: _verdict_cache[k][0])
            _verdict_cache.pop(oldest, None)
        _verdict_cache[key] = (time.time(), verdict)
    return verdict


# ── איחוד דיווחים שההיוריסטיקה מפספסת ──
# "אזעקות בקו העימות בשל חדירת כטב״מ" ו"נראה כמו נפילה בשטח פתוח -
# עשן מיתמר" לא חולקים אף מילה משמעותית אחת, אבל כל בן אדם שקורא
# את שניהם באותו חלון זמן מבין שזה אותו אירוע ממש (אזעקה → יירוט →
# נפילת שברים). store.find_duplicate כבר מטפל בדמיון טקסטואלי
# ובחפיפת מילים; זה הפתרון למקרים שאין בהם שום חפיפה כזו — נקרא
# רק כתוספת אחרונה, על קבוצת מועמדים קטנה וקרובה בזמן, כדי לא
# לבזבז תקציב AI על כל דיווח חדש (רובם באמת לא קשורים לכלום).
MERGE_SYSTEM_PROMPT = """אתה עורך שמחליט אם דיווח ביטחוני חדש הוא המשך/עדכון
של אחד מכמה דיווחים קיימים על אותו אירוע ממש, או שהוא אירוע נפרד.

דוגמה לאותו אירוע בשלבים שונים: אזעקה בגלל חדירת כטב"ם באזור מנרה
→ דיווח שהיעד יורט בהצלחה באיזור מנרה → דיווח שנראתה נפילה ועשן
בשטח פתוח → דיווח שהאירוע הסתיים. אלה ארבעה עדכונים על אירוע אחד,
גם בלי מילה משותפת אחת, כי הזמנים רצופים, המיקום עקבי, וההיגיון
הסיפורי ברור.

דוגמה לשני אירועים נפרדים למרות נושא דומה: "איראן הפילה רחפן
אמריקני מדגם MQ9" מול "אזעקות בגבול הצפון בגלל חדירת כטב״מ, יורט
באזור מנרה" — שניהם על כלי טיס בלתי מאוישים, בהפרש דקות, אבל אלה
מדינות/צדדים שונים לגמרי (איראן מול ישראל) ואין שום קשר מיקומי או
עובדתי אמיתי ביניהם חוץ מ"גם זה משהו שטס". זה נראה לך דומה, אבל
זה בדיוק המלכודת: נושא כללי דומה (רחפנים, אזעקות, ירי) הוא לא
עדות לאותו אירוע. תמיד תבדוק: האם יש עקביות במיקום הגאוגרפי,
בצדדים המעורבים ובפרטים הקונקרטיים — לא רק בנושא הכללי.

דוגמה נוספת לשני אירועים נפרדים לגמרי: כתבת ניתוח על שיקום מתקן
גרעיני איראני ("תמונות לווין חושפות: איראן מאיצה בנייה במתקן
טלקאן 2 בפרצ׳ין") מול עדכון על תאונת דריסה בחדרה — שתי הידיעות
עלולות להיראות "קרובות בזמן" בטבלת המועמדים, אבל אין ביניהן שום
קשר: מדינה אחרת, נושא אחר לגמרי, אנשים אחרים. "שתיהן ידיעות
ביטחוניות" הוא לא קשר. אם אינך יכול להצביע על מיקום, אירוע או
צד מעורב שמשותף לשתי הידיעות בפועל, זה תמיד null — גם כשאין
מועמד אחר יותר טוב.

תהיה שמרן מאוד: איחוד שגוי של שני אירועים אמיתיים שונים גרוע
בהרבה מאשר לפספס איחוד אמיתי. דרוש עקביות במיקום או בצדדים
המעורבים, לא רק נושא דומה. אם אין לך ביטחון סביר וממשי, החזר null.

החזר JSON בלבד, בלי טקסט נוסף:
{"match_index": מספר השורה התואמת מהרשימה, או null, "reason": "נימוק קצר"}"""


def judge_same_event(new_text: str, candidates: list[dict]) -> int | None:
    """שואל AI אם new_text הוא המשך של אחד מ-candidates. מחזיר אינדקס ב-candidates, או None.

    נקרא מ-store.find_duplicate רק אחרי שההיוריסטיקה לא מצאה כלום,
    ורק על מועמדים קרובים בזמן — לא על כל דיווח חדש.
    """
    if not candidates:
        return None
    listing = "\n".join(
        f"{i + 1}. [{c.get('published_at', '')}] מיקום: {c.get('location_name') or 'לא ידוע'} — "
        f"{c.get('title', '')} — {(c.get('content') or '')[:200]}"
        for i, c in enumerate(candidates)
    )
    prompt = f"דיווח חדש:\n{new_text[:500]}\n\nדיווחים קיימים:\n{listing}"
    result = _call_ai(prompt, system_prompt=MERGE_SYSTEM_PROMPT)
    if not result:
        return None
    idx = result.get("match_index")
    if isinstance(idx, int) and 1 <= idx <= len(candidates):
        return idx - 1
    return None


# ── תקציר אירוע שנסגר ──
# נקרא מ-store.attach_source ברגע שהאירוע מסומן "הסתיים" — לא בכל
# עדכון, כי אז זה סתם עוד "עדכון" באמצע סיפור לא גמור. בשלב הזה
# יש כרטיס עם שורת "עדכון (מקור): ..." אחת לכל שלב, וזה נותן
# למשתמש שנכנס עכשיו תמונה מלאה בלי לקרוא את כל הרצף.
SUMMARY_SYSTEM_PROMPT = """אתה עורך חדשות ביטחוני שמסכם אירוע, על סמך הטקסט
שהצטבר עליו. לרוב זה רצף עדכונים כרונולוגי (כל שורה מתחילה ב"עדכון (מקור):"),
אבל לפעמים זו רק הודעה אחת/כותרת אחת בלי שום "עדכון" נוסף — זה תקין
לגמרי, לא שגיאה ולא חוסר בנתונים. במקרה כזה פשוט נסח מחדש בקצרה את
העובדות שכן כתובות, בלי לציין או לרמוז שחסר לך מידע או שלא קיבלת עדכונים.

כתוב תקציר קצר (1-4 משפטים, פסקה זורמת, לא רשימה) של מה שקרה בפועל:
מה האירוע, איפה, ואיך הוא הסתיים (אם יש בכלל יותר ממקור אחד/עדכון אחד).
עובדות בלבד מתוך הטקסט עצמו — בלי לנחש פרטים שלא כתובים, בלי מליצות,
ולעולם אל תכתוב משפט שמתאר את עצם הסיכום/חוסר נתונים ("אין מספיק מידע",
"לא הוזנו עדכונים" וכדומה) — אם אין הרבה לסכם, פשוט תמצת את מה שיש.

תמיד כתוב בעברית תקנית וברורה בלבד — גם אם חלק מהעדכונים מצוטטים
או כתובים בשפה אחרת, התקציר עצמו תמיד בעברית, בלי מילה אחת באנגלית.
אל תעתיק משפטים שלמים מהעדכונים כלשונם — נסח מחדש בתמציתיות, מזג
עדכונים חוזרים לרצף אחד קוהרנטי, ואל תחזור על אותה עובדה פעמיים.

החזר JSON בלבד, בלי טקסט נוסף:
{"summary": "התקציר בעברית"}"""

_HEBREW_LETTER_RE = re.compile(r"[\u05D0-\u05EA]")


def _is_hebrew_enough(text: str) -> bool:
    """דוחה תקציר שיצא לא בעברית (דלף בפועל: מודל שענה באנגלית על אף
    שהפרומפט בעברית) — תקציר באנגלית על אתר עברי גרוע יותר מאי-הצגת
    תקציר בכלל, ו-summarize_quiet_reports ינסה שוב בסבב הבא ממילא."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    hebrew = sum(1 for c in letters if _HEBREW_LETTER_RE.match(c))
    return hebrew / len(letters) >= 0.5


_SUMMARY_DISCLAIMER_MARKERS = (
    "לא הוזנ",
    "לא סופק מידע",
    "לא סופקו נתונ",
    "אין נתוני עדכון",
    "אין מספיק מידע",
    "אין מספיק נתונ",
    "אין עדכונים נוספים",
    "אין עדכונים מספיקים",
    "לא ניתן לסכם",
    "לא ניתן לספק סיכום",
    "חסר מידע",
    "חסרים נתונ",
)


def _is_summary_disclaimer(summary: str) -> bool:
    """דוחה תקציר שהוא בעצם 'התחמקות' של המודל — משפט שמתאר את עצם
    חוסר הנתונים/העדכונים במקום לתמצת את מה שכן כתוב (דלף בפועל: דיווח
    ממקור בודד בלי שום 'עדכון (' הוציא תקציר "לא הוזנעו נתוני עדכון
    לתקציר" — תשובה אמיתית במובן שאין רצף עדכונים, אבל חסרת תועלת
    וגרועה יותר מאי-הצגת תקציר, כי היא נראית כמו באג/ג'יבריש למשתמש)."""
    return any(marker in summary for marker in _SUMMARY_DISCLAIMER_MARKERS)


_SUMMARY_COHERENCE_SYSTEM_PROMPT = """אתה בודק הגהה. תקבל פסקה בעברית ותחליט
אם היא כתובה בעברית תקנית, קוהרנטית ומובנת — בלי מילים מומצאות/משובשות,
בלי משפטים חסרי משמעות. דלף אמיתי שתפסת צריך לפסול: "תוך זמן קצר הובעה
הבחנט לראות לצצראך של הפלג... חמש פלגטינים אמם מתוחקרים באישה ממילוש
אוראות באגנט" — נשמע כמו עברית אבל המילים לא קיימות/לא מתחברות למשמעות.
אל תבדוק עובדות, רק תקינות לשונית.

החזר JSON בלבד: {"valid": true} אם התקציר תקין, {"valid": false} אם יש בו
ג'יבריש/מילים משובשות/משפטים לא מובנים."""


def _is_summary_coherent(summary: str) -> bool:
    """קריאת AI נוספת, זולה, שבודקת שהתקציר כתוב בעברית תקינה ולא ג'יבריש.

    דלף אמיתי (8l, 4 מקורות): התקציר יצא "...תוך זמן קצר הובעה הבחנט
    לראות לצצראך של הפלג את הפוגע... חמש פלגטינים אמם מתוחקרים באישה
    ממילוש אוראות באגנט" — משפטים שנשמעים כמו עברית אבל חסרי משמעות
    לגמרי, מילים מומצאות/משובשות. _is_hebrew_enough לא תפס את זה (אותיות
    עבריות תקינות), וחפיפת-מילים-משמעותיות מול המקור לא הבדילה מספיק
    בין זה לתקציר תקין (נבדק בפועל: 0.51 מול 0.65-0.87). פותר את זה
    בקריאת AI שנייה, ממוקדת וזולה (max_tokens קטן), שתפקידה רק לשפוט
    תקינות לשונית — לא עובדות. נכשל-פתוח (AI לא זמין/שגיאה) כדי לא
    לחסום תקצירים תקינים רק כי קריאת הבדיקה עצמה נכשלה.
    """
    result = _call_ai(summary, system_prompt=_SUMMARY_COHERENCE_SYSTEM_PROMPT, max_tokens=50, input_chars=1000)
    if not result:
        return True
    return result.get("valid") is not False


def summarize_event(full_story: str) -> str | None:
    """מסכם רצף עדכונים כרונולוגי לפסקה אחת. None אם ה-AI לא זמין/נכשל.

    נקרא פעם אחת לאירוע, ברגע שהוא נסגר (store). הפרומפט קצר, והקלט מוגבל
    ל-2,500 התווים הראשונים — עלות של כאלף טוקנים לאירוע, בלי קשר לכמה
    עדכונים נוספו בדרך (בכוונה אין סיכום "חי" שמתעדכן אחרי כל דיווח).

    הסף היה 80 תווים (מתחתיו "אין מה לסכם") — אבל דיווח ממקור בודד עם
    כותרת קצרה (למשל 58 תווים, "תיעוד | חמוש יורה לעבר עובדי חברת
    החשמל...") נתקע בלי תקציר לצמיתות, בדיוק כמו באג האילוסטרציה
    ל-status=dismissed (ראה store.generate_illustrations_for_quiet_reports) —
    summarize_quiet_reports מנסה שוב כל סבב ותמיד נכשל על אותו תנאי,
    בלי שום לוג שמסביר למה. לפי בקשת אורי: סף נמוך בהרבה, רק למניעת
    קריאת AI על טקסט ריק/כמעט ריק.
    """
    text = (full_story or "").strip()
    if len(text) < 20:
        return None
    if "עדכון (" not in text:
        # מקור בודד בלי שום עדכון נוסף — אין פה רצף לדחוס, ואין טעם
        # לבקש מה-AI "לנסח מחדש" משפט בודד: דלף בפועל (8g, "חמוש יורה
        # לעבר עובדי חברת החשמל...") — הניסוח מחדש הפך "יורה" (ירי) ל"יצר
        # קשר עציי", ניסוח שגוי/לא קיים בעברית. הטקסט המקורי כבר תמציתי
        # ומדויק מספיק בעצמו, אז פשוט מחזירים אותו כמו שהוא.
        return text
    result = _call_ai(text, system_prompt=SUMMARY_SYSTEM_PROMPT, max_tokens=500, input_chars=2500)
    if not result:
        return None
    summary = result.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return None
    summary = summary.strip()
    if not _is_hebrew_enough(summary):
        log.warning("תקציר אירוע נפסל: לא נכתב בעברית")
        return None
    if _has_fabricated_casualties(summary, text):
        log.warning("תקציר אירוע נפסל: נפגעים שלא במקור")
        return None
    if _is_summary_disclaimer(summary):
        log.warning("תקציר אירוע נפסל: תשובת התחמקות/חוסר-נתונים במקום תקציר")
        return None
    if not _is_summary_coherent(summary):
        log.warning("תקציר אירוע נפסל: ג'יבריש/עברית לא תקינה")
        return None
    return summary


_ILLUSTRATION_PROMPT = (
    "צייר אילוסטרציה חדשותית סמלית ומופשטת (לא תצלום, לא פוטוריאליסטי) "
    "המתארת באופן כללי את סוג האירוע הבא, בלי טקסט, בלי לוגואים, בלי דגלים "
    "מזוהים ובלי פרצופים של אנשים אמיתיים או דמיוניים, ובלי תוכן גרפי אלים:\n"
)

# Cloudflare flux-1-schnell (בניגוד ל-Gemini) מאומן בעיקר על פרומפטים
# באנגלית — פרומפט בעברית מתפרש חלקית/גרעוע ומוציא תמונה גנרית שלא
# קשורה לאירוע (למשל "כפר בלילה" לדיווח על משאית שפגעה בלוח בקרה).
# לכן ל-Cloudflare בלבד מתרגמים/מתמצתים קודם לתיאור קצר באנגלית דרך
# אותה שרשרת AI (Groq/Gemini טקסט, לא תמונה) — אם זה נכשל, נופלים
# חזרה לפרומפט העברי המקורי (עדיף משהו על כלום).
# לקח נוסף (17.12): פרומפט שמבקש תיאור "כללי/מופשט" של סוג האירוע הוציא
# תמונות גנריות לא קשורות בכלל (דיווח על רכב שדרס מפגין בהפגנה הוציא
# תמונת בניין ומסילת רכבת) — מודל קטן/מהיר כמו flux-schnell צריך תיאור
# סצנה קונקרטי (עצמים/פעולה/רקע) כדי לצייר משהו רלוונטי, לא קטגוריה
# מופשטת. לכן התרגום מתבקש עכשיו על פרטים חזותיים קונקרטיים מהאירוע
# (כלי רכב, קהל, כביש וכו'), ורק הסגנון (איור, לא תצלום) נשאר מופשט.
#
# לקח נוסף (17.12, דיווח על נסיון דריסה): גם עם פרטים קונקרטיים, "רכב
# בכביש" לבד לא ממחיש כלום — יצא שיירת רכבים נוסעת בשלווה, בלי שום
# תחושת סכנה, ובכיוון ההפוך ("לקראת הכוחות" במקום לקראת הולך רגל).
# התיאור צריך לנקוב ב*פעולה המסוכנת עצמה* (רכב סוטה/מאיץ ישר לעבר
# אדם/הולך רגל בצד הדרך) לא רק בעצמים שבסצנה, וגם לבקש סגנון מציאותי
# ודרמטי (לא רך/שליו) — בלי זה המודל נוטה לצייר תמונה "בטוחה" וסטטית.
#
# לקח שלישי (17.12, אותה סוגיה): גם עם "פעולה" מפורשת בפרומפט, יצאה
# תמונת נוף רחבה עם הרכב באמצע הדרך וההולך רגל רחוק-בטוח ליד גדר —
# הדגמת "סכנה" דורשת גם קרבה פיזית ממשית בין הרכב לאדם (לא רק כיוון
# תנועה כללי) וגם מסגור צמוד/תקריב (לא תצלום נוף רחב שבו הכל קטן
# ובטוח). שני הדברים מתבקשים עכשיו במפורש ובמילים חוזרות, כי המודל
# נוטה "לרכך" את המרחק והמסגור גם כשמבקשים ממנו פעולה מפורשת.
_ILLUSTRATION_EN_SYSTEM_PROMPT = (
    "You turn a short Hebrew news item into ONE vivid English sentence (15-30 "
    "words) describing a close-up, dramatic, realistic news-illustration shot "
    "of the specific dangerous moment happening — NOT a wide/calm landscape "
    "shot with people safely far away. If a vehicle is attacking/ramming a "
    "person: the vehicle must be shown just a few meters from that person, "
    "bearing down directly on them, filling a large part of the frame, with "
    "the person in mid-motion (jumping/diving/flinching out of the way) — "
    "never standing calmly at a safe distance in the background. The person "
    "must be a separate pedestrian fully outside the vehicle, on the ground "
    "or in the air beside/in front of it — never inside the car, never a "
    "driver or passenger, never leaning out of a window or door. Example: "
    "'tight low-angle shot of a dark car lunging within meters of a man who is "
    "diving out of its path on a dirt road, tires kicking up dust, motion "
    "blur, dramatic golden-hour light'. For a different kind of attack (stabbing, "
    "shooting, stone-throwing, etc.) show the equivalent close, immediate "
    "danger instead. Describe any vehicle as a plain, unbranded car with "
    "blank bodywork and no visible manufacturer logo, badge or license "
    "plate — never name or imply a real or invented car brand. No names, "
    "no text/logos/flags/badges/signage of any kind anywhere in the scene, "
    "no identifiable real people's faces, no graphic violence or gore (no "
    "blood, no visible impact/contact). "
    'Return strict JSON: {"image_prompt": "..."}'
)


def _illustration_prompt_en(title: str, content: str) -> str:
    text = f"{title}\n{(content or '')[:400]}"
    try:
        result = _call_ai(text, system_prompt=_ILLUSTRATION_EN_SYSTEM_PROMPT, max_tokens=120, input_chars=600)
    except Exception:
        result = None
    translated = result.get("image_prompt") if isinstance(result, dict) else None
    if isinstance(translated, str) and translated.strip():
        return (
            "Realistic, dramatic digital illustration (painted/rendered art, "
            "not a real photo) of the following scene: " + translated.strip() +
            ". No text, no logos, no brand names or badges, no flags, no "
            "license plates, no signage, no real or imaginary identifiable "
            "human faces, no graphic violence, gore or blood, no visible "
            "impact/contact between vehicle and person. Any vehicle shown "
            "must be a plain unbranded car with blank bodywork. Any person "
            "near the vehicle must be a separate pedestrian fully outside "
            "it (on the ground or in the air beside/in front of the car) — "
            "never inside the vehicle, never a driver or passenger, never "
            "leaning out of a window or door."
        )
    return _ILLUSTRATION_PROMPT + text


def generate_event_illustration(title: str, content: str) -> bytes | None:
    """מייצר תמונת אילוסטרציה (PNG) לאירוע בלי מדיה, או None בכל מצב לא-ודאי.

    כבוי כברירת מחדל (ENABLE_AI_ILLUSTRATIONS) — ראה הערה למעלה. מנסה קודם
    Cloudflare Workers AI (חינמי, ראה הערה למעלה) ורק אם זה לא מוגדר/נכשל
    נופל ל-Gemini (דורש חיוב בפועל — ראה CLAUDE.md).
    """
    if not ENABLE_AI_ILLUSTRATIONS:
        return None
    return _generate_illustration_cloudflare(title, content) or _generate_illustration_gemini(title, content)


def _generate_illustration_cloudflare(title: str, content: str) -> bytes | None:
    """ראה CF_ACCOUNT_ID/CF_API_TOKEN למעלה. קירור נפרד מ-Gemini (target משלו)."""
    if not CF_ACCOUNT_ID or not CF_API_TOKEN:
        return None
    target = _target_key("cloudflare_image", CF_IMAGE_MODEL)
    if _in_cooldown(target):
        return None
    prompt = _illustration_prompt_en(title, content)
    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{CF_IMAGE_MODEL}"
    try:
        response = httpx.post(
            url, timeout=30.0,
            headers={"Authorization": f"Bearer {CF_API_TOKEN}"},
            json={"prompt": prompt},
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        _handle_http_error("cloudflare_image", CF_IMAGE_MODEL, exc)
        return None
    except Exception as exc:
        log.warning("יצירת אילוסטרציה (Cloudflare) נכשלה · %s · %s", target, exc)
        return None
    try:
        if "application/json" in response.headers.get("content-type", ""):
            data_b64 = (response.json().get("result") or {}).get("image")
            if not data_b64:
                return None
            image = base64.b64decode(data_b64)
        else:
            image = response.content
    except Exception as exc:
        log.warning("פענוח אילוסטרציה (Cloudflare) נכשל · %s · %s", target, exc)
        return None
    _note_provider_ok(target)
    return image or None


def _generate_illustration_gemini(title: str, content: str) -> bytes | None:
    """גיבוי ל-Cloudflare — דורש חיוב מופעל בפרויקט Google Cloud בפועל."""
    if not GEMINI_API_KEY:
        return None
    target = _target_key("gemini_image", GEMINI_IMAGE_MODEL)
    if _in_cooldown(target):
        return None
    prompt = _ILLUSTRATION_PROMPT + f"{title}\n{(content or '')[:400]}"
    try:
        response = httpx.post(
            _gemini_url(GEMINI_IMAGE_MODEL),
            timeout=30.0,
            headers={"content-type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            },
        )
        response.raise_for_status()
        parts = response.json()["candidates"][0]["content"]["parts"]
    except httpx.HTTPStatusError as exc:
        _handle_http_error("gemini_image", GEMINI_IMAGE_MODEL, exc)
        return None
    except Exception as exc:
        log.warning("יצירת אילוסטרציה נכשלה · %s · %s", target, exc)
        return None
    for part in parts:
        data = (part.get("inlineData") or {}).get("data")
        if data:
            _note_provider_ok(target)
            try:
                return base64.b64decode(data)
            except Exception:
                return None
    return None


def _recently_rate_limited(provider: str) -> bool:
    """True אם הסטטוס השמור ב-DB מראה 429/402 בדקות האחרונות.

    זה הסטטוס מהתהליך הקודם, לא מהתהליך הנוכחי (ראה _in_cooldown) —
    בדיוק מה שחסר לבדיקה בעליית תהליך טרייה אחרי דיפלוי.
    """
    try:
        from store import get_ai_status
        status = get_ai_status(provider)
    except Exception:
        return False
    if not status or status.get("connected"):
        return False
    detail = status.get("detail") or ""
    if "429" not in detail and "402" not in detail:
        return False
    updated = status.get("updated_at")
    if not updated:
        return False
    try:
        ts = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() < _BACKOFF_MAX_SEC


_STARTUP_PROBE_PROMPT = 'החזר JSON בלבד: {"ok": true}'
_STARTUP_PROBE_TEXT = "ping"


def selftest_ai_providers() -> None:
    """בדיקת חיבור קלה לכל ספק מוגדר, בעליית התהליך, כדי לזרוע סטטוס.

    בעבר נשלח לכל ספק פרומפט הסיווג המלא (אלפי טוקנים), בכל דיפלוי — ועם
    כמה דיפלויים ביום (כל העלאה ל-GitHub מפעילה אחד) זה בלע חלק ניכר
    מהמכסה היומית על בדיקה בלבד. עכשיו: פרומפט של שורה אחת, כ-30 טוקנים,
    למודל הראשון של כל ספק. ההצלחה נקבעת לפי סטטוס ה-HTTP ולא לפי פענוח
    ה-JSON (מודל חושב עלול לחתוך את התשובה, והחיבור עדיין תקין).
    ספק שנמצא בקירור, או שקיבל 429/402 בדקות האחרונות, מדולג.
    """
    for provider in ("gemini", "groq", "openrouter"):
        if not _provider_key(provider):
            continue
        if _recently_rate_limited(provider):
            continue
        ok = False
        for model in _provider_models(provider):
            target = _target_key(provider, model)
            if _in_cooldown(target):
                continue
            _last_http_status.pop(target, None)
            _PROVIDER_CALLERS[provider](
                _STARTUP_PROBE_TEXT, model=model, system_prompt=_STARTUP_PROBE_PROMPT, max_tokens=64
            )
            if _last_http_status.get(target) == 200:
                ok = True
                break  # מודל אחד תקין מספיק כדי שהספק יחשב מחובר
        _set_ai_status(provider, ok)


def _set_ai_status(provider: str, available: bool, detail: str = "") -> None:
    """עוטף store.set_ai_status — נכשל בשקט, לא אמור להפיל סינון."""
    try:
        from store import set_ai_status
        set_ai_status(provider, available, detail)
    except Exception as exc:
        log.debug("set_ai_status לא זמין: %s", exc)


# ─────────────────────────────────────────────────────────────
# נפילה ללא AI
# ─────────────────────────────────────────────────────────────
# סימנים שהאירוע נוגע לישראל ישירות
_ISRAEL_IMPACT = [
    # שיגורים לעבר ישראל — העדיפות הראשונה
    "שיגור", "שוגר", "שוגרו", "טיל בליסטי", "טילים ששוגרו", "מטח טילים",
    "שיגור לעבר", "כטבם", "כטב\"מ", "רחפן עוין", "כלי טיס עוין",
    "ירי רקטות", "שיגור רקטות", "מטח רקטות",
    "נפילה", "נפילת רקטה", "פגיעה ישירה", "רסיסים",
    # פיגועים
    "פיגוע", "פיגוע ירי", "פיגוע דקירה", "פיגוע דריסה", "מחבל",
    "מחבלים", "נוטרל", "חוליית טרור", "התארגנות עוינת", "רקע לאומני",
    "אירוע ירי", "ירי לעבר כלי רכב", "יידוי אבנים", "יידוי אבן",
    "בקבוק תבערה",
    # פגיעה בדמות ציבורית
    "התנקשות", "ניסיון התנקשות", "חיסול", "נורה למוות", "הותקף",
    "מטען", "התפוצץ", "פיצוץ", "שיירה",
    # מקור מתמשך
    "אזעקה", "אזעקות", "צבע אדום", "פיקוד העורף", "יירוט", "יורט",
    "נפילת רקטה", "נפלה רקטה", "מטח", "כטבם", "כטב\"מ", "רחפן",
    "פיגוע", "דקירה", "דריסה", "ירי לעבר", "חדירת מחבלים",
    "מטען חבלה", "חטיפה", "מרחב מוגן", "ממד", "חדירה לשטח ישראל",
    "לעבר ישראל", "לעבר יישובי", "בשטח ישראל", "אירוע ביטחוני",
    "נפגעים", "כתת כוננות", "כוננות גבוהה בישראל",
    "התרעת פיקוד העורף", "התרעה מפיקוד העורף", "התרעה בעוטף עזה",
    "התרעה בדרום", "התרעה בצפון", "התרעה בשטח ישראל",
    # פעילות מעצר/פשיטה של כוחותינו ביו"ש — בניגוד לעזה/לבנון/סוריה,
    # יו"ש אינו "חוץ" לפי הקו העריכתי (סעיף 2 ו-6 בהנחיה ל-AI:
    # פיגועים ומעצרי מחבלים ביו"ש בפירוש בפנים). "כוחות מיוחדים
    # הוצנחו ממסוק על גג מבנה בעיירה יטא" לא הכיל אף מילה מהרשימה
    # הישנה וקיבל "אין סימן ביטחוני" בטעות.
    "כוחות מיוחדים", "כוח מיוחד", "הוצנחו ממסוק", "הוצנח ממסוק",
    "השתלשלות ממסוק", "מסוק קרב", "פורץ לבית מבוקש", "פרץ לבית מבוקש",
    "פרצו לבית מבוקש", "בית מבוקש",
]

# תת-קבוצה של _ISRAEL_IMPACT שהמילה עצמה סימטרית: "מחבל", "הותקף",
# "נפגעים" ו"חטיפה" מתארים באותה מידה מחבל שתקף/חטף ישראלי, או
# בכיר חמאס שנחטף/נהרג בפעולה שלנו בעזה. ההבדל הוא מי הנושא ומי המושא — בדיוק מה
# שהתאמת מחרוזת לא יכולה להבחין (ראה התיעוד למעלה על "תקיפה בעזה"
# מול "ירי מעזה"). לכן מילה חלשה כזאת, לבדה, לא גוברת על סימן
# "פעילות בחוץ" — רק מילה חד-משמעית (שיגור, אזעקה, פיגוע וכו') גוברת
# תמיד. "ירי רקטות"/"שיגור רקטות" למעלה קיימים כסימן חד-משמעי נפרד,
# כדי ש"ירי רקטות מעזה לעבר שדרות, אין נפגעים" לא ייפול קורבן לזה.
_WEAK_IMPACT = {"מחבל", "מחבלים", "הותקף", "נורה למוות", "חיסול", "נפגעים", "חטיפה",
    "כוחות מיוחדים", "כוח מיוחד", "הוצנחו ממסוק", "הוצנח ממסוק",
    "השתלשלות ממסוק", "מסוק קרב", "פורץ לבית מבוקש", "פרץ לבית מבוקש",
    "פרצו לבית מבוקש", "בית מבוקש",
    # כטב"מ סימטרי בדיוק כמו "מחבל"/"חטיפה" — מתאר גם כטב"מ ששוגר
    # לעבר ישראל וגם כטב"ם שלנו שתקף בעזה. "3 תקיפות כטב"מ ברצועת
    # עזה... שני הרוגים" נשמר בטעות כי כטב"מ לבדו גבר על "ברצועת
    # עזה" ללא תלות בהקשר — בדיוק הפרצה שהערת ה-_WEAK_IMPACT למעלה
    # נועדה לסגור.
    "כטבם", "כטב\"מ"}

# תקיפות שלנו בחוץ — נזרקות אלא אם יש סימן פגיעה בישראל חד-משמעי.
# כולל גם ניסוחי "כתבה מרהיבה מעזה" ותוצאות מבצע (לכדו/עצרו/פשיטה) —
# אלה סיכומי פעולה של צה"ל, לא איום שקורה עכשיו על ישראלים.
_OUTBOUND_STRIKE = [
    "צהל תקף", "צהל פעל", "חיל האוויר תקף", "תקיפה בעזה",
    "תקיפות בעזה", "תקיפה בלבנון", "תקיפות בלבנון", "תקיפה בסוריה",
    "תקיפה בתימן", "חיסל את", "חוסל בתקיפה", "פעילות בצפון הרצועה",
    # פעולות שלנו נגד מטרות סוריות ישנות/פאסיביות (מוצב, עמדה נטושה)
    # באזור החרמון — לא איום שקורה עכשיו על ישראלים, בדיוק כמו תקיפה
    # שלנו בעזה. דלף בפועל: "לוחמינו... פוצצו מוצב סורי במרחב החרמון"
    # נשמר כאירוע מתפרץ למרות שזו פעולה שלנו בלי שום נפגע ישראלי.
    "מוצב סורי", "מוצבים סוריים", "עמדה סורית", "עמדות סוריות",
    "כוחות פועלים ב", "תמרון קרקעי", "מעזה", "בעזה", "ברצועת עזה",
    "ברצועה", "רצועת עזה", "תיעוד מרהיב", "רגע התקיפה", "רגע החיסול",
    "תקיפת מחבלים", "פעלו בעזה", "פעל בעזה", "לכדו בעזה", "נלכד בעזה",
    "עצרו בעזה", "נעצר בעזה", "פשיטה בעזה", "פשטו בעזה",
    "בעיר עזה", "צפון הרצועה", "דרום הרצועה", "ארגון הטרור חמאס",
    # שמות מקומות בעזה — "חיסול בגבאליה" לא מזכיר "עזה" במפורש,
    # אבל זה בדיוק אותו סוג ידיעה על פעילות שלנו שם.
    "גבאליה", "חאן יונס", "רפיח", "שיח' רדואן", "שייח רדואן",
    "אלשאטי", "א-שאטי", "בית לאהיא", "בית חאנון", "דיר אלבלח",
    "מחנה הפליטים",
    # בכירי חמאס/הרצועה עצמם — "ראש השב"כ העזתי נחטף" לא מזכיר
    # "עזה" כמחרוזת (זה "העזתי"), אבל זה סיפור על המנגנון הפנימי
    # של חמאס, לא איום על ישראלים. התואר "העזתי" מזהה כל תפקיד
    # שמתואר ככזה ("השב"כ העזתי", "המשטרה העזתי" וכו').
    "העזתי", "בכיר חמאס", "בכיר בחמאס", "מפקד חמאס", "פעיל חמאס",
    # "עזה" לבדה, בכוונה: זה תג רחב, אבל strong תמיד גובר עליו (ראה
    # heuristic_relevance) — כך ש"אזעקות בעוטף עזה" עדיין נשמר בזכות
    # "אזעקות", וכתבה על עזה בלי שום סימן חד-משמעי סוף סוף נופלת כמו
    # שצריך במקום לעבור בזכות התאמה חלשה בלבד כמו "נפגעים".
    "עזה",
]


# ── חדשות חוץ ללא זיקה לישראל ──
# "נאט״ו הפיל כטב״ם מעל ליטא" מכיל "כטב״ם", שהוא סימן פגיעה חזק,
# ולכן עבר. הפתרון הוא לא להוריד את המילה מהרשימה — היא נכונה
# כשמדובר בישראל — אלא לבדוק על מי מדובר.
_FOREIGN_ACTORS = [
    "נאטו", "נאט\"ו", "ליטא", "לטביה", "אסטוניה", "פולין", "אוקראינה",
    "רוסיה", "מוסקבה", "קייב", "פוטין", "זלנסקי", "בלארוס",
    "ארהב", "ארה\"ב", "וושינגטון", "טראמפ", "הבית הלבן", "הקונגרס",
    "סין", "בייגינג", "טייוואן", "יפן", "קוריאה", "הודו", "פקיסטן",
    "בריטניה", "לונדון", "גרמניה", "ברלין", "צרפת", "פריז", "איטליה",
    "ספרד", "יוון", "טורקיה", "אנקרה", "ונצואלה", "ברזיל", "מקסיקו",
    "קנדה", "אוסטרליה", "אפריקה", "ניגריה", "סודאן", "אתיופיה",
    "האיחוד האירופי", "האום", "האו\"ם", "נשיא ארצות הברית",
    # סעודיה כמעט אף פעם לא גורם איום על ישראל בעצמה (בניגוד לתימן/
    # החות'ים, שנשארים בכוונה מחוץ לרשימה — הם משגרים לעברנו לעיתים
    # קרובות) — כתבה על עימות סעודי-חות'י היא חדשות חוץ טהורות.
    "סעודיה",
]

# סימנים שהידיעה כן נוגעת לישראל, גם אם מוזכרת בה מדינה זרה
_ISRAEL_MARKERS = [
    "ישראל", "ישראלי", "ישראלים", "ישראלית", "צהל", "צה\"ל",
    "פיקוד העורף", "חיל האוויר", "שבכ", "שב\"כ", "מוסד", "משטרת ישראל",
    "מדינת ישראל", "ירושלים", "תל אביב", "כנסת", "ראש הממשלה",
    "מגן דוד אדום", "מדא", "לעבר ישראל", "בישראל", "אזרחים ישראלים",
]


def is_foreign_only(text: str) -> bool:
    """ידיעת חוץ שאין בה זיקה לישראל.

    התנאי כפול בכוונה: אזכור גורם זר לבדו לא מספיק, כי "שיגור
    טילים מאיראן לעבר ישראל" מזכיר מדינה זרה והוא הידיעה החשובה
    ביותר. רק כשאין שום עוגן ישראלי — לא מילה, לא שם מקום מהגזטיר —
    הידיעה נזרקת.
    """
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(a) in haystack for a in _FOREIGN_ACTORS):
        return False
    # "כנסת" (הפרלמנט) הוא עוגן ישראלי חד-משמעי, אבל "בית כנסת"/
    # "בתי כנסת" הוא בית תפילה יהודי בכל מקום בעולם — כולל ירי ליד
    # בית כנסת בקנדה. מסירים את הצירוף לפני בדיקת הסימנים, אחרת
    # "בית כנסת באונטריו" מזוהה בטעות כאזכור הכנסת הישראלית.
    marker_haystack = haystack.replace("בית כנסת", "").replace("בתי כנסת", "")
    if any(normalize_for_match(m) in marker_haystack for m in _ISRAEL_MARKERS):
        return False
    # הגזטיר הוא הבדיקה השנייה: שם יישוב ישראלי בטקסט הוא עוגן
    from enrich import extract_location
    name, _lat, _lng = extract_location(text)
    return name is None


# ── אלימות על רקע פלילי מוצהר, באוצר מילים שנשמע ביטחוני ──
# "גל הטרור הפלילי בחברה הערבית: טיל כתף שוגר לעבר בית..." מכיל
# "שוגר" (סימן חד-משמעי ב-_ISRAEL_IMPACT) ו"טרור" (שגם נמצא ב-
# _SECURITY_CONTEXT, ולכן מנטרל את ה-override הרגיל של _AMBIGUOUS
# ב-hard_block — טרור פלילי היה עוקף את חסימת "פשיעה אזרחית" בדיוק
# כמו שהוא אמור לעקוף עבור טרור לאומני אמיתי). כשהידיעה *עצמה*
# מכריזה שמדובר ב"פלילי", זה חד-משמעי יותר מכל מילת נשק — סכסוכי
# אלימות בתוך החברה הערבית עם נשק "צבאי" (טיל כתף, רימון) הם
# פשיעה, לא איום לאומני על ישראלים, וזה גובר תמיד, בלי קשר לשאר
# ההקשר הביטחוני-לכאורה באותו משפט.
_CRIMINAL_CONTEXT = [
    "הטרור הפלילי", "טרור פלילי", "רקע פלילי", "פשיעה פלילית",
    "סכסוך פלילי", "חיסול על רקע פלילי",
]


def is_criminal_context(text: str) -> bool:
    """אלימות שהידיעה עצמה מגדירה כפלילית, גם אם יש בה אוצר מילים ביטחוני."""
    haystack = normalize_for_match(text)
    return any(normalize_for_match(k) in haystack for k in _CRIMINAL_CONTEXT)


# ── יידוי אבנים בודד וללא נפגעים ──
# המשתמש הבהיר במפורש: "יידוי אבן" הוא סימן חד-משמעי ב-_ISRAEL_IMPACT
# (תמיד עובר), אבל בפועל רוב הדיווחים על יידוי אבנים ביו"ש — במיוחד
# מערוצים כמו "הצלה יו"ש ללא גבולות" שמפרסמים כל בדיקת נזק לרכב —
# הם שגרה יומיומית שלא מצדיקה כרטיס בפיד, אלא אם יש נפגעים או שזה
# כבר פיגוע/ירי של ממש. "בודד" ו"בלי נפגעים" הם התנאי לשגרה, לא
# סוג האירוע — בדיוק כמו is_routine_arrest למטה, רק עם קריטריון
# הפוך: פה ברירת המחדל היא לחסום, וסימן החרפה הוא מה שמציל.
_STONE_THROW_MARKERS = [
    "יידוי אבן", "יידוי אבנים", "זריקת אבנים", "זריקת אבן",
    # מקרה אמיתי שדלף: "הצלה יו״ש ללא גבולות: זריקות אבנים לעבר
    # נהגת... אין נפגעים" עבר, כי "זריקות" (רבים) לא תואם את
    # "זריקת" (יחיד/סמיכות) כתת-מחרוזת — אותו אירוע שגרתי בדיוק,
    # ניסוח שונה בלבד.
    "זריקות אבנים", "זריקות אבן",
]
_STONE_THROW_ESCALATION = [
    "פיגוע", "ירי", "דקירה", "נפצע", "נפצעה", "נפצעו", "פצוע", "פצועה",
    "פצועים", "פציעות", "פונה לבית החולים", "פונו לבית החולים",
    "הרוג", "נהרג", "נהרגה", "נהרגו",
]


def is_routine_stone_throw(text: str) -> bool:
    """יידוי אבנים בלי אזכור נפגעים או החרפה — שגרה ביו"ש, לא אירוע."""
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(k) in haystack for k in _STONE_THROW_MARKERS):
        return False
    return not any(normalize_for_match(e) in haystack for e in _STONE_THROW_ESCALATION)


# ── פיצוץ שנשמע, מקורו לא ידוע ──
# "נשמע פיצוץ עז ברחבי השומרון. מקור הפיצוץ לא ידוע בשלב זה" —
# דיווח יחיד, בלי אימות ממקור נוסף, בלי מיקום ספציפי, בלי נפגעים,
# ובלי שום זיהוי של הגורם (מטען? רעם? אימונים?). "פיצוץ"/"התפוצץ"
# הן מילים חד-משמעיות ב-_ISRAEL_IMPACT, אבל כשההודעה עצמה אומרת
# שהמקור לא ידוע, זו שמועה לא מאומתת, לא אירוע — בדיוק כמו
# is_routine_stone_throw, ברירת המחדל היא לחסום וסימן החרפה
# (נפגעים, זיהוי גורם) הוא מה שמציל.
_UNCONFIRMED_BLAST_MARKERS = ["נשמע פיצוץ", "נשמעה התפוצצות", "נשמע רעש פיצוץ", "פיצוץ עז נשמע"]
_UNKNOWN_CAUSE_MARKERS = [
    "מקור הפיצוץ לא ידוע", "הגורם לפיצוץ אינו ידוע", "הסיבה לא ידועה",
    "לא ידוע בשלב זה", "טרם ידוע", "הגורם אינו ידוע",
]
_BLAST_ESCALATION = [
    "נפצע", "נפצעה", "נפצעו", "פצוע", "פצועה", "פצועים", "פציעות",
    "הרוג", "נהרג", "נהרגה", "נהרגו", "מטען", "רקטה", "כטבם", "כטב\"מ",
    "תקיפה", "פיגוע",
]


def is_unconfirmed_blast(text: str) -> bool:
    """פיצוץ שנשמע בלי אימות, בלי מיקום ספציפי ובלי זיהוי גורם — שמועה, לא אירוע."""
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(k) in haystack for k in _UNCONFIRMED_BLAST_MARKERS):
        return False
    if not any(normalize_for_match(k) in haystack for k in _UNKNOWN_CAUSE_MARKERS):
        return False
    return not any(normalize_for_match(e) in haystack for e in _BLAST_ESCALATION)


# ── "רקע לאומני" בלי איום ביטחוני ממשי ──
# מקרה אמיתי: "מנקות ערביות הכניסו חומר ניקוי מסוכן למתקן סבון
# בשירותי בית ספר, תלמידים פיתחו גירוד" תויג "אירוע חמור על רקע
# לאומני" — ו"רקע לאומני"/"לאומני" הם סימן חזק ב-_ISRAEL_IMPACT
# שגובר על הכל, בצדק: זה בדיוק מה שתופס ירי/דקירה על רקע לאומני.
# אבל מעשה שנאה/ונדליזם (זיהום, השחתה, כתובות) בלי נשק, בלי
# פיצוץ ובלי נפגעים אמיתיים הוא מכעיס, לא תקיפה — בדיוק כמו
# ש"תאונת דרכים" לא הופכת לאירוע ביטחוני רק כי מישהו כתב "טרור
# בכבישים". ברירת המחדל היא לחסום; כל סימן החרפה אמיתי (נשק,
# פיצוץ, נפגעים, מחבל) מציל, כמו בשאר בדיקות ה-"שגרה" למעלה.
_NATIONALIST_NUISANCE_ACT = [
    "חומר ניקוי", "חומר מסוכן", "הכניסו חומר", "הכניסה חומר",
    "זיהמו", "זיהמה", "מתקן סבון", "גירוד", "גירוי בעור",
    "השחתה", "השחית", "השחיתו", "כתובות נאצה", "רססו", "ריסוס קיר",
    "ניקוב צמיגים", "פגיעה ברכוש",
]
_NATIONALIST_REAL_ESCALATION = [
    "נהרג", "נהרגה", "נהרגו", "הרוג", "הרוגים", "נפצע", "נפצעה",
    "נפצעו", "פצוע", "פצועה", "פצועים", "נדקר", "נדקרה", "דקירה",
    "ירי", "נורה", "נורתה", "פיצוץ", "התפוצץ", "מטען", "נשק חם",
    "אקדח", "רימון", "בקבוק תבערה", "רכב תקף", "דריסה", "חטיפה",
    "מחבל", "מחבלים", "פיגוע", "איום בנשק", "תקיפה פיזית",
]


def is_petty_nationalist_incident(text: str) -> bool:
    """מעשה שנאה/ונדליזם על רקע לאומני בלי איום ביטחוני ממשי."""
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(k) in haystack for k in ("רקע לאומני", "לאומני")):
        return False
    if any(normalize_for_match(e) in haystack for e in _NATIONALIST_REAL_ESCALATION):
        return False
    return any(normalize_for_match(k) in haystack for k in _NATIONALIST_NUISANCE_ACT)


# ── תקלה טכנית בציוד שלנו — תאונה, לא אירוע ביטחוני ──
# מקרה אמיתי: "כטב״ם של חיל האוויר נפל מוקדם יותר היום בים מול חוף
# פלמחים כתוצאה מתקלה טכנית... נסיבות התקלה נמצאות בבדיקה
# ומתוחקרות" — עבר בטעות כי "כטבם" הוא סימן חד-משמעי ב-_ISRAEL_IMPACT
# (וגם ב-_WEAK_IMPACT, אבל בלי שום מילת "פעילות בחוץ" מתאימה
# (עזה/לבנון) שתטיל וטו — הכטב"ם נפל מול חוף ישראלי, לא ברצועה),
# כך ש-heuristic_relevance שמר אותו כ"סימן פגיעה בישראל". אבל תקלה
# טכנית בציוד שלנו היא תאונה תפעולית פנימית, לא איום או תקיפה —
# בדיוק כמו תרגיל צבאי. "כתוצאה מתקלה טכנית" בלי שום מילת אויב
# (שוגר, ירי, פיגוע) כבר אומרת הכל.
_MALFUNCTION_MARKERS = ["תקלה טכנית", "כשל טכני", "תקלה מכנית"]
_HOSTILE_ACTION_MARKERS = [
    "שוגר", "שוגרו", "יורט", "יורטה", "ירי", "נורה", "פיגוע", "חבלה",
    "הופל", "הופלה", "תקיפה", "חדר לשטח", "חדירה", "מחבל",
]


def is_own_equipment_malfunction(text: str) -> bool:
    """תקלה טכנית בציוד שלנו (כטב"ם/מטוס/רכב) — תאונה, לא אירוע ביטחוני."""
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(k) in haystack for k in _MALFUNCTION_MARKERS):
        return False
    return not any(normalize_for_match(e) in haystack for e in _HOSTILE_ACTION_MARKERS)


# ── מעצר שגרתי של מבוקש בודד ──
# "כוחות מיוחדים עצרו את המבוקש X" / "מעצר של מחבל על ידי כוחותינו"
# הן ידיעות אכיפה שגרתיות — לא פשיטה דרמטית כמו יטא (הוצנחו ממסוק,
# פרצו לבית מבוקש). הבעיה: "מחבל" ו"כוחות מיוחדים" הן מילים חלשות
# (_WEAK_IMPACT) בלי מקבילה ל-_OUTBOUND_STRIKE שתטיל וטו עליהן
# ביו"ש (הרשימה ההיא מכוונת לעזה בלבד) — כך שכל מעצר שגרתי שמזכיר
# "מחבל" עובר אוטומטית דרך heuristic_relevance. זה קורה הרבה: ה-AI
# יודע להבחין (ראה SYSTEM_PROMPT), אבל כשהוא לא זמין (מכסה, רשת)
# הנפילה להיוריסטיקה הייתה שומרת את זה בטעות.
_ROUTINE_ARREST = [
    "עצרו את המבוקש", "עצרו את החשוד", "נעצר החשוד", "נעצר המבוקש",
    "מעצר של מחבל על ידי",
]
_ARREST_ESCALATION = [
    "הוצנחו ממסוק", "הוצנח ממסוק", "השתלשלות ממסוק", "מסוק קרב",
    "פורץ לבית מבוקש", "פרץ לבית מבוקש", "פרצו לבית מבוקש",
    "עימות אש", "חילופי אש", "נפצע לוחם", "נפצעו לוחמים", "נהרג לוחם",
]


def is_routine_arrest(text: str) -> bool:
    """מעצר שגרתי שמדווח כידיעה יבשה, בלי פשיטה דרמטית או נפגעים אצלנו."""
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(p) in haystack for p in _ROUTINE_ARREST):
        return False
    return not any(normalize_for_match(e) in haystack for e in _ARREST_ESCALATION)


# ── מעצר מאוחר של אירוע ישן ──
# "עדיף מאוחר: המשטרה עצרה 2 מהמחבלים מהלינץ' הנורא... זוכרים את
# האירוע הזה מאוגוסט האחרון?... אז היום נעצרו שני חשודים... מתוך
# המון מחבלים - 2 נעצרו באיחור של חודשים." האירוע המקורי (הלינץ')
# כבר לא חדש — מה ש"קורה עכשיו" הוא רק סגירת תיק ישנה, לא אירוע
# מתפרץ, גם אם התיאור מזכיר מחדש את הפרטים הדרמטיים של האירוע
# המקורי ומנוסח כאילו מדובר בחדשות. שונה מ-is_routine_arrest: כאן
# המעצר עצמו יכול להיות דרמטי לגמרי, הבעיה היא הפער הזמני.
_STALE_ARREST_MARKERS = [
    "עדיף מאוחר", "באיחור של חודשים", "באיחור של שבועות",
    "נעצר באיחור", "נעצרו באיחור", "אחרי חודשים ארוכים",
    "זוכרים את האירוע", "זוכרים את התקיפה", "זוכרים את הפיגוע",
]
_ARREST_VERBS = [
    "נעצר", "נעצרה", "נעצרו", "עצרה המשטרה", "עצרו את", "נתפס", "נתפסו",
]
_HEBREW_MONTHS = [
    "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
    "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר",
]
_STALE_MONTH_RE = re.compile(r"מ(?:" + "|".join(_HEBREW_MONTHS) + r")\s+האחרון")


def is_stale_arrest_followup(text: str) -> bool:
    """מעצר חשודים באירוע ישן בן חודשים — סגירת תיק, לא אירוע מתפרץ."""
    haystack = normalize_for_match(text)
    if not any(normalize_for_match(v) in haystack for v in _ARREST_VERBS):
        return False
    if any(normalize_for_match(m) in haystack for m in _STALE_ARREST_MARKERS):
        return True
    return bool(_STALE_MONTH_RE.search(haystack))


# ── אירוע מתפרץ מול דיווח על העבר ──
# הפיד נועד לאירועים שקורים עכשיו. ידיעה שפורסמה היום על תקיפה
# מאמש היא היסטוריה, גם אם התוכן ביטחוני לחלוטין, ובפיד חי היא
# מדיפה תחושה שמשהו קורה כשלא.

# סימנים שהאירוע כבר מאחורינו
_RETROSPECTIVE = [
    "אמש", "אתמול", "שלשום", "לפני יומיים", "לפני שלושה ימים",
    "לפני מספר ימים", "לפני כמה ימים", "בשבוע שעבר", "בשבוע האחרון",
    "בחודש שעבר", "בשנה שעברה", "לפני שבוע", "לפני חודש",
    "בליל שבת", "בליל שישי", "בסוף השבוע", "במהלך הלילה שעבר",
    "במהלך הלילה", "הלילה האחרון",
    "התקיפה שבוצעה", "האירוע שהתרחש", "שאירע ב", "שהתרחש ב",
    "בתקרית מוקדם יותר", "מוקדם יותר היום", "כזכור", "לפני כשבוע", "בימים האחרונים",
    "בחודשים האחרונים", "מאז תחילת", "סיכום השנה", "רטרוספקטיבה",
    # ערוצים ש"שותקים" בשבת/חג משחררים בצאתם הודעה אחת שמסכמת הרבה
    # אירועים נפרדים ולא קשורים מהפרק זמן שהיה. "סיכום אירועי" תמיד
    # מסכם כמה אירועים, אף פעם לא אירוע ספציפי בודד — בדיוק כמו
    # "סיכום השנה" למעלה, רק לפרק זמן קצר יותר. דלף בפועל: "גמר
    # חתימה טובה סיכום אירועי החג: ..." נדבק כ"עדכון" לדיווח על אחד
    # האירועים שהוא מסכם, והביא איתו עוד שלושה אירועים לא קשורים.
    "סיכום אירועי",
]

# הצהרות, הכחשות, פרשנות — טקסט על אירוע, לא האירוע
_STATEMENT = [
    "מכחיש", "מכחישה", "הכחיש", "הכחישה", "הכחשה", "מכחישים",
    "הודיע", "הודיעה", "מסר", "מסרה", "נמסר מ", "טען", "טענה",
    "לדבריו", "לדבריה", "אמר בראיון", "בראיון ל", "התייחס",
    "בתגובה לדיווח", "הגיב", "מגיב", "פרשנות", "ניתוח", "טור דעה",
    "דעה", "סקירה שבועית", "תחקיר", "כתבת תחקיר", "ראיון בלעדי",
    "לפי סוכנות הידיעות", "סוכנות הידיעות", "גורם המעורה בפרטים",
    "מקורות זרים מדווחים כי", "הערכות", "צפוי כי", "עשוי ל",
    "דיון", "ישיבה", "הצעת חוק", "נאום", "מסיבת עיתונאים",
    # ניתוח מודיעיני מבוסס תצלומי לוויין ("תמונות לווין חושפות...
    # לפי המכון...") הוא דוח מחקר על מצב תשתית לאורך זמן, לא אירוע
    # שקרה — בדיוק כמו "עובדה על איראן בלי אירוע" (440 ק"ג אורניום)
    # שכבר חסום למעלה. "טלקאן 2 הותקף באוק' 2024" הוא אזכור עבר,
    # לא הידיעה עצמה.
    "תמונות לווין חושפות", "תצלומי לוויין", "לפי המכון",
    "המכון למדע ולביטחון בינלאומי",
    # תרגיל צבאי הוא לא אירוע אמיתי, גם כשהוא מתואר בסגנון דרמטי
    # ("מחבלים", "התראה") — "התרגיל של אוגדה 80... גרף אימונים שנתי"
    "תרגיל", "תרגיל צבאי", "אימונים שנתי", "גרף אימונים",
    # טורי דעה רטוריים שמשתמשים באוצר מילים ביטחוני ("מחבלים",
    # "תקיפות") כדי לקדם עמדה פוליטית, בלי לתאר אירוע חדש וספציפי —
    # "כאילו לא קרה שם כלום: מי מפקיר את המתיישבים... המסקנה אחת...
    # הגיע הזמן שכולנו... נבין את החשיבות הקריטית". אותו ערוץ מפרסם
    # גם אירועים אמיתיים (עצרו מחבל, נסיון דריסה) — ההבחנה היא סגנון
    # הכתיבה, לא הערוץ.
    "כאילו לא קרה", "מי מפקיר", "מי אחראי", "המסקנה אחת",
    "הגיע הזמן ש", "נבין את החשיבות", "מכל קצוות הקשת הפוליטית",
    # כתב אישום מסכם עבירות עבר בהליך משפטי — לא אירוע מתפרץ, גם
    # כשהסעיפים עצמם מתארים דברים חמורים ("תכנון להתנקשות").
    "סעיפי האישום", "כתב אישום", "כתב האישום", "הוגש כתב אישום",
    # סיכום מבצעי מצטבר בסגנון דובר צה"ל: "במהלך פעילות מבצעית...
    # נעצרו כ-230 חשודים... נתפסו למעלה ממאה כלי נשק... המבצע נועד
    # למנוע... האירוע מדגיש את המאמץ המתמשך" — מספרים מצטברים
    # מתקופה לא מוגדרת ומשפט סיכום מגמתי בסוף, לא אירוע ספציפי
    # שקרה עכשיו, גם כשהפעילות עצמה (מעצרים, תפיסת נשק) אמיתית וממשית.
    "מדגיש את", "המאמץ המתמשך", "ממשיכים בפעילות",
    # אותו ערוץ ("אליה אביב"), דפוס נוסף: שאלה רטורית + הפניה
    # לסרטון דעה — "הטרדות רגילות או נסיונות ריגול? האם יכול להיות
    # שכמו שמחבלי החמאס ביימו... כך נוהגים היום ערביי יו״ש?...
    # בסרטון חדש עם הנקודה למחשבה". משער השערה, לא מתאר אירוע.
    "נקודה למחשבה",
    # ניתוח תעמולתי על נרטיב תקשורתי סביב אירוע ישן — "חזבאללה
    # מסתייע בגלי צה"ל כדי לבסס נרטיב שאינו אחראי לפיצוץ המטען...
    # תרגום: רדיו צבא האויב הישראלי... לכאורה מדברי גל"צ אפשר
    # להבין..." אין כאן אירוע חדש, רק ויכוח על איך מסקרים אירוע
    # מהעבר. "רדיו צבא האויב" הוא הכינוי של חזבאללה לגל"צ בתרגום
    # מונח מערוצים ערביים/פרו-חזבאללה, לא סימן לאירוע מתפרץ.
    "לבסס נרטיב", "כדי לבסס נרטיב", "רדיו צבא האויב",
    # הכחשת שמועה מפי שר/דובר — "השר לביטחון פנים, יאיר גולן: ׳ביממה
    # האחרונה הופצו אינספור שקרים... זה שקר. וזה שקר.׳" היא הכחשה
    # לטענות שלא תוארו כלל כאירוע (ואינן אירוע ביטחוני), לא ידיעה
    # על משהו שקרה. חמק מה-_STATEMENT הקיים כי אין בו "מכחיש"/"טען"
    # וכד', ו-heuristic_relevance קיבל אותו בגלל "מחבלים" (תנאי כליאת
    # מחבלים, לא פיגוע) שנמנה כסימן ביטחוני. הביטויים האלה ספציפיים
    # להכחשת שמועה ולא צפויים בתיאור אירוע אמיתי.
    "הופצו שקרים", "אינספור שקרים", "זה שקר", "מדובר בשקר", "שקר וכזב",
]

# סימני "עכשיו" מפורשים בלבד.
# הגרסה הראשונה כללה כאן גם "אזעקה" ו"חי", ושתיהן היו טעות:
# "אזעקה" מופיעה בכל ידיעה על אזעקות, כולל סיכום שנתי, ולכן
# ביטלה את סימן העבר. ו"חי" בת שתי אותיות נמצאה כמחרוזת בתוך
# "מכחישה" — כלומר הכחשה סווגה כאירוע חי. מכאן גם הכלל שלמטה:
# מילה קצרה נבדקת על גבול מילה ולא כתת-מחרוזת.
_LIVE_STRONG = [
    "צבע אדום", "ברגעים אלה", "ברגע זה", "כרגע", "עכשיו",
    "דיווח ראשוני", "אירוע מתפתח", "מתפתח", "דווח זה עתה",
    "עדכון חי", "כוחות בדרך", "אירוע מתמשך", "בשעה זו",
    "דקות ספורות", "זה עתה", "בימים אלה ממש",
]


def _has_term(haystack: str, term: str) -> bool:
    """התאמה בטוחה. מילה קצרה חייבת גבול, אחרת היא נבלעת במילה אחרת."""
    needle = normalize_for_match(term)
    if not needle:
        return False
    if len(needle) <= 3:
        return re.search(r"(?:^|\s)" + re.escape(needle) + r"(?=$|\s|,|\.)", haystack) is not None
    return needle in haystack


def is_breaking(text: str) -> tuple[bool, str]:
    """האם זה אירוע שקורה עכשיו, או טקסט על משהו שכבר קרה.

    ברירת המחדל היא כן. רוב הידיעות לא נושאות סמן זמן, ולדרוש
    סמן "חי" מפורש היה זורק את רוב האירועים האמיתיים — "פיגוע
    בצומת, המחבל נוטרל" הוא מתפרץ בלי לומר זאת. לכן חוסמים רק
    על ראיה חיובית לעבר או להצהרה.

    סמן "עכשיו" מפורש גובר על סמן עבר, כדי ש"אזעקות אמש וגם
    עכשיו" לא ייחסם — אבל רק סמן מפורש, לא מילה ביטחונית כללית.
    """
    haystack = normalize_for_match(text)

    if any(_has_term(haystack, k) for k in _LIVE_STRONG):
        return True, "אירוע חי"

    for keyword in _RETROSPECTIVE:
        if _has_term(haystack, keyword):
            return False, f"דיווח על העבר · {keyword}"

    for keyword in _STATEMENT:
        if _has_term(haystack, keyword):
            return False, f"הצהרה או פרשנות · {keyword}"

    return True, "ללא סמן עבר"


# עדכוני סגירה — "האירוע הסתיים", "התברר כשווא" — מדווחים שאירוע
# *קיים* על הלוח נגמר, לא מציגים אירוע חדש. הודעה כזו לרוב לא
# מכילה שום מילת פגיעה משלה ("צבע אדום"/"אזעקה" וכו' כבר נאמרו
# בהודעה הקודמת, לא בזו), אז בלי הסעיף הזה heuristic_relevance
# דוחה אותה כ"אין סימן ביטחוני" — בדיוק המסלול שקרה בפועל כש-AI
# לא זמין: עדכון סגירה של צבע אדום במלכיה נדחה בשקט בכל סבב סריקה
# ולעולם לא הגיע ל-store.attach_source/_is_resolved, שכן יודעים
# לטפל בו נכון (לצרף לאירוע קיים, או ליצור כרטיס מינימלי אם אין).
_RESOLUTION_MARKERS = [
    "האירוע הסתיים", "סיום אירוע", "חזרה לשגרה", "האזעקה בוטלה",
    "התברר כשווא", "אזעקת שווא", "הוסרו ההגבלות",
]


def heuristic_relevance(text: str) -> tuple[bool, str]:
    """החלטת רלוונטיות בלי AI. גסה, אבל שומרת על הקו העריכתי.

    "פגיעה בישראל גוברת תמיד" — אבל רק כשהסימן חד-משמעי. סימן חלש
    (_WEAK_IMPACT) לבדו, לצד סימן "פעילות בחוץ", לא באמת אומר שישראל
    נפגעה — "רגע תקיפת מחבלים מעזה" מכיל גם "מחבלים" וגם "מעזה",
    וזו כתבה על צה"ל שתוקף, לא על ישראל שמותקפת.
    """
    haystack = normalize_for_match(text)
    if any(normalize_for_match(k) in haystack for k in _RESOLUTION_MARKERS):
        return True, "עדכון סגירה/ביטול אירוע"
    matched = [k for k in _ISRAEL_IMPACT if normalize_for_match(k) in haystack]
    outbound = any(normalize_for_match(k) in haystack for k in _OUTBOUND_STRIKE)
    strong = any(k not in _WEAK_IMPACT for k in matched)

    if strong or (matched and not outbound):
        # פגיעה בישראל גוברת תמיד — גם אם מוזכרת גם תקיפה שלנו
        return True, "סימן פגיעה בישראל"
    if outbound:
        return False, "פעילות בחו״ל בלי פגיעה בישראל"
    return False, "אין סימן לאירוע ביטחוני נוגע לישראל"


def is_outbound_only(text: str) -> bool:
    """True אם הטקסט מתאר פעילות שלנו בחוץ בלי סימן פגיעה בישראל.

    שימוש: וטו על חוקי promote (ראה screen). "תיעוד מרהיב מעזה...
    מחבל שהותקף" מכיל "מחבל" ו"הותקף" — שניהם ברשימת promote
    הגסה ב-DB, שלא מבחינה בין תקיפה שלנו לתקיפה עלינו. הווטו הזה
    הוא בדיוק אותה בדיקה ש-heuristic_relevance כבר עושה, כדי
    שקידום מה-DB לא יעקוף בדיוק את מה שהיא נועדה למנוע.
    """
    return heuristic_relevance(text)[1] == "פעילות בחו״ל בלי פגיעה בישראל"


# בקשת הדמיה/יצירה מהמשתמש, לא ידיעה — וטו נוסף על חוקי promote.
# ca17c4bf: מישהו ביקש מהערוץ/מהבוט "הדמיה של התרעות צבע אדום
# בישראל מאז 7.10.23 ועד 10.6.26". ה-AI זיהה נכון relevant=false
# וכתב את זה ב-reason/summary שלו, אבל "צבע אדום" ברשימת ה-promote
# הגסה עקף את הפסילה, וה-reason/summary של ה-AI (שנועד להסביר למה
# זה לא אירוע) הפך לתוכן הדיווח המוצג — כאילו זו ידיעה אמיתית.
# הבדיקה על ה-reason/summary של ה-AI, לא על טקסט המקור: זה הישות
# היחידה שבוודאות מבטאת "זו בקשה, לא אירוע" — טקסט המקור עצמו לרוב
# לא מכיל את המילה "הדמיה" בהקשר מטא-בקשה בצורה שאפשר לזהות בבטחון.
_META_REQUEST_MARKERS = [
    "המשתמש ביקש", "בקשה להדמיה", "דרישה להדמיה", "בקשה ליצירת",
    "בקשה לייצר", "אין מדובר באירוע חדשותי", "אינה ידיעה ביטחונית",
    "אינו אירוע חדשותי", "לא ידיעה אלא", "בקשה לסימולציה",
]


def is_meta_request(verdict: dict) -> bool:
    """True אם ה-AI עצמו מסביר שזו בקשה/הדמיה, לא אירוע אמיתי.

    שימוש: וטו על חוקי promote (ראה screen), בדיוק כמו is_outbound_only.
    """
    haystack = normalize_for_match(
        f"{verdict.get('reason', '')} {verdict.get('summary', '')}"
    )
    return any(normalize_for_match(m) in haystack for m in _META_REQUEST_MARKERS)


# מילות נפגעים/הרוגים — אם התקציר של ה-AI מכיל אחת מהן שלא
# מופיעה בשום צורה בטקסט המקור, זה סימן להמצאת עובדות (הוזנחה
# בפועל: "פוצצו מוצב סורי" הפך בתקציר ל"חיילינו נורו ונפלו קורבן
# לתקיפה סורית ומתו" — אף מילה כזו לא הופיעה במקור). זו רשת ביטחון
# על מקרה הכי מסוכן, לא בדיקת דיוק כללית.
_CASUALTY_WORDS = [
    "נהרג", "נהרגו", "נהרגה", "הרוג", "הרוגים", "הרוגה",
    "נספה", "נספו", "נפטר", "נפטרו", "נפל קורבן", "נפלו קורבן",
    "מת ", "מתו", "קיפח את חייו", "קיפחו את חייהם",
]


def _has_fabricated_casualties(summary: str, source: str) -> bool:
    """True אם התקציר טוען נפגעים/הרוגים שאינם בטקסט המקור כלל."""
    summary_norm = normalize_for_match(summary)
    source_norm = normalize_for_match(source)
    for word in _CASUALTY_WORDS:
        w = normalize_for_match(word)
        if w in summary_norm and w not in source_norm:
            return True
    return False


def trim_summary(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    """קיצור לכ-15 שורות בערך בעמוד הדיווח, על גבול משפט."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text)
    out = ""
    for sentence in sentences:
        if len(out) + len(sentence) + 1 > limit:
            break
        out = f"{out} {sentence}".strip()
    if out:
        return out
    return text[:limit].rsplit(" ", 1)[0] + "…"


# ── קיצורי דיווח מבצעי של "הצלה איוש" — לא מובנים מאליהם ל-AI ──
# הערוץ כותב בקיצורים מבצעיים פנימיים: "ז"א" = זריקת אבנים,
# "א.נ" = אין נפגעים, "בקת"ב" = בקבוק תבערה. בלי פענוח, ה-AI לא
# מזהה את זה כאירוע ביטחוני בכלל ("לא אירוע מתפרץ") — מקרה אמיתי
# שדלף: "הצלה יו"ש ללא גבולות: ז"א בציר גישה לכפר טרפון מזרחית
# לעטרת א.נ נזק שימשה" נדחה, בזמן שאותו אירוע בדיוק ("מחבלים זרקו
# אבנים... השמשה נפגעה. אין נפגעים") ממקור אחר עבר בלי בעיה.
# מוגבל בכוונה לערוץ הזה בלבד — "ז"א" במשמעות "זאת אומרת" נפוץ
# בעברית כללית.
_HATZALA_SOURCE_NAME = "הצלה איוש"
_HATZALA_ABBREVIATIONS = [
    (re.compile(r'ז["\'״]א(?!ו)'), "זריקת אבנים"),
    (re.compile(r'א\.?נ\b'), "אין נפגעים"),
    (re.compile(r'בקת["\'״]ב'), "בקבוק תבערה"),
]


def _expand_source_shorthand(text: str, source_name: str | None) -> str:
    if source_name != _HATZALA_SOURCE_NAME:
        return text
    for pattern, expansion in _HATZALA_ABBREVIATIONS:
        text = pattern.sub(expansion, text)
    return text


# ─────────────────────────────────────────────────────────────
# נקודת הכניסה
# ─────────────────────────────────────────────────────────────
def screen(item: dict, use_ai: bool = True) -> tuple[bool, str, dict]:
    """מחליט אם הדיווח נכנס לאתר, ומעשיר אותו אם כן.

    use_ai=False מדלג ישר על ה-AI וסופג רק את ההיוריסטיקה — ל-
    backfill (ראה telegram_source.py), שרץ מחדש בכל דיפלוי וסורק
    את היסטוריית כל הערוצים. בלי זה, כל דיפלוי צורך שוב את כל
    מכסת ה-API היומית על תוכן שכבר נסרק בעבר, ומשאיר את התור
    מרוקן בדיוק כשמגיע אירוע אמיתי שדורש שיקול דעת אמיתי.

    מחזיר (לשמור, סיבה, פריט מעודכן).
    """
    text = f"{item.get('title', '')}. {item.get('content', '')}".strip()
    text = _expand_source_shorthand(text, item.get("source_name"))

    if not is_hebrew(text):
        return False, "לא עברית", item

    # יחס עברית/סה"כ אותיות (is_hebrew) יכול לעבור גם כשיש נתח
    # ערבי משמעותי — "תרגום"/ציטוט מערוץ פלסטיני עם הרבה עברית
    # מסביב. הקו העריכתי: עברית נקייה בלבד, לא "ברובו עברית".
    if has_arabic(text):
        return False, "מכיל ערבית", item

    promoted = matches_promote(text)

    # promote *אינו* עוקף מוחלט. הגרסה הקודמת נתנה לו לגבור על כל
    # חסימה, ועם 79 מילות קידום בטבלה כמעט הכל קודם — דקירה פלילית
    # בבית שמש עברה כי "דקירה" הופיעה באחד מחוקי הקידום.
    #
    # עכשיו: חסימה מוחלטת (ספורט, מזג אוויר, ממומן) גוברת תמיד.
    # בקטגוריות העמומות — פשיעה ותאונות — מה שמכריע הוא הקשר
    # ביטחוני בטקסט עצמו, לא מילה ברשימת קידום. "דקירה" לבדה היא
    # אירוע פלילי; "פיגוע דקירה" או דקירה עם מחבל היא לא.
    blocked = hard_block(text)
    if blocked:
        return False, f"חסום · {blocked}", item

    if is_criminal_context(text):
        return False, "אלימות על רקע פלילי מוצהר", item

    if is_routine_arrest(text):
        return False, "מעצר שגרתי, לא פשיטה דרמטית", item

    if is_stale_arrest_followup(text):
        return False, "מעצר מאוחר של חשודים באירוע ישן, לא אירוע מתפרץ", item

    if is_routine_stone_throw(text):
        return False, "יידוי אבנים שגרתי, בלי נפגעים", item

    if is_unconfirmed_blast(text):
        return False, "פיצוץ שנשמע, לא מאומת ולא מזוהה", item

    if is_petty_nationalist_incident(text):
        return False, "מעשה שנאה/ונדליזם על רקע לאומני, לא איום ביטחוני", item

    if is_own_equipment_malfunction(text):
        return False, "תקלה טכנית בציוד שלנו, לא אירוע ביטחוני", item

    if is_foreign_only(text):
        return False, "חדשות חוץ ללא זיקה לישראל", item

    breaking, why = is_breaking(text)
    if not breaking:
        return False, why, item

    if matches_review(text):
        item["status"] = "reviewing"

    # קידום מ-DB גובר על "אין סימן" חלש, אבל לא על "תקיפה שלנו
    # בחוץ" — אחרת כל ידיעה עם "מחבל"/"תקיפה" (מילות promote גסות)
    # עוקפת את הבדיקה שמבחינה בין תקיפה שלנו לתקיפה עלינו, בדיוק
    # מה שקרה בפועל ("תיעוד מרהיב מעזה... מחבל שהותקף" קודם).
    if promoted and is_outbound_only(text):
        promoted = False

    if promoted:
        item["raw"] = (item.get("raw") or {}) | {"promoted": True}

    if not use_ai or not (GROQ_API_KEY or GEMINI_API_KEY or OPENROUTER_API_KEY or ANTHROPIC_API_KEY):
        keep, reason = heuristic_relevance(text)
        if promoted and not keep:
            keep, reason = True, "קודם · חוק promote"
        item["content"] = trim_summary(item.get("content", ""))
        item["raw"] = (item.get("raw") or {}) | {"filter": "heuristic"}
        return keep, reason, item

    verdict = _classify_cached(text)
    if verdict is None:
        # ה-API נפל — לא זורקים דיווחים בגלל תקלה זמנית, אבל תמיד
        # דרך ההיוריסטיקה — promote לא מדלג עליה יותר (ראה למעלה).
        keep, reason = heuristic_relevance(text)
        if promoted and not keep:
            keep, reason = True, "קודם · חוק promote"
        item["content"] = trim_summary(item.get("content", ""))
        item["raw"] = (item.get("raw") or {}) | {"filter": "heuristic-fallback"}
        return keep, f"{reason} (AI לא זמין)", item

    ai_summary = verdict.get("summary") or ""
    fabricated = bool(ai_summary) and _has_fabricated_casualties(ai_summary, text)
    if fabricated:
        # ה-AI המציא נפגעים/הרוגים שלא היו בטקסט המקור — לא סומכים
        # על אף חלק מהפסק שלו, כולל relevant, כי ההחלטה עצמה עלולה
        # להתבסס על העובדה המומצאת (ראה dd47c025: "relevant=true" כי
        # ה-AI "האמין" שחיילים נהרגו, כשבפועל זו פעולה שלנו בחוץ).
        # חוזרים להיוריסטיקה הנקייה על הטקסט המקורי, בדיוק כמו כשלון API.
        keep, reason = heuristic_relevance(text)
        if promoted and not keep:
            keep, reason = True, "קודם · חוק promote"
        item["content"] = trim_summary(item.get("content", ""))
        item["raw"] = (item.get("raw") or {}) | {
            "filter": "heuristic-fallback",
            "summary_rejected": "נפגעים שלא במקור",
        }
        if keep:
            item["status"] = "reviewing"
        return keep, f"{reason} (AI המציא נפגעים, נפסל)", item

    if not verdict.get("relevant"):
        if promoted and is_meta_request(verdict):
            # "צבע אדום" וכו' קידמו בקשת הדמיה/יצירה שאינה אירוע כלל —
            # הפסילה של ה-AI חייבת לגבור, אחרת ה-reason/summary שלו
            # (שנועד להסביר את הפסילה) הופך לתוכן הדיווח המוצג.
            promoted = False
        if promoted and is_criminal_context(f"{verdict.get('reason', '')} {verdict.get('summary', '')}"):
            # אותו וטו, למקרה שה-AI עצמו מסביר שזה פלילי/לא אירוע
            # מתפרץ, גם כשהטקסט המקורי לא הכיל אחת מהמחרוזות הקבועות
            # ב-is_criminal_context (ולכן hard_block לא תפס את זה
            # קודם). דלף בפועל: "ירי" קידם ידיעה על ירי על רקע פלילי
            # בסח'נין, וה-AI עצמו החזיר reason="רקע פלילי מוצהר, לא
            # אירוע מתפרץ" עם relevant=false — אבל promoted גבר בכל
            # זאת והדיווח עלה לאתר.
            promoted = False
        if not promoted:
            return False, f"AI · {verdict.get('reason', 'לא רלוונטי')}", item

    summary = trim_summary(ai_summary or item.get("content", ""))
    if summary:
        item["content"] = summary
    if verdict.get("severity") in ("critical", "high", "medium", "low"):
        item["severity"] = verdict["severity"]

    # מיקום שה-AI זיהה בטקסט — נשמר ב-raw בלבד. store.insert_report
    # הופך אותו למיקום (גזטיר ← גיאוקוד ← אזור ← איו"ש) רק אחרי בדיקת
    # הכפילויות, ראה locate.py למה לא כאן.
    # ייבוא מוגן: קובץ locate.py חסר/שבור לא יפיל ידיעה שאושרה.
    try:
        from locate import clean_ai_location
        ai_location = clean_ai_location(verdict.get("location"))
    except Exception as exc:
        log.warning("locate לא זמין, ממשיך בלי מיקום AI: %s", exc)
        ai_location = None
    item["raw"] = (item.get("raw") or {}) | {
        "filter": "ai",
        "category": verdict.get("category"),
        "reason": verdict.get("reason"),
        "promoted": promoted or None,
        "ai_location": ai_location,
    }
    label = verdict.get("category", "רלוונטי")
    return True, f"AI · {label}" + (" · קודם" if promoted else ""), item
