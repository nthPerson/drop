/// <reference lib="webworker" />
// The service worker: wiring only. Its rules are in `handlers.ts`. Built on its own as `/sw.js`
// (`vite.sw.config.ts`), served with `Cache-Control: no-cache` so an update is picked up.

import { openIdbOutbox, type OutboxStore } from "../share/idb";
import { cleanCaches, clickTarget, handleFetch, openTarget, shapeNotification, type ClientsLike, type SwDeps } from "./handlers";

declare const self: ServiceWorkerGlobalScope;

let outbox: Promise<OutboxStore> | null = null;
const deps: SwDeps = {
  origin: self.location.origin,
  fetch: (request) => fetch(request),
  caches,
  outbox: {
    put: async (share) => {
      outbox ??= openIdbOutbox().catch((e: unknown) => {
        outbox = null;
        throw e;
      });
      await (await outbox).put(share);
    },
  },
};

self.addEventListener("install", () => {
  void self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(Promise.all([self.clients.claim(), cleanCaches(caches)]));
});

self.addEventListener("fetch", (event) => {
  const answer = handleFetch(event, deps);
  if (answer) event.respondWith(answer);
});

self.addEventListener("push", (event) => {
  let data: unknown = null;
  try {
    data = event.data?.json();
  } catch {
    return;
  }
  const shaped = shapeNotification(data);
  if (shaped) event.waitUntil(self.registration.showNotification(shaped.title, shaped.options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = clickTarget(event.notification.data, self.location.origin);
  event.waitUntil(openTarget(self.clients as unknown as ClientsLike, url));
});
