"""
בדיקות דה-דופליקציה של עדכונים בתוך כרטיס. הרצה: python test_store.py

store.py דורש חיבור ל-Supabase כדי להיטען (config.settings.load()) —
ממלאים משתני סביבה מדומים כדי שהבדיקה תרוץ בלי חיבור אמיתי, אותו
טריק שכל שאר בדיקות המסנן לא צריכות כי הן לא נוגעות ב-store.
"""

import os

os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test-key")

from datetime import datetime, timedelta, timezone
from unittest import mock

import store
from store import _insert_update_line, _is_near_duplicate_line, find_duplicate

# דלף בפועל באירוע נוה צוף (69 מקורות, 14,939 תווים): אותה הודעת
# דוברות מד"א חזרה פעמיים במילה במילה (עם ניסוח פורמט שונה במעט —
# כוכביות/"טל" בסוף), וכך גם ציטוט של ראש מועצת בנימין. הבדיקה הישנה
# (similarity מול כל ה-base כמחרוזת אחת) לא תפסה אף אחת מהן — נמדד
# בפועל 0.09 מול סף 0.30, כי שאר 68 העדכונים בכרטיס מדללים את היחס.
BASE = """נווה צוף - פרטים ראשוניים: ירי בוצע מרכב אאוטלנדר אדום לעבר אנשים השוהים במעיין עין ריא, הרכב נמלט מהמקום, דווח על מספר נפגעים במקום במצבים שונים.
עדכון (חדשות הבזק, 11:32:56): ראשוני: נווה צוף, אירוע ירי פעיל, חשד לפח״ע.
עדכון (הלל ביטון רוזן, 11:35:24): ראשוני: דיווח על ירי לעבר רכב באזור נוה צוף.
עדכון (אהרון ידיעות, 11:35:33): מספר נפגעים בזירה, היורה נמלט ברכב - מצוד אחריו.
עדכון (הצלה איוש, 12:04:33): *דוברות מד"א:* עדכון לפיגוע סמוך לנווה צוף חובשים ופראמדיקים של מד"א מעניקים טיפול רפואי ומפנים לבי"ח בלינסון, גבר כבן 30 במצב קשה, עם פצעי ירי. טל
עדכון (עמית סגל, 12:05:20): המחבל יצא מרכבו כשהוא חמוש ונמלט רגלית. הוקפצו כלי טיס של חיל האוויר
עדכון (צה"ל, 11:35:39): דובר צה"ל מודיע על קבלת דיווח על ירי במרחב נווה צוף שבחטיבת בנימין. פרטי האירוע נמצאים בבדיקה והכוחות הצבאיים נשלחו לנקודה. לא נמסרו פרטים נוספים לגבי נפגעים, מקור הירי או חומרת הפגיעה. האירוע נחשב לירי מתפרץ ברקע ביטחוני, ולכן נכלל בלוח המחוונים עם רמת חומרה בינונית.
עדכון (הצלה איוש, 12:17:50): הצלה יו"ש ללא גבולות : סיכום ביניים : מחבל חמוש ברובה ביצע ירי לעבר רכבים במעיין (עין ריא) *מעיין בנבה* על שם אל"מ יצחק בן בשט הי"ד, בן הישוב נווה צוף שנפל במלחמת חרבות ברזל כתוצאה מהירי נפגע יהודי כבן 30 שהיה ברכבו ולאחר החייאה בשטח פונה לבלינסון פרטים על מצבו בדוברות ביה"ח / המועצה נפגע נוסף מחרדה טופל בישוב המחבל מסתמן שנמלט רגלית ומתנהל אחריו מרדף
עדכון (מבזקים מיו"ש - אליה אביב, 12:25:23): ראש מועצת בנימין ויו"ר מועצת יש"ע ישראל גנץ בזירת הפיגוע בנווה צוף: "תושבים באים לקראת יום כיפור לטבול במעיין, מחבל מגיע חמוש ב-M16 ופותח עליהם באש. אחד התושבים נפצע קשה מאוד, ומפונה לבית חולים. כוחות צה"ל, משטרה, שב״כ, מג״ב, כולם במצוד אחרי המחבל שעדיין נמצא כאן באזור. זה אירוע קשה מאוד אבל אנחנו חזקים ונעבור גם אותו. בעזרת ה' בסוכות המקום הזה יתמלא מטיילים, אף אחד לא יבריח אותנו מכאן"
עדכון (חדשות הבזק, 14:20:17): המחבל שביצע את הפיגוע בנווה צוף נלכד על ידי כוחותינו."""

