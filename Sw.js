/* OSINET-PRO · service worker: מציג התראות Web Push גם כשהאתר סגור.
   הוורקר שולח {title, body, tag, url}; בלחיצה פותחים את הדיווח. */
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'אירוע חדש', {
    body: d.body || '',
    tag: d.tag || 'osinet',        // אותה תגית מחליפה התראה קיימת במקום להכפיל
    icon: '/assets/apple-touch-icon.png',
    badge: '/assets/favicon-64.png',
    ...(d.image ? { image: d.image } : {}),   // תמונה גדולה בהתראה (אם יש; סרטון לא נשלח)
    dir: 'rtl',
    lang: 'he',
    data: { url: d.url || '/' },
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/';
  const m = /[?&]report=([^&]+)/.exec(url);
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    for (const c of list) {
      // אתר כבר פתוח: מעבירים לו הודעה ופותחים את הדיווח בלי לטעון מחדש
      if ('focus' in c) { if (m) c.postMessage({ type: 'open-report', id: decodeURIComponent(m[1]) }); return c.focus(); }
    }
    return self.clients.openWindow(url);
  }));
});
