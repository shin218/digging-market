/*
 * 문의 알림용 서비스 워커 (/sw.js 로 내려감)
 * - 서버가 보낸 푸시를 알림으로 띄우고, 앱 아이콘에 답을 기다리는 문의 수를 붙인다
 * - 알림을 누르면 셀러의 문의 관리 화면을 연다
 * - 페이지 캐시는 하지 않는다 (배포하면 바로 새 화면이 보이도록)
 */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });

self.addEventListener('push', function (event) {
  var data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data && event.data.text() }; }
  var jobs = [
    self.registration.showNotification(data.title || '새 문의', {
      body: data.body || '',
      icon: data.icon,
      tag: data.tag ? data.tag + '-' + Date.now() : undefined,
      data: { url: data.url || '/' },
    }),
  ];
  if (typeof data.badge === 'number' && self.navigator && 'setAppBadge' in self.navigator) {
    jobs.push(data.badge > 0 ? self.navigator.setAppBadge(data.badge) : self.navigator.clearAppBadge());
  }
  event.waitUntil(Promise.all(jobs).catch(function () {}));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var url = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        var c = list[i];
        if ('focus' in c) {
          return c.focus().then(function (w) { return w && 'navigate' in w ? w.navigate(url) : null; })
            .catch(function () { return self.clients.openWindow(url); });
        }
      }
      return self.clients.openWindow(url);
    })
  );
});
