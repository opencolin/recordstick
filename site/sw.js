// Minimal service worker so Chrome/Edge on Mac, Windows, and Android offer native PWA installation.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
