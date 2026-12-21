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

  // 안드로이드 크롬: '앱 설치' 조건(한 번 이상 터치 + 30초 이상 머묾 등)이 채워지면 이 이벤트가 온다.
  // 크롬이 알아서 띄우는 작은 배너는 잘 안 보이므로, 받아 두었다가 우리 버튼으로 설치 창을 띄운다
  var installPrompt = null;
  window.addEventListener('beforeinstallprompt', function (e) {
    e.preventDefault();
    installPrompt = e;
    if (typeof window.onInstallReady === 'function') window.onInstallReady();
  });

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
    var isAndroid = /Android/.test(ua);
    // 카톡·인스타 등 앱 안의 브라우저에서는 홈 화면 추가도, 알림도 안 된다
    var inApp = /KAKAOTALK/i.test(ua) ? 'kakao' : (/Instagram|FBAN|FBAV|NAVER\(inapp|Line\//.test(ua) ? 'other' : '');
    var box, installBox, registration = null, publicKey = null;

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

    function sameKey(sub) {
      try {
        var used = sub.options && sub.options.applicationServerKey;
        if (!used) return true;  // 알 수 없으면 일단 믿는다
        var a = new Uint8Array(used), b = keyBytes(publicKey);
        if (a.length !== b.length) return false;
        for (var i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
        return true;
      } catch (e) { return true; }
    }

    function resetSubscription() {
      if (!registration) return renderOff();
      registration.pushManager.getSubscription()
        .then(function (sub) { return sub ? sub.unsubscribe() : null; })
        .catch(function () {})
        .then(renderOff);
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
          .then(function (res) {
            if (res.ok) return '보냈어요 ✓';
            return res.json().then(function (j) {
              var reason = j && j.detail && j.detail.reason;
              // 구독이 없어졌으면(404/410·구독 없음) 다시 켤 수 있게 '알림 받기'로 돌아간다
              if (!reason || /404|410|구독 없음/.test(reason)) {
                resetSubscription();
                return null;
              }
              return '실패 (' + reason + ')';
            });
          })
          .catch(function () { return '실패 · 잠시 후 다시'; })
          .then(function (msg) {
            if (msg === null) return;
            btn.textContent = msg;
            setTimeout(function () { btn.disabled = false; btn.textContent = '테스트 알림'; }, 6000);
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

    function renderInApp() {
      var appName = inApp === 'kakao' ? '카카오톡' : '이 앱';
      if (isAndroid) {
        show('<span>🔔 ' + appName + ' 안에서는 문의 알림을 켤 수 없어요. <b>크롬</b>으로 열어주세요</span>' +
          '<button type="button" class="push-btn" id="open-chrome">크롬으로 열기</button>', 'is-guide');
        document.getElementById('open-chrome').addEventListener('click', function () {
          var here = location.href;
          location.href = inApp === 'kakao'
            ? 'kakaotalk://web/openExternal?url=' + encodeURIComponent(here)
            : 'intent://' + here.replace(/^https?:\/\//, '') + '#Intent;scheme=https;package=com.android.chrome;end';
        });
      } else {
        show('<span>🔔 ' + appName + ' 안에서는 문의 알림을 켤 수 없어요. ' +
          (inApp === 'kakao' ? '오른쪽 아래 <b>⋯</b> 또는 <b>공유</b> 버튼 → ' : '메뉴 → ') +
          '<b>Safari로 열기</b> 후 홈 화면에 추가해주세요</span>', 'is-guide');
      }
    }

    // 안드로이드: 홈 화면에 앱으로 추가하는 줄 (설치 창을 띄울 수 있으면 버튼, 아니면 크롬 메뉴 안내)
    function renderInstall() {
      if (!isAndroid || standalone || inApp) return;
      if (storeGet('dm_install_closed') === '1') return;
      if (!installBox) {
        installBox = document.createElement('div');
        installBox.className = 'push-box is-install';
        box.insertAdjacentElement('afterend', installBox);
      }
      installBox.hidden = false;
      if (installPrompt) {
        installBox.innerHTML = '<span>📲 홈 화면에 앱으로 추가하면 아이콘에 새 문의가 표시돼요</span>' +
          '<button type="button" class="push-btn" id="do-install">추가</button>';
        document.getElementById('do-install').addEventListener('click', function () {
          var ev = installPrompt;
          installPrompt = null;
          ev.prompt();
          ev.userChoice.then(function (r) { if (r.outcome === 'accepted') installBox.hidden = true; })
            .catch(function () {});
        });
      } else {
        installBox.innerHTML = '<span>📲 앱처럼 쓰려면 크롬 메뉴 <b>⋮</b> → <b>홈 화면에 추가</b>(또는 앱 설치)</span>' +
          '<button type="button" class="push-close" aria-label="닫기">×</button>';
        installBox.querySelector('.push-close').addEventListener('click', function () {
          storeSet('dm_install_closed', '1');
          installBox.hidden = true;
        });
      }
    }

    if (!mount()) return;
    if (inApp) return renderInApp();
    window.onInstallReady = renderInstall;
    renderInstall();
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
        if (!sameKey(sub)) {
          // 예전 알림 키로 만든 구독이면 서버가 보낼 수 없다 → 지우고 다시 받게 한다
          return sub.unsubscribe().catch(function () {}).then(renderOff);
        }
        save(sub).catch(function () {});  // 서버에서 지워졌을 수도 있으니 다시 저장 (같은 주소면 덮어씀)
        renderOn();
      } else {
        renderOff();
      }
    }).catch(function () {});
  }
})();
