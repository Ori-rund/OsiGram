"""בדיקות Web Push (push.py): סינון נמענים, הצפנה אמיתית, מנוי שפג. בלי רשת.
הרצה: python test_push.py"""
import base64, os
os.environ.update(SUPABASE_URL="https://example.invalid", SUPABASE_SERVICE_KEY="k",
                  VAPID_PRIVATE_KEY="")
from unittest import mock
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization

if not os.environ["VAPID_PRIVATE_KEY"]:   # מפתח בדיקה זמני אם אין קובץ
    k = ec.generate_private_key(ec.SECP256R1())
    os.environ["VAPID_PRIVATE_KEY"] = base64.urlsafe_b64encode(
        k.private_numbers().private_value.to_bytes(32, "big")).rstrip(b"=").decode()

import push

R = []
def check(label, got, want):
    ok = got == want; R.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← {got!r} != {want!r}"))

def b64u(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
def browser_sub(endpoint):
    """מנוי כמו שדפדפן יוצר: מפתח ציבורי P-256 + סוד auth של 16 בייט."""
    pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": endpoint, "p256dh": b64u(pub), "auth": b64u(os.urandom(16))}

class Resp:
    ok = True
    reason = "Created"
    def __init__(self, code): self.status_code, self.text, self.headers = code, "", {}
    def raise_for_status(self): pass

print("── שליחה אמיתית (הצפנה + חתימת VAPID), בלי רשת ──")
sent = {}
def fake_post(url, data=None, headers=None, **kw):
    sent.update(url=url, size=len(data or b""), auth=(headers or {}).get("authorization", "")[:12], enc=(headers or {}).get("content-encoding"))
    return Resp(201)
v = push._vapid()
with mock.patch("pywebpush.requests.post", fake_post):
    res = push._send(browser_sub("https://fcm.googleapis.com/fcm/send/abc"), {"title": "אירוע חדש", "body": "ירי"}, v, "mailto:a@b.c")
check("התוצאה ok", res, "ok")
check("נשלח לנקודת הקצה של הדפדפן", sent.get("url"), "https://fcm.googleapis.com/fcm/send/abc")
check("הגוף מוצפן (aes128gcm)", sent.get("enc"), "aes128gcm")
check("כותרת VAPID נשלחה", sent.get("auth", "").lower().startswith("vapid"), True)

class Resp410:
    status_code, text, reason, headers, ok = 410, "gone", "Gone", {}, False
class Resp500(Resp410):
    status_code, text, reason = 500, "boom", "Server Error"
with mock.patch("pywebpush.requests.post", lambda *a, **k: Resp410()):
    check("410 → המנוי פג (gone)", push._send(browser_sub("https://x/1"), {"t": 1}, v, "mailto:a@b.c"), "gone")
with mock.patch("pywebpush.requests.post", lambda *a, **k: Resp500()):
    check("500 → error (המנוי נשאר)", push._send(browser_sub("https://x/2"), {"t": 1}, v, "mailto:a@b.c"), "error")

print("── סינון נמענים ──")
class Q:
    def __init__(self, db, t): self.db, self.t, self.f, self.op = db, t, {}, "select"
    def select(self, *_): return self
    def eq(self, k, v): self.f[k] = v; return self
    def in_(self, k, v): self.f["in"] = (k, v); return self
    def delete(self): self.op = "delete"; return self
    def execute(self):
        if self.op == "delete": self.db.deleted.extend(self.f["in"][1]); return mock.Mock(data=[])
        rows = self.db.tables[self.t]
        if self.f.get("status"): rows = [r for r in rows if r.get("status") == self.f["status"]]
        return mock.Mock(data=rows)
class DB:
    def __init__(self, tables): self.tables, self.deleted = tables, []
    def table(self, t): return Q(self, t)

subs = [
    {"id": "1", "user_id": "admin", "endpoint": "e1", "p256dh": "x", "auth": "y", "min_sev": "low"},
    {"id": "2", "user_id": "appr",  "endpoint": "e2", "p256dh": "x", "auth": "y", "min_sev": "high"},
    {"id": "3", "user_id": "ex",    "endpoint": "e3", "p256dh": "x", "auth": "y", "min_sev": "low"},   # הגישה בוטלה
    {"id": "4", "user_id": "appr",  "endpoint": "e4", "p256dh": "x", "auth": "y", "min_sev": "low"},   # פג תוקף
]
db = DB({"push_subscriptions": subs, "admins": [{"user_id": "admin"}],
         "access_requests": [{"user_id": "appr", "status": "approved"}, {"user_id": "ex", "status": "rejected"}]})
calls = []
def fake_send(sub, payload, vapid, subject):
    calls.append(sub["id"]); return "gone" if sub["id"] == "4" else "ok"

with mock.patch("store.db", return_value=db), mock.patch("push._send", fake_send):
    n = push.notify_new_report({"id": "r1", "title": "ירי בנעה", "severity": "medium", "source_name": "אליה אביב", "status": "verified"})
check("נשלח רק למי שמורשה ועומד בחומרה", sorted(calls), ["1", "4"])
check("הספירה: מנוי אחד הצליח", n, 1)
check("מנוי שפג תוקפו נמחק", db.deleted, ["4"])
calls.clear()
with mock.patch("store.db", return_value=db), mock.patch("push._send", fake_send):
    push.notify_new_report({"id": "r2", "title": "פיגוע", "severity": "critical", "status": "verified"})
check("חומרה קריטית מגיעה גם לסף 'high'", sorted(calls), ["1", "2", "4"])
calls.clear()
with mock.patch("store.db", return_value=db), mock.patch("push._send", fake_send):
    check("אירוע שנסגר לא שולח", push.notify_new_report({"id": "r3", "severity": "high", "status": "dismissed"}), 0)
check("לא נקרא כלום", calls, [])


print("── תוכן ההתראה ──")
r1 = {"id": "r1", "title": "ירי בנעה", "location_name": "נעה", "source_name": "אליה אביב", "severity": "high",
      "raw": {"media": [{"type": "video", "url": "https://cdn/x.mp4"}, {"type": "image", "url": "https://cdn/p.jpg"}]}}
p1 = push.build_payload(r1)
check("הכותרת היא כותרת הדיווח", p1["title"], "ירי בנעה")
check("שורה שנייה: מיקום ומקור", p1["body"], "נעה · אליה אביב")
check("תמונה — מהפריט מסוג image", p1.get("image"), "https://cdn/p.jpg")
p2 = push.build_payload({"id": "r2", "title": "x", "raw": {"media": [{"type": "video", "url": "https://cdn/x.mp4"}]}})
check("סרטון לא מוצג בהתראה", "image" not in p2, True)
p3 = push.build_payload({"id": "r3", "title": "x", "raw": {"media": [{"type": "video_link", "href": "https://t.me/a/1", "url": "https://cdn/thumb.jpg"}]}})
check("גם כרטיס סרטון בטלגרם לא מוצג", "image" not in p3, True)
p4 = push.build_payload({"id": "r4", "title": "x", "raw": None})
check("בלי מיקום/מקור — טקסט ברירת מחדל", p4["body"], "אירוע חדש")

print("── בלי מפתח — כבוי ──")
with mock.patch.dict(os.environ, {"VAPID_PRIVATE_KEY": ""}):
    check("אין VAPID → 0", push.notify_new_report({"id": "r4", "severity": "high", "status": "verified"}), 0)

print("\n" + ("✅ הכל עבר" if all(R) else f"❌ {R.count(False)} כשלים"))
raise SystemExit(0 if all(R) else 1)
