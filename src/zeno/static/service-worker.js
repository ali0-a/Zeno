"use strict";

self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (event.request.mode !== "navigate" || url.origin !== self.location.origin || url.pathname !== "/") return;

  // Only supply an offline page. Chat history, screenshots, and API requests stay on the network.
  event.respondWith(fetch(event.request).catch(() => new Response(`<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Zeno is offline</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light"></head>
<body><main><h1>Zeno is offline</h1><p>Reconnect to the private network and check that Zeno is running on your computer.</p>
<p><a href="/">Try again</a></p></main></body></html>`, {
    headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
      "Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'"},
  })));
});
