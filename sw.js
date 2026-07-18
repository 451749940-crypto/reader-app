const VER = "v2";
const CACHE = `reader-${VER}`;
const PRE = ["/", "/index.html", "/manifest.json", "/icon.svg"];

self.addEventListener("install", e => {
  e.waitUntil(
    caches.open(CACHE).then(c => c.addAll(PRE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

// Cache-then-network for chapter content, cache-first for app shell
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;

  // App shell: cache first
  if (url.pathname === "/" || url.pathname.endsWith(".html") ||
      url.pathname.endsWith(".json") || url.pathname.endsWith(".svg")) {
    e.respondWith(
      caches.match(e.request).then(cached => cached || fetch(e.request))
    );
    return;
  }

  // Proxy requests: network only (don't cache proxy responses)
  e.respondWith(fetch(e.request));
});
