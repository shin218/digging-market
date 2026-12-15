// 손님 화면(메인·둘러보기): 이 브라우저로 셀러 화면을 연 적이 있으면 "셀러 화면으로" 버튼을 띄운다.
// × 를 누르면 기억해 둔 셀러 링크를 이 브라우저에서 지운다 (폰을 남에게 빌려줄 때 등).
(function sellerReturnButton() {
  let link = null;
  try { link = localStorage.getItem('dm_seller_link'); } catch (e) { return; }
  if (!link || !/^\/sell\?token=[\w%-]+$/.test(link)) return;
  const box = document.createElement('div');
  box.className = 'seller-return';
  box.innerHTML = '<a class="seller-return-go" href="' + link + '">🧑‍🎨 셀러 화면으로</a>'
    + '<button type="button" class="seller-return-forget" aria-label="이 브라우저에서 셀러 링크 잊기">×</button>';
  box.querySelector('.seller-return-forget').addEventListener('click', () => {
    try { localStorage.removeItem('dm_seller_link'); } catch (e) {}
    box.remove();
  });
  document.body.appendChild(box);
})();
