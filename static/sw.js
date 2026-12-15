/* 현장사진 바로전송(가칭) — 지휘차 공용폰 웹 알림용 Service Worker
   서버에서는 GET /sw.js 로 서빙된다(Service-Worker-Allowed: /).
   캐시는 쓰지 않는다: 현장자료는 공용폰에 남기지 않는다(no-store). */

self.addEventListener("install", function () {
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

// 알림을 누르면 이미 열린 지휘차 탭을 앞으로 가져오고, 없으면 새로 연다.
self.addEventListener("notificationclick", function (event) {
  event.notification.close();

  var data = event.notification.data || {};
  var target;
  try {
    target = new URL(data.url || "/unit", self.location.origin);
  } catch (e) {
    target = new URL("/unit", self.location.origin);
  }
  // 같은 사이트 주소만 연다.
  if (target.origin !== self.location.origin) target = new URL("/unit", self.location.origin);

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        var client = list[i];
        var url = new URL(client.url);
        if (url.origin === target.origin && url.pathname === target.pathname) {
          if (data.item_id) client.postMessage({ type: "focus_item", item_id: data.item_id });
          return client.focus();
        }
      }
      return self.clients.openWindow(target.href);
    })
  );
});
