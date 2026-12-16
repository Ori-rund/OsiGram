# OSINET-PRO — הקשר למפתח (Claude Code)

בעלים: Ori Rund (עברית, Asia/Jerusalem). לענות לו בעברית, קצר. אתר חדשות OSINT בעברית.
ארכיטקטורה: 6 ערוצי טלגרם + 2 אתרי חדשות → worker ב-Railway (Python, Telethon) → Supabase (פרויקט peymjlrerncrtjclcpod) → Realtime → `index.html` (קובץ יחיד, Vercel, https://osinet-pro.vercel.app/).
Railway: project 5e17153e-0aef-4338-ad26-a692da6ad959, service 7d860b22-6bfd-41e9-bab8-e4ee840bc533, env 688e3865-cf9e-4ce0-b9f9-eb918792ffea. Push ל-main = פריסה אוטומטית. שמות קבצים תמיד באותיות קטנות (Linux/Vercel רגישים לאותיות).
אין להדפיס/לשמור סודות. VAPID_PRIVATE_KEY נחשף בצ'אט — מומלץ לסובב (ליצור זוג חדש, לעדכן Railway + מפתח ציבורי ב-index.html).

## קו עריכתי
הפיד = רק אירועים מתפרצים שנוגעים לישראלים: שיגורים לישראל, פיגועים (בעיקר יו"ש), ירי ברקע לאומני, אזעקות, חדירות גבול, פגיעה בדמויות ציבור. חסום: ספורט, בידור, מזג אוויר, תאונות, פשיעה אזרחית, כלכלה, ממומן, פוליטיקה, חדשות חוץ בלי עוגן ישראלי, דיווח על אתמול, הצהרות/פרשנות.
`relevance.py`: התאמת גבולות מילה, חסימה קשיחה גוברת על קידום, חוקים גם בטבלת `filter_rules` (נטענים בעליית ה-worker). לקח: מילים רחבות ("מבצע","פרסום","במימון","בחסות") חסמו חדשות אמיתיות — לא להוסיף כאלה. תמיד להריץ: `for f in test_*.py; do python3 $f; done` (סקריפטים, לא pytest; test_push דורש pywebpush).

## מצב נוכחי (16.12.2026)
תוקנו השבוע (ראה היסטוריית git): שגיאת Push גולמית למשתמש (הודעה ידידותית בלבד), סדר כרונולוגי של עדכונים בתוך דיווח (`store._insert_update_line`), כפתור עריכה (`#reportEditBtn`) הועבר למודל הסטטי ליד כפתור הסגירה, מדיניות הפרטיות עודכנה (סעיף "סיכום בינה מלאכותית" + "כתב ויתור כללי"), ונוסף פיצ'ר אילוסטרציית AI (ראה למטה) — **כבוי כברירת מחדל**, לא רץ בפרודקשן עדיין.
נבדק ותקין: קליטת reports חדשים (reports.created_at טרי), `__pycache__` לא בריפו ולא ב-git (כבר מכוסה ב-.gitignore).
טרם נבדק מהסשן הזה (אין גישת רשת לאתר החי מהסביבה שבה Claude רץ): ש-/sw.js מוגש בפרודקשן עם JS MIME בלי 404 — צריך אימות ידני על ידי אורי באתר החי.
הערות: Groq מחזיר 429 הרבה; אין מקורות RSS פעילים בטבלת sources (אתרי חדשות כבויים); CEREBRAS/SAMBANOVA keys לא בשימוש.

## משימות פתוחות
1. אימות ידני: `/sw.js` נטען נקי בפרודקשן (Network tab, לא 404, MIME נכון) ושרישום ה-SW מצליח.
2. איור AI לאירוע — הקוד קיים (`relevance.generate_event_illustration` + `store.generate_illustrations_for_quiet_reports`, נבדק במלואו ב-`test_illustration.py` עם מוק, בלי לצרוך מכסה) אבל **כבוי** (`ENABLE_AI_ILLUSTRATIONS=false`). לפני הפעלה ב-Railway: לבדוק את המכסה היומית של תמונות ב-Gemini (נפרדת מהמכסה הטקסטואלית של הסיווג/סיכום), ולוודא ששם המודל `GEMINI_IMAGE_MODEL` (ברירת מחדל `gemini-3-flash-image`) עדיין נכון/זמין. רק אז להוסיף `ENABLE_AI_ILLUSTRATIONS=true` כמשתנה סביבה ב-Railway.
3. קובץ לוגו שאורי שלח בצ'אט ("תנסה את הקובץ הזה") — טרם נבדק/טופל.

## פרטים טכניים
AI: מאגרי מודלים Groq/Gemini/OpenRouter עם cooldown ל-429, פרומפט קומפקטי, cache. סיכום AI נוצר 30 דקות אחרי העדכון האחרון (`summarize_quiet_reports`). אילוסטרציית AI (כבוי כברירת מחדל, ראה משימות פתוחות) נוצרת 60 דקות אחרי העדכון האחרון לאירוע בלי מדיה (`generate_illustrations_for_quiet_reports`), מסומנת `raw.media[].ai_generated=true`, ונמחקת אוטומטית ברגע שמגיעה מדיה אמיתית (`_drop_ai_illustrations`). מדיה עד 25MB, וידאו גדול → כרטיס `video_link`, ניקוי מדיה אחרי 48 שעות. RPC `get_reports_for_user` ממיין לפי published_at. מנהלים: `admins.role`, RPCs is_owner/promote_admin/remove_admin. Web Push: push.py + sw.js + טבלת push_subscriptions; באנדרואיד להשתמש ב-registration.showNotification.
כללי עבודה: להעלות לגיטהאב ישירות (יש הרשאת push), להריץ בדיקות לפני, לדווח לאורי בעברית בקצרה מה השתנה.