CASES = [
    ("עדכון מד\"א זהה במילה, בלי כוכביות ובלי \"טל\" בסוף",
     'דוברות מד"א: עדכון לפיגוע סמוך לנווה צוף חובשים ופראמדיקים של מד"א מעניקים טיפול רפואי ומפנים לבי"ח בלינסון, גבר כבן 30 במצב קשה, עם פצעי ירי.',
     True),
    ("ציטוט זהה של ראש מועצת בנימין, עם כוכביות פתיחה שונות",
     '*ראש מועצת בנימין ויו"ר מועצת יש"ע ישראל גנץ בזירת הפיגוע בנווה צוף:* "תושבים באים לקראת יום כיפור לטבול במעיין, מחבל מגיע חמוש ב-M16 ופותח עליהם באש. אחד התושבים נפצע קשה מאוד, ומפונה לבית חולים. כוחות צה"ל, משטרה, שב״כ, מג״ב, כולם במצוד אחרי המחבל שעדיין נמצא כאן באזור. זה אירוע קשה מאוד אבל אנחנו חזקים ונעבור גם אותו. בעזרת ה\' בסוכות המקום הזה יתמלא מטיילים, אף אחד לא יבריח אותנו מכאן"',
     True),
    ("עובדה חדשה לגמרי — לא אמור להיתפס", "המחבל שביצע את הפיגוע נהרג בחילופי אש עם כוחות הביטחון בכניסה לרמאללה.", False),
    ("עדכון קצר וממוקד שרק חוזר על מקום — לא אמור להיתפס בטעות", "עדכון נוסף מהשטח בנווה צוף.", False),
]


def check_chronological_order() -> int:
    """attach_source מוסיף שורת עדכון למקום הכרונולוגי הנכון, לא
    תמיד בסוף — דלף בפועל: מקורות לא תמיד נקלטים בסדר הפרסום שלהם,
    ועדכון שפורסם ב-17:35 שנקלט אחרי עדכון שפורסם ב-17:44 הופיע
    מתחתיו ברצף ("17:44 לפני 17:35" בתצוגה)."""
    failures = 0
    print("\n── סדר כרונולוגי של עדכונים " + "─" * 33)
    base = ("הסיפור הבסיסי כאן.\n"
            "עדכון (ערוץ א, 17:44:00): עדכון מאוחר.")
    result = _insert_update_line(base, "עדכון (ערוץ ב, 17:35:00): עדכון מוקדם יותר שהגיע באיחור.", "17:35:00")
    lines = result.split("\n")
    ok = lines == [
        "הסיפור הבסיסי כאן.",
        "עדכון (ערוץ ב, 17:35:00): עדכון מוקדם יותר שהגיע באיחור.",
        "עדכון (ערוץ א, 17:44:00): עדכון מאוחר.",
    ]
    failures += not ok
    print(f"  {'✓' if ok else '✗'} עדכון מוקדם שמגיע באיחור נכנס לפני עדכון מאוחר שכבר ברצף")

    # שורה בלי שעה ניתנת לזיהוי — לא מזיזים כלום, פשוט מוסיפים בסוף
    result2 = _insert_update_line(base, "עדכון: בלי שעה בכלל.", None)
    ok2 = result2 == base + "\nעדכון: בלי שעה בכלל."
    failures += not ok2
    print(f"  {'✓' if ok2 else '✗'} עדכון בלי שעה ניתנת לזיהוי מתווסף בסוף כברירת מחדל")
    return failures


def check_backfill_merge_window() -> int:
    """find_duplicate צריך להשוות מול occurred_at (קפוא על הזמן האמיתי),
    לא published_at (ש"קופץ" ל"עכשיו" בכל אישוש — ראה attach_source).

    דלף בפועל: אחרי פער בקליטה, באקפיל קלט בבת אחת שישה ערוצים שדיווחו
    על אותה דריסה בצומת יצהר (הודעות אמיתיות מ-18:28-18:58, כולן נקלטו
    יחד סביב 23:27-23:29). מועמד שכבר אושש פעם אחת (published_at נדחף
    ל"עכשיו" של הבאקפיל, שעות אחרי הזמן האמיתי) יצא מחוץ לחלון של 90
    דקות מול new_time (הזמן האמיתי של ההודעה החדשה) — והמערכת פתחה
    שישה כרטיסים נפרדים לאותו אירוע ממש במקום למזג."""
    failures = 0
    print("\n── חלון איחוד מול occurred_at ולא published_at (באקפיל) " + "─" * 5)

    class Q:
        def __init__(self, rows):
            self.rows = rows

        def __getattr__(self, name):
            def call(*a, **k):
                return self
            return call

        def execute(self):
            return mock.Mock(data=self.rows)

    class DB:
        def __init__(self, rows):
            self.rows = rows

        def table(self, _):
            return Q(self.rows)

    t0 = datetime(2026, 12, 16, 16, 33, 38, tzinfo=timezone.utc)  # 18:33:38 ישראל — הזמן האמיתי
    bumped_now = t0 + timedelta(hours=5)  # published_at אחרי אישוש בזמן הבאקפיל, שעות אחר כך
    candidate = {
        "id": "existing-1", "title": "דריסה בצומת יצהר", "source_count": 1, "severity": "high",
        "content": 'ראשוני: דיווח על דריסה בצומת יצהר בשומרון. לפי הדיווח צעיר פצוע באורח קשה בנקודה.',
        "published_at": bumped_now.isoformat(), "occurred_at": t0.isoformat(),
        "location_name": "יצהר", "raw": {},
    }
    db = DB([candidate])
    new_content = 'בהמשך לצומת יצהר ככל הנראה משאית או רכב שפגעו בחייל, פצוע קשה בהכרה, פרטים נוספים בהמשך'
    new_published = (t0 + timedelta(minutes=10)).isoformat()  # הודעה חדשה, קרובה בזמן האמיתי

    with mock.patch.object(store, "db", return_value=db):
        found = find_duplicate("irrelevant", new_content, window_hours=6,
                                location="יצהר", published_at=new_published)
    ok = bool(found) and found.get("id") == "existing-1"
    failures += not ok
    print(f"  {'✓' if ok else '✗'} התמזג עם המועמד האמיתי במקום לפתוח כרטיס נפרד")
    return failures


