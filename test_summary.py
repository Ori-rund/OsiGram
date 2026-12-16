"""בדיקות תקציר אחרי 30 דקות שקט + הסרת תקציר ישן בעדכון. בלי רשת. הרצה: python test_summary.py"""
import os
os.environ.update(SUPABASE_URL="https://example.invalid", SUPABASE_SERVICE_KEY="k")
from datetime import datetime, timedelta, timezone
from unittest import mock
import store

R = []
def check(label, got, want):
    ok = got == want; R.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← {got!r} != {want!r}"))

print("── הסרת תקציר ישן ──")
check("מסיר סיכום בסוף", store._strip_summary("עדכון (א, 10:00:00): ירי\n\n\nסיכום AI: ירי בנעה"), "עדכון (א, 10:00:00): ירי")
check("בלי סיכום — לא משתנה", store._strip_summary("טקסט רגיל"), "טקסט רגיל")

print("── סבב תקצירים ──")
NOW = datetime.now(timezone.utc)
def ago(m): return (NOW - timedelta(minutes=m)).isoformat()

class Q:
    def __init__(self, db): self.db, self.ops = db, []
    def __getattr__(self, name):
        if name == "not_": return self
        def call(*a, **k): self.ops.append((name, a)); return self
        return call
    def execute(self):
        if any(o[0] == "update" for o in self.ops):
            eqs = {a[0]: a[1] for n, a in self.ops if n == "eq"}
            upd = [a[0] for n, a in self.ops if n == "update"][0]
            self.db.updates.append((eqs, upd)); return mock.Mock(data=[])
        return mock.Mock(data=self.db.rows)
class DB:
    def __init__(self, rows): self.rows, self.updates = rows, []
    def table(self, _): return Q(self)

body = "עדכון (אליה, 10:00:00): ירי לעבר רכב בנעה בשומרון, ללא נפגעים. כוחות הגיעו לזירה."
rows = [{"id": "r1", "content": body, "published_at": ago(45)},
        {"id": "r2", "content": "קצר", "published_at": ago(40)}]
db = DB(rows)
store._summary_attempts.clear()
with mock.patch.object(store, "db", return_value=db), \
     mock.patch("relevance.summarize_event", side_effect=lambda t: "ירי בנעה ללא נפגעים." if len(t) > 80 else None):
    n = store.summarize_quiet_reports()
check("נוסף תקציר לאירוע אחד", n, 1)
check("הכתיבה מותנית ב-published_at (לא דורסים עדכון חדש)", db.updates[0][0].get("published_at"), rows[0]["published_at"])
check("התוכן כולל סיכום AI", "סיכום AI: ירי בנעה ללא נפגעים." in db.updates[0][1]["content"], True)

print("── ניסיונות חוזרים מוגבלים ──")
store._summary_attempts.clear(); db3 = DB([rows[0]])
with mock.patch.object(store, "db", return_value=db3), mock.patch("relevance.summarize_event", return_value=None) as m:
    for _ in range(4): store.summarize_quiet_reports()
check("אירוע שה-AI נכשל בו: רק 2 ניסיונות", m.call_count, 2)

print("\n" + ("✅ הכל עבר" if all(R) else f"❌ {R.count(False)} כשלים"))
raise SystemExit(0 if all(R) else 1)
