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
