"""בדיקות קביעת מיקום (locate.py). הרצה: python test_locate.py — בלי רשת."""
import os
os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test-key")

from locate import DEFAULT_NAME, clean_ai_location, region_from_text, resolve_location


def fake_geocoder(table):
    return lambda name, region=None, timeout=6.0: table.get(name)


def item(content, ai=None, **kw):
    d = {"title": content[:30], "content": content, "raw": {"ai_location": ai} if ai else {}}
    d.update(kw)
    return d


CASES = []


def check(label, got, want):
    ok = got == want
    CASES.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← קיבלנו {got!r}, ציפינו {want!r}"))


print("── ניקוי פלט ה-AI ──")
check("שם תקין", clean_ai_location(" נעה "), "נעה")
check("ריק", clean_ai_location(""), None)
check("'לא ידוע'", clean_ai_location("לא ידוע"), None)
check("עם ספרות", clean_ai_location("כביש 60"), None)
check("לא מחרוזת", clean_ai_location(None), None)

print("── אזורים בטקסט ──")
check("שומרון", (region_from_text("שני אירועים ביטחוניים במהלך השבת בשומרון") or ("",))[0], "שומרון")
check("יו\"ש כללי", (region_from_text("אירוע ביהודה ושומרון") or ("",))[0], DEFAULT_NAME)
check("בנימין כשם פרטי — לא אזור", region_from_text("ראש הממשלה בנימין נתניהו הודיע"), None)

print("── שרשרת המיקום ──")
it = item("אירוע ירי בנעה", ai="נעה")
resolve_location(it, geocoder=fake_geocoder({"נעה": (32.1, 35.3)}))
check("יישוב חדש — גיאוקוד", (it["location_name"], it["latitude"]), ("נעה", 32.1))

it = item("אירוע ירי בשומרון, ללא פרטים", ai="נעה")
resolve_location(it, geocoder=fake_geocoder({}))
check("גיאוקוד נכשל — מרכז האזור", (it["location_name"], it["latitude"]), ("נעה (שומרון)", 32.25))

it = item("אירוע ירי, אין פרטים", ai="נעה")
resolve_location(it, geocoder=fake_geocoder({}))
check("אין אזור — איו\"ש", it["location_name"], f"נעה ({DEFAULT_NAME})")

it = item("אירוע ירי בשומרון")
resolve_location(it, geocoder=fake_geocoder({}))
check("בלי AI — אזור מהטקסט", it["location_name"], "שומרון")

it = item("אירוע ירי, אין פרטים")
resolve_location(it, geocoder=fake_geocoder({}))
check("הכל נכשל — ברירת מחדל איו\"ש", it["location_name"], DEFAULT_NAME)

it = item("אירוע ירי, אין פרטים")
check("allow_default=False לא ממציא", resolve_location(it, allow_default=False, geocoder=fake_geocoder({})), False)

it = item("ירי בקריית שמונה", ai="קריית שמונה", location_name="קריית שמונה", latitude=33.2, longitude=35.5)
check("כבר יש מיקום — לא נוגעים", resolve_location(it, geocoder=fake_geocoder({})), False)

it = item("אירוע בבית שמש", ai="בית שמש")
resolve_location(it, geocoder=fake_geocoder({}))
check("AI נתן שם מהגזטיר — בלי גיאוקוד", it["location_name"], "בית שמש")

print("\n" + ("✅ הכל עבר" if all(CASES) else f"❌ {CASES.count(False)} כשלים"))
raise SystemExit(0 if all(CASES) else 1)
