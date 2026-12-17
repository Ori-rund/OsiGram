"""בדיקות שכבת ה-AI: מאגרי מודלים, קירור, מטמון, בדיקת עלייה זולה, תקציר.
הרצה: python test_ai_layer.py — בלי רשת (httpx מדומה)."""
import os
os.environ.update(SUPABASE_URL="https://example.invalid", SUPABASE_SERVICE_KEY="k",
                  GROQ_API_KEY="g", GEMINI_API_KEY="m")
import httpx
from unittest import mock

import relevance as r

R = []
def check(label, got, want):
    ok = got == want; R.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← {got!r} != {want!r}"))

def reset():
    r._provider_cooldown_until.clear(); r._provider_backoff_sec.clear(); r._dead_until.clear()
    r._last_http_status.clear(); r._verdict_cache.clear()

class Resp:
    def __init__(self, code, content='{"relevant": true}', gem=False):
        self.status_code = code; self.text = "err"; self._c = content; self._gem = gem
    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://x"), response=self)
    def json(self):
        if self._gem:
            return {"candidates": [{"content": {"parts": [{"text": self._c}]}}]}
        return {"choices": [{"message": {"content": self._c}}]}

calls = []
def fake_post(script):
    def _post(url, **kw):
        body = kw.get("json", {})
        model = body.get("model") or url.split("/models/")[1].split(":")[0]
        calls.append((model, body))
        code = script.get(model, 200)
        return Resp(code, gem="generativelanguage" in url)
    return _post

