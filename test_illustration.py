"""
בדיקות אילוסטרציית AI לאירועים בלי מדיה (CLAUDE.md, משימה 6 — פיצ'ר במחקר).

כולן ממוקות לגמרי — אין קריאת רשת אמיתית פה, גם לא ל-Gemini. זה בכוונה:
הפיצ'ר כבוי כברירת מחדל (ENABLE_AI_ILLUSTRATIONS=false) בדיוק כדי שלא
ייצרוך מכסת LLM לפני שאורי מאשר להפעיל אותו בפועל, והבדיקה צריכה
להוכיח את זה — לא רק את ההיגיון כשהוא מופעל. הרצה: python test_illustration.py
"""

import os

os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test-key")

from datetime import datetime, timedelta, timezone
from unittest import mock

import httpx

import relevance
import store

R = []


def check(label, got, want):
    ok = got == want
    R.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← {got!r} != {want!r}"))


NOW = datetime.now(timezone.utc)


def ago(m):
    return (NOW - timedelta(minutes=m)).isoformat()


class Q:
    def __init__(self, db, rows):
        self.db, self.rows, self.ops = db, rows, []

    def __getattr__(self, name):
        if name == "not_":
            return self

        def call(*a, **k):
            self.ops.append((name, a))
            return self
        return call

    def execute(self):
        if any(o[0] == "update" for o in self.ops):
            eqs = {a[0]: a[1] for n, a in self.ops if n == "eq"}
            upd = [a[0] for n, a in self.ops if n == "update"][0]
            self.db.updates.append((eqs, upd))
            return mock.Mock(data=[])
        eq_id = next((a[1] for n, a in self.ops if n == "eq" and a[0] == "id"), None)
        if eq_id is not None:
            return mock.Mock(data=[r for r in self.rows if r["id"] == eq_id])
        return mock.Mock(data=self.rows)


class DB:
    def __init__(self, rows):
        self.rows, self.updates = rows, []
        self.storage_removed = []

    def table(self, _):
        return Q(self, self.rows)

    def storage(self):
        return self


print("── relevance.generate_event_illustration: כבוי כברירת מחדל ──")
with mock.patch("httpx.post") as m:
    got = relevance.generate_event_illustration("כותרת", "תוכן")
check("מחזיר None בלי לגעת ברשת כש-ENABLE_AI_ILLUSTRATIONS כבוי", (got, m.call_count), (None, 0))

with mock.patch.object(relevance, "ENABLE_AI_ILLUSTRATIONS", True), \
     mock.patch.object(relevance, "GEMINI_API_KEY", ""), \
     mock.patch("httpx.post") as m:
    got = relevance.generate_event_illustration("כותרת", "תוכן")
check("מחזיר None בלי מפתח Gemini גם כשמופעל", (got, m.call_count), (None, 0))

print("── relevance.generate_event_illustration: מופעל + ממוקה ──")


def fake_image_response(*a, **k):
    body = {"candidates": [{"content": {"parts": [{"inlineData": {"data": "aGVsbG8="}}]}}]}
    resp = httpx.Response(200, json=body, request=httpx.Request("POST", "https://x"))
    return resp


with mock.patch.object(relevance, "ENABLE_AI_ILLUSTRATIONS", True), \
     mock.patch.object(relevance, "GEMINI_API_KEY", "fake-key"), \
     mock.patch("httpx.post", side_effect=fake_image_response):
    relevance._provider_cooldown_until.clear()
    relevance._dead_until.clear()
    got = relevance.generate_event_illustration("ירי בצומת", "תיאור קצר")
check("מפענח את ה-base64 שחוזר מ-Gemini", got, b"hello")

print("── store.generate_illustrations_for_quiet_reports: כבוי כברירת מחדל ──")
rows = [{"id": "r1", "title": "אירוע", "content": "תוכן", "raw": {}, "published_at": ago(90)}]
db = DB(rows)
store._illustration_attempts.clear()
with mock.patch.object(store, "db", return_value=db), \
     mock.patch.object(relevance, "ENABLE_AI_ILLUSTRATIONS", False), \
     mock.patch.object(relevance, "generate_event_illustration") as gi:
    n = store.generate_illustrations_for_quiet_reports()
