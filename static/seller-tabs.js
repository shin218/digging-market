// 셀러 화면을 연 브라우저에 셀러 화면 주소를 기억해 둔다 → 손님 화면에서 "셀러 화면으로" 버튼으로 돌아올 수 있게
(function rememberSellerLink() {
  const token = new URLSearchParams(location.search).get('token');
  if (!token) return;
  try { localStorage.setItem('dm_seller_link', `/sell?token=${encodeURIComponent(token)}`); } catch (e) {}
})();

/*
 * 셀러 화면 공통 탭: 상품 등록(/sell) · 내 상품(/my?tab=items) · 문의 관리(/my?tab=inquiries)
 * - 내 상품 탭에는 등록한 상품 수, 문의 관리 탭에는 답을 기다리는 문의 수(숨긴 문의 제외)를 표시한다
 * - /my 안에서는 페이지를 다시 불러오지 않고 패널만 바꾼다 (window.onSellerTab)
 */
(function () {
  var token = new URLSearchParams(location.search).get('token') || '';
  var enc = encodeURIComponent(token);
  var TABS = [
    { key: 'sell', label: '상품 등록', href: '/sell?token=' + enc },
    { key: 'items', label: '내 상품', href: '/my?token=' + enc + '&tab=items' },
    { key: 'inquiries', label: '문의 관리', href: '/my?token=' + enc + '&tab=inquiries' },
  ];
  var current = 'sell';

  function render() {
    var el = document.getElementById('seller-tabs');
    if (!el) return;
    el.innerHTML = TABS.map(function (t) {
      return '<a class="tag selectable' + (t.key === current ? ' active' : '') + '" href="' + t.href +
        '" data-tab="' + t.key + '">' + t.label +
        (t.key === 'items' ? '<span class="tab-count" id="seller-tab-items" hidden></span>' : '') +
        (t.key === 'inquiries' ? '<span class="inquiry-count" id="seller-tab-count" hidden></span>' : '') + '</a>';
    }).join('');
    el.querySelectorAll('a').forEach(function (a) {
      a.addEventListener('click', function (e) {
        var key = a.dataset.tab;
        if (key !== 'sell' && typeof window.onSellerTab === 'function') {
          e.preventDefault();
          window.renderSellerTabs(key);
          window.onSellerTab(key);
          history.replaceState(null, '', a.getAttribute('href'));
        }
      });
    });
    window.refreshInquiryCount();
    window.refreshItemCount();
  }

  window.renderSellerTabs = function (active) {
    current = active;
    render();
  };

  // 상품 수는 중립색 숫자 (문의 수 빨간 배지는 '할 일'이라는 뜻이라 구분)
  window.refreshItemCount = function (items) {
    var apply = function (list) {
      var badge = document.getElementById('seller-tab-items');
      if (!badge) return;
      badge.textContent = list.length;
      badge.hidden = list.length === 0;
    };
    if (items) return apply(items);
    if (!token) return;
    fetch('/api/sellers/' + enc + '/items')
      .then(function (res) { return res.ok ? res.json() : []; })
      .then(apply)
      .catch(function () {});
  };

  window.refreshInquiryCount = function (list) {
    var apply = function (items) {
      var n = items.filter(function (q) { return q.status === 'open' && !q.hidden; }).length;
      var badge = document.getElementById('seller-tab-count');
      if (!badge) { syncAppBadge(n); return; }
      badge.textContent = n;
      badge.hidden = n === 0;
      syncAppBadge(n);
    };
    if (list) return apply(list);
    if (!token) return;
    fetch('/api/sellers/' + enc + '/inquiries')
      .then(function (res) { return res.ok ? res.json() : []; })
      .then(apply)
      .catch(function () {});
  };

  // 홈 화면 앱 아이콘의 숫자도 답을 기다리는 문의 수에 맞춘다 (알림을 허용한 경우에만 보임)
  function syncAppBadge(n) {
    try {
      if (!('setAppBadge' in navigator)) return;
      if (window.Notification && Notification.permission !== 'granted') return;
      (n > 0 ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(function () {});
    } catch (e) {}
  }

  // 이 스크립트는 <head>에서 읽히므로 탭이 화면에 생긴 뒤에 붙인다
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setupPush);
  else setupPush();

  /*
   * 문의 알림(웹 푸시) 안내 줄 — 탭 바로 아래
   * - 아이폰 사파리: 홈 화면에 추가해야 알림을 받을 수 있다고 안내
   * - 알림 가능: [알림 받기] → 허용하면 서버에 구독 저장
   * - 켜짐: [테스트] 로 직접 확인 / 차단됨: 휴대폰 설정에서 켜라고 안내
   */
  function setupPush() {
    if (!token) return;
    var ua = navigator.userAgent;
    var isIOS = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
    var standalone = navigator.standalone === true ||
      (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
    var supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
    var box, registration = null, publicKey = null;

    function mount() {
      var tabs = document.getElementById('seller-tabs');
      if (!tabs) return false;
      box = document.createElement('div');
      box.className = 'push-box';
      box.hidden = true;
      tabs.insertAdjacentElement('afterend', box);
      return true;
    }

    function show(html, cls) {
      box.className = 'push-box' + (cls ? ' ' + cls : '');
      box.innerHTML = html;
      box.hidden = false;
    }

    function storeGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
    function storeSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }

    function keyBytes(b64) {
      var pad = '='.repeat((4 - (b64.length % 4)) % 4);
      var raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
      var out = new Uint8Array(raw.length);
      for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
      return out;
    }

    function save(sub) {
      return fetch('/api/sellers/' + enc + '/push', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(sub.toJSON()),
      }).then(function (res) { if (!res.ok) throw new Error('save'); });
    }

    function renderOff() {
      show('<span>🔔 새 문의가 오면 폰으로 알려드릴게요</span>' +
        '<button type="button" class="push-btn" id="push-on">알림 받기</button>');
      document.getElementById('push-on').addEventListener('click', turnOn);
    }

    function renderOn() {
      show('<span>🔔 문의 알림 켜짐</span>' +
        '<button type="button" class="push-link" id="push-test">테스트 알림</button>', 'is-on');
      document.getElementById('push-test').addEventListener('click', function () {
        var btn = this;
        btn.disabled = true;
        btn.textContent = '보내는 중…';
        fetch('/api/sellers/' + enc + '/push/test', { method: 'POST' })
          .then(function (res) { return res.ok ? '보냈어요 ✓' : '실패 · 다시 켜주세요'; })
          .catch(function () { return '실패 · 다시 켜주세요'; })
          .then(function (msg) {
            btn.textContent = msg;
            setTimeout(function () { btn.disabled = false; btn.textContent = '테스트 알림'; }, 4000);
          });
      });
    }

    function renderDenied() {
      show('<span>🔕 알림이 꺼져 있어요. 휴대폰 <b>설정 → 알림</b>에서 이 앱의 알림을 켜주세요</span>', 'is-muted');
    }

    function renderIOSGuide() {
      if (storeGet('dm_push_guide_closed') === '1') return;
      show('<span>🔔 문의 알림을 받으려면 공유 버튼 <b>□↑</b> → <b>홈 화면에 추가</b> 후, ' +
        '<b>홈 화면 아이콘</b>으로 열어주세요</span>' +
        '<button type="button" class="push-close" aria-label="닫기">×</button>', 'is-guide');
      box.querySelector('.push-close').addEventListener('click', function () {
        storeSet('dm_push_guide_closed', '1');
        box.hidden = true;
      });
    }

    function turnOn() {
      var btn = document.getElementById('push-on');
      if (!registration || !publicKey) return;
      btn.disabled = true;
      // 아이폰은 버튼을 누른 그 순간에 subscribe를 불러야 허용 창이 뜬다 (await 없이 바로)
      registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(publicKey) })
        .then(save)
        .then(function () { renderOn(); window.refreshInquiryCount(); })
        .catch(function () {
          if (Notification.permission === 'denied') return renderDenied();
          btn.disabled = false;
          btn.textContent = '다시 시도';
        });
    }

    if (!mount()) return;
    if (!supported) {
      if (isIOS && !standalone) renderIOSGuide();
      return;
    }
    if (Notification.permission === 'denied') return renderDenied();

    Promise.all([
      navigator.serviceWorker.register('/sw.js').then(function () { return navigator.serviceWorker.ready; }),
      fetch('/api/push/public-key').then(function (res) { return res.json(); }),
    ]).then(function (r) {
      registration = r[0];
      publicKey = r[1].key;
      return registration.pushManager.getSubscription();
    }).then(function (sub) {
      if (sub && Notification.permission === 'granted') {
        save(sub).catch(function () {});  // 서버에서 지워졌을 수도 있으니 다시 저장 (같은 주소면 덮어씀)
        renderOn();
      } else {
        renderOff();
      }
    }).catch(function () {});
  }
})();
