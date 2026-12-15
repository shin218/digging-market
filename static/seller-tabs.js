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
      if (!badge) return;
      badge.textContent = n;
      badge.hidden = n === 0;
    };
    if (list) return apply(list);
    if (!token) return;
    fetch('/api/sellers/' + enc + '/inquiries')
      .then(function (res) { return res.ok ? res.json() : []; })
      .then(apply)
      .catch(function () {});
  };
})();