check("לא מייצר כלום כשהפיצ'ר כבוי", (n, gi.call_count), (0, 0))

print("── store.generate_illustrations_for_quiet_reports: מופעל ──")
rows2 = [{"id": "r2", "title": "ירי בצומת", "content": "תיאור", "raw": {}, "published_at": ago(90)}]
db2 = DB(rows2)
store._illustration_attempts.clear()
with mock.patch.object(store, "db", return_value=db2), \
     mock.patch.object(relevance, "ENABLE_AI_ILLUSTRATIONS", True), \
     mock.patch.object(relevance, "generate_event_illustration", return_value=b"PNGDATA") as gi, \
     mock.patch.object(store, "upload_media", return_value="https://x/ai.png") as um:
    n = store.generate_illustrations_for_quiet_reports()
check("נוצרה אילוסטרציה אחת", n, 1)
check("upload_media נקרא עם נתיב ai-illustrations", um.call_args[0][1], store._ai_illustration_path("r2"))
patched_raw = db2.updates[0][1]["raw"]
check("הפריט מסומן ai_generated", patched_raw["media"][0]["ai_generated"], True)
check("storage_path נשמר לצורך מחיקה עתידית", patched_raw["media"][0]["storage_path"], store._ai_illustration_path("r2"))

print("── דיווח שכבר יש לו מדיה — מדלגים ──")
rows3 = [{"id": "r3", "title": "x", "content": "x", "raw": {"media": [{"type": "image", "url": "u"}]}, "published_at": ago(90)}]
db3 = DB(rows3)
store._illustration_attempts.clear()
with mock.patch.object(store, "db", return_value=db3), \
     mock.patch.object(relevance, "ENABLE_AI_ILLUSTRATIONS", True), \
     mock.patch.object(relevance, "generate_event_illustration") as gi:
    n = store.generate_illustrations_for_quiet_reports()
check("לא קורא ל-AI כשכבר יש מדיה", (n, gi.call_count), (0, 0))

print("── ניסיונות חוזרים מוגבלים ──")
rows4 = [{"id": "r4", "title": "x", "content": "x", "raw": {}, "published_at": ago(90)}]
db4 = DB(rows4)
store._illustration_attempts.clear()
with mock.patch.object(store, "db", return_value=db4), \
     mock.patch.object(relevance, "ENABLE_AI_ILLUSTRATIONS", True), \
     mock.patch.object(relevance, "generate_event_illustration", return_value=None) as gi:
    for _ in range(4):
        store.generate_illustrations_for_quiet_reports()
check("אירוע שה-AI נכשל בו: רק 2 ניסיונות", gi.call_count, store.ILLUSTRATION_MAX_ATTEMPTS)

print("── מדיה אמיתית מוחקת אילוסטרציה קודמת ──")
existing = [{"type": "image", "url": "https://x/ai.png", "ai_generated": True, "storage_path": "ai-illustrations/r5.png"}]
with mock.patch.object(store, "_delete_media_path") as dm:
    kept = store._drop_ai_illustrations(existing)
check("האילוסטרציה הוסרה מהרשימה", kept, [])
check("נקרא מחיקה מה-Storage עם הנתיב הנכון", dm.call_args[0][0], "ai-illustrations/r5.png")

real_media = [{"type": "image", "url": "https://real.jpg"}]
with mock.patch.object(store, "_delete_media_path") as dm2:
    kept2 = store._drop_ai_illustrations(real_media)
check("מדיה אמיתית לא מוסרת", kept2, real_media)
check("לא נקראה מחיקה כשאין אילוסטרציה להסיר", dm2.call_count, 0)

print("\n" + ("✅ הכל עבר" if all(R) else f"❌ {R.count(False)} כשלים"))
raise SystemExit(0 if all(R) else 1)
