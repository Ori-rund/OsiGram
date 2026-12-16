"""בדיקות _attach_media: סרטון גדול הופך לכרטיס קישור. הרצה: python test_media.py"""
import asyncio, os
os.environ.update(SUPABASE_URL="https://example.invalid", SUPABASE_SERVICE_KEY="k")
from unittest import mock
import telegram_source as ts

R = []
def check(label, got, want):
    ok = got == want; R.append(ok)
    print(f"  {'✓' if ok else '✗'} {label}" + ("" if ok else f"   ← {got!r} != {want!r}"))

class F:  # file
    def __init__(self, mime, size, ext=".mp4"): self.mime_type, self.size, self.ext = mime, size, ext
class C:  # client
    def __init__(self, fail=False): self.fail, self.calls = fail, []
    async def download_media(self, msg, file=None, thumb=None):
        self.calls.append(thumb)
        if self.fail and thumb is None: raise RuntimeError("boom")
        return b"thumb" if thumb is not None else b"video-bytes"
class M:
    def __init__(self, file, client): self.file, self.client, self.id = file, client, 1939

def item(): return {"source_id": "s1", "external_id": "1939", "source_url": "https://t.me/eliya14now/1939", "raw": {}}
MB = 1024 * 1024

async def run():
    with mock.patch.object(ts, "upload_media", side_effect=lambda d, p, c: f"https://cdn/{p}"):
        print("── סרטון גדול מהתקרה ──")
        c = C(); out = await ts._attach_media(M(F("video/mp4", 40 * MB), c), item())
        m = out["raw"]["media"][0]
        check("כרטיס קישור לפוסט", (m["type"], m["href"]), ("video_link", "https://t.me/eliya14now/1939"))
        check("תמונה ממוזערת הועלתה", m.get("url"), "https://cdn/s1/1939_thumb.jpg")
        check("הסרטון עצמו לא הורד", c.calls, [-1])

        print("── סרטון בגודל סביר (עד 25MB) ──")
        c = C(); out = await ts._attach_media(M(F("video/mp4", 20 * MB), c), item())
        m = out["raw"]["media"][0]
        check("הועלה כסרטון רגיל", (m["type"], m["url"]), ("video", "https://cdn/s1/1939.mp4"))

        print("── הורדה נכשלה ──")
        c = C(fail=True); out = await ts._attach_media(M(F("video/mp4", 20 * MB), c), item())
        check("נופל לכרטיס קישור", out["raw"]["media"][0]["type"], "video_link")

        print("── תמונה גדולה ──")
        out = await ts._attach_media(M(F("image/jpeg", 40 * MB, ".jpg"), C()), item())
        check("תמונה גדולה לא הופכת לכרטיס וידאו", out["raw"].get("media"), None)

        print("── בלי קישור לפוסט ──")
        it = item(); it["source_url"] = None
        out = await ts._attach_media(M(F("video/mp4", 40 * MB), C()), it)
        check("אין קישור — אין כרטיס", out["raw"].get("media"), None)

asyncio.run(run())
print("\n" + ("✅ הכל עבר" if all(R) else f"❌ {R.count(False)} כשלים"))
raise SystemExit(0 if all(R) else 1)
