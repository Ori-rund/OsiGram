"""
קביעת מיקום לדיווח חדש — כך שלכל כרטיס יהיה מיקום על המפה.

שרשרת, מהמדויק לגס:
  1. הגזטיר (enrich.extract_location) — כבר רץ לפני ה-AI, מוגדר ב-item.
  2. שם שה-AI זיהה בטקסט (item["raw"]["ai_location"]) — כולל יישוב קטן או חדש
     שלא בגזטיר (למשל "נעה"). אם הוא בגזטיר מתחת לשם אחר — משתמשים בו.
  3. גיאוקוד של השם (Nominatim/OSM), רק בתוך תיבת ישראל + יו"ש.
  4. אזור שמוזכר בטקסט (שומרון, בנימין, עוטף עזה...) — מרכז האזור.
  5. ברירת מחדל: איו"ש. ביקשת "העיקר שיהיה מיקום".

חשוב: זה רץ רק ביצירת דיווח חדש (store.insert_report), לא לפני בדיקת
הכפילויות. מיקום חלופי שנקבע מוקדם מדי היה נחשב "סתירת מיקום" מול דיווח
קיים ומונע איחוד (ראה no_location_conflict ב-store.find_duplicate).
"""

from __future__ import annotations

import logging
import re

import httpx

from enrich import _term_pattern, extract_location, normalize_for_match

log = logging.getLogger("locate")

DEFAULT_NAME = "איו״ש"
DEFAULT_COORDS = (32.00, 35.30)

# (שם להצגה, lat, lng, ביטויי זיהוי בטקסט). הסדר קובע, ההתאמה הראשונה זוכה:
# "יהודה ושומרון" ראשון, כדי שלא ייתפס כ"שומרון" בלבד.
REGIONS: list[tuple[str, float, float, tuple[str, ...]]] = [
    ("איו״ש", DEFAULT_COORDS[0], DEFAULT_COORDS[1],
     ("יהודה ושומרון", 'יו"ש', "יו״ש", 'איו"ש', "איו״ש", 'יש"ע', "יש״ע")),
    ("בקעת הירדן", 32.00, 35.45, ("בקעת הירדן", "הבקעה")),
    ("גוש עציון", 31.65, 35.12, ("גוש עציון",)),
    ("הר חברון", 31.40, 35.05, ("הר חברון", "דרום הר חברון")),
    ("בנימין", 31.95, 35.25, ("מטה בנימין", "מועצת בנימין", "אזור בנימין")),
    ("שומרון", 32.25, 35.20, ("שומרון", "שומרון המערבי")),
    ("דרום יהודה", 31.55, 35.05, ("דרום יהודה", "מטה יהודה")),
    ("עוטף עזה", 31.45, 34.50, ("עוטף עזה", "עוטף")),
    ("גוש דן", 32.07, 34.82, ("גוש דן",)),
    ("השרון", 32.30, 34.90, ("השרון",)),
    ("השפלה", 31.80, 34.80, ("השפלה",)),
    ("הגליל", 32.90, 35.30, ("הגליל", "גליל")),
    ("קו העימות", 33.05, 35.40, ("קו העימות", "קו הגבול הצפוני")),
    ("הגולן", 33.00, 35.80, ("הגולן", "רמת הגולן")),
    ("הנגב", 31.00, 34.80, ("הנגב",)),
    ("הערבה", 30.50, 35.10, ("הערבה",)),
]

_REGION_PATTERNS = [
    (name, lat, lng, [_term_pattern(normalize_for_match(k)) for k in keys if normalize_for_match(k)])
    for name, lat, lng, keys in REGIONS
]

# תיבת ישראל + יהודה ושומרון + עזה — כדי שגיאוקוד לא יחזיר "נעה" מסרביה
_BBOX = (29.40, 33.50, 34.20, 35.95)  # lat_min, lat_max, lng_min, lng_max
_cache: dict[str, tuple[float, float] | None] = {}
_UA = "OsiGram/1.0 (location lookup for new settlements)"


def region_from_text(text: str) -> tuple[str, float, float] | None:
    hay = normalize_for_match(text or "")
    for name, lat, lng, patterns in _REGION_PATTERNS:
        if any(p.search(hay) for p in patterns):
            return name, lat, lng
    return None


