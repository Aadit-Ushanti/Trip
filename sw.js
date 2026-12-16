/* tripkit service worker */
var CACHE = 'tripkit-v1', MARK = 'tripkit-shell', EXTRA = ['manifest.webmanifest', 'icon-192.png', 'icon-512.png', 'icon-maskable-512.png', 'apple-touch-icon.png'];
function ours(r) { return r && r.ok ? r.clone().text().then(function (t) { return t.indexOf(MARK) > -1; }) : Promise.resolve(false); }
function shell() { return fetch('./', { cache: 'no-store' }).then(function (r) { return ours(r).then(function (ok) { if (!ok) throw new Error('not the kit'); return r; }); }); }
self.addEventListener('install', function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) {
    return shell().then(function (r) { return c.put('./', r); }).then(function () { return c.addAll(EXTRA).catch(function () {}); });
  }).then(function () { return self.skipWaiting(); }));
});
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (e) {
  var req = e.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin || url.pathname.indexOf(new URL('./', self.location).pathname) !== 0) return;
  /* The calendar hand-off: a file this phone made a moment ago, given back as an address so the phone's calendar can read it. */
  if (/\/cal-ok$/.test(url.pathname)) { e.respondWith(new Response(null, { status: 204 })); return; }
  if (/\/Trip\.ics$/.test(url.pathname)) {
    e.respondWith(caches.open(CACHE).then(function (c) { return c.match('Trip.ics'); }).then(function (hit) { return hit || new Response('', { status: 404 }); }));
    return;
  }
  if (req.mode === 'navigate') {
    /* online: take the newest lock screen, but only if it really is ours (public Wi-Fi often answers with its own sign-in page) */
    e.respondWith(caches.open(CACHE).then(function (c) {
      var fresh = Promise.race([shell(), new Promise(function (_, no) { setTimeout(no, 3500); })]).then(function (r) { c.put('./', r.clone()); return r; });
      return fresh.catch(function () { return c.match('./').then(function (hit) { return hit || fetch(req); }); });
    }));
    return;
  }
  e.respondWith(caches.open(CACHE).then(function (c) {
    return c.match(req, { ignoreSearch: true }).then(function (hit) {
      if (hit) return hit;
      return fetch(req).then(function (r) { if (r.ok && !/\.bin$/.test(url.pathname)) c.put(req, r.clone()); return r; });
    });
  }));
});
/* A push always shows something. iPhones show it themselves from the same message; this is for the browsers that hand it to us. */
self.addEventListener('push', function (e) {
  var d = null; try { d = e.data ? e.data.json() : null; } catch (x) {}
  var n = (d && d.notification) || {}, k = (d && d.kit) || {};
  var title = typeof n.title === 'string' && n.title ? n.title.slice(0, 140) : 'Trip Kit';
  var body = typeof n.body === 'string' ? n.body.slice(0, 300) : 'Open the kit for the latest.';
  var opts = { body: body, icon: 'icon-192.png', data: { go: typeof k.go === 'string' ? k.go.slice(0, 40) : '' } };
  if (typeof k.id === 'string' && k.id) opts.tag = k.id.slice(0, 120);
  e.waitUntil(self.registration.showNotification(title, opts));
});
self.addEventListener('notificationclick', function (e) {
  e.notification.close();
  var go = (e.notification.data && e.notification.data.go) || '', base = new URL('./', self.location).href;
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) {
      if (list[i].url.indexOf(base) === 0) { list[i].postMessage({ kit: 'go', go: go }); return list[i].focus ? list[i].focus().catch(function () {}) : null; }
    }
    return self.clients.openWindow(base + '#go-' + encodeURIComponent(go));
  }));
});