with mock.patch("relevance._set_ai_status"):
    print("── מעבר בין מודלים ──")
    reset(); calls.clear()
    with mock.patch("httpx.post", fake_post({"openai/gpt-oss-120b": 429})):
        out = r._call_ai("טקסט")
    check("מודל ראשון 429 → המודל השני של Groq עונה", [c[0] for c in calls], ["openai/gpt-oss-120b", "openai/gpt-oss-20b"])
    check("התקבלה תשובה", out, {"relevant": True})
    calls.clear()
    with mock.patch("httpx.post", fake_post({"openai/gpt-oss-120b": 429})):
        r._call_ai("עוד טקסט")
    check("מודל בקירור מדולג בלי בקשה", [c[0] for c in calls], ["openai/gpt-oss-20b"])

    print("── מודל לא תקף מושתק ──")
    reset(); calls.clear()
    with mock.patch("httpx.post", fake_post({"openai/gpt-oss-120b": 400, "openai/gpt-oss-20b": 400, "qwen/qwen3.8-27b": 404})):
        out = r._call_ai("טקסט")
    check("כל Groq נכשל → Gemini ראשון (Flash-Lite) עונה", calls[-1][0], "gemini-3.5-flash-lite")
    check("מודלי Groq שחזרו 400/404 מושתקים", all(r._in_cooldown(f"groq:{m}") for m in r.GROQ_MODELS), True)

    print("── צריכת טוקנים לקריאה ──")
    reset(); calls.clear()
    with mock.patch("httpx.post", fake_post({})):
        r._call_ai("א" * 5000)
    body = calls[0][1]
    check("הקלט נחתך ל-1200 תווים", len(body["messages"][1]["content"]), r.CLASSIFY_INPUT_CHARS)
    check("reasoning_effort נמוך למודלי gpt-oss", body.get("reasoning_effort"), "low")
    check("תקרת פלט 300", body["max_tokens"], 300)
    check("הפרומפט הדחוס נשלח", body["messages"][0]["content"], r.SYSTEM_PROMPT)

    print("── מטמון ──")
    reset(); calls.clear()
    with mock.patch("httpx.post", fake_post({})):
        r._classify_cached("דיווח זהה")
        r._classify_cached("דיווח זהה")
        r._classify_cached("דיווח אחר")
    check("הודעה חוזרת לא נשלחת שוב", len(calls), 2)

    print("── בדיקת עלייה זולה ──")
    reset(); calls.clear()
    with mock.patch("httpx.post", fake_post({})), mock.patch("relevance._recently_rate_limited", return_value=False):
        r.selftest_ai_providers()
    sizes = [len(c[1]["messages"][0]["content"]) if "messages" in c[1] else len(c[1]["systemInstruction"]["parts"][0]["text"]) for c in calls]
    check("נשלחו שתי בדיקות (Groq, Gemini)", len(calls), 2)
    check("הפרומפט בבדיקה קצר מ-60 תווים", all(n < 60 for n in sizes), True)


    print("── Gemini: וריאנטי חשיבה ──")
    reset(); calls.clear(); r._gemini_thinking_idx.clear()
    seq = {"n": 0}
    def gem_post(url, **kw):
        calls.append(("gem", kw["json"]["generationConfig"]))
        seq["n"] += 1
        return Resp(400 if seq["n"] < 3 else 200, gem=True)
    with mock.patch("httpx.post", gem_post):
        out = r._call_gemini_api("טקסט", model="gemini-3.5-flash-lite")
    check("400 פעמיים ואז הצלחה בלי thinkingConfig", ("thinkingConfig" in calls[0][1], "thinkingConfig" in calls[1][1], "thinkingConfig" in calls[2][1]), (True, True, False))
    check("התקבלה תשובה", out, {"relevant": True})
    check("המודל זוכר את הווריאנט שעבד", r._gemini_thinking_idx.get("gemini-3.5-flash-lite"), 2)

    print("── בדיקת עלייה: מודל ראשון שגוי, שני תקין ──")
    reset(); calls.clear(); r._gemini_thinking_idx.clear()
    status_calls = []
    with mock.patch("httpx.post", fake_post({"gemini-3.5-flash-lite": 404})), \
         mock.patch("relevance._recently_rate_limited", return_value=False), \
         mock.patch("relevance._set_ai_status", side_effect=lambda p, ok, d="": status_calls.append((p, ok))):
        r.selftest_ai_providers()
    check("Gemini נחשב מחובר כי המודל השני עונה", ("gemini", True) in status_calls, True)

    print("── תקציר אירוע ──")
    reset()
    with mock.patch("relevance._call_ai", return_value={"summary": "ירי בנעה. אין נפגעים."}) as m:
        check("תקציר תקין", r.summarize_event("עדכון (א, 18:00:00): ירי לעבר רכב בנעה. " * 3), "ירי בנעה. אין נפגעים.")
        check("אורך קלט 2500", m.call_args_list[0].kwargs.get("input_chars"), 2500)
    with mock.patch("relevance._call_ai") as m:
        check("טקסט קצר מדי — בלי קריאה", r.summarize_event("קצר"), None)
        check("לא נקראה ה-AI", m.called, False)
    with mock.patch("relevance._call_ai", return_value={"summary": "נהרגו 3 אנשים"}):
        check("תקציר שממציא נפגעים נפסל", r.summarize_event("עדכון (א, 18:00:00): ירי לעבר רכב, ללא נפגעים. " * 4), None)
    with mock.patch("relevance._call_ai") as m:
        check("מקור בודד בלי עדכון — מוחזר כמו שהוא בלי קריאת AI", r.summarize_event("תיעוד | חמוש יורה לעבר עובדי חברת החשמל"), "תיעוד | חמוש יורה לעבר עובדי חברת החשמל")
        check("לא נקראה ה-AI על מקור בודד", m.called, False)
    with mock.patch("relevance._call_ai", return_value={"summary": "לא הוזנו נתוני עדכון לתקציר."}):
        check("תקציר-התחמקות נפסל", r.summarize_event("עדכון (א, 18:00:00): ירי לעבר רכב בנעה. " * 3), None)
    with mock.patch("relevance._call_ai", side_effect=[
        {"summary": "תוך זמן קצר הובעה הבחנט לראות לצצראך של הפלג."},
        {"valid": False},
    ]):
        check("תקציר ג'יבריש נפסל ע\"י בדיקת הקוהרנטיות", r.summarize_event("עדכון (א, 18:00:00): ירי לעבר רכב בנעה. " * 3), None)
    with mock.patch("relevance._call_ai", side_effect=[
        {"summary": "ירי לעבר רכב, אין נפגעים."},
        None,
    ]):
        check("בדיקת קוהרנטיות שנכשלה לא חוסמת תקציר תקין", r.summarize_event("עדכון (א, 18:00:00): ירי לעבר רכב בנעה. " * 3), "ירי לעבר רכב, אין נפגעים.")

print("\n" + ("✅ הכל עבר" if all(R) else f"❌ {R.count(False)} כשלים"))
raise SystemExit(0 if all(R) else 1)
