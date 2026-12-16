"""בדיקות ניקוי מדיה ישנה (store.cleanup_old_media). בלי רשת. הרצה: python test_media_cleanup.py"""
import os
os.environ.update(SUPABASE_URL="https://example.invalid", SUPABASE_SERVICE_KEY="k")
from datetime import datetime, timedelta, timezone
from unittest import mock
import store

R = []
def check(label, got, want):
    ok = got == want; R.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← {got!r} != {want!r}"))

NOW = datetime.now(timezone.utc)
def ago(h): return (NOW - timedelta(hours=h)).isoformat().replace("+00:00", "Z")

class Bucket:
    def __init__(self, tree): self.tree, self.removed = tree, []
    def list(self, prefix="", options=None):
        entries = self.tree.get(prefix, [])
        o = options or {}
        return entries[o.get("offset", 0): o.get("offset", 0) + o.get("limit", 100)]
    def remove(self, paths): self.removed.extend(paths)
class Storage:
    def __init__(self, b): self.b = b
    def from_(self, name):
        assert name == "report-media", name
        return self.b
class DB:
    def __init__(self, b): self.storage = Storage(b)

def f(name, hours): return {"name": name, "id": "x-" + name, "created_at": ago(hours)}

tree = {
    "": [{"name": "src1", "id": None}, {"name": "src2", "id": None}, f("rootold.jpg", 100)],
    "src1": [f("old.mp4", 60), f("fresh.mp4", 10), f("edge.jpg", 47.9), f("thumb_old.jpg", 49)],
    "src2": [f("old2.jpg", 200), {"name": "no_date.jpg", "id": "z", "created_at": None}],
}
b = Bucket(tree)
with mock.patch.object(store, "db", return_value=DB(b)):
    n = store.cleanup_old_media(48)
print("── ניקוי 48 שעות ──")
check("נמחקו בדיוק הישנים", sorted(b.removed), sorted(["rootold.jpg", "src1/old.mp4", "src1/thumb_old.jpg", "src2/old2.jpg"]))
check("הספירה תואמת", n, 4)
check("טרי (10 שעות) לא נמחק", "src1/fresh.mp4" in b.removed, False)
check("47.9 שעות לא נמחק", "src1/edge.jpg" in b.removed, False)
check("קובץ בלי תאריך לא נמחק", "src2/no_date.jpg" in b.removed, False)

print("── דפדוף ובאצ'ים ──")
big = {"": [{"name": "s", "id": None}], "s": [f(f"o{i}.jpg", 100) for i in range(250)]}
b2 = Bucket(big)
with mock.patch.object(store, "db", return_value=DB(b2)):
    n2 = store.cleanup_old_media(48)
check("250 קבצים בדפים של 100", n2, 250)

print("── bucket ריק ──")
b3 = Bucket({})
with mock.patch.object(store, "db", return_value=DB(b3)):
    check("אין מה למחוק", store.cleanup_old_media(48), 0)

print("\n" + ("✅ הכל עבר" if all(R) else f"❌ {R.count(False)} כשלים"))
raise SystemExit(0 if all(R) else 1)