def geocode(name: str, region: str | None = None, timeout: float = 6.0) -> tuple[float, float] | None:
    """Nominatim, מוגבל לתיבת ישראל. כל תקלה = None (נופלים לאזור). עם מטמון."""
    key = f"{name}|{region or ''}"
    if key in _cache:
        return _cache[key]
    result = None
    queries = [f"{name}, {region}"] if region else []
    queries.append(name)
    for q in queries:
        try:
            resp = httpx.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "q": q, "format": "jsonv2", "limit": 1, "accept-language": "he",
                    "viewbox": f"{_BBOX[2]},{_BBOX[1]},{_BBOX[3]},{_BBOX[0]}", "bounded": 1,
                },
                headers={"User-Agent": _UA},
                timeout=timeout,
            )
            resp.raise_for_status()
            rows = resp.json()
        except Exception as exc:
            log.debug("גיאוקוד נכשל · %s · %s", q, exc)
            continue
        if rows:
            lat, lng = float(rows[0]["lat"]), float(rows[0]["lon"])
            if _BBOX[0] <= lat <= _BBOX[1] and _BBOX[2] <= lng <= _BBOX[3]:
                result = (lat, lng)
                break
    _cache[key] = result
    return result


def clean_ai_location(value) -> str | None:
    """מנקה את מה שה-AI החזיר: מחרוזת קצרה, בלי ספרות/סימנים, בלי 'לא ידוע'.

    דלף בפועל: "האזעקות בצפון: משאית פגעה בלוח בקרה..." — ה-AI החזיר
    "צפון" (כיוון מצפן, לא שם מקום) כ-ai_location. זה לא בגזטיר, אז
    geocode() חיפש את המילה "צפון" מילולית בנומינטים והחזיר תוצאה
    אקראית בתוך תיבת ישראל — ליד עזה, רחוק לגמרי מהאירוע עצמו. כיווני
    מצפן אינם שם מקום בר-גיאוקוד; נדחים כאן כדי שהמיקום ייפול הלאה
    ל-region_from_text/ברירת מחדל במקום להצביע על קואורדינטות שרירותיות.
    """
    if not isinstance(value, str):
        return None
    v = re.sub(r"\s+", " ", value).strip(" .,:;-\"'()[]")
    if not v or len(v) > 40 or re.search(r"\d", v):
        return None
    if v in {"לא ידוע", "לא מצוין", "אין", "לא צוין", "ישראל", "null", "none", "None", "N/A",
             "צפון", "דרום", "מזרח", "מערב", "מרכז", "מרכז הארץ"}:
        return None
    return v


def resolve_location(item: dict, allow_default: bool = True, geocoder=geocode) -> bool:
    """משלים location_name/latitude/longitude על הפריט. True אם נקבע מיקום חדש.

    לא נוגע בפריט שכבר יש לו מיקום עם קואורדינטות.
    """
    if item.get("location_name") and item.get("latitude") is not None and item.get("longitude") is not None:
        return False

    text = f"{item.get('title') or ''} {item.get('content') or ''}"
    ai_loc = clean_ai_location(((item.get("raw") or {}).get("ai_location")))
    region = region_from_text(text)

    if ai_loc:
        name, lat, lng = extract_location(ai_loc)  # אולי בגזטיר בניסוח אחר
        if name:
            item.update(location_name=name, latitude=lat, longitude=lng)
            return True
        coords = geocoder(ai_loc, region[0] if region else None)
        if coords:
            item.update(location_name=ai_loc, latitude=coords[0], longitude=coords[1])
            return True
        if region:
            item.update(location_name=f"{ai_loc} ({region[0]})", latitude=region[1], longitude=region[2])
            return True
        if allow_default:
            item.update(location_name=f"{ai_loc} ({DEFAULT_NAME})",
                        latitude=DEFAULT_COORDS[0], longitude=DEFAULT_COORDS[1])
            return True
        return False

    if item.get("location_name"):  # שם מהגזטיר בלי קואורדינטות (לא אמור לקרות)
        name, lat, lng = extract_location(item["location_name"])
        if name:
            item.update(latitude=lat, longitude=lng)
            return True

    if region:
        item.update(location_name=region[0], latitude=region[1], longitude=region[2])
        return True
    if allow_default:
        item.update(location_name=DEFAULT_NAME, latitude=DEFAULT_COORDS[0], longitude=DEFAULT_COORDS[1])
        return True
    return False