def check_backfill_since_anchor() -> int:
    """find_duplicate צריך לעגן את תחילת חלון החיפוש (since) בזמן ההודעה
    החדשה (published_at), לא ב-datetime.now() — אחרת באקפיל שמעבד הודעה
    ישנה שעות אחרי שנשלחה חותך החוצה בשאילתת ה-SQL מועמד אמיתי וקרוב
    בזמן האמיתי, עוד לפני שדמיון הטקסט (שהיה עובר בקלות) בכלל נבדק.

    דלף בפועל: שני דיווחים על אותו ירי שוגג בסוריה, 55 שניות זה מזה
    (דמיון טקסט 0.88, הרבה מעל הסף), עובדו יחד בבאקפיל כ-7 שעות אחרי
    שנשלחו. since שחושב מ-datetime.now() פחות DEDUP_WINDOW_HOURS (6)
    יצא אחרי published_at של הראשון — והוא נחתך מחוץ לשאילתה."""
    failures = 0
    print("\n── עוגן חלון החיפוש (since) בזמן ההודעה, לא ב-now() (באקפיל) " + "─" * 5)

    class Q:
        def __init__(self, rows):
            self.rows = rows

        def gte(self, field, value):
            self.rows = [r for r in self.rows if str(r.get(field, "")) >= value]
            return self

        def __getattr__(self, name):
            def call(*a, **k):
                return self
            return call

        def execute(self):
            return mock.Mock(data=self.rows)

    class DB:
        def __init__(self, rows):
            self.rows = rows

        def table(self, _):
            return Q(self.rows)

    real_message_time = datetime.now(timezone.utc) - timedelta(days=5)
    candidate = {
        "id": "syria-1", "title": "חשד לאירוע חריג בסוריה", "source_count": 1, "severity": "low",
        "content": 'חשד לאירוע חריג בסוריה: לפני כשעה, דווח כי כוחותינו ביצעו ירי שוגג לעבר מוצב או״ם, ממנו ישנם מספר הרוגים ופצועים רבים. חלק מהנפגעים פונו לבתי חולים בישראל.',
        "published_at": real_message_time.isoformat(), "occurred_at": real_message_time.isoformat(),
        "location_name": "סוריה", "raw": {},
    }
    db = DB([candidate])
    new_content = candidate["content"] + " הלל ביטון רוזן"
    new_published = (real_message_time + timedelta(seconds=55)).isoformat()

    with mock.patch.object(store, "db", return_value=db):
        found = find_duplicate("irrelevant", new_content, window_hours=6,
                                location="סוריה", published_at=new_published)
    ok = bool(found) and found.get("id") == "syria-1"
    failures += not ok
    print(f"  {'✓' if ok else '✗'} התמזג עם המועמד האמיתי במקום לפתוח כרטיס נפרד")
    return failures


def main() -> int:
    failures = 0
    print("── near_duplicate שורה-מול-שורה (לא מול כל ה-base) " + "─" * 10)
    for label, note, expected in CASES:
        got = _is_near_duplicate_line(note, BASE)
        ok = got == expected
        failures += not ok
        print(f"  {'✓' if ok else '✗'} {'כפול' if got else 'חדש '}  {label}")

    failures += check_chronological_order()
    failures += check_backfill_merge_window()
    failures += check_backfill_since_anchor()

    print("\n" + ("✅ הכל עבר" if not failures else f"❌ {failures} כשלים"))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
