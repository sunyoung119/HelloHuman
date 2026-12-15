/* 현장사진 바로전송(가칭) — 지휘차 공용폰 Service Worker
   하는 일: 알림을 누르면 이미 열린 /unit 탭에 초점을 주고, 없으면 /unit 을 연다.
   캐시는 하지 않는다(현장 자료를 공용폰에 남기지 않는 원칙). */
'use strict';

self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var target = (event.notification.data && event.notification.data.url) || '/unit';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        var c = list[i];
        var path = '';
        try { path = new URL(c.url).pathname; } catch (e) { path = ''; }
        if ((path === '/unit' || path === '/static/unit.html') && 'focus' in c) return c.focus();
      }
      if (self.clients.openWindow) return self.clients.openWindow(target);
      return undefined;
    })
  );
});
