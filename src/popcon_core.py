"""팝콘D플레이 취소표 감시 프로그램 (기간 전체 감시 + 최우선 회차, 결제는 직접)

창에서 날짜/시간/간격을 정하고
  [1. 브라우저 열기] → 브라우저에서 직접 로그인
  [2. 감시 시작]     → 정해진 간격마다 회차 상태 확인
예매 가능해 보이면 (옵션) 회차 → [예매하기] → 수량 1 → [결제하기] → 결제 화면 약관 체크 → [₩0 결제하기]까지
누르고, 소리 + 팝업으로 알린다. 0원이 아니면 결제 단계는 누르지 않고 사용자에게 넘긴다.
보안 확인('로봇이 아닙니다')이 뜨면 우회하지 않고 멈춘다.
"""
import ctypes
import datetime
import json
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

# exe로 실행해도 사용자 PC에 설치된 Playwright 브라우저를 쓰도록
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH",
                      str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"))

from playwright.sync_api import sync_playwright  # noqa: E402

import snap  # noqa: E402  예상 밖 화면 저장

BASE = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
PROFILE = BASE / "browser_profile"
LOG_FILE = BASE / "감시기록.txt"
DEFAULT_URL = "https://www.popcondplay.com/reserve/view/124"   # 2차 사전예약 (12/11~1/10). 1차는 121
MIN_INTERVAL = 0.05    # 회차 목록 요청 간격의 최소값 (12/9 0.3 → 0.15 → 0.05, 모두 가원 님 요청). 0.3은 12/8 약 23만 번에 실패 3번,
                       # 0.15는 12/9 16:38~18:00 막힘 없음. 0.05는 보안 확인 위험이 커서 잠깐 쓰는 용도
IS_SHARE = (Path(__file__).resolve().parent / ".배포판").exists()   # 배포판(exe가 소스코드를 풀 때 .배포판 파일을 만듦)
POLL_BUDGET = 1.0      # 빠른 확인(TURNS_JS의 opt) 한 번에 창 안에서 목록을 되풀이해 부르는 시간(초). 새로 열린 회차가 보이면 그 즉시 끝
POLL_BUDGET_HOLD = 0.5   # 열어 둔 예매 화면(holds)이 있을 때는 [결제하기]를 제때 누르도록 짧게
TELL_SEC = 300         # 같은 회차의 텔레그램은 이 시간(초)에 한 번만
# 취소표가 나오면 다른 사람이 먼저 잡아 '결제 중'이 되는 일이 많다. 그동안 사이트엔 회차가 열려 보이지만
# 누르면 '잔여 좌석수가 부족합니다'가 뜬다. 그 사람이 결제를 안 하고 시간이 지나면 자리가 다시 풀리므로
# 그런 회차는 쉬지 않고 이 간격(초)마다 다시 눌러 본다. 매진으로 바뀌면(그 사람이 결제를 마침) 그만둔다.
HELD_RETRY_SEC = 3
# 결제 중인 회차는 놓친 예매 화면을 닫지 않고 열어 둔 채, 감시하는 틈틈이 이 간격(초)마다 [결제하기]만 다시 누른다.
# (회차 창 → [예매하기] → 수량을 처음부터 다시 하는 것보다 훨씬 빠르다)
HOLD_PRESS_SEC = 1.0
HOLD_MAX = 2           # 이렇게 열어 둘 예매 화면 수
# 내 계정이 이미 잡고 있는 회차('회차당 1매' 안내, 2026-12-09 15:19 19:00): 사이트 선점은 최대 8분.
# 결제 화면을 잃었으면 그 자리가 풀리는 순간 다시 잡도록 예매 화면을 열어 두고 [결제하기]를 계속 누른다.
# 언제 잡았는지 알면(누른 때 + 8분) 그 앞뒤로는 OWN_FAST_SEC마다 누른다 (다른 봇은 풀린 뒤에야 안다).
PREEMPT_SEC = 8 * 60
OWN_FAST_SEC = 0.2
OWN_FAST_BEFORE, OWN_FAST_AFTER = 5, 30
OWN_RE = re.compile(r"1\s*매")
# 날짜를 누를 때마다 사이트에서 회차를 새로 불러오면, 회차 창을 매번 닫았다 열지 않고 날짜만 다시 누른다.
# 그래도 이 시간(초)마다 한 번은 창을 새로 연다 (로그인·보안 확인 확인용)
REOPEN_SEC = 30
# 회차 목록을 창 안에서 바로 부르는 동안에는 창을 새로 여는 간격을 늘린다 (새로 여는 2초 동안은 확인을 못 한다).
# 로그인이 풀리면 바로 부르기가 실패해서 그때 창을 새로 연다.
API_REOPEN_SEC = 300   # 창을 새로 여는 2초 동안은 못 본다 → 2분마다(하루 720번, 1.7%) 대신 5분마다. 로그아웃은 목록 요청 실패로도 알 수 있다
# 바로 불러오기가 실패해 예전 방식으로 돌아간 뒤 다시 시도하기까지 (실패가 이어지면 두 배씩, 최대 API_RETRY_MAX)
API_RETRY_SEC = 60
API_RETRY_MAX = 600
# 회차와 상관없는 요청(통계·광고·채팅 등)을 보내는 주소
NOT_DATA_HOSTS = ("google", "doubleclick", "facebook", "kakao", "wcs.naver", "clarity", "hotjar", "datadog",
                  "sentry", "channel.io", "criteo", "adsrvr", "branch.io", "amplitude", "mixpanel", "braze")
MAIN_REUSE_SEC = 30    # 예약 페이지는 이 시간(초)마다만 새로 불러오고, 그 사이엔 떠 있는 페이지에서 [더보기]만 누른다
SLOW_SEC = 12          # 한 번 확인이 이보다 오래 걸리면 어디가 느린지 기록
SOLD_OUT_WORDS = ("매진", "마감", "불가", "없음", "sold")


def slot_time(text):
    """회차 글자(예: '2026.12.04(금) 14:30')에서 시작 시각 (14, 30). 못 읽으면 None."""
    m = re.findall(r"(\d{1,2}):(\d{2})", text or "")
    return (int(m[-1][0]), int(m[-1][1])) if m else None


def time_rank(cfg, text):
    """원하는 시간 안에서의 순위 (0 = 가장 먼저). 원하는 시간이 아니면 None.
    '그 밖의 아무 시간이나'를 켰으면 목록 밖 시간은 목록 뒤 순위. (2026-12-03 요청: 네이버처럼 원하는 시간대만 예매)"""
    times = cfg.get("times") or []
    t = slot_time(text)
    # 날짜별 마지막 시간 (2026-12-10 가원 님 요청: 금요일은 전체, 토요일은 17:30 전만). 그 날짜는 이 시각까지만 (포함)
    until = cfg.get("day_until") or {}
    if until and t:
        m = re.search(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", text or "")
        if m:
            lim = until.get(datetime.date(int(m[1]), int(m[2]), int(m[3])))
            if lim and t > lim:
                return None
    if t in times:
        return times.index(t)
    return len(times) if cfg.get("any_time") else None



def times_label(cfg):
    names = [f"{h}:{m:02d}" for h, m in cfg.get("times") or []]
    if cfg.get("any_time"):
        names.append("그 밖의 아무 시간" if names else "아무 시간이나")
    return " → ".join(names)

# 알림 (텔레그램·디스코드 중 secret_config.py에 설정된 곳으로. 없으면 알림만 꺼진다)
def send_telegram(text, source="팝콘"):
    """텔레그램·디스코드로 메시지를 보낸다. 실패해도 감시는 계속되도록 결과만 돌려준다.
    맨 앞에 [출처]를 붙여 어느 감시에서 온 알림인지 바로 알 수 있게 한다 (메가박스도 이 함수를 쓴다)."""
    from tg_send import notify
    if source:
        text = f"[{source}] {text}"
    return notify(text)


DAY_FAIL_MAX = 3          # 다른 날짜는 되는데 한 날짜만 이만큼 연속 안 눌리면
DAY_SKIP_SEC = 10 * 60    # 그 날짜는 이만큼 건너뛴다 (그 뒤 다시 확인)
RELOGIN_SEC = 2 * 60      # 로그인이 풀려 기다리는 동안 저장된 아이디로 자동 로그인을 다시 해 보는 간격 (12/9 가원 님 요청 10분 → 2분: 23:15 자동 로그인 실패 뒤 10분 동안 감시가 멈춤)
HELD_LOG_SEC = 60         # 결제 중 회차만 다시 눌러 보는 동안(그 바퀴는 기록이 없음) 이 간격으로 한 줄 남긴다

LOST_RE = re.compile(r"좌석\s*수가\s*부족|잔여.*부족|매진|마감")     # 다른 사람이 먼저 잡았을 때의 안내

# 예매 1단계(/order/quantity/view): 입장티켓 1 → [선택완료] → 가격/매수 1. 페이지 안에서 한 번에 진행한다.
# 돌려주는 값: 'ok' 또는 멈춘 이유
TICKET_JS = """async () => {
  const wait = async (f, ms) => { const end = Date.now() + ms; for (;;) { const r = f(); if (r) return r;
    if (Date.now() > end) return null; await new Promise(r => setTimeout(r, 20)); } };
  // 그 목록의 첫 수량칸을 1로. [+]를 누르지 않고 값을 직접 넣는다:
  // 사이트는 수량칸을 seat-grade 응답 때 그리지만 [+] 동작은 receive 응답 뒤에야 붙인다 → 그 사이에 누르면 아무 일도
  // 없어서 예전엔 400ms를 그냥 기다렸다 (2026-12-08 15:44, 12-09 00:15 놓친 기록의 0.4초 공백이 이것).
  // [선택완료]·[결제하기]는 칸의 값만 읽으므로 직접 넣어도 똑같다 (사이트 [+]도 값만 1 올린다).
  const setOne = async (sel, ms) => {
    const inp = await wait(() => document.querySelector(sel + ' input.form-quantity-input'), ms);
    if (!inp) return 'none';
    if (inp.value === '0' || inp.value === '') {
      inp.value = '1';
      inp.dispatchEvent(new Event('change', {bubbles: true}));
    }
    return inp.value;
  };
  if (!await wait(() => document.querySelector('#orderSeatGradeList'), 10000)) return '예매 수량 화면이 아니에요';
  let v = await setOne('#orderSeatGradeList', 10000);
  if (v !== '1') return '입장티켓 수량을 1로 못 바꿨어요 (' + v + ')';
  const price = 'div[name=orderPriceDiv] ul.order-price-list';
  for (let k = 0; k < 3 && !document.querySelector(price); k++) {
    const b = document.querySelector('#seatGradeSelectBtn');
    if (!b) return '[선택완료]를 못 찾았어요';
    if (b.classList.contains('btn-primary')) b.click();      // 누르고 나면 [초기화]로 바뀐다 → 다시 누르면 안 됨
    await wait(() => document.querySelector(price), 5000);
  }
  v = await setOne(price, 3000);
  if (v !== '1') return '가격/매수를 1로 못 바꿨어요 (' + v + ')';
  // 티켓 수령 방법(receive 응답)이 있어야 [결제하기] 성공 뒤 사이트가 주문 정보를 만든다 → 없으면 잠깐 기다린다
  await wait(() => document.querySelector('#ticketReceiveList input[type=radio]'), 3000);
  const radios = [...document.querySelectorAll('#ticketReceiveList input[type=radio]')];
  if (radios.length && !radios.some(r => r.checked)) radios[0].click();
  return 'ok';
}"""


# 결제 화면(/payment): 필수 약관 체크 → '₩0 결제하기'. 0원이 아니면 누르지 않는다.
# 돌려주는 값: 'ok' 또는 멈춘 이유
FINISH_JS = """async () => {
  const wait = async (f, ms) => { const end = Date.now() + ms; for (;;) { const r = f(); if (r) return r;
    if (Date.now() > end) return null; await new Promise(r => setTimeout(r, 30)); } };
  const boxes = await wait(() => { const b = [...document.querySelectorAll('#ul_paymentTerms input[type=checkbox]')];
    return b.length ? b : null; }, 10000);              // 약관 목록은 화면이 뜬 뒤에 따로 불러온다
  if (!boxes) return '약관 체크박스를 못 찾았어요';
  for (const b of boxes) if (!b.checked) b.click();
  await new Promise(r => setTimeout(r, 150));
  if (boxes.some(b => !b.checked && b.dataset.essentiality === 'Y')) return '필수 약관이 체크되지 않았어요';
  const btn = [...document.querySelectorAll('.buy-btn-container button')].find(e => e.textContent.includes('결제하기'))
    || [...document.querySelectorAll('button')].find(e => /결제하기/.test(e.textContent));
  if (!btn) return '[결제하기] 버튼을 못 찾았어요';
  const t = btn.textContent.replace(/\\s+/g, '');
  if (!/[₩￦]0결제하기/.test(t)) return '0원이 아니라서 누르지 않았어요 (' + t + ')';
  setTimeout(() => btn.click(), 0);
  return 'ok';
}"""

# 예매 1단계 화면의 [결제하기]를 누른다 (안내창이 떠도 여기서 멈추지 않게 클릭은 따로)
PRESS_PAY_JS = """() => { const b = document.querySelector('#goPaymentBtn') ||
    [...document.querySelectorAll('button')].find(e => e.textContent.trim() === '결제하기');
    if (!b) return false; setTimeout(() => b.click(), 0); return true; }"""

# 수량 화면이 뜨자마자 화면 안에서 바로 [입장티켓 1 → 선택완료 → 가격/매수 1 → (0원이면) 결제하기]를 진행한다.
# 2026-12-08 15:44 놓친 기록: 수량 화면 준비(0.19초) 뒤 우리가 [선택완료]를 누르기까지 0.42초가 비었다
# (파이썬이 새 탭을 찾고 → 화면 로드를 기다리고 → 스크립트를 넣는 왕복). 그사이 다른 사람이 먼저 선점했다.
# 예매하기 직전에 회차 창의 sessionStorage에 '__pdAuto'(시각)를 남기면, 새 탭이 그 값을 물려받아 스스로 시작한다.
# 결과는 window.__pdAuto (Promise): 'pressed'(결제하기 누름) / 'ok'(1장까지 고름, 0원이 아님) / 멈춘 이유.
AUTO_QTY_JS = """(() => {
  window.__pdDiag = (window.__pdDiag ? window.__pdDiag + '>' : '') + (location.pathname || location.href);
  const go = () => {              // 수량 화면이 아니면 false
    if (window.__pdAuto) return true;
    if (location.pathname !== '/order/quantity/view') return false;
    // 2026-12-09 실사이트에서 자동 진행이 안 됐다: 새 탭이 sessionStorage를 안 물려받는 것으로 보여 localStorage도 본다
    let t = 0;
    try { t = +sessionStorage.getItem('__pdAuto') || +localStorage.getItem('__pdAuto');
          sessionStorage.removeItem('__pdAuto'); localStorage.removeItem('__pdAuto'); }
    catch (e) { window.__pdDiag += ' 저장소오류'; return true; }
    if (!t || Date.now() - t > 15000) { window.__pdDiag += ' 표시없음(' + t + ')'; return true; }
    window.__pdDiag += ' 시작';
    window.__pdAuto = (async () => {
      const r = await (__TICKET__)();
      if (r !== 'ok') return r;
      const nums = [...document.body.innerText.matchAll(/[₩￦]\\s*([\\d,]+)|([\\d,]+)\\s*원/g)]
        .map(m => (m[1] || m[2]).replace(/,/g, '')).filter(s => s !== '').map(Number);
      if (!nums.length || nums.some(n => n)) return 'ok';        // 0원이 아니면 결제하기는 사람이
      return (__PAY__)() ? 'pressed' : 'ok';
    })().catch(e => '자동 진행 오류: ' + e);
    return true;
  };
  if (go() || location.href !== 'about:blank') return;
  // 새 탭은 about:blank로 먼저 열리고, 크롬은 같은 창(window)을 그대로 써서 수량 화면을 띄운다 → 이 스크립트가
  // 다시 실행되지 않는다. 그래서 about:blank에서 주소가 바뀌는 순간을 지켜보다가 시작한다 (타이머는 이어서 돈다).
  const end = Date.now() + 15000;
  const iv = setInterval(() => {
    if (location.href === 'about:blank') { if (Date.now() > end) clearInterval(iv); return; }
    clearInterval(iv);
    go();
  }, 5);
})();""".replace("__TICKET__", TICKET_JS).replace("__PAY__", PRESS_PAY_JS)
# on: 두 저장소에 다 남긴다. off: 회차 창의 sessionStorage만 지운다 (localStorage는 새 탭과 같이 쓰므로 새 탭이 읽기
# 전에 지우면 안 된다 — 15초가 지나면 어차피 무시된다)
AUTO_FLAG_JS = """(on) => { try { if (on) { const t = String(Date.now()); sessionStorage.setItem('__pdAuto', t);
    localStorage.setItem('__pdAuto', t); } else sessionStorage.removeItem('__pdAuto'); } catch (e) {} }"""

# 사이트가 화면 안에 띄우는 안내(알림 상자)의 글
ALERTS_JS = """() => [...document.querySelectorAll('.alert-container')]
  .filter(e => { const s = getComputedStyle(e); return e.classList.contains('is-active') || (s.display !== 'none'
    && s.visibility !== 'hidden' && s.opacity !== '0' && e.getClientRects().length); })
  .map(e => e.innerText.trim().replace(/\\s+/g, ' ')).filter(Boolean).join(' / ')"""

# 새 탭이 열리면 크롬이 최소화된 창을 올려 버린다 → 최소화 중에는 새 탭 대신 같은 탭에서 이동하게
SAME_TAB_JS = """() => {
  if (window.__same) return; window.__same = 1;
  window.open = (u, n) => { if (n && !String(n).startsWith('_')) window.name = n;
    if (u && u !== 'about:blank') location.href = u; return window; };
  const self_ = e => { if (e && e.target && e.target !== window.name) e.target = '_self'; };
  const sub = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () { self_(this); return sub.call(this); };
  document.addEventListener('submit', e => self_(e.target), true);
  document.addEventListener('click', e => { const a = e.target.closest && e.target.closest('a[target]'); if (a) self_(a); }, true);
}"""

# 회차 창이 열릴 때 한 번 부르는 회차 목록 주소를 창 안에서 직접 다시 부른다 (2026-12-07).
# 날짜를 눌러도 회차를 새로 불러오지 않는 사이트라, 예전엔 매번 창을 닫았다 열어 한 번 확인에 2초가 걸렸다
# (그중 창 열기 1.8초). 12/7 15:47 12일 12:00 취소표를 0.9초 차이로 놓쳤다.
# 돌려주는 값: [{seq, text, open, day, cancel}] (text는 회차 버튼 글자와 같다). 못 부르면 문자열(이유).
TURNS_JS = """async ([req, opt]) => {
  if (typeof params === 'undefined' || typeof foCommonJs === 'undefined') return '회차 창이 아니에요';
  if (!params.partnerCode) return '회차 창이 아직 다 안 떴어요';
  // 사이트가 쓰는 주소 (2026-12-07에 비지정석은 /api/public/... → /api/product/... 로 바뀜). 기록이 없을 때만 쓴다.
  const urls = params.salePatternCode == '1'
    ? ['/api/product/ticket/turn/info', '/api/public/product/ticket/turn/info']
    : ['/api/public/product/ticket/turn/seat/info', '/api/product/ticket/turn/seat/info'];
  // 사이트의 $.get과 똑같이 보낸다: 주소는 창이 열릴 때 사이트가 실제로 보낸 주소를 그대로 다시 쓰고,
  // 머리말은 $.ajaxSetup의 것(Authorization 등)만 붙인다. GET에는 Content-Type을 붙이지 않는다(jQuery도 안 붙임).
  // (2026-12-07 16:24·16:47: 직접 만든 주소/머리말로 보냈더니 '400 시스템이용중 장애' → 예전 방식으로 돌아갔다)
  // req: 창이 열릴 때 사이트가 실제로 보낸 요청(주소·머리말)을 브라우저 단에서 기록해 둔 것 (watch_site_req)
  // 목록 가볍게 읽기 (2026-12-09 23:40): 목록은 상품 전체 584회차, 풀면 4.2MB라 받을 때마다 통째로 읽으면(JSON) 창이 바빠진다.
  // 혼자 받으면 0.055~0.077초인데 0.05초 간격으로 감시하면 평균 0.12~0.16초였다 (답이 와도 앞 답 읽기를 기다림).
  // 그래서 감시 중엔 글자에서 '"soldOutYn":"' 표시만 훑어 세고, 열림(N)이 있으면 그 회차 부분만 읽는다.
  // 나머지 값은 10초마다 한 번 통째로 읽어 둔 것을 쓴다. 표시 수가 안 맞거나 모르는 회차가 나오면 통째로 읽는다.
  const fast = !!(opt && opt.fast !== false);
  const MK = '"soldOutYn":"';
  const marks = (x, all) => {
    let y = 0; const ns = [];
    for (let i = x.indexOf(MK); i >= 0; i = x.indexOf(MK, i + 13)) {
      const c = x.charCodeAt(i + 13);
      if (all) all.push(i);
      if (c === 89) y++; else if (c === 78) ns.push(i);
    }
    return {y, ns};
  };
  const dkey = fast ? (opt.days || []).join(',') : '';
  const recEnd = (x, s) => {        // s의 '{'와 짝이 맞는 '}' 위치 (따옴표 안은 건너뜀)
    let d = 0, str = false;
    for (let k = s; k < x.length; k++) {
      const c = x.charCodeAt(k);
      if (str) { if (c === 92) k++; else if (c === 34) str = false; }
      else if (c === 34) str = true; else if (c === 123) d++; else if (c === 125 && --d === 0) return k;
    }
    return -1;
  };
  const quick = x => {
    const C = window.__pcFast;
    if (!C || Date.now() - C.t > 10000 || Math.abs(x.length - C.len) > 50000) return null;
    const {y, ns} = marks(x);
    if (y + ns.length !== C.marks) return null;
    const open = new Set(), recs = [];
    for (const i of ns) {
      const s = x.lastIndexOf(C.head, i);
      if (s < 0) return null;
      const e = recEnd(x, s);
      if (e < i) return null;
      let t; try { t = JSON.parse(x.slice(s, e + 1)); } catch (err) { return null; }
      if (!t || t.soldOutYn !== 'N' || !C.bySeq.has(t.turnSequence)) return null;
      open.add(t.turnSequence); recs.push(t);
    }
    window.__pcRaw = recs;       // (확인용) 열린 회차의 값 (통째로 읽은 때는 전체)
    window.__pcQuick = (window.__pcQuick || 0) + 1;
    return open.size ? C.closed.map(r => open.has(r.seq) ? Object.assign({}, r, {open: true}) : r) : C.closed;
  };
  // 원하는 날짜 회차까지만 받아 보고 정하기 (2026-12-09 23:50): 목록은 날짜순이라 12/11~12/13 같은 원하는 날짜는 앞쪽 10%쯤에 있다.
  // 지난번 통째로 읽을 때 원하는 회차의 '"soldOutYn":"' 자리(글자 위치)를 적어 두고, 받는 중에 거기까지 오면 그 자리만 보고
  // 나머지는 받지 않는다. 자리가 하나라도 안 맞으면(앞쪽 값 길이가 바뀐 등) 끝까지 받아 예전처럼 읽고 자리를 다시 적는다.
  const quickHead = (x, C) => {
    const open = new Set(), recs = [];
    for (const w of C.want) {
      if (!x.startsWith(MK, w.off) || !x.startsWith(w.sig, w.soff)) return null;
      const c = x.charCodeAt(w.off + 13);
      if (c === 78) {
        let t; try { t = JSON.parse(x.slice(w.s, w.e + 1)); } catch (err) { return null; }
        if (!t || t.soldOutYn !== 'N' || t.turnSequence !== w.seq) return null;
        open.add(w.seq); recs.push(t);
      } else if (c !== 89) return null;
    }
    window.__pcRaw = recs;
    window.__pcHead = (window.__pcHead || 0) + 1;
    return open.size ? C.closed.map(r => open.has(r.seq) ? Object.assign({}, r, {open: true}) : r) : C.closed;
  };
  const readBody = async r => {
    const C = window.__pcFast;
    if (!(C && C.want && C.daysKey === dkey && Date.now() - C.t < 10000 && r.body && r.body.getReader))
      return {x: await r.text()};
    const rd = r.body.getReader(), dec = new TextDecoder();
    let x = '';
    for (;;) {
      if (x.length >= C.wantEnd) {
        const q = quickHead(x, C);
        if (q) { rd.cancel().catch(() => {}); return {rows: q}; }
        C.want = null;                   // 자리가 바뀌었다 → 다음에 통째로 읽을 때(10초 안)까지는 끝까지 받아 훑어본다
        window.__pcHeadMiss = (window.__pcHeadMiss || 0) + 1;
        break;
      }
      const {done, value} = await rd.read();
      if (done) break;
      x += dec.decode(value, {stream: true});
    }
    for (;;) { const {done, value} = await rd.read(); if (done) break; x += dec.decode(value, {stream: true}); }
    return {x: x + dec.decode()};
  };
  const learn = (x, data, rows) => {
    window.__pcFast = null;
    if (!data.length || !data[0] || typeof data[0] !== 'object') return;
    const head = '{"' + Object.keys(data[0])[0] + '":';
    const all = [];
    const {y, ns} = marks(x, all);
    const yy = data.filter(t => t.soldOutYn === 'Y').length, nn = data.filter(t => t.soldOutYn === 'N').length;
    if (y !== yy || ns.length !== nn || x.indexOf(head) < 0) { window.__pcFastOff = `표시 수가 달라요 (글자 ${y}/${ns.length}, 값 ${yy}/${nn})`; return; }
    // 원하는 날짜 회차들의 자리 (모든 회차에 표시가 하나씩 있을 때만)
    let want = null, wantEnd = 0;
    if (all.length === data.length) {
      const ds = new Set(opt.days || []);
      want = [];
      for (let k = 0; k < data.length && want; k++) {
        if (!ds.has(rows[k].day)) continue;
        const off = all[k], s = x.lastIndexOf(head, off), e = s < 0 ? -1 : recEnd(x, s);
        const seq = data[k].turnSequence, sigA = '"turnSequence":' + seq;
        const soff = s < 0 ? -1 : x.indexOf(sigA, s);
        if (s < 0 || e < off || soff < s || soff > e || !/[,}]/.test(x[soff + sigA.length])) { want = null; break; }
        let t; try { t = JSON.parse(x.slice(s, e + 1)); } catch (err) { t = null; }
        if (!t || t.turnSequence !== seq) { want = null; break; }
        want.push({off, s, e, seq, soff, sig: sigA + x[soff + sigA.length]});
        wantEnd = Math.max(wantEnd, e + 1);
      }
      if (want && !want.length) want = null;
    }
    window.__pcFast = {t: Date.now(), len: x.length, marks: y + ns.length, head, bySeq: new Set(rows.map(r => r.seq)),
                       closed: rows.map(r => r.open ? Object.assign({}, r, {open: false}) : r),
                       want, wantEnd, daysKey: dkey};
    window.__pcWantPct = want ? Math.round(wantEnd / x.length * 100) : null;
    window.__pcFull = (window.__pcFull || 0) + 1;
  };
  const one = async () => {
    const sent = req && req.url;
    let headers;
    if (sent) {
      headers = {};
      for (const [k, v] of Object.entries(req.headers || {}))
        if (!/^(cookie|referer|user-agent|host|origin|connection|content-length|accept-encoding|sec-|:)/i.test(k)) headers[k] = v;
    } else {
      const st = (window.$ && $.ajaxSettings) || {};
      headers = Object.assign({'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json, text/javascript, */*; q=0.01'},
                              st.headers || {});
    }
    const q = window.$ && $.param ? $.param(params) : new URLSearchParams(params).toString();
    const tries = sent ? [sent] : urls.map(u => u + '?' + q);
    let j, why = '', x = null;
    for (const full of tries) {
      const ctl = new AbortController(); const timer = setTimeout(() => ctl.abort(), 4000);
      let r;
      try { r = await fetch(full, {cache: 'no-store', credentials: 'same-origin', signal: ctl.signal, headers}); }
      catch (e) { why = '회차 목록 요청 실패 (' + e.name + ')'; continue; } finally { clearTimeout(timer); }
      if (r.ok) {
        // (확인용, 2026-12-09) 목록이 중간(CDN 등)에서 묵은 것인지 보려고 응답 머리말을 남긴다
        const hd = {}; for (const k of ['date', 'age', 'cache-control', 'x-cache', 'cf-cache-status', 'via', 'server', 'x-amz-cf-pop', 'expires', 'last-modified', 'etag'])
          { const v = r.headers.get(k); if (v) hd[k] = v.slice(0, 80); }
        hd.url = full.split('?')[0].replace(location.origin, '');
        window.__pcHdr = hd;
        try {
          if (fast) { const b = await readBody(r); if (b.rows) return b.rows; x = b.x; }
          else x = await r.text();
        } catch (e) { return '회차 목록을 다 못 받았어요'; }
        if (fast) { const q = quick(x); if (q) return q; }
        try { j = JSON.parse(x); } catch (e) { return '회차 목록이 JSON이 아니에요'; }
        if (j && Array.isArray(j.data)) break;
        why = '회차 목록 형식이 달라요 (' + (j && j.resultCode) + ')'; j = null; continue;
      }
      let b = ''; try { b = (await r.text()).replace(/\\s+/g, ' ').slice(0, 100); } catch (e) {}
      why = '회차 목록 응답 ' + r.status + (b ? ' ' + b : '') + ' [' + (sent ? '사이트 주소' : '만든 주소') + ': '
            + full.split('?')[0].replace(location.origin, '') + ' / 머리말: ' + Object.keys(headers).join(',') + ']';
    }
    if (!j) return why;
    const lang = foCommonJs.getLanCookie();
    window.__pcRaw = j.data;      // (확인용) 원래 목록 (열린 회차의 모든 값을 기록에 남긴다)
    const rows = j.data.map(t => ({seq: t.turnSequence, open: t.soldOutYn == 'N', cancel: t.cancelPossibleDateTime || '',
      day: String(t.turnDateTime || '').replace(/\\D/g, '').slice(0, 8),
      text: String(foCommonJs.formatDateAndTime(t.turnDateTime, lang) || '').trim().replace(/\\s+/g, ' ')}));
    if (fast && x) learn(x, j.data, rows);
    return rows;
  };
  if (!opt) return one();
  // 빠른 확인 (2026-12-09): opt.every(ms)마다 목록 요청을 시작한다. 앞 요청의 답을 기다리지 않고(동시에 최대 2개)
  // opt.budget(ms) 동안 되풀이하다가, 원하는 날짜에 새로 열린 회차(opt.known에 없던 것)가 보이면 그 즉시 돌려준다.
  // 예전엔 한 번 부를 때마다 파이썬으로 돌아와 기록하고 간격을 50ms 단위로 쉬어 실제 0.34초마다 봤고,
  // 가끔 느린 답(0.5~0.7초, 12초쯤마다)이 오면 그동안은 못 봤다. 12/9 08:44 빈자리를 0.03초 만에 눌렀는데도 이미 늦었다.
  const days = new Set(opt.days), known = new Set(opt.known);
  const par = opt.par || 2;   // 동시에 보내 둘 요청 수 (파이썬이 간격에 맞춰 정함)
  // 창 안에서 바로 누르기 (2026-12-09): 원하는 회차가 새로 열린 게 보이면 파이썬을 거치지 않고 미리 열어 둔 수량 화면 탭에
  // 곧바로 알린다 (같은 사이트 탭끼리 BroadcastChannel). 12/9 12:24 회차가 보인 뒤 파이썬이 [결제하기]를 누르기까지
  // 1.2초 넘게 걸렸다 (기록의 '발견→[결제하기] 31ms'는 파이썬이 받은 때부터 잰 값이라 이게 안 보였다).
  const order = opt.order || [];
  const fireNew = rows => {
    if (!opt.bc || !order.length) return null;
    const open = new Map(rows.filter(t => t.open && !known.has(t.text)).map(t => [t.text, t]));
    const t = order.map(x => open.get(x)).find(Boolean);
    if (!t) return null;
    try { const bc = new BroadcastChannel('pdFire'); bc.postMessage({t: {seq: t.seq, text: t.text, cancel: t.cancel}, at: Date.now()}); bc.close(); }
    catch (e) { return null; }
    return t.text;
  };
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  // 바퀴가 바뀌어도 간격이 이어지게 다음 요청 시각을 창에 남겨 둔다 (바퀴 사이에 몰아 보내지 않게)
  const t0 = Date.now(), pending = new Map();     // 보낸 요청 → 보낸 시각
  let n = 0, done = 0, fails = 0, err = null, last = null, lastK = -1, hit = null, slow = 0, sum = 0;
  let next = Math.min(Math.max(t0, window.__pcNext || 0), t0 + opt.every);
  const isNew = rows => rows.some(t => t.open && days.has(t.day) && !known.has(t.text));
  const start = () => {
    const k = n++, ts = Date.now();
    const p = one().then(r => {
      done++; sum += Date.now() - ts;     // (확인용) 평균 답 시간: 동시에 여러 개 보내면 서로 느려지는지
      if (Date.now() - ts > 400) slow++;
      if (typeof r === 'string') { fails++; err = r; return; }
      if (k > lastK) { lastK = k; last = r; }
      if (!hit && isNew(r)) {
        const at = Date.now();
        hit = {rows: r, at, hdr: window.__pcHdr, ts, bc: fireNew(r)};
        window.__pcHitRaw = window.__pcRaw;     // (확인용) 기록은 누른 뒤에 따로 읽는다 (큰 값을 돌려주면 늦어진다)
      }
      if (k === lastK) for (const t of r) if (!t.open) known.delete(t.text);   // 매진됐다가 다시 열리면 새로 열린 것
    }, e => { done++; fails++; err = String(e); });
    pending.set(p, ts);
    p.finally(() => pending.delete(p));
  };
  // budget이 지나면 새로 보내지 않고 보낸 요청의 답을 마저 본다. 다만 느린 답(0.5초 넘게)을 기다리는 동안에도
  // 다른 한 자리로는 간격대로 계속 보낸다 (예전엔 느린 답 하나에 그만큼 못 봤다). 최대 budget+2초.
  for (;;) {
    const el = Date.now() - t0;
    if (hit || (err && !last && fails >= 2) || el > opt.budget + 2000) break;
    if (el >= opt.budget && !pending.size) break;
    const stuck = [...pending.values()].some(ts => Date.now() - ts > Math.max(500, opt.every * 2));
    if (pending.size < par && Date.now() >= next && (el < opt.budget || stuck)) {
      start();
      next = Math.max(next + opt.every, Date.now() + opt.every / 2);
    }
    await sleep(Math.max(1, Math.min(10, next - Date.now())));
  }
  window.__pcNext = next;
  if (!hit && pending.size) await Promise.all([...pending.keys()]);
  if (hit) return {rows: hit.rows, n, done, fails, slow, age: Date.now() - hit.at, ms: Date.now() - t0,
                   hdr: hit.hdr, rtt: hit.at - hit.ts, at: hit.at, now: Date.now(), bc: hit.bc};
  if (!last) return err || '회차 목록 없음';
  return {rows: last, n, done, fails, slow, age: 0, ms: Date.now() - t0, avg: done ? Math.round(sum / done) : null,
          quick: window.__pcQuick || 0, full: window.__pcFull || 0, off: window.__pcFastOff || null,
          head: window.__pcHead || 0, miss: window.__pcHeadMiss || 0, pct: window.__pcWantPct || null,
          headOn: !!(window.__pcFast && window.__pcFast.want)};
}"""

# 회차 버튼을 누른 것과 똑같이 고른다 (사이트의 회차 버튼 클릭 처리와 같은 값). 창의 버튼은 예전 목록이라 쓰지 않는다.
SELECT_TURN_JS = """t => { if (typeof reqData === 'undefined') return false;
  reqData.turnSequence = t.seq; reqData.turnDate = t.text; reqData.cancelPossibleDateTime = t.cancel;
  try { $('#turnBottom').val(JSON.stringify({turnSequence: t.seq, turnText: t.text,
                                             cancelPossibleDateTime: t.cancel})); } catch (e) {}
  return true; }"""
# ---------- 빠른 예매 (2026-12-09) ----------
# API 감시로 바꾼 뒤(12/7 저녁~) 취소표 5번을 모두 놓쳤다: 빈자리를 본 뒤 실제로 자리를 잡는 요청
# (POST /order/quantity/seat-select-complete)까지 0.3~0.7초가 걸렸고(예매하기→수량 화면 로드→수량 고르기),
# 그사이 다른 프로그램이 먼저 잡았다. 그래서 수량 화면(입장티켓 1장까지 고른 상태)을 따로 탭에 미리 열어 두고,
# 빈자리가 보이면 그 화면에서 회차만 바꿔 사이트의 [결제하기]를 바로 누른다
# → 가격 정보 받기(seat-grade-select) + 자리 잡기(seat-select-complete) 두 요청만, 합쳐서 0.05초쯤.
# 성공하면 사이트 코드가 그대로 결제 화면으로 넘어가므로(주문 정보도 사이트가 만든다) 그 뒤는 예전과 같다.
ARM_REFRESH_SEC = 60 * 60   # 미리 열어 둔 수량 화면은 이 시간마다 새로 연다 (혹시 오래돼 안 먹을까 봐)
ARM_RETRY_SEC = 60          # 준비가 안 되면 이만큼 뒤 다시 (실패할수록 두 배씩, 최대 ARM_RETRY_MAX)
ARM_RETRY_MAX = 30 * 60
ARM_AFTER_FLAG_SEC = 20     # 예전 방식이 수량 화면 자동 진행 표시(__pdAuto)를 남긴 뒤 이만큼은 준비하지 않는다
FAST_VERIFY = 2             # 빠른 예매로 놓쳤을 때 예전 방식으로도 눌러 보는 횟수 (둘 다 놓치면 빠른 예매를 믿는다)
FAST_WAIT_SEC = 10          # [결제하기] 답을 기다리는 시간
LOST_CODES = ("FAILURE_REMAIN_NOTHING", "FAILURE_REMAIN_OVER")      # 잔여 좌석 부족 = 다른 사람이 먼저

# 회차 창에서: 사이트의 [예매하기]와 똑같이 유효성 확인·이용료 조회를 하고 수량 화면에 넘길 예매 정보를 만든다.
# (사이트는 이걸 sessionStorage 'ticketReqData'에 넣고 수량 화면으로 간다.) 돌려주는 값: {json} 또는 이유(문자열)
ARM_REQ_JS = """async (t) => {
  if (typeof reqData === 'undefined' || typeof params === 'undefined' || !window.$) return '회차 창이 아니에요';
  if (typeof salePatternCode !== 'undefined' && salePatternCode != '1') return '지정석 상품이에요';
  const p = Object.assign({}, params, {turnSequence: t.seq,
    userPurchasePossibleQuantity: typeof userPurchasePossibleQuantity === 'undefined' ? 0 : userPurchasePossibleQuantity});
  let v, f;
  try { v = await $.get('/api/public/product/ticket/validation', p); }
  catch (e) { return '유효성 확인 요청 실패 (' + (e && e.status) + ')'; }
  if (!v || v.resultCode != '0000') return '유효성 확인 응답 ' + (v && v.resultCode);
  if (v.data !== 'SUCCESS') return '유효성 확인: ' + v.data;
  try { f = await $.get('/api/public/product/ticket/use-fee/info', p); }
  catch (e) { return '이용료 요청 실패 (' + (e && e.status) + ')'; }
  if (!f || f.resultCode != '0000') return '이용료 응답 ' + (f && f.resultCode);
  const r = Object.assign({}, reqData, {turnSequence: t.seq, turnDate: t.text, cancelPossibleDateTime: t.cancel,
    ticketUseFee: (f.data || []).map(x => ({useFeeSequence: x.useFeeSequence, applyTypeCode: x.applyTypeCode,
      fixedRateYn: x.fixedRateYn, useFee: x.useFee, useFeeName: x.useFeeName}))});
  return {json: JSON.stringify(r)};
}"""

# 미리 열어 둘 탭에만 넣는 스크립트: 수량 화면이 뜨기 전에 예매 정보를 넣어 둔다 (사이트의 foCommonJs.setSession과 같은 형식)
ARM_INIT_JS = """(() => { try {
  if (location.pathname === '/order/quantity/view' && !sessionStorage.getItem('ticketReqData'))
    sessionStorage.setItem('ticketReqData', __JSON__);
} catch (e) {} })();"""

# 미리 열어 둔 수량 화면이 바로 [결제하기]를 누를 수 있는 상태인지
ARMED_JS = """() => {
  const o = {path: location.pathname};
  if (o.path !== '/order/quantity/view') return o;
  o.req = typeof ticketReqData !== 'undefined' && !!ticketReqData;
  o.info = typeof seatGradeAndPriceInformation !== 'undefined' && !!seatGradeAndPriceInformation;
  o.busy = typeof goPayClickFlag !== 'undefined' && !!goPayClickFlag;
  o.order = !!sessionStorage.getItem('orderReqData');
  o.picked = [...document.querySelectorAll('div[name=orderPriceDiv] input.form-quantity-input')]
    .reduce((s, i) => s + (+i.value || 0), 0);
  o.receive = !!document.querySelector('input[name="ticketOption"]:checked');
  o.btn = !!document.getElementById('goPaymentBtn');
  o.ready = o.req && o.info && !o.busy && !o.order && o.picked === 1 && o.receive && o.btn;
  return o;
}"""

# 미리 열어 둔 수량 화면에서 회차 t로 바꾸고 사이트의 [결제하기]를 누른다. dry면 바꾸기 전 확인까지만 (누르지 않음).
# 1) 그 회차의 가격 정보를 사이트의 [선택완료]와 똑같이 받는다 (회차마다 productTurnPriceSequence가 다르다)
# 2) 화면의 가격 칸과 모양이 같은지·0원인지 확인 3) 사이트가 [결제하기]에 쓰는 값(회차 번호, 칸의
#    data-turn-price-sequence, 가격 정보, sessionStorage의 예매 정보)만 바꾼다 4) [결제하기] (사이트 코드가 요청·결제 화면 이동)
# 결과는 window.__pdFire = {code: resultCode, ms: 누른 뒤 답까지}. 돌려주는 값: {ok, prep(ms)} 또는 {err}
FIRE_JS = """async (a) => {
  const t = a.t, T0 = performance.now();
  try {
    if (location.pathname !== '/order/quantity/view') return {err: '수량 화면이 아니에요'};
    if (typeof ticketReqData === 'undefined' || !ticketReqData) return {err: '예매 정보가 없어요'};
    if (sessionStorage.getItem('orderReqData')) return {err: '이미 잡은 자리 정보가 있어요'};
    if (typeof goPayClickFlag !== 'undefined' && goPayClickFlag) return {err: '앞 요청이 아직 안 끝났어요'};
    const param = [];
    document.querySelectorAll('#orderSeatGradeList li').forEach(li => {
      const inp = li.querySelector('input.form-quantity-input');
      if (inp && inp.id && +inp.value > 0) param.push({seatGradeCode: inp.id,
        seatGradeName: ((li.querySelector('.left-context h1') || {}).textContent || '').trim(), seatGradeCount: inp.value,
        productMasterCode: ticketReqData.productMasterCode, turnSequence: t.seq});
    });
    if (!param.length) return {err: '입장티켓 수량이 0이에요'};
    // 회차별 가격 정보는 미리 받아 둔 게 있으면 그대로 쓴다 (2026-12-09: 0원 고정, 회차마다 번호만 다름 → 요청 하나 24~33ms 절약)
    const cache = window.__pdPrice || (window.__pdPrice = {});
    let data = a.dry ? null : cache[t.seq], cached = !!data;
    if (!data) {
      let r;
      try {
        r = await $.ajax({url: '/order/quantity/seat-grade-select', type: 'POST', data: JSON.stringify(param),
                          contentType: 'application/json; charset=utf-8', dataType: 'json'});
      } catch (e) { return {err: '가격 정보를 못 받았어요 (' + (e && e.status) + ')'}; }
      data = r && r.data;
      if (!data || typeof data !== 'object' || !Object.keys(data).length) return {err: '가격 정보가 비어 있어요'};
      cache[t.seq] = data;
    }
    const prep = Math.round(performance.now() - T0);
    let picked = 0, free = true;
    const inputs = [];
    for (const [grade, list] of Object.entries(data)) {
      for (const v of (list || [])) {
        const inp = document.getElementById('orderPriceSequence' + v.productPriceSequence);
        const ul = inp && inp.closest('ul');
        if (!inp || !ul || ul.id !== 'orderPrice' + grade) return {err: '가격 칸 모양이 달라요 (' + grade + '/' + v.productPriceSequence + ')'};
        if (v.productTurnPriceSequence == null) return {err: '회차 가격 번호가 없어요'};
        if (+inp.value > 0) { picked += +inp.value; if (Number(v.productSalePrice) !== 0) free = false; }
        inputs.push([inp, v.productTurnPriceSequence]);
      }
    }
    if (picked !== 1) return {err: '고른 표가 1장이 아니에요 (' + picked + ')'};
    if (!free) return {err: '0원이 아니에요'};
    const btn = document.getElementById('goPaymentBtn');
    if (!btn) return {err: '[결제하기] 버튼이 없어요'};
    if (a.dry) return {ok: true, prep};
    if (cached) window.__pdCached = t.seq;
    for (const [inp, seq] of inputs) inp.setAttribute('data-turn-price-sequence', seq);
    seatGradeAndPriceInformation = data;
    ticketReqData.turnSequence = t.seq; ticketReqData.turnDate = t.text; ticketReqData.cancelPossibleDateTime = t.cancel;
    sessionStorage.setItem('ticketReqData', JSON.stringify(ticketReqData));
    // 답을 사이트 코드보다 먼저 받아 둔다: 미리 거는 처리(prefilter)에서 붙인 done/fail은 사이트의 success보다
    // 먼저 불린다 (사이트는 실패하면 alert를 띄워 멈추므로, 그 뒤에 기록하면 안내창 닫는 시간까지 섞인다)
    // (성공하면 바로 결제 화면으로 넘어가므로 같은 탭에 남는 sessionStorage에도 적어 둔다)
    if (!window.__pdHook) {
      window.__pdHook = 1;
      const keep = f => { window.__pdFire = f; try { sessionStorage.setItem('__pdFire', JSON.stringify(f)); } catch (x) {} };
      $.ajaxPrefilter((o, orig, x) => {
        if (!window.__pdT1 || !/seat-select-complete/.test(o.url || '')) return;
        const T1 = window.__pdT1; window.__pdT1 = 0;
        // 누른 때·가격 미리 받음도 같이 적어 둔다 (성공하면 곧바로 결제 화면으로 넘어가 파이썬이 이 탭의 값을 못 읽는다.
        // 2026-12-10 00:03 성공 기록의 '발견→[결제하기] 177ms'는 실제로 누른 때가 아니라 파이썬이 알게 된 때였다)
        x.done(d => keep({code: (d && d.data && d.data.resultCode) || 'NO_CODE', ms: Math.round(performance.now() - T1),
                          clickAt: window.__pdClickAt || null, cached: !!window.__pdCached}));
        x.fail(e => keep({code: 'HTTP ' + (e && e.status), ms: Math.round(performance.now() - T1)}));
      });
    }
    window.__pdFire = null;
    sessionStorage.removeItem('__pdFire');
    window.__pdT1 = performance.now();
    window.__pdCached = cached;
    window.__pdClickAt = Date.now();
    btn.click();
    if (window.__pdT1) { window.__pdT1 = 0; return {err: '[결제하기]를 눌렀는데 요청이 안 나갔어요'}; }
    return {ok: true, prep, cached};
  } catch (e) { return {err: '빠른 예매 오류: ' + e}; }
}"""

# 미리 열어 둔 수량 화면 탭에 '창 안에서 바로 누르기'를 건다 (2026-12-09). 회차 창이 BroadcastChannel로 회차를 보내면
# 파이썬을 거치지 않고 곧바로 FIRE_JS로 [결제하기]. 파이썬도 같은 회차를 누르러 오면(__pdGo) 같은 요청의 결과를 기다린다
# (같은 회차를 두 번 누르지 않는다). 돌려주는 FIRE_JS 결과에 via(bc=창 안에서/py=파이썬), at(누르기 시작한 때), clickAt를 붙인다.
GO_INSTALL_JS = "() => { window.__pdFireFn = " + FIRE_JS + """;
  window.__pdGo = (t, via) => {
    const g = window.__pdGoing;
    if (g && g.seq === t.seq && Date.now() - g.at < 2500) return g.p;
    const at = Date.now();
    window.__pdClickAt = 0;
    const p = window.__pdFireFn({t, dry: false}).then(r => Object.assign({}, r, {via, at, clickAt: window.__pdClickAt || null}));
    window.__pdGoing = {seq: t.seq, at, p, via};
    return p;
  };
  if (!window.__pdBc) {
    window.__pdBc = new BroadcastChannel('pdFire');
    window.__pdBc.onmessage = e => {
      const d = e.data || {};
      if (!d.t) return;
      window.__pdBcLag = Date.now() - (d.at || Date.now());
      window.__pdGo(d.t, 'bc');
    };
  }
  return typeof window.__pdGo === 'function';
}"""
GO_JS = "async (t) => window.__pdGo ? await window.__pdGo(t, 'py') : null"

# 원하는 회차들의 가격 정보를 미리 받아 둔다 (기다리지 않고 탭 안에서 천천히, 0.3초에 하나). 돌려주는 값: 시작했으면 true
PRICE_PREFETCH_JS = """(seqs) => {
  if (location.pathname !== '/order/quantity/view' || typeof ticketReqData === 'undefined' || !window.$) return false;
  const cache = window.__pdPrice || (window.__pdPrice = {});
  const grades = [];
  document.querySelectorAll('#orderSeatGradeList li').forEach(li => {
    const inp = li.querySelector('input.form-quantity-input');
    if (inp && inp.id && +inp.value > 0) grades.push({seatGradeCode: inp.id,
      seatGradeName: ((li.querySelector('.left-context h1') || {}).textContent || '').trim(), seatGradeCount: inp.value});
  });
  if (!grades.length) return false;
  window.__pdPriceN = 0; window.__pdPriceErr = null;
  (async () => {
    for (const seq of seqs) {
      if (cache[seq]) continue;
      if (typeof goPayClickFlag !== 'undefined' && goPayClickFlag) break;     // [결제하기] 중이면 그만
      try {
        const r = await $.ajax({url: '/order/quantity/seat-grade-select', type: 'POST', contentType: 'application/json; charset=utf-8',
          dataType: 'json', data: JSON.stringify(grades.map(g => Object.assign({}, g, {productMasterCode: ticketReqData.productMasterCode, turnSequence: seq})))});
        if (r && r.data && Object.keys(r.data).length) { cache[seq] = r.data; window.__pdPriceN++; }
      } catch (e) { window.__pdPriceErr = String(e && e.status); break; }
      await new Promise(ok => setTimeout(ok, 300));
    }
  })();
  return true;
}"""

# (확인용, 2026-12-09 23시) 더 가벼운 신호가 있는지 감시를 켤 때 한 번만 재 본다 (기록만, 감시·예매에는 안 씀).
# 회차 목록은 상품 전체 회차를 돌려줘서 답이 0.11~0.16초 걸리는데, 같은 서버의 [결제하기] 답은 0.02~0.03초다.
# → 목록을 날짜 하나로 줄이거나(turnDate) 회차 하나만 묻는 요청이 훨씬 빠르고 매진 여부를 알려 주면 알아채기가 0.1초쯤 빨라진다.
# 요청은 모두 읽기(GET)이고 0.3초 간격으로 6~7번. (12/9 23:34 1차: 날짜 거르기는 무시됨, 수량 확인은 매진에도 SUCCESS → 뺌)
PROBE_JS = """async ([req, days]) => {
  const raw = window.__pcRaw || [];
  const dayOf = t => String(t.turnDateTime || '').replace(/\\D/g, '').slice(0, 8);
  const sold = raw.find(t => days.includes(dayOf(t)) && t.soldOutYn == 'Y');
  const open = raw.find(t => t.soldOutYn == 'N');
  const headers = {};
  for (const [k, v] of Object.entries((req && req.headers) || {}))
    if (!/^(cookie|referer|user-agent|host|origin|connection|content-length|accept-encoding|sec-|:)/i.test(k)) headers[k] = v;
  const base = req && req.url;
  if (!base || !sold) return {err: '맞는 요청/회차 없음', total: raw.length};
  const q = 'productMasterCode=' + params.productMasterCode + '&partnerCode=' + params.partnerCode;
  const sleep = ms => new Promise(ok => setTimeout(ok, ms));
  // 걸린 시간을 나눠 잰다: 서버가 첫 바이트를 보내기까지(서버) / 받기(내려받기) / 글자로 풀기 / JSON 읽기
  const one = async u => {
    const tag = (u.includes('?') ? '&' : '?') + '_pd=' + Math.random().toString(36).slice(2);
    const full = u + tag;
    const t0 = performance.now();
    try {
      const r = await fetch(full, {cache: 'no-store', credentials: 'same-origin', headers});
      const x = await r.text();
      const t1 = performance.now();
      let j = null; try { j = JSON.parse(x); } catch (e) {}
      const t2 = performance.now();
      const e = performance.getEntriesByType('resource').filter(e => e.name.includes(tag)).pop();
      const out = {ms: Math.round(t1 - t0), parse: Math.round(t2 - t1), st: r.status, len: x.length};
      if (e) Object.assign(out, {server: Math.round(e.responseStart - e.requestStart), down: Math.round(e.responseEnd - e.responseStart),
                                 wire: e.transferSize, enc: e.encodedBodySize});
      out.data = j && j.data;
      return out;
    } catch (e) { return {ms: Math.round(performance.now() - t0), err: String(e).slice(0, 80)}; }
  };
  const keep = d => {        // 값이 있는 칸만 (회차 하나짜리 답의 내용을 보려고)
    const o = {}; for (const [k, v] of Object.entries(d || {})) if (v !== null && v !== '' && !(Array.isArray(v) && !v.length)) o[k] = v;
    return o;
  };
  const out = {total: raw.length, sold: sold.turnDateView + ' ' + sold.turnTimeView, open: open ? open.turnDateView + ' ' + open.turnTimeView : null};
  const tests = [['목록 전체', base, 3],
    ['회차 가격·등급(매진)', '/api/public/product/ticket/price/seat-grade/info?' + q + '&turnSequence=' + sold.turnSequence, 3]];
  if (open) tests.push(['회차 가격·등급(열림)', '/api/public/product/ticket/price/seat-grade/info?' + q + '&turnSequence=' + open.turnSequence, 1]);
  for (const [name, u, times] of tests) {
    const rs = [];
    for (let i = 0; i < times; i++) { rs.push(await one(u)); await sleep(300); }
    const pick = k => rs.map(r => r[k]);
    const o = {ms: pick('ms'), server: pick('server'), down: pick('down'), parse: pick('parse'), wire: rs[0].wire, enc: rs[0].enc,
               len: rs[0].len, st: rs[0].st, err: rs[0].err};
    const d = rs[0].data;
    if (name.startsWith('회차')) o.fields = Array.isArray(d) ? d.slice(0, 3).map(keep) : d;
    out[name] = o;
  }
  return out;
}"""

API_FAIL_MAX = 3       # 회차 목록 직접 부르기가 이만큼 연달아 안 되면 예전 방식(창 다시 열기)으로 돌아간다
SAME_TAB_FAIL_MAX = 3      # 최소화 중 같은 탭 열기가 이만큼 연달아 안 되면
SAME_TAB_RETRY_SEC = 600   # 이 시간 동안만 새 창으로 열고, 그 뒤 같은 탭을 다시 써 본다


class Worker(threading.Thread):
    """Playwright는 한 스레드에서만 다뤄야 하므로 모든 브라우저 작업을 여기서 한다."""

    def __init__(self, ui):
        super().__init__(daemon=True)
        self.ui = ui
        self.cmds = queue.Queue()
        self.monitoring = threading.Event()
        self.last_dialog, self.lost = None, False      # 예매 중 사이트 안내창
        self.auto_alert = False
        self.auto_confirm = False   # 0원 결제를 마무리하는 동안만 True
        self.same_tab = True    # 최소화 중 같은 탭에서 진행 (사이트에서 안 되면 끔)
        self.told = {}          # 회차 → 마지막으로 알린 시각
        self.held = {}          # 다른 사람이 결제 중인 회차 → 마지막으로 다시 눌러 본 시각
        self.won, self.day_fetch = None, {}
        self.quiet = False      # 결제 중인 회차를 다시 눌러 볼 때는 기록을 줄인다
        self.holds = {}         # 결제 중인 회차 → 열어 둔 예매 화면과 상태 (keep_hold)
        self.net = {"start": 0, "end": 0, "paths": set()}   # 회차 창의 사이트 요청 수 (watch_net)
        self.watched = []
        self.fresh = None       # 날짜를 누를 때마다 회차를 새로 불러오는 사이트인지 (모르면 None)
        self.reusing = False    # 이번 바퀴는 회차 창을 다시 열지 않고 날짜만 다시 누르는 중
        self.api = None         # 회차 목록을 창 안에서 직접 부를 수 있는지 (모르면 None, 안 되면 False)
        self.api_fail = 0
        self.api_turns = {}     # 회차 글자 → 회차 정보 (TURNS_JS)
        self.poll, self.poll_ok, self.poll_low = None, True, 0     # 빠른 확인(TURNS_JS opt) 결과·쓸지·느렸던 횟수
        # 빠른 예매 (FIRE_JS): 미리 열어 둔 수량 화면과 상태
        self.armed = None       # {"page", "t", "msg", "fn", "base"}
        self.arm_next = self.flag_t = 0.0
        self.arm_fail = self.arm_n = 0
        self.fast_ok_n = 0      # 빠른 예매로 놓친 뒤 예전 방식으로도 놓친 횟수 (FAST_VERIFY번이면 빠른 예매를 믿는다)
        self.fast_won = False
        self.fast_off = False   # 빠른 예매가 이 사이트에서 안 맞는 것으로 보이면 끈다 (프로그램을 다시 켜면 다시 시도)
        self.fast_check = None  # 예전 방식으로 한 번 더 눌러 보는 회차
        self.armed_logged = False
        self.fired_at = {}      # 회차 → 마지막으로 [결제하기]를 누른 때 (내가 잡은 자리가 언제 풀리는지 셈)
        self.own_text = None    # 지금 '회차당 1매'(내가 잡고 있음)로 열어 두려는 회차

    def log(self, msg):
        now = datetime.datetime.now()
        self.ui.q.put(("log", f"[{now:%H:%M:%S}] {msg}"))
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"[{now:%Y-%m-%d %H:%M:%S}] {msg}\n")
        except OSError:
            pass

    # ---------- 브라우저 동작 ----------
    def tell(self, text):
        """텔레그램을 뒤에서 보내고(실패하면 몇 번 다시) 결과를 기록에 남긴다. 감시는 기다리지 않는다."""
        def run():
            sent, err = send_telegram(text)
            self.log((f"알림을 보냈어요. ({err})" if err else "알림을 보냈어요.") if sent else f"알림 실패: {err}")
        threading.Thread(target=run, daemon=True).start()

    def captcha(self, pg):
        try:
            if pg.locator("iframe[src*='recaptcha'], iframe[title*='reCAPTCHA']").count():
                return True
            return pg.get_by_text("로봇이 아닙니다").count() > 0
        except Exception:
            return False

    def logged_out(self):
        """예약 페이지가 로그인 전 상태면 True. (판단할 버튼이 없으면 None)"""
        more = self.page.get_by_role("link", name="더보기", exact=True).first
        try:
            return "btn-login" in (more.get_attribute("class", timeout=8000) or "")
        except Exception:
            return None

    def auto_login(self, cfg):
        """저장된 아이디·비밀번호로 로그인 창을 채운다. 보안 확인은 사람이 직접. 한 번만 시도한다."""
        uid, pw = cfg.get("id"), cfg.get("pw")
        if not uid or not pw:
            return False
        self.log("저장된 아이디로 로그인하는 중…")
        pop = None
        try:
            # 로그인 창이 새 창(팝업)으로 뜰 때도, 같은 탭에서 열릴 때도 있다
            # (2026-12-02 00:48·08:10 TimeoutError: 팝업만 15초 기다리다 실패)
            try:
                self.page.evaluate("() => { try { delete window.__same; } catch (e) {} }")
            except Exception:
                pass
            self.click_more(self.page)
            pop = self.find_login_form(15)
            if pop is None:
                raise TimeoutError("로그인 창이 안 열렸어요")
            if pop is not self.page:
                pop.on("dialog", lambda d: (self.log(f"로그인 안내: {d.message[:80]}"), d.accept()))
            form = pop.locator("#loginForm")
            form.locator("input[name=memberId]").fill(uid, timeout=15000)
            form.locator("input[name=password]").fill(pw)
            if self.captcha(pop):
                self.log("로그인 창에 보안 확인이 떴어요. 직접 풀고 [로그인]을 눌러 주세요.")
                self.login_captcha = True       # 이후엔 자동 로그인을 다시 시도하지 않는다 (wait_login)
                return False
            pop.locator("a.membership_btn, button.membership_btn").filter(has_text="로그인").first.click(timeout=5000)
            for _ in range(60):              # 로그인되면 팝업은 저절로 닫히고, 같은 탭이면 로그인 화면을 벗어난다
                if pop.is_closed():
                    break
                try:
                    if pop.locator("#loginForm").count() == 0:
                        break
                except Exception:
                    pass                     # 화면이 넘어가는 중
                self.page.wait_for_timeout(250)
            else:
                self.log("자동 로그인이 안 됐어요. 로그인 창을 직접 확인해 주세요.")
                return False
            if self.after_login(cfg):
                self.log("자동 로그인했어요.")
                return True
        except Exception as e:
            # 로그인은 됐는데 그 뒤 화면 이동만 꼬인 경우(2026-12-02 20:18 net::ERR_ABORTED)는 성공으로 본다
            try:
                if self.after_login(cfg, tries=2):
                    self.log("자동 로그인했어요. (도중에 화면이 한 번 꼬였지만 로그인은 됐어요)")
                    return True
            except Exception:
                pass
            self.log(f"자동 로그인 실패 ({e.__class__.__name__}: {str(e).strip().splitlines()[0][:80] if str(e).strip() else ''}). "
                     "직접 로그인해 주세요.")
            # 어디서 막혔는지 다음에 고칠 수 있게 화면을 남긴다 (2026-12-02 00:48 실패는 화면이 없어 원인을 못 봄)
            snap.save(pop if pop is not None and not pop.is_closed() else self.page, BASE, "팝콘", "자동로그인실패", self.log)
        return False

    def close_notice(self, pg):
        """예약 페이지에 뜨는 '예매 안내' 팝업([오늘은 그만 볼래요]/[팝업 닫기])을 닫는다. 닫았으면 True.
        2026-12-03 08:18~10:01: 로그인이 풀린 뒤 이 팝업이 화면을 덮어 [더보기]가 안 눌려
        자동 로그인이 10분마다 11번 연속 실패했다 (TimeoutError 10000ms, 화면기록 팝콘_20261203_*_자동로그인실패)."""
        try:
            done = pg.evaluate("""() => {
                const box = document.querySelector('.reserve-layer-popup.active');
                if (!box) return false;
                const b = box.querySelector('.today_cls') || box.querySelector('.cls');
                if (b) b.click();
                box.classList.remove('active');
                document.documentElement.classList.remove('lock-scroll');
                return true;
            }""")
        except Exception:
            return False
        if done and not getattr(self, "notice_logged", False):
            self.notice_logged = True
            self.log("예약 페이지의 '예매 안내' 팝업을 닫았어요 ([오늘은 그만 볼래요]).")
        return done

    def click_more(self, pg, timeout=10000):
        """[더보기]를 누른다. 팝업을 먼저 닫고, 그래도 일반 클릭이 막히면 화면 갱신을 기다리지 않는 클릭으로."""
        self.close_notice(pg)
        more = pg.get_by_role("link", name="더보기", exact=True).first
        try:
            more.click(timeout=timeout)
        except Exception:
            if not self.browser_alive():
                raise
            self.close_notice(pg)
            more.evaluate("e => e.click()", timeout=3000)

    def find_login_form(self, sec):
        """로그인 입력칸(#loginForm)이 있는 창을 찾는다 (새 팝업 또는 같은 탭). 없으면 None."""
        end = time.time() + sec
        while time.time() < end:
            for pg in list(self.ctx.pages):
                try:
                    if not pg.is_closed() and pg.locator("#loginForm input[name=memberId]").count():
                        return pg
                except Exception:
                    pass
            self.page.wait_for_timeout(200)
        return None

    def after_login(self, cfg, tries=20):
        """로그인 뒤 예약 화면으로 돌아와 로그인 상태인지 확인. 사이트가 스스로 새로고침하는 중이면
        우리 이동이 net::ERR_ABORTED로 끊길 수 있어서 몇 번 다시 해 본다."""
        for _ in range(tries):               # 로그인 쿠키가 반영될 틈 (최대 10초)
            if self.logged_out() is False:
                break
            self.page.wait_for_timeout(500)
        for i in range(3):
            try:
                self.page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            try:
                self.page.goto(cfg["url"])
                break
            except Exception as e:
                if "ERR_ABORTED" not in str(e) and "interrupted" not in str(e) or i == 2:
                    raise
                self.page.wait_for_timeout(700)
        return self.logged_out() is False

    def win_state(self, pg):
        """창 상태: normal / minimized / maximized / fullscreen (모르면 "")."""
        try:
            s = self.ctx.new_cdp_session(pg)
            try:
                return s.send("Browser.getWindowForTarget")["bounds"].get("windowState", "")
            finally:
                s.detach()
        except Exception:
            return ""

    def minimize(self, pg):
        try:
            s = self.ctx.new_cdp_session(pg)
            try:
                wid = s.send("Browser.getWindowForTarget")["windowId"]
                s.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "minimized"}})
            finally:
                s.detach()
        except Exception:
            pass

    def watch_net(self, pg):
        """회차 창에서 보내는 데이터 요청(xhr/fetch, 광고·통계 제외)을 센다.
        날짜를 누를 때마다 요청이 나가면 창을 다시 열지 않아도 최신 회차가 보인다는 뜻.
        (회차 목록이 다른 주소(예매 대행 사이트 등)에서 올 수도 있어 주소는 가리지 않는다)"""
        self.watched = [w for w in self.watched if not w.is_closed()]
        if pg in self.watched:
            return
        self.watched.append(pg)

        def mine(r):
            return (r.resource_type in ("xhr", "fetch")
                    and not any(w in (urlsplit(r.url).hostname or "") for w in NOT_DATA_HOSTS))

        def start(r):
            if mine(r):
                self.net["start"] += 1
                u = urlsplit(r.url)
                self.net["paths"].add(f"{u.hostname}{u.path}"[:80])

        def end(r):
            if mine(r):
                self.net["end"] += 1
        pg.on("request", start)
        pg.on("requestfinished", end)
        pg.on("requestfailed", end)

    def watch_site_req(self):
        """회차 창이 열릴 때 사이트가 보내는 회차 목록 요청(주소·머리말)을 기록한다 → TURNS_JS가 똑같이 다시 보낸다.
        (직접 만든 요청은 사이트가 '400 시스템이용중 장애'로 거절했다, 2026-12-07)"""
        if getattr(self, "_req_ctx", None) is self.ctx:
            return
        self._req_ctx = self.ctx
        try:
            self.ctx.add_init_script(AUTO_QTY_JS)       # 수량 화면이 뜨면 스스로 진행 (fill_tickets)
        except Exception:
            pass

        self.site_apis = []      # 사이트가 부른 데이터 주소 (회차 목록을 못 찾을 때 원인 확인용)

        def heard(r):
            try:
                if "/api/" in r.url and r.resource_type in ("xhr", "fetch"):
                    u = urlsplit(r.url)
                    name = f"{r.method} {u.path}"
                    if name not in self.site_apis and len(self.site_apis) < 40:
                        self.site_apis.append(name)
                # 2026-12-07: 사이트가 /api/public/product/ticket/turn/info → /api/product/ticket/turn/info 로 바꿨다
                if "/product/ticket/turn/" in r.url and "info?" in r.url and r.method == "GET":
                    self.site_req = {"url": r.url, "headers": dict(r.headers)}
            except Exception:
                pass
            self._trace_add(r, "→")

        def answered(resp):
            self._trace_add(resp.request, f"← {resp.status}")
        self.trace = None
        self.ctx.on("request", heard)
        self.ctx.on("response", answered)

    def _trace_add(self, r, tag):
        """예매하는 동안(handle_found) 사이트와 주고받은 요청을 시간과 함께 모은다 → 어디서 늦는지 기록에 남긴다."""
        tr = getattr(self, "trace", None)
        if tr is None or len(tr) >= 60:
            return
        try:
            if r.resource_type not in ("document", "xhr", "fetch") or not any(
                    h in r.url for h in ("popcondplay", "ustraticket")):
                return
            tr.append(f"{time.time() - self.trace_t0:.2f} {tag} {r.method} {urlsplit(r.url).path}")
        except Exception:
            pass

    def refresh_popup(self, pop, cfg):
        """회차 창을 닫고 새로 연다 (이 사이트의 회차 창은 새로고침하면 달력이 안 나온다).
        사용자가 최소화해 두었으면 새 창도 바로 최소화한다."""
        alive = pop is not None and not pop.is_closed()
        hide = "minimized" in (self.win_state(pop) if alive else "", self.win_state(self.page))
        if alive and pop != self.page:
            pop.close()
        # 같은 탭이 안 되면 새 창으로 여는데, 최소화 중엔 새 창이 잠깐 떴다가 내려가 화면이 깜빡인다.
        # 예전엔 사이트가 느려 한 번만 시간 초과돼도 계속 새 창으로 열었다 (2026-12-07 16:44~ 매번 깜빡임)
        # → SAME_TAB_FAIL_MAX번 연달아 안 될 때만 새 창으로 바꾸고, SAME_TAB_RETRY_SEC 뒤에 다시 같은 탭을 써 본다.
        if not self.same_tab and time.time() >= getattr(self, "same_tab_retry", 0):
            self.same_tab, self.same_tab_fail = True, 0
        if hide and self.same_tab:
            try:
                got = self.open_same_tab(cfg)
                self.same_tab_fail = 0
                return got
            except Exception as e:
                if not self.browser_alive():
                    raise
                self.same_tab_fail = getattr(self, "same_tab_fail", 0) + 1
                if self.same_tab_fail >= SAME_TAB_FAIL_MAX:
                    self.same_tab, self.same_tab_retry = False, time.time() + SAME_TAB_RETRY_SEC
                    self.log(f"같은 탭에서 회차 화면이 {SAME_TAB_FAIL_MAX}번 연달아 안 열려서 "
                             f"{SAME_TAB_RETRY_SEC // 60}분 동안 새 탭으로 열어요. ({e.__class__.__name__})")
        return self.open_popup(cfg, hide)

    def open_same_tab(self, cfg):
        """최소화 중: 새 탭을 열지 않고 메인 화면에서 바로 회차 화면으로 들어간다."""
        page = self.page
        page.goto(cfg["url"])
        if self.captcha(page):
            return page, "captcha"
        more = page.get_by_role("link", name="더보기", exact=True).first
        if "btn-login" in (more.get_attribute("class") or ""):
            return None, "logout"
        page.evaluate(SAME_TAB_JS)
        url = page.url
        more.evaluate("e => { setTimeout(() => e.click(), 0) }")
        end = time.time() + 10
        while page.url == url:
            if time.time() > end:
                raise TimeoutError("회차 화면")
            page.wait_for_timeout(30)
        page.get_by_title("다음").first.wait_for(state="attached", timeout=10000)
        if self.captcha(page):
            return page, "captcha"
        page.wait_for_load_state("networkidle")
        self.watch_net(page)
        self.cal_offset = 0
        return page, "ok"

    def show_window(self):
        """최소화된 창을 다시 띄운다. 확인창이 떠 있어 페이지가 멈춰 있어도 되도록 윈도우 기능으로."""
        try:
            import ctypes
            from naver_core import profile_windows
            for hwnd, _ in profile_windows(PROFILE):
                if ctypes.windll.user32.IsIconic(hwnd):
                    ctypes.windll.user32.ShowWindow(hwnd, 9)       # SW_RESTORE
        except Exception:
            pass

    def open_popup(self, cfg, hide=False):
        """예약 페이지 → [더보기] → 회차 선택 창을 연다."""
        page = self.page
        more = page.get_by_role("link", name="더보기", exact=True).first
        # 회차 창은 매번 새로 열지만, 그걸 여는 예약 페이지는 이미 떠 있으면 다시 불러오지 않는다 (0.5~1초 절약)
        if (page.url != getattr(self, "main_url", None) or time.time() - getattr(self, "main_t", 0) > MAIN_REUSE_SEC
                or not more.count()):
            page.goto(cfg["url"])
            self.main_t, self.main_url = time.time(), page.url
            if self.captcha(page):
                return None, "captcha"
            if "btn-login" in (more.get_attribute("class") or ""):
                return None, "logout"
        self.close_notice(page)
        with page.expect_popup(timeout=15000) as info:
            more.click()
        pop = info.value
        if hide:
            self.minimize(pop)
        pop.wait_for_load_state("domcontentloaded")
        if self.captcha(pop):
            return pop, "captcha"
        pop.wait_for_load_state("networkidle")
        self.watch_net(pop)
        self.cal_offset = 0  # 달력은 이번 달에서 시작한다
        return pop, "ok"

    def select_day(self, pop, d):
        """달력을 d가 있는 달로 넘기고 그 날짜를 누른다.
        창이 최소화되면 화면 갱신이 1초에 한 번쯤이라 일반 클릭은 매번 2초씩 걸린다 → 화면 갱신을 기다리지 않는 클릭을 쓴다."""
        today = datetime.date.today()
        want = (d.year - today.year) * 12 + d.month - today.month
        while self.cal_offset < want:
            pop.get_by_title("다음").evaluate("e => e.click()", timeout=3000)   # 못 찾으면 30초씩 기다리지 않게
            self.cal_offset += 1
        while self.cal_offset > want:
            pop.get_by_title("이전").evaluate("e => e.click()", timeout=3000)
            self.cal_offset -= 1
        # 회차 버튼 글자 예: "2026.12.04(금) 14:30" — 페이지엔 숨은 목록도 있어 '보이는' 버튼만 본다
        slots = pop.locator("button:visible").filter(has_text=f"{d:%Y.%m.%d}")
        link = pop.get_by_role("link", name=str(d.day), exact=True).first
        net = self.net
        for _ in range(4):          # 달이 막 바뀌는 중이면 안 먹을 수 있어 다시 누른다 (합쳐서 최대 4초)
            s0 = net["start"]
            link.evaluate("e => e.click()", timeout=3000)
            end = time.time() + 1
            while time.time() < end:
                asked = net["start"] > s0
                # 창을 다시 열지 않은 바퀴에는 예전 화면이 남아 있으므로, 새로 불러온 회차가 도착할 때까지 기다린다
                if slots.count() and (not self.reusing or asked and net["end"] >= net["start"]):
                    if self.reusing:
                        pop.wait_for_timeout(20)        # 받은 회차가 화면에 그려질 틈
                    self.day_fetch[d] = asked
                    return slots
                pop.wait_for_timeout(20)
        self.day_fetch[d] = False
        return slots

    @staticmethod
    def read_slots(slots):
        """회차 버튼 전체를 한 번에 읽어 [(열림, 글자)]. 사이트는 매진 회차 버튼에 class 'disable'을 붙인다."""
        out = []
        for text, cls, off in slots.evaluate_all(
                """els => els.map(e => [e.innerText || '', e.getAttribute('class') || '',
                   e.matches(':disabled') || !!e.closest('[aria-disabled="true"]')])"""):
            text = text.strip().replace("\n", " ")
            tokens = cls.lower().split()
            blocked = (off or "disable" in tokens or "disabled" in tokens
                       or "soldout" in tokens or any(w in text.lower() for w in SOLD_OUT_WORDS))
            out.append((not blocked, text))
        return out

    def scan(self, pop, cfg):
        """우선 날짜부터 범위 안 모든 날짜를 훑어 열린 회차를 찾는다.
        돌려주는 값: 새로 열린 회차, 다시 눌러 볼 '결제 중' 회차, 날짜별 회차 수, 실패한 날짜."""
        pd = cfg["prio_date"]
        order = sorted(cfg["dates"], key=lambda d: (d != pd, d))
        found, held, counts, fails = [], [], {}, []
        self.day_secs, self.day_fetch, self.won, self.skipped_open = {}, {}, None, []
        self.api_turns = {}         # 이번 바퀴는 창의 회차 버튼으로 예매한다
        self.scan_texts = set()     # 창에서 읽은 회차 글자 (회차 목록 직접 부르기를 처음 쓸 때 맞춰 보기용)
        # 지난 날짜와, 계속 눌리지 않는 날짜는 건너뛴다.
        # 2026-12-01 23:39~ 기록: 오늘(12/1) 날짜가 달력에서 눌리지 않아 매번 3초×2번 기다리다 실패 →
        # 한 번 확인이 1.6초 → 8초로 느려졌다 (오늘 회차가 끝나 날짜가 꺼진 것으로 보임).
        today = datetime.date.today()
        dead = self.__dict__.setdefault("dead_days", {})       # 날짜 → 다시 볼 시각
        fail_n = self.__dict__.setdefault("day_fail_n", {})    # 날짜 → 연속 실패 횟수
        self.skipped = [d for d in order if d < today or dead.get(d, 0) > time.time()]
        order = [d for d in order if d not in self.skipped]
        for d in order:
            if not self.monitoring.is_set() or pop.is_closed():
                break
            self.won = self.poke_holds()        # 날짜 사이사이에 열어 둔 예매 화면의 [결제하기]를 다시 누른다
            if self.won:
                break
            day_t = time.time()
            for attempt in (1, 2):      # 실패하면 그 자리에서 한 번 더
                try:
                    rows = self.read_slots(self.select_day(pop, d))
                    counts[d] = len(rows)
                    self.scan_texts.update(text for _, text in rows)
                    for ok, text in rows:
                        if not ok:
                            if self.held.pop(text, None) is not None:
                                self.drop_hold(text)
                                self.log(f"'{text}' 매진됐어요. 먼저 잡은 사람이 결제를 마쳤어요.")
                        elif time_rank(cfg, text) is None:
                            self.skipped_open.append(text)      # 원하는 시간이 아님 → 예매하지 않는다
                        elif text in self.holds:
                            pass        # 열어 둔 예매 화면에서 [결제하기]를 계속 누르는 중
                        elif text not in self.held:
                            found.append((d, text))
                        elif time.time() - self.held[text] >= HELD_RETRY_SEC:
                            held.append((d, text))
                    if attempt == 2:
                        self.log(f"{d.month}/{d.day} 날짜를 다시 시도해서 확인했어요.")
                    fail_n.pop(d, None)
                    break
                except Exception as e:
                    if attempt == 2 or pop.is_closed() or not self.monitoring.is_set():
                        fails.append(f"{d.month}/{d.day}({e.__class__.__name__})")
                        if counts and not pop.is_closed():      # 다른 날짜는 되는데 이 날짜만 안 됨
                            fail_n[d] = fail_n.get(d, 0) + 1
                            if fail_n[d] >= DAY_FAIL_MAX:
                                dead[d] = time.time() + DAY_SKIP_SEC
                                fail_n.pop(d, None)
                                self.log(f"{d.month}/{d.day} 날짜가 {DAY_FAIL_MAX}번 연속 안 눌려서 "
                                         f"{DAY_SKIP_SEC // 60}분 동안 건너뛰어요 (다른 날짜 확인이 느려지지 않게).")
                        break
                    time.sleep(0.5)
            self.day_secs[d] = time.time() - day_t
            if fails and not counts:
                # 첫 날짜부터 안 되면 창이 이상한 것(로그인 풀림 등) → 나머지 날짜는 건너뛰고 바로 창을 새로 연다
                # (예전엔 날짜마다 1분씩 기다려 10분 동안 감시가 멈춰 있었다)
                break
            if found:
                break  # 최우선 날짜부터 보므로, 새로 열린 회차가 있으면 바로 예매로 (늦으면 뺏긴다)
        return found, held, counts, fails

    def api_scan(self, pop, cfg):
        """scan과 같은 일을 창을 다시 열지 않고 회차 목록 한 번 부르기로 한다. 못 부르면 None."""
        self.day_secs, self.day_fetch, self.won, self.skipped_open = {}, {}, None, []
        self.hit_diag = None
        today = datetime.date.today()
        self.skipped = [d for d in cfg["dates"] if d < today]
        self.won = self.poke_holds()
        if self.won:
            return [], [], {}, []
        t0 = time.time()
        want = {f"{d:%Y%m%d}": d for d in cfg["dates"] if d not in self.skipped}
        # 맞춰 보기가 끝난 뒤(self.api)에는 창 안에서 목록을 되풀이해 부르다 새로 열린 회차가 보이면 바로 돌아온다
        opt = None
        if self.api and self.poll_ok:
            known = [x for x, t in self.api_turns.items() if t.get("open")]    # 이미 열려 있던 회차(결제 중·원하지 않는 시간)
            now = time.time()
            soon = any(h.get("until") and h["until"] - OWN_FAST_BEFORE - 1 <= now <= h["until"] + OWN_FAST_AFTER
                       for h in self.holds.values())
            opt = {"every": int(cfg["interval"] * 1000), "days": list(want), "known": known,
                   # 동시에 보내 둘 요청 수: 답이 0.2~0.3초 걸려서(12/9 집 PC) 0.05초를 맞추려면 6개가 필요 (0.15초 이상은 2개)
                   "par": min(6, max(2, round(0.3 / cfg["interval"]))),
                   "budget": int((OWN_FAST_SEC if soon else POLL_BUDGET_HOLD if self.holds else POLL_BUDGET) * 1000)}
            if self.armed and self.armed.get("bc") and not self.fast_off and cfg["auto_reserve"]:
                # 원하는 회차를 pick()과 같은 순서로 (창 안에서 이 순서대로 첫 번째 새로 열린 회차를 바로 누른다)
                wanted = [(want[t["day"]], x) for x, t in self.api_turns.items()
                          if t.get("day") in want and time_rank(cfg, x) is not None]
                wanted.sort(key=lambda w: (time_rank(cfg, w[1]), w[0] != cfg["prio_date"], w[0]))
                opt.update(bc=True, order=[x for _, x in wanted])
        rows = pop.evaluate(TURNS_JS, [getattr(self, "site_req", None), opt])
        self.found_t = time.time()      # 이 목록을 받은 때 (빠른 예매 걸린 시간의 시작점)
        self.poll = None
        if self.api is None:
            try:     # (확인용) 처음 한 번: 응답 머리말과 회차 한 줄의 모든 값
                hd, raw = pop.evaluate("() => [window.__pcHdr || null, (window.__pcRaw || [])[0] || null]")
                raw = {k: v for k, v in (raw or {}).items() if v not in (None, "", [], {})}     # 빈 값은 빼고
                self.log(f"(확인용) 회차 목록 응답 머리말: {json.dumps(hd, ensure_ascii=False)[:500]} / "
                         f"회차 한 줄: {json.dumps(raw, ensure_ascii=False)[:2000]}")
            except Exception:
                pass
            if not getattr(self, "probed", False):
                self.probed = True
                try:
                    pr = pop.evaluate(PROBE_JS, [getattr(self, "site_req", None), list(want)])
                    self.log(f"(확인용) 더 가벼운 신호 재 보기: {json.dumps(pr, ensure_ascii=False)[:6000]}")
                except Exception as e:
                    self.log(f"(확인용) 더 가벼운 신호 재 보기 실패 ({e.__class__.__name__})")
        if isinstance(rows, dict):
            self.poll = rows
            if rows.get("at"):
                self.hit_diag = (rows, want, pop, time.time())     # 기록은 [결제하기]를 누른 뒤에 (늦지 않게)
                self.found_t = rows["at"] / 1000                    # 회차가 보인 목록을 창이 실제로 받은 때 (컴퓨터 시계)
            else:
                self.found_t -= rows.get("age", 0) / 1000
            rows = rows.get("rows")
            self.check_poll(cfg)
        if not isinstance(rows, list):
            raise RuntimeError(rows or "회차 목록 없음")
        counts, turns = {d: 0 for d in want.values()}, {}
        for t in rows:
            d = want.get(t.get("day"))
            text = t.get("text") or ""
            if d is not None and text:
                counts[d] += 1
                turns[text] = t
        if self.api is None:
            # 처음 한 번은 방금 창에서 읽은 회차와 똑같은지 맞춰 본다. 다르면 이 방법은 쓰지 않는다.
            ref = getattr(self, "api_ref", None)
            if not ref:
                raise RuntimeError("맞춰 볼 회차가 아직 없어요")
            if set(turns) != ref:
                diff = sorted(set(turns) ^ ref)[:3]
                raise RuntimeError(f"창의 회차와 달라요 (창 {len(ref)}개, 목록 {len(turns)}개, 예: {diff})")
        found, held = [], []
        for text, t in turns.items():
            d = want[t["day"]]
            if not t.get("open"):
                if self.held.pop(text, None) is not None:
                    self.drop_hold(text)
                    self.log(f"'{text}' 매진됐어요. 먼저 잡은 사람이 결제를 마쳤어요.")
            elif time_rank(cfg, text) is None:
                self.skipped_open.append(text)
            elif text in self.holds:
                pass
            elif text not in self.held:
                found.append((d, text))
            elif time.time() - self.held[text] >= HELD_RETRY_SEC:
                held.append((d, text))
        self.api_turns = turns
        self.day_secs = {d: (time.time() - t0) / max(1, len(counts)) for d in counts}
        return found, held, counts, []

    def log_hit_diag(self, st, want, pop=None, got=None):
        """(확인용, 2026-12-09) 새로 열린 회차가 보인 목록의 머리말·값. 목록이 늦게 바뀌는지(CDN 묵은 답 등),
        다른 신호(남은 수 등)가 있는지 보려고 남긴다. 받는 분 12/9 10:14:35: 0.04초 만에 눌렀는데 이미 남은 자리 없음."""
        try:
            raw = st.get("raw")
            if raw is None and pop is not None and not pop.is_closed():
                # 열린 회차만, 빈 값은 빼고 (전체를 가져오면 수백 ms~1초가 걸린다)
                raw = pop.evaluate("""() => (window.__pcHitRaw || []).filter(t => t.soldOutYn == 'N').map(t =>
                    Object.fromEntries(Object.entries(t).filter(([k, v]) => v !== null && v !== '' &&
                    !(Array.isArray(v) && !v.length))))""")
            opened = [{k: v for k, v in t.items() if v not in (None, "", [], {})}
                      for t in raw or [] if t.get("soldOutYn") == "N"
                      and re.sub(r"\D", "", str(t.get("turnDateTime") or ""))[:8] in want]
            local = datetime.datetime.fromtimestamp(st["now"] / 1000 - st.get("age", 0) / 1000)
            late = f", 창→파이썬 {(got - st['now'] / 1000) * 1000:.0f}ms" if got and st.get("now") else ""
            self.log(f"(확인용) 열린 회차가 보인 목록: 받은 때 {local:%H:%M:%S.%f}"[:-3] + f", 걸린 {st.get('rtt')}ms{late}, "
                     f"머리말 {json.dumps(st.get('hdr'), ensure_ascii=False)[:400]} / "
                     f"열린 회차 값 {json.dumps(opened[:2], ensure_ascii=False)[:2000]}")
        except Exception as e:
            self.log(f"(확인용) 열린 회차 기록 실패 ({e.__class__.__name__})")

    def check_poll(self, cfg):
        """빠른 확인이 정한 간격대로 목록을 불렀는지. 창이 백그라운드라 타이머가 느려지는 등으로 절반도 못 부르면
        파이썬이 한 번씩 부르는 예전 방식으로 돌아간다 (그래도 예전보다 느려지지 않게)."""
        st = self.poll
        if st.get("age") or st.get("ms", 0) < 600:
            return                          # 새 회차를 보고 일찍 끝났거나 너무 짧아 셀 수 없음
        # 0.15초보다 짧은 간격은 답 시간 때문에 다 못 맞출 수 있어서, 0.15초 기준으로도 절반을 못 불렀을 때만 예전 방식으로
        # (12/9 21:55 집 PC 0.05초: 1.2초에 10번인데 25번 기대로 잡아 예전 방식(0.2~0.3초)으로 떨어져 오히려 느려짐)
        expect = st["ms"] / 1000 / max(cfg["interval"], 0.15)
        if st["n"] >= expect * 0.5:
            self.poll_low = 0
            return
        self.poll_low += 1
        if self.poll_low >= 5:
            self.poll_ok = False
            self.log(f"창 안에서 목록을 되풀이해 부르는 게 느려요 ({st['ms'] / 1000:.1f}초에 {st['n']}번, "
                     f"예상 {expect:.0f}번) → 이번 감시 동안은 예전처럼 한 번씩 불러요.")

    def pick(self, found, cfg):
        """원하는 시간 순위가 가장 앞인 회차. 같으면 최우선 날짜, 그다음 이른 날짜."""
        return min(found, key=lambda x: (time_rank(cfg, x[1]), x[0] != cfg["prio_date"], x[0]))

    def press_reserve(self, pop, slot_btn, turn=None):
        """열린 회차 버튼을 누르고 '예매하기'까지 누른 뒤, 새로 열린 예매 화면을 돌려준다. (기다림은 필요한 만큼만)
        turn: 회차 목록을 직접 부른 경우의 회차 정보 → 버튼 대신 그 회차를 바로 고른다."""
        before, url = list(self.ctx.pages), pop.url
        if turn is not None:
            if not pop.evaluate(SELECT_TURN_JS, turn):
                raise RuntimeError("회차를 고르지 못했어요")
        else:
            slot_btn.evaluate("e => { setTimeout(() => e.click(), 0) }", timeout=5000)
        reserve = pop.locator("button:visible, a:visible").filter(has_text="예매하기").first
        last, tries, end = 0.0, 0, time.time() + 15
        while time.time() < end:
            new = [p for p in self.ctx.pages if p not in before]
            if new:
                return new[-1]
            if pop.is_closed() or pop.url != url:
                return pop
            if time.time() - last > 2.5:        # 반응이 없으면 다시 누른다
                if not last and turn is None:
                    pop.wait_for_timeout(120)   # 고른 회차가 화면에 반영될 틈
                last = time.time()
                try:
                    # 최소화된 창에서는 일반 클릭이 화면 갱신을 기다리느라 2초쯤 늦다 → 처음 두 번은 기다리지 않는 클릭
                    tries += 1
                    if tries <= 2:
                        reserve.evaluate("e => { setTimeout(() => e.click(), 0) }", timeout=4000)
                    else:
                        reserve.click(timeout=4000)
                except Exception:
                    if pop.is_closed() or pop.url != url or len(self.ctx.pages) > len(before):
                        continue
                    if self.captcha(pop):
                        raise RuntimeError("보안 확인이 떴어요")
            self.page.wait_for_timeout(30)
        raise RuntimeError("예매 화면이 안 열렸어요")

    def open_browser(self, p, cfg):
        """브라우저를 열고 (필요하면) 자동 로그인. 로그인 상태면 True."""
        PROFILE.mkdir(exist_ok=True)
        if getattr(self, "ctx", None):  # 다시 열 때는 이전 브라우저를 정리
            try:
                self.ctx.close()
            except Exception:
                pass
        self.armed = None
        kw = dict(headless=False, locale="ko-KR",
                  chromium_sandbox=True,   # '--no-sandbox' 경고 제거
                  viewport={"width": 1280, "height": 800})
        if not os.path.exists(p.chromium.executable_path):   # Playwright 브라우저가 없는 컴퓨터는 설치된 크롬으로
            kw["channel"] = "chrome"
        self.ctx = p.chromium.launch_persistent_context(str(PROFILE), **kw)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.goto(cfg["url"])
        out = self.logged_out()
        if out and self.auto_login(cfg):
            out = False
        return out is False

    def browser_alive(self):
        try:
            return bool(self.ctx.pages) and not self.page.is_closed()
        except Exception:
            return False

    def begin(self, p, cfg):        # 이름을 start로 하면 스레드의 start()를 덮어쓴다
        """브라우저 열기 → 로그인(또는 사람이 로그인할 때까지 대기) → 감시."""
        self.monitoring.set()
        if self.browser_alive():
            self.keep_dialogs(False)
            self.page.goto(cfg["url"])
            logged = self.logged_out() is False or self.auto_login(cfg)
        else:
            self.ui.q.put(("state", ("브라우저 여는 중", "run")))
            logged = self.open_browser(p, cfg)
        if not logged:
            self.log("로그인해 주세요. 로그인되면 감시를 바로 시작해요.")
            self.ui.q.put(("state", ("로그인하면 감시 시작", "warn")))
        while not logged and self.monitoring.is_set():
            self.page.wait_for_timeout(1000)        # 창이 닫히면 오류로 빠져나간다
            logged = self.logged_out() is False
        if not self.monitoring.is_set():
            self.log("멈췄어요.")
            self.ui.q.put(("stopped", None))
            return
        self.ui.q.put(("state", ("감시 중", "run")))
        self.loop(cfg)

    def run(self):
        with sync_playwright() as p:
            while True:
                cmd, cfg = self.cmds.get()
                try:
                    if cmd == "open":
                        self.ui.q.put(("opened", self.open_browser(p, cfg)))
                    elif cmd == "start":
                        self.begin(p, cfg)
                    elif cmd == "quit":
                        break
                except Exception as e:
                    self.monitoring.clear()
                    if "TargetClosed" in e.__class__.__name__ or not self.browser_alive() and "closed" in str(e):
                        self.log("브라우저 창이 닫혀서 멈췄어요.")
                    else:
                        self.log(f"오류: {e.__class__.__name__}: {str(e)[:150]}")
                    self.ui.q.put(("stopped", None))

    def keep_dialogs(self, on):
        """Playwright는 듣는 곳이 없으면 확인창을 자동으로 '취소'한다 → 사람이 예매하는 동안은 그대로 두고 사람이 누르게."""
        if getattr(self, "_dlg", None):
            try:
                self.ctx.remove_listener("dialog", self._dlg)
            except Exception:
                pass
            self._dlg = None
        if on:
            def heard(d):
                if getattr(d, "page", None) in [h["page"] for h in self.holds.values()] + self.armed_pages():
                    return      # 열어 둔 예매 화면의 안내창은 그 화면이 따로 처리한다 (keep_hold, arm)
                self.last_dialog = d.message[:150]
                if d.type == "alert" and LOST_RE.search(d.message):     # 놓쳤다는 안내 → [확인] 누르고 다시 감시
                    self.lost = True
                    if not self.quiet:
                        self.log(f"사이트 안내창: {self.last_dialog} → [확인]을 눌렀어요.")
                    d.accept()
                elif d.type in ("alert", "confirm") and self.auto_confirm:   # 0원 결제 마무리 중: '결제할까요?'에도 [확인]
                    self.log(f"사이트 안내창: {self.last_dialog} → [확인]을 눌렀어요.")
                    d.accept()
                elif d.type == "alert" and self.auto_alert:      # 자동 진행 중의 단순 안내는 닫고 글만 남긴다 (열어 두면 멈춤)
                    self.log(f"사이트 안내창: {self.last_dialog}")
                    d.accept()
                else:
                    self.log(f"사이트 안내창: {self.last_dialog} (창에서 직접 눌러 주세요)")
            self.last_dialog, self.lost = None, False
            self._dlg = heard
            self.ctx.on("dialog", self._dlg)

    def save_page(self, pg, tag):
        """예매 화면을 이 PC의 팝콘 폴더에만 저장 (다음에 자동화를 고칠 때 쓰려고. GitHub에는 안 올라감)."""
        try:
            (BASE / f"예매화면_{datetime.datetime.now():%H%M%S}_{tag}.html").write_text(pg.content(), encoding="utf-8")
        except Exception:
            pass

    def fill_tickets(self, pg):
        """예매 1단계: 입장티켓 1 → [선택완료] → 가격/매수 1. ([결제하기]는 press_pay) 됐으면 None, 아니면 이유.
        수량 화면이 AUTO_QTY_JS로 이미 스스로 진행 중이면 그 결과를 받는다 (0원이면 [결제하기]까지 → self.auto_pressed)."""
        self.auto_pressed, self.auto_diag = False, None
        try:
            pg.wait_for_load_state("domcontentloaded", timeout=15000)
            r = "pressed" if "/payment" in pg.url else pg.evaluate("() => window.__pdAuto || null")
            if r is None and "/payment" in pg.url:     # 그사이 스스로 결제 화면까지 넘어갔다
                r = "pressed"
            if r is None:       # 자동 진행이 안 돌았다 → 왜 그런지 남긴다 (log_trace)
                try:
                    self.auto_diag = pg.evaluate("() => window.__pdDiag || '스크립트 안 돎'") + f" @{pg.url[:60]}"
                except Exception:
                    pass
                r = pg.evaluate(TICKET_JS)
            elif r == "pressed":
                self.auto_pressed, r = True, "ok"
        except Exception as e:
            if not self.lost:       # 묻는 순간 결제 화면으로 넘어가는 중이었을 수 있다 (조금만 기다려 본다)
                try:
                    pg.wait_for_url(lambda u: "/payment" in u, timeout=2000)
                except Exception:
                    pass
            if "/payment" in pg.url or self.lost:      # 스스로 [결제하기]까지 눌러 화면이 넘어갔다 / 놓쳤다는 안내
                self.auto_pressed, r = True, "ok"
            else:
                r = f"화면이 바뀌었어요 ({e.__class__.__name__})"
        if r == "ok":
            return None
        if self.captcha(pg):
            r = "보안 확인이 떴어요"
        self.save_page(pg, "막힘")
        return r

    def is_free(self, pg):
        """화면에 보이는 금액이 하나 이상 있고 전부 0원일 때만 True."""
        text = pg.evaluate("() => document.body.innerText")
        won = re.findall(r"[₩￦]\s*([\d,]+)|([\d,]+)\s*원", text)
        nums = [int((a or b).replace(",", "") or 0) for a, b in won if (a or b).strip(",")]
        return bool(nums) and not any(nums)

    def press_pay(self, pg, pressed=False):
        """[결제하기]를 한 번 누르고 (결과, 글). 결과: paid=결제 화면으로 / lost=다른 사람이 먼저 / dialog=다른 안내창 / none.
        pressed: 수량 화면이 스스로 이미 눌렀음 (AUTO_QTY_JS) → 누르지 않고 답만 기다린다 (이미 온 안내창도 그대로 본다)."""
        url = pg.url
        if not pressed:
            self.last_dialog = None
            if not pg.evaluate(PRESS_PAY_JS):
                return "none", "[결제하기] 버튼을 못 찾았어요. 직접 누르세요!"
        end = time.time() + 12
        while (time.time() < end and not self.last_dialog and pg.url == url and "/payment" not in pg.url
               and not pg.is_closed()):
            self.page.wait_for_timeout(20 if pressed else 50)
        if self.last_dialog:
            if self.lost:
                return "lost", f"다른 사람이 먼저 잡았어요: {self.last_dialog}"
            if "1매" in (self.last_dialog or ""):
                # 회차당 1매 제한 = 내 계정이 이미 그 회차 자리를 잡고 있다 (다른 탭에서 먼저 잡았을 수 있음) → 결제 화면 탭을 찾아 앞으로
                for other in list(self.ctx.pages):
                    try:
                        if other is not pg and not other.is_closed() and "/payment" in other.url:
                            other.bring_to_front()
                            return "dialog", ("내 계정이 이미 이 회차 자리를 잡고 있어요! 앞으로 띄운 결제 화면 탭에서 바로 결제하세요. "
                                              f"“{self.last_dialog}”")
                    except Exception:
                        pass
                return "own", ("[결제하기]를 눌렀는데 “회차당 1매” 안내가 떴어요. 내 계정이 이미 이 회차 자리를 잡고 있는데 "
                               f"결제 화면이 없어요. “{self.last_dialog}”")
            return "dialog", f"[결제하기]를 눌렀고 안내창이 떴어요. 직접 확인하세요! “{self.last_dialog}”"
        if "/payment" in pg.url:
            return "paid", "자리를 잡았어요! 결제 화면에서 제한 시간 안에 마무리하세요!"
        if pg.is_closed() or pg.url != url:
            return "moved", "[결제하기]를 눌러 다음 화면으로 넘어갔어요. 확인하고 마무리하세요!"
        return "none", "[결제하기]를 눌렀는데 화면이 그대로예요. 직접 확인하세요!"

    def finish_payment(self, pg):
        """결제 화면에서 필수 약관을 모두 체크하고 '₩0 결제하기'를 누른다. (결과, 글). 결과: done / stuck"""
        url, self.last_dialog = pg.url, None
        self.auto_confirm = True
        try:
            pg.wait_for_load_state("domcontentloaded", timeout=15000)
            before = pg.evaluate(ALERTS_JS)
            snap.save(pg, BASE, "팝콘", "결제화면_누르기전", self.log)    # 실제 결제 화면 모양을 남겨 둔다 (아직 실사용 확인 전)
            r = pg.evaluate(FINISH_JS)
            if r != "ok":
                self.save_page(pg, "결제막힘")
                snap.save(pg, BASE, "팝콘", "결제막힘", self.log)
                return "stuck", f"결제 화면에서 멈췄어요: {r}. 직접 마무리하세요!"
            self.log("결제 화면: 약관을 모두 체크하고 [₩0 결제하기]를 눌렀어요.")
            end, shown = time.time() + 15, ""
            while time.time() < end and not pg.is_closed() and pg.url == url:
                shown = pg.evaluate(ALERTS_JS)
                if shown and shown != before:
                    break
                self.page.wait_for_timeout(100)
            if pg.is_closed() or pg.url != url:
                snap.save(pg, BASE, "팝콘", "결제후_넘어감", self.log)
                return "done", "[₩0 결제하기]까지 눌러 다음 화면으로 넘어갔어요. 예매 완료됐는지 확인하세요!"
            new = shown and shown != before
            snap.save(pg, BASE, "팝콘", "결제후", self.log)
            if new and "완료" in shown:
                return "done", f"예매가 끝났어요! “{shown[:100]}”"
            self.save_page(pg, "결제후")
            if new:
                return "stuck", f"[₩0 결제하기]를 눌렀더니 안내가 떴어요. 직접 확인하세요! “{shown[:100]}”"
            if self.last_dialog:
                return "stuck", f"[₩0 결제하기]를 눌렀더니 안내창이 떴어요. 직접 확인하세요! “{self.last_dialog}”"
            return "stuck", "[₩0 결제하기]를 눌렀는데 화면이 그대로예요. 직접 확인하세요!"
        except Exception as e:
            return "stuck", f"결제 화면 자동 진행이 막혔어요 ({e.__class__.__name__}). 직접 마무리하세요!"
        finally:
            self.auto_confirm = False

    def keep_hold(self, text, d, pg, until=None):
        """다른 사람이 결제 중인 회차의 예매 화면(수량 1까지 고른 상태)을 닫지 않고 열어 둔다.
        감시하는 틈틈이 poke_holds가 [결제하기]만 다시 눌러, 자리가 풀리는 순간 바로 잡는다."""
        st = {"d": d, "page": pg, "url": pg.url, "last": time.time(), "sent": 0.0, "msg": None, "n": 1, "until": until}
        if until is not None or self.own_text == text:      # 내가 잡고 있는 자리: 풀릴 때(모르면 8분+) 조금 지나면 그만
            st["own"], st["end"] = True, (until + OWN_FAST_AFTER + 30 if until else time.time() + PREEMPT_SEC + 60)

        def heard(dl):
            st["msg"] = dl.message[:150]
            try:
                dl.accept() if dl.type == "alert" else dl.dismiss()
            except Exception:
                pass
        st["fn"] = heard
        pg.on("dialog", heard)
        self.holds[text] = st

    def drop_hold(self, text, why=None, close=True):
        st = self.holds.pop(text, None)
        if not st:
            return
        if why:
            self.log(f"'{text}' 예매 화면에서 [결제하기]를 그만 눌러요: {why}")
        try:
            st["page"].remove_listener("dialog", st["fn"])
            if close:
                st["page"].close()
        except Exception:
            pass

    def poke_holds(self):
        """열어 둔 예매 화면들에서 [결제하기]를 다시 누른다. 결제 화면으로 넘어간 게 있으면 (회차, 상태)."""
        now = time.time()
        for text, st in list(self.holds.items()):
            pg = st["page"]
            try:
                if pg.is_closed():
                    self.drop_hold(text, "예매 화면이 닫혔어요")
                    continue
                if "/payment" in pg.url:
                    return text, st
                if st.get("own") and now > st["end"]:
                    self.drop_hold(text, "내 계정이 잡고 있던 자리가 풀릴 시간이 지났어요")
                    continue
                fast = st.get("until") and st["until"] - OWN_FAST_BEFORE <= now <= st["until"] + OWN_FAST_AFTER
                if st["sent"]:                  # 누른 결과를 기다리는 중
                    if st["msg"]:
                        if not (LOST_RE.search(st["msg"]) or st.get("own") and OWN_RE.search(st["msg"])):
                            self.drop_hold(text, f"다른 안내가 떴어요 “{st['msg']}”")
                            continue
                        st["sent"], st["msg"] = 0.0, None      # 아직 결제 중 → 다음에 또 누른다
                    elif pg.url != st["url"]:
                        self.drop_hold(text, f"예매 화면이 넘어갔어요 ({pg.url.split('?')[0]})")
                        continue
                    elif now - st["sent"] < 10:
                        continue
                    else:
                        st["sent"] = 0.0        # 10초 동안 답이 없으면 다시 누른다
                if now - st["last"] >= (OWN_FAST_SEC if fast else HOLD_PRESS_SEC):
                    st["last"] = st["sent"] = now
                    if not pg.evaluate(PRESS_PAY_JS):
                        self.drop_hold(text, "[결제하기] 버튼이 없어졌어요")
                        continue
                    st["n"] += 1
            except Exception as e:
                if not pg.is_closed() and "/payment" in pg.url:
                    return text, st
                self.drop_hold(text, f"화면이 바뀌었어요 ({e.__class__.__name__})")
        return None

    def take_hold(self, cfg, text, st):
        """열어 둔 예매 화면이 결제 화면으로 넘어갔다 = 결제 중이던 자리가 풀려서 잡았다."""
        t0, pg = time.time(), st["page"]
        self.drop_hold(text, close=False)
        self.held.pop(text, None)
        self.log(f"결제 중이던 '{text}' 자리가 풀려서 잡았어요! ([결제하기] {st['n']}번째, "
                 f"누른 뒤 {t0 - st['last']:.1f}초)")
        head = f"{text} 회차 자리가 풀려서 잡았어요!"
        self.told[text] = time.time()
        self.keep_dialogs(True)
        self.auto_alert = True
        for t in list(self.holds):              # 다른 회차는 이제 안 눌러도 된다 (한 장이면 충분)
            self.drop_hold(t)
        how, note = self.finish_payment(pg)
        self.log(f"{note.splitlines()[0]} (결제 화면 뒤 {time.time() - t0:.1f}초)")
        return self.hand_over(pg, how, note, head, text, True)

    # ---------- 빠른 예매: 미리 열어 둔 수량 화면 ----------
    def armed_pages(self):
        st = self.armed
        return [st["page"]] if st else []

    def disarm(self, close=True):
        """미리 열어 둔 수량 화면을 그만 쓴다 (close=False: 결제 화면처럼 사람이 이어서 쓸 화면이면 닫지 않는다)."""
        st, self.armed = self.armed, None
        if not st:
            return
        try:
            if st.get("fn"):
                st["page"].remove_listener("dialog", st["fn"])
            if close and not st["page"].is_closed():
                st["page"].close()
        except Exception:
            pass

    def fast_trusted(self):
        return self.fast_won or self.fast_ok_n >= FAST_VERIFY

    def maybe_arm(self, pop, cfg):
        """회차 목록을 바로 부르는 중이고 빈자리가 없을 때, 빠른 예매용 수량 화면이 없으면 연다."""
        now = time.time()
        if self.fast_off or not cfg["auto_reserve"] or not self.api or not self.api_turns:
            return
        st = self.armed
        if st:
            try:
                alive = not st["page"].is_closed() and urlsplit(st["page"].url).path == "/order/quantity/view"
            except Exception:
                alive = False
            if alive and now - st["t"] < ARM_REFRESH_SEC:
                return
            if not alive:
                self.log("빠른 예매용 수량 화면이 닫혔거나 넘어가서 다시 열어요.")
            self.disarm()
        if now < self.arm_next or now - self.flag_t < ARM_AFTER_FLAG_SEC:
            return
        self.arm(pop, cfg)

    def arm(self, pop, cfg):
        """새 탭에 수량 화면을 열고 입장티켓 1장·가격 1장까지 골라 둔다 ([결제하기]는 누르지 않음).
        기준 회차는 원하는 시간의 회차 아무거나 (매진이어도 수량 화면은 열린다). 다른 회차로 바꾸기도 미리 시험한다."""
        t_start = time.time()
        prio = f"{cfg['prio_date']:%Y%m%d}"
        turns = sorted((t for x, t in self.api_turns.items() if time_rank(cfg, x) is not None),
                       key=lambda t: (time_rank(cfg, t["text"]), t["day"] != prio, t["day"], t["text"]))
        if not turns:
            return
        base = turns[self.arm_n % len(turns)]
        try:
            r = pop.evaluate(ARM_REQ_JS, base)
            if not isinstance(r, dict) or "json" not in r:
                raise RuntimeError(str(r))
            hidden = self.win_state(self.page) == "minimized"
            pg = self.ctx.new_page()
            if hidden:
                self.minimize(pg)       # 새 탭이 최소화된 창을 올렸으면 다시 내린다
            st = {"page": pg, "t": time.time(), "msg": None, "base": base["text"]}

            def heard(dl):              # 이 화면의 안내창은 글만 남기고 닫는다 (열어 두면 화면이 멈춘다)
                st["msg"] = dl.message[:150]
                try:
                    dl.accept() if dl.type == "alert" else dl.dismiss()
                except Exception:
                    pass
            st["fn"] = heard
            pg.on("dialog", heard)
            self.armed = st
            pg.add_init_script(ARM_INIT_JS.replace("__JSON__", json.dumps(r["json"])))
            u = urlsplit(pop.url)
            pg.goto(f"{u.scheme}://{u.netloc}/order/quantity/view", wait_until="domcontentloaded", timeout=15000)
            v = pg.evaluate(TICKET_JS)
            if v != "ok":
                raise RuntimeError(v)
            s = pg.evaluate(ARMED_JS)
            if not s.get("ready"):
                raise RuntimeError(f"준비 상태가 아니에요 {s}" + (f" / 안내창: {st['msg']}" if st["msg"] else ""))
            test = next((t for t in turns if t["seq"] != base["seq"]), None)
            tr = pg.evaluate(FIRE_JS, {"t": test, "dry": True}) if test else None
            if tr and not tr.get("ok"):
                raise RuntimeError(f"다른 회차('{test['text']}')로 바꾸기 시험: {tr.get('err')}")
            try:
                st["bc"] = bool(pg.evaluate(GO_INSTALL_JS))
            except Exception as e:      # 못 걸면 예전처럼 파이썬이 누른다
                st["bc"] = False
                self.log(f"창 안에서 바로 누르기를 못 걸었어요 ({e.__class__.__name__}) → 파이썬이 눌러요.")
            try:        # 원하는 회차들의 가격 정보를 탭 안에서 천천히 미리 받아 둔다 (기다리지 않음)
                pg.evaluate(PRICE_PREFETCH_JS, [t["seq"] for t in turns])
            except Exception:
                pass
            if hidden:
                self.minimize(pg)
            else:
                try:
                    pop.bring_to_front()    # 보던 화면을 다시 앞으로
                except Exception:
                    pass
        except Exception as e:
            why = str(e).strip().splitlines()[0][:200] if str(e).strip() else e.__class__.__name__
            if self.arm_fail == 0 and self.armed is not None and not self.armed["page"].is_closed():
                snap.save(self.armed["page"], BASE, "팝콘", "빠른예매준비실패", self.log)    # 처음 한 번만 화면을 남긴다
            self.disarm()
            if not self.browser_alive() or pop.is_closed():
                raise
            self.arm_fail += 1
            self.arm_n += 1             # 다음엔 다른 회차로 시도
            wait = min(ARM_RETRY_SEC * 2 ** (self.arm_fail - 1), ARM_RETRY_MAX)
            self.arm_next = time.time() + wait
            self.log(f"빠른 예매 준비가 안 됐어요 ({why}). 빈자리가 나면 예전 방식으로 예매해요. "
                     f"{wait // 60 if wait >= 60 else wait}{'분' if wait >= 60 else '초'} 뒤 다시 준비해 볼게요.")
            return
        self.arm_fail = 0
        msg = (f"'{base['text']}' 기준, {time.time() - t_start:.1f}초"
               + (f", 다른 회차로 바꾸기 시험 {tr['prep']}ms" if tr else ""))
        if not self.armed_logged:
            self.armed_logged = True
            self.log(f"빠른 예매 준비 완료: 수량 화면을 새 탭에 미리 열어 뒀어요 ({msg}). 빈자리가 보이면 그 화면에서 "
                     "회차만 바꿔 [결제하기]를 바로 눌러요. 이 탭은 닫지 마세요 (닫으면 다시 열어요).")
        else:
            self.log(f"빠른 예매 화면을 새로 준비했어요 ({msg}).")

    def fire_armed(self, cfg, text):
        """미리 열어 둔 수량 화면에서 text 회차로 [결제하기]를 누른다. 눌렀으면 정보(dict), 못 썼으면 None (→ 예전 방식)."""
        st, turn = self.armed, self.api_turns.get(text)
        if self.fast_off or not st or turn is None or not cfg["auto_reserve"]:
            return None
        pg, t0, bc_on = st["page"], time.time(), st.get("bc")
        st["msg"] = None
        self.trace, self.trace_t0 = [], getattr(self, "found_t", t0)   # 주고받은 요청 시각 (log_trace와 같은 방식)
        try:
            if pg.is_closed():
                r = None
            elif st.get("bc"):
                r = pg.evaluate(GO_JS, {"seq": turn["seq"], "text": turn["text"], "cancel": turn.get("cancel", "")})
                if r is None:       # 화면이 새로 떠서 걸어 둔 게 없어졌다
                    st["bc"] = False
                    r = pg.evaluate(FIRE_JS, {"t": turn, "dry": False})
            else:
                r = pg.evaluate(FIRE_JS, {"t": turn, "dry": False})
        except Exception as e:
            r = {"err": f"{e.__class__.__name__}: {str(e).strip().splitlines()[0][:80] if str(e).strip() else ''}"}
        if (not isinstance(r, dict) or not r.get("ok")) and bc_on:
            # 창 안에서 먼저 눌러 이미 결제 화면으로 넘어갔으면(또는 넘어가는 중이면) 성공한 것 → 이 화면을 닫으면 안 된다.
            # 2026-12-09 15:19 12/11 19:00: 창 안에서 잡아 결제 화면으로 넘어가는 중(주소는 아직 수량 화면)에
            # 'Execution context was destroyed'가 나서 실패로 보고 이 탭을 닫았다 → 자리는 내 계정이 잡은 채 결제 화면을 잃었다.
            moved, end = False, time.time() + 5
            while time.time() < end and not moved:
                try:
                    if pg.is_closed():
                        break
                    if "/payment" in pg.url:
                        moved = True
                        break
                    moved = bool(pg.evaluate(
                        "() => { const g = window.__pdGoing; return !!(g && Date.now() - g.at < 8000)"
                        " || !!sessionStorage.getItem('__pdFire') || !!sessionStorage.getItem('preemptData'); }"))
                    if not moved and "context was destroyed" not in str((r or {}).get("err", "")):
                        break           # 넘어가는 중이 아니고 누른 흔적도 없으면 정말 못 쓴 것
                except Exception:
                    pass                # 화면이 넘어가는 중 → 조금 기다렸다 다시 본다
                self.page.wait_for_timeout(50)
            if moved:
                r = {"ok": True, "via": "bc", "prep": None}
                try:        # 결제 화면으로 넘어가기 전에 적어 둔 누른 때 (같은 탭의 sessionStorage)
                    f = pg.evaluate("() => JSON.parse(sessionStorage.getItem('__pdFire') || 'null')") or {}
                    if f.get("clickAt"):
                        r.update(clickAt=f["clickAt"], cached=f.get("cached"))
                except Exception:
                    pass
        if not isinstance(r, dict) or not r.get("ok"):
            self.trace = None
            why = (r or {}).get("err") if isinstance(r, dict) else "화면이 닫혔어요"
            self.log(f"빠른 예매를 못 썼어요 ({why}" + (f" / 안내창: {st['msg']}" if st["msg"] else "")
                     + ") → 예전 방식으로 예매해요.")
            # 창 안에서 누를 수 있던 탭은 혹시 자리를 잡았을 수 있어 닫지 않는다 (결제 화면을 잃지 않게)
            self.disarm(close=not bc_on or pg.is_closed())
            self.arm_next = time.time() + ARM_RETRY_SEC
            return None
        r["t0"], r["t1"] = t0, time.time()
        self.fired_at[text] = r.get("at", t0 * 1000) / 1000 if r.get("at") else t0
        if r.get("clickAt"):
            r["t1"] = r["clickAt"] / 1000       # 실제로 [결제하기]를 누른 때 (창 안에서 눌렀으면 파이썬보다 앞선다)
        return r

    def after_fire(self, shot, cfg, d, text, others, retry):
        """빠른 예매 [결제하기]의 답을 기다려 처리한다.
        True: 놓쳐서 다시 감시 / False: 사람이 이어받음 / None: 예전 방식으로 (한 번 더) 예매해 본다."""
        st = self.armed
        pg, found_t = st["page"], getattr(self, "found_t", shot["t0"])
        res, end = None, time.time() + FAST_WAIT_SEC
        while time.time() < end:
            try:
                if pg.is_closed():
                    break
                res = pg.evaluate("() => window.__pdFire || JSON.parse(sessionStorage.getItem('__pdFire') || 'null')")
                if res:
                    break
                if "/payment" in pg.url:
                    res = {"code": "SUCCESS"}
                    break
            except Exception:
                pass            # 결제 화면으로 넘어가는 중
            self.page.wait_for_timeout(10)
        code = (res or {}).get("code") or "답 없음"
        tr, self.trace = self.trace or [], None
        if not (retry and code in LOST_CODES):      # 결제 중 회차를 다시 눌러 보다 또 놓친 건 조용히 (3초마다라 쌓인다)
            self.log(f"빠른 예매 걸린 시간: 발견→[결제하기] {(shot['t1'] - found_t) * 1000:.0f}ms"
                     + (" (창 안에서 바로 누름)" if shot.get("via") == "bc" else " (파이썬이 누름)" if shot.get("via") else "")
                     + " "
                     + ("(가격 정보는 미리 받아 둔 것), 누른 뒤 답 " if shot.get("cached") else
                        f"(그중 가격 정보 받기 {shot.get('prep')}ms), 누른 뒤 답 ")
                     + (f"{res['ms']}ms" if res and res.get("ms") is not None else "-") + f" → {code}"
                     + (" | 요청: " + " / ".join(tr) if tr else ""))
        prio = d == cfg["prio_date"] and time_rank(cfg, text) == 0
        head = f"{'⭐ 최우선 ' if prio else ''}{text} 회차가 예매 가능해 보여요!"
        if others:
            head += f"\n(그 외 열린 회차: {', '.join(others)})"
        tell = not retry and time.time() - self.told.get(text, 0) > TELL_SEC
        if code == "SUCCESS" or (not pg.is_closed() and "/payment" in pg.url):
            self.fast_won = True
            self.disarm(close=False)        # 이제 결제 화면 → 결제 마무리·사람이 쓰는 화면
            try:
                pg.wait_for_url(lambda u: "/payment" in u, timeout=10000)
            except Exception:
                pass
            if retry:
                self.log(f"결제 중이던 '{text}' 자리가 풀렸어요!")
            self.log(f"자리를 잡았어요! 빠른 예매 (발견 뒤 {time.time() - found_t:.1f}초)")
            if tell:
                self.told[text] = time.time()
                self.tell("🎟 취소표 발견!\n" + head)
            self.held.pop(text, None)
            self.keep_dialogs(True)
            self.auto_alert = True
            for t in list(self.holds):      # 다른 회차는 이제 안 눌러도 된다 (한 장이면 충분)
                self.drop_hold(t)
            how, note = self.finish_payment(pg)
            self.log(f"{note.splitlines()[0]} (발견 뒤 {time.time() - found_t:.1f}초)")
            return self.hand_over(pg, how, note, head, text, tell)
        if code in LOST_CODES:
            if not retry and not self.fast_trusted():
                # 빠른 예매가 이 사이트에서 정말 맞게 동작하는지: 처음 몇 번은 예전 방식으로도 눌러 본다
                self.log(f"빠른 예매는 '{text}'을 놓쳤어요 ({code}). 맞게 동작하는지 확인하려고 예전 방식으로도 "
                         f"한 번 더 눌러 봐요 ({self.fast_ok_n + 1}/{FAST_VERIFY}).")
                self.fast_check = text
                return None
            first = text not in self.held
            self.held[text] = time.time()
            if not retry:
                if tell:
                    self.told[text] = time.time()
                    self.tell("🎟 취소표 발견!\n" + head)
                if first:
                    self.log(f"'{text}'은 다른 사람이 먼저 잡아 결제 중이에요. 결제를 안 하고 풀리면 바로 잡도록 "
                             f"매진될 때까지 {HELD_RETRY_SEC}초마다 다시 눌러 볼게요.")
                    if tell:
                        self.tell(f"😢 {text} 다른 사람이 먼저 잡아 결제 중이에요. 풀리면 바로 잡도록 계속 눌러 볼게요.")
            return True
        msg = st.get("msg")
        if code == "FAILURE_ORDER_LIMIT":
            # 회차당 1매 = 내 계정이 이미 잡고 있다 → 예전 방식으로 예매 화면을 열어 결제 화면 탭을 찾거나 풀릴 때까지 누른다
            self.log("빠른 예매: '회차당 1매' → 내 계정이 이미 잡고 있어요. 예전 방식으로 이어서 확인해요.")
            return None
        if res is None or code.startswith("HTTP") or code == "NO_CODE":
            # 답이 없거나 오류 → 화면을 확인해야 한다 (늦게라도 자리를 잡았을 수 있어 닫지 않고 사람에게 넘긴다)
            if res is not None and not pg.is_closed() and "/payment" not in pg.url:
                self.log(f"빠른 예매 요청이 실패했어요 ({code}) → 예전 방식으로 예매해요.")
                self.disarm()
                self.arm_next = time.time() + ARM_RETRY_SEC
                return None
            self.disarm(close=False)
            note = "[결제하기]를 눌렀는데 답이 없어요. 브라우저에서 직접 확인하세요!"
        else:                       # FAILURE_ORDER_LIMIT(1인 매수 제한) 등 → 사람이 확인
            self.disarm(close=False)
            note = f"[결제하기]를 눌렀고 안내가 떴어요 ({code}). 직접 확인하세요!" + (f" “{msg}”" if msg else "")
        self.log(note)
        if tell:
            self.told[text] = time.time()
            self.tell("🎟 취소표 발견!\n" + head)
        self.keep_dialogs(True)
        return self.hand_over(pg, "none", note, head, text, tell)

    def attend(self, pg):
        """사람이 예매를 마칠 때까지 안내창을 살려 두고 다음 화면을 기록한다. 좌석을 놓쳤다는 안내면 True(다시 감시)."""
        end, url = time.time() + 20 * 60, pg.url
        if "/payment" in url:
            self.page.wait_for_timeout(1500)
            self.save_page(pg, "결제화면")
        while time.time() < end and self.monitoring.is_set() and self.browser_alive() and not pg.is_closed():
            self.page.wait_for_timeout(300)
            if self.lost:
                return True
            if pg.url != url:
                url = pg.url
                self.log(f"예매 화면이 넘어갔어요: {url.split('?')[0]}")
                self.page.wait_for_timeout(1500)
                self.save_page(pg, "다음단계")
        return False

    def wait_login(self, cfg):
        """다시 로그인될 때까지 기다린다 (예약 페이지를 10초마다 다시 불러 확인). 로그인되면 True, 멈추면 False."""
        last = auto_t = time.time()
        while self.monitoring.is_set():
            self.page.wait_for_timeout(1000)        # 창이 닫히면 오류로 빠져나간다
            # 자리를 비운 사이(밤 등)에도 이어지게, 저장된 아이디가 있으면 RELOGIN_SEC(2분)마다 자동 로그인을 다시 해 본다
            # (2026-12-02 00:48 로그인 풀림 → 자동 로그인 한 번 실패 → 02:59까지 2시간 동안 감시가 멈춰 있었다)
            if (time.time() - auto_t >= RELOGIN_SEC and cfg.get("id") and cfg.get("pw")
                    and not getattr(self, "login_captcha", False)):
                auto_t = time.time()
                try:
                    self.page.goto(cfg["url"])
                    self.main_t, self.main_url = time.time(), self.page.url
                    if self.captcha(self.page):
                        auto_t = float("inf")       # 보안 확인이 뜨면 더는 자동으로 하지 않는다
                    elif self.logged_out() is False or self.auto_login(cfg):
                        return True
                except Exception:
                    if not self.browser_alive():
                        raise
                last = time.time()
                continue
            if time.time() - last >= 10:
                last = time.time()
                try:
                    self.page.goto(cfg["url"])
                    self.main_t, self.main_url = time.time(), self.page.url
                except Exception:
                    if not self.browser_alive():
                        raise
                    continue
            if self.logged_out() is False:
                return True
        return False

    def halt(self, msg):
        """감시가 스스로 멈출 때: 팝업 + 텔레그램 (자리를 비워도 알 수 있게)."""
        self.tell("⚠️ 취소표 감시가 멈췄어요\n" + msg)
        self.ui.q.put(("alert", msg))

    def loop(self, cfg):
        self.monitoring.set()
        ds = cfg["dates"]
        self.log(f"감시 시작: {ds[0].month}/{ds[0].day}~{ds[-1].month}/{ds[-1].day} 전체 회차, "
                 f"최우선 날짜 {cfg['prio_date'].month}/{cfg['prio_date'].day}, 원하는 시간 {times_label(cfg)}, "
                 + "".join(f"{d.month}/{d.day}은 {h}:{m:02d}까지, " for d, (h, m) in sorted((cfg.get("day_until") or {}).items()))
                 + f"{cfg['interval']:g}초 간격")
        pop = None
        self.relogin_tried = False
        # [감시 시작]마다 처음부터 다시 시도한다 (지난번에 한 번 안 됐다고 계속 느린 방식으로 남지 않게)
        self.api, self.api_fail, self.api_ref = None, 0, None
        self.api_off_t, self.api_wait = 0.0, API_RETRY_SEC
        self.poll, self.poll_ok, self.poll_low = None, True, 0
        self.same_tab, self.same_tab_fail = True, 0
        try:
            self.watch_site_req()
        except Exception as e:
            self.log(f"회차 목록 요청을 기록하지 못했어요 ({e.__class__.__name__})")
        slow_logged = opened_t = held_logged = 0.0
        stale_n, round_sum, open_sum, round_n = 0, 0.0, 0.0, 0
        n = 0
        while self.monitoring.is_set():
            n += 1
            round_t = time.time()
            self.poll = None
            # 바로 불러오기가 한 번 실패해도(로그인이 잠깐 풀리는 등) 조금 뒤 다시 시도한다.
            # (2026-12-07 22:47 로그인이 풀렸다가 1초 뒤 자동 로그인됐는데, 그 뒤로 계속 느린 방식으로 남았다)
            if self.api is False and round_t - self.api_off_t > self.api_wait:
                self.api, self.api_fail, self.api_ref = None, 0, None
                self.api_wait = min(self.api_wait * 2, API_RETRY_MAX)   # 또 실패하면 더 오래 기다렸다 시도
            try:
                alive = (pop is not None and not pop.is_closed()
                         and time.time() - opened_t < (API_REOPEN_SEC if self.api else REOPEN_SEC))
                # 회차 목록을 창 안에서 직접 부를 수 있으면 창을 다시 열지 않는다 (한 번 확인 2초 → 0.2초쯤).
                # 로그인·보안 확인은 REOPEN_SEC마다 창을 새로 열 때 확인한다.
                use_api = bool(alive and (self.api or self.api is None and getattr(self, "api_ref", None)))
                # 날짜를 누를 때마다 회차를 새로 불러오는 사이트면 창을 다시 열지 않고 날짜만 다시 누른다 (약 1초 절약)
                self.reusing = bool(alive and not use_api and self.fresh)
                if use_api or self.reusing:
                    status = "ok"
                else:
                    pop, status = self.refresh_popup(pop, cfg)
                    opened_t = time.time()
                open_s = time.time() - round_t
                if status == "captcha":
                    self.log("보안 확인 창이 떠서 감시를 멈췄어요. 브라우저에서 직접 확인하세요.")
                    self.halt("보안 확인('로봇이 아닙니다')이 떠서 감시를 멈췄어요.")
                    break
                if status == "logout" and not self.relogin_tried:
                    self.relogin_tried = True        # 로그인이 풀리면 한 번만 자동으로
                    if self.auto_login(cfg):
                        continue
                if status == "logout":
                    # 멈추지 않고, 사람이 다시 로그인하면 그대로 이어서 감시한다
                    self.log("로그인이 풀렸어요. 브라우저에서 다시 로그인하면 감시를 이어서 해요.")
                    self.halt("팝콘 로그인이 풀렸어요. 브라우저에서 다시 로그인하면 감시를 이어서 해요.")
                    self.ui.q.put(("state", ("로그인하면 감시 계속", "warn")))
                    if not self.wait_login(cfg):
                        break
                    self.log("다시 로그인돼서 감시를 이어서 해요.")
                    self.ui.q.put(("state", ("감시 중", "run")))
                    self.relogin_tried, pop = False, None
                    continue
                self.relogin_tried = False
                result = None
                if use_api:
                    try:
                        result = self.api_scan(pop, cfg)
                        if self.api is None:
                            self.log("회차 목록을 창 안에서 바로 불러와요 → 창을 다시 열지 않아서 더 자주 확인해요 "
                                     f"({API_REOPEN_SEC // 60}분마다 한 번은 창을 새로 열어 로그인을 확인해요).")
                        self.api, self.api_fail, self.api_wait = True, 0, API_RETRY_SEC
                    except Exception as e:
                        if pop.is_closed() or not self.browser_alive():
                            raise
                        self.api_fail += 1
                        if self.api is None or self.api_fail >= API_FAIL_MAX:
                            first = self.api is not None or self.api_wait <= API_RETRY_SEC
                            self.api, self.api_off_t = False, time.time()
                            if first:       # 다시 시도하다 또 실패한 건 조용히 (기록이 쌓이지 않게)
                                self.log(f"회차 목록을 바로 불러오지 못해서 잠시 예전처럼 창을 매번 다시 열어요. "
                                         f"({API_RETRY_SEC}초 뒤 다시 시도) ({str(e)[:400]})")
                                self.log("사이트가 부른 데이터 주소: " + (", ".join(getattr(self, "site_apis", [])) or "없음"))
                                snap.save(pop, BASE, "팝콘", "회차목록실패", self.log)
                        opened_t = 0.0      # 다음 바퀴는 창을 새로 연다
                        continue
                if result is None:
                    result = self.scan(pop, cfg)
                found, held, counts, fails = result
                if self.won:
                    if self.take_hold(cfg, *self.won):
                        self.ui.q.put(("state", ("감시 중", "run")))
                        pop = None
                        continue
                    break
                if not cfg["auto_reserve"]:
                    held = []       # 자동 진행을 꺼 두면 같은 회차로 계속 부르지 않는다
                total = sum(counts.values())
                secs = time.time() - round_t
                whole = len(counts) == len(cfg["dates"]) - len(self.skipped) and not fails
                if use_api:
                    pass
                elif not self.reusing and self.fresh is None and whole:
                    self.fresh = all(self.day_fetch.get(d) for d in counts)
                    paths = ", ".join(sorted(self.net["paths"]))[:200]
                    self.log("날짜를 누를 때마다 사이트에서 회차를 새로 불러와요 → 회차 창을 매번 다시 열지 않고 "
                             f"날짜만 다시 눌러요 ({REOPEN_SEC}초마다 한 번은 새로 열어요). [{paths}]" if self.fresh else
                             f"날짜를 눌러도 회차를 새로 불러오지 않아서 회차 창을 매번 다시 열어요. [{paths}]")
                elif self.reusing:
                    if fails or not all(self.day_fetch.get(d) for d in counts):
                        opened_t, stale_n = 0.0, stale_n + 1        # 이번엔 새로 안 불러온 날짜가 있음 → 다음엔 창을 새로
                        if stale_n >= 3:
                            self.fresh = False
                            self.log("날짜를 눌러도 회차를 새로 불러오지 않을 때가 있어서 회차 창을 매번 다시 열어요.")
                    else:
                        stale_n = 0
                if whole and not found and not use_api and self.api is None:
                    self.api_ref = set(self.scan_texts)     # 다음 바퀴에 회차 목록 직접 부르기를 이것과 맞춰 본다
                if whole and not found and not self.poll:      # 빠른 확인 바퀴는 1초쯤이라 평균에서 뺀다
                    round_sum, open_sum, round_n = round_sum + secs, open_sum + open_s, round_n + 1
                    if round_n == 200:
                        self.log(f"최근 200번 평균: 한 번 확인에 {round_sum / round_n:.1f}초 "
                                 f"(그중 회차 창 열기 {open_sum / round_n:.1f}초)")
                        round_sum, open_sum, round_n = 0.0, 0.0, 0
                if secs > SLOW_SEC and self.day_secs and time.time() - slow_logged > 60:
                    slow_logged = time.time()
                    worst = max(self.day_secs, key=self.day_secs.get)
                    self.log(f"#{n} 확인이 느려요: {secs:.0f}초 (창 열기 {open_s:.1f}초, 날짜 {len(self.day_secs)}개 "
                             f"{sum(self.day_secs.values()):.1f}초, 가장 느린 날 {worst.month}/{worst.day} "
                             f"{self.day_secs[worst]:.1f}초)")
                detail = ", ".join(f"{d.month}/{d.day}:{c}" for d, c in sorted(counts.items()))
                if fails:
                    self.log(f"#{n} 날짜 선택 실패: {', '.join(fails)}")
                if total == 0 and (pop.is_closed() or not self.monitoring.is_set()):
                    pass        # 창을 닫았거나 멈추기를 누름
                elif total == 0 and self.skipped and not fails:
                    if n % 60 == 1:
                        self.log(f"#{n} 지금 볼 날짜가 없어요 (지난 날짜이거나 잠시 건너뛰는 날짜뿐). 날짜 범위를 확인하세요.")
                elif total == 0:
                    self.log(f"#{n} 회차 버튼을 하나도 못 찾았어요 (페이지 구조 확인 필요)")
                    snap.save(pop, BASE, "팝콘", "회차버튼없음", self.log)
                elif not found and not held:
                    self.log((f"#{n} 다른 사람이 결제 중인 회차 {len(self.held)}개 말고는 매진" if self.held
                              else f"#{n} 원하는 시간은 전부 매진" if self.skipped_open else f"#{n} 전부 매진")
                             + (f" ({len(counts)}일 {total}개 회차, {secs:.1f}초 동안 {self.poll['done']}번 확인"
                                + (f", 평균 답 {self.poll['avg']}ms" if self.poll.get("avg") else "")
                                + (f", 앞 {self.poll['pct']}%만 읽음" if self.poll.get("headOn") and self.poll.get("pct") else "")
                                + (f", 자리 안 맞음 누적 {self.poll['miss']}번" if self.poll.get("miss") else "")
                                + (f", 느린 답 {self.poll['slow']}번" if self.poll["slow"] else "")
                                + (f", 실패 {self.poll['fails']}번" if self.poll["fails"] else "") + ")"
                                if use_api and self.poll else f" ({len(counts)}일 {total}개 회차 확인, {secs:.1f}초)")
                             + (f" · 원하는 시간 아님(안 누름):{', '.join(self.skipped_open[:5])}"
                                if self.skipped_open else "")
                             + (f"  [{detail}]" if n == 1 else ""))
                else:
                    retry = not found
                    d, text = self.pick(found or held, cfg)
                    bc = (self.poll or {}).get("bc")
                    if bc and not retry:        # 창 안에서 이미 누른 회차 (pick과 같은 순서로 골랐지만 혹시 다르면 그것을 따른다)
                        d, text = next(((x, t) for x, t in found if t == bc), (d, text))
                    others = [t for _, t in found if t != text]
                    # 빠른 예매: 기록·알림보다 먼저 [결제하기]부터 (결제 중 회차 다시 눌러 보기는 빠른 예매가 확인된 뒤에만)
                    shot = (self.fire_armed(cfg, text) if use_api and (not retry or self.fast_trusted())
                            else None)
                    if not retry:
                        self.log(f"#{n} 예매 가능! '{text}'" + (f" (그 외 열린 회차: {', '.join(others)})" if others else ""))
                    ok = self.after_fire(shot, cfg, d, text, others, retry) if shot else None
                    keep_pop = ok is not None       # 빠른 예매로 끝났으면 회차 창은 그대로 쓴다 (다시 열지 않음)
                    diag, self.hit_diag = getattr(self, "hit_diag", None), None
                    if ok is None:
                        ok = self.handle_found(pop, cfg, d, text, others, retry)
                        if self.fast_check == text:     # 빠른 예매로 놓친 회차를 예전 방식으로도 눌러 본 결과
                            self.fast_check = None
                            if ok:
                                self.fast_ok_n += 1
                                if self.fast_trusted():
                                    self.log("빠른 예매 확인 끝: 예전 방식으로도 똑같이 놓쳤어요 → 이제 빠른 예매만 써요.")
                            else:
                                self.fast_off = True
                                self.log("빠른 예매는 놓쳤는데 예전 방식은 다음 단계로 넘어갔어요 → "
                                         "이번에 프로그램을 켜 둔 동안은 빠른 예매를 쓰지 않아요.")
                    if diag:        # (확인용) 다 누른 뒤에 남긴다
                        self.log_hit_diag(*diag)
                    if ok:
                        if not retry:
                            self.log("다시 감시해요.")
                        elif time.time() - held_logged >= HELD_LOG_SEC:
                            # 결제 중 회차를 다시 눌러 보는 바퀴는 조용해서 멈춘 것처럼 보였다 (2026-12-02 10:33~ 기록)
                            held_logged = time.time()
                            self.log(f"#{n} 결제 중 회차 {len(self.held)}개를 계속 다시 눌러 보는 중, 나머지는 매진 "
                                     f"({len(counts)}일 {total}개 회차 확인, {secs:.1f}초)")
                        self.ui.q.put(("state", ("감시 중", "run")))
                        if not keep_pop:
                            pop = None
                    else:
                        break
                if use_api and not found and not held and not self.won:
                    self.maybe_arm(pop, cfg)    # 빈자리가 없을 때만 (준비하는 1~2초 동안 확인이 멈춘다)
            except Exception as e:
                self.log(f"#{n} 확인 실패: {e.__class__.__name__}: {str(e)[:120]}")
                snap.save(pop if pop is not None and not pop.is_closed() else self.page, BASE, "팝콘",
                          f"확인실패_{e.__class__.__name__}", self.log)
                if "TargetClosed" in e.__class__.__name__ and (self.page.is_closed() or not self.ctx.pages):
                    self.log("브라우저 창이 닫혀서 감시를 멈췄어요. [감시 시작]을 누르면 다시 열어요.")
                    self.ui.q.put(("reopen", None))
                    break
            # 간격은 '확인을 시작한 때'부터 센다 (확인에 걸린 시간만큼 덜 쉰다). 쉬는 동안에도 열어 둔 예매 화면은 누른다.
            # 빠른 확인으로 창 안에서 이미 간격대로 불렀으면 쉬지 않고 바로 다음 바퀴
            polled = bool(self.poll) and self.api
            while not polled and self.monitoring.is_set() and time.time() < round_t + cfg["interval"]:
                try:
                    won = self.poke_holds()
                    if won:
                        if self.take_hold(cfg, *won):
                            pop = None
                            continue
                        self.monitoring.clear()
                        break
                    self.page.wait_for_timeout(50)      # 기다리는 동안 안내창 같은 브라우저 소식을 받는다
                except Exception:
                    time.sleep(0.05)
        for t in list(self.holds):
            self.drop_hold(t)
        self.disarm()
        self.monitoring.clear()
        self.log("감시를 멈췄어요.")
        self.ui.q.put(("stopped", None))
        try:
            self.keep_dialogs(True)         # 이제부터는 사람이 쓰는 창
        except Exception:
            pass

    def log_trace(self, target, t0, t1, t2, t3):
        """예매 단계별로 걸린 시간과 그동안 사이트에 보낸 요청을 남긴다. 수량 화면은 한 번 저장해 둔다.
        (2026-12-07 20:14·21:37: 발견 0.2초 뒤 예매 화면이 떴는데 0.8초에 '잔여 좌석수 부족' → 남은 0.6초가 어디서 드는지 확인용)"""
        tr, self.trace = self.trace or [], None
        part = [f"예매하기→수량화면 {t1 - t0:.2f}초"]
        if t2:
            part.append(f"수량 고르기 {t2 - t1:.2f}초")
        if t3:
            part.append(f"결제하기→답 {t3 - t2:.2f}초")
        part.append(f"자동 진행 {'안 됨: ' + self.auto_diag if getattr(self, 'auto_diag', None) else '됨'}")
        self.log("걸린 시간: " + ", ".join(part) + (" | 요청: " + " / ".join(tr) if tr else ""))
        if not getattr(self, "qty_saved", False) and target is not None and not target.is_closed() \
                and "/payment" not in target.url:
            self.qty_saved = True
            snap.save(target, BASE, "팝콘", "수량화면", self.log)

    def handle_found(self, pop, cfg, d, text, others, retry=False):
        """열린 회차를 예매 화면까지 진행. 다른 사람이 먼저 잡았으면 True(다시 감시), 사람이 이어받았으면 False.
        retry: 다른 사람이 결제 중이던 회차를 다시 눌러 보는 것 (놓치면 조용히 넘어간다)."""
        t0 = time.time()
        t2 = t3 = None
        self.trace, self.trace_t0 = [], t0     # 예매하는 동안 사이트와 주고받은 요청 (log_trace)
        self.quiet = retry
        prio =d == cfg["prio_date"] and time_rank(cfg, text) == 0
        head = f"{'⭐ 최우선 ' if prio else ''}{text} 회차가 예매 가능해 보여요!"
        if others:
            head += f"\n(그 외 열린 회차: {', '.join(others)})"
        # 진행하는 동안 늦지 않게 먼저 알린다 (같은 회차는 TELL_SEC에 한 번만, 다시 눌러 볼 때는 안 알림)
        tell = not retry and time.time() - self.told.get(text, 0) > TELL_SEC
        if tell:
            self.told[text] = time.time()
            self.tell("🎟 취소표 발견!\n" + head)
        target, how, note, keep = pop, "human", "브라우저에서 직접 예매하세요.", False
        self.keep_dialogs(True)
        self.auto_alert = bool(cfg["auto_reserve"])
        if cfg["auto_reserve"]:
            before = list(self.ctx.pages)
            try:
                turn = self.api_turns.get(text) if self.api else None
                slots = pop.locator("button:visible").filter(has_text=f"{d:%Y.%m.%d}")
                if retry and turn is None:  # 결제 중 회차는 다른 날짜까지 다 훑은 뒤라 그 날짜를 다시 골라야 버튼이 보인다
                    self.select_day(pop, d)
                hidden = self.win_state(self.page) == "minimized"
                if hidden and self.same_tab:
                    pop.evaluate(SAME_TAB_JS)
                pop.evaluate(AUTO_FLAG_JS, True)    # 수량 화면이 뜨자마자 스스로 진행하게 (AUTO_QTY_JS)
                self.flag_t = time.time()           # 이 표시가 남아 있는 동안은 빠른 예매 화면을 새로 열지 않는다 (arm)
                target = self.press_reserve(pop, slots.filter(has_text=text.split()[-1]).first, turn)
                if target is not pop:
                    try:
                        pop.evaluate(AUTO_FLAG_JS, False)   # 새 탭이 물려받았으니 회차 창에는 남기지 않는다
                    except Exception:
                        pass
                if hidden and target != pop:
                    self.minimize(target)   # 새 탭이 창을 올렸으면 다시 내린다
                t1 = time.time()
                why = self.fill_tickets(target)
                t2 = time.time()
                if self.lost and not self.auto_pressed:
                    how, note = "lost", f"다른 사람이 먼저 잡았어요: {self.last_dialog}"
                elif why:
                    note = f"[예매하기]까지 눌렀어요. ({why}) 나머지는 직접 하세요."
                elif not self.auto_pressed and not self.is_free(target):
                    note = "입장티켓 1장까지 골랐어요. 0원이 아니거나 금액을 못 읽었어요. [결제하기]는 직접 누르세요!"
                else:
                    prev = self.fired_at.get(text)
                    self.fired_at[text] = time.time()
                    how, note = self.press_pay(target, pressed=self.auto_pressed)
                    t3 = time.time()
                    if how == "own":
                        self.fired_at[text] = prev      # 이번 누름은 실패 → 잡은 때는 그 전
                        keep = target not in (pop, self.page) and text not in self.holds
                    # [결제하기]에서 놓친 예매 화면은 (새 탭이면) 열어 두고 [결제하기]만 다시 누른다
                    keep = keep or (how == "lost" and target not in (pop, self.page) and len(self.holds) < HOLD_MAX
                                    and text not in self.holds)
                    if how == "paid":       # 결제 화면: 약관 체크 → [₩0 결제하기]까지
                        self.log(f"{note} (발견 뒤 {time.time() - t0:.1f}초)")
                        how, note = self.finish_payment(target)
                if not (retry and how == "lost"):
                    if retry:
                        self.log(f"결제 중이던 '{text}' 자리가 풀렸어요!")
                    self.log(f"{note.splitlines()[0]} (발견 뒤 {time.time() - t0:.1f}초, 예매 화면까지 {t1 - t0:.1f}초)")
                    self.log_trace(target, t0, t1, t2, t3)
            except Exception as e:
                note = f"[예매하기] 자동 진행이 막혔어요 ({str(e)[:60] or e.__class__.__name__}). 브라우저에서 직접 하세요."
                new = [p for p in self.ctx.pages if p not in before]
                target = new[-1] if new else pop
                self.log(note)
        self.trace = None
        if keep:
            until = None
            if how == "own":
                self.own_text = text
                at = self.fired_at.get(text)
                until = at + PREEMPT_SEC if at and time.time() - at < PREEMPT_SEC else None
            self.keep_hold(text, d, target, until)
            self.own_text = None
        return self.hand_over(target, how, note, head, text, tell)

    def hand_over(self, target, how, note, head, text, tell):
        """자동 진행이 끝난 뒤: 사람이 이어받게 알리거나(False), 놓쳤으면 정리하고 다시 감시(True)."""
        self.auto_alert, self.quiet = False, False
        if how == "own":
            st = self.holds.get(text) or {}
            when = (f"{datetime.datetime.fromtimestamp(st['until']):%H:%M:%S}쯤" if st.get("until") else "최대 8분 안에")
            if text not in self.held:
                self.log(f"'{text}'은 내 계정이 이미 잡고 있는데 결제 화면이 없어요 → 그 자리가 {when} 풀리는 순간 다시 잡도록 "
                         "[결제하기]를 계속 눌러요" + (" (풀리는 때 앞뒤로는 0.2초마다)." if st.get("until") else "."))
                self.tell(f"⚠️ {text} 내 계정이 이미 잡고 있는데 결제 화면을 잃었어요. 자리가 {when} 풀리면 바로 다시 잡을게요.")
            how, own = "lost", True        # 사람에게 넘기지 않고 감시를 이어 간다
        else:
            own = False
        if how != "lost":
            self.show_window()      # 사람이 이어받아야 할 때만 창을 올린다
            try:
                if not self.last_dialog:        # 안내창이 떠 있으면 응답이 멈추므로 건드리지 않는다
                    target.bring_to_front()
            except Exception:
                pass
            self.tell("👉 이어서 진행하세요\n" + head + "\n" + note)
            self.ui.q.put(("alert", head + "\n" + note))
            lost = self.attend(target)
            if not lost:
                return False
            self.log(f"다른 사람이 먼저 잡았어요: {self.last_dialog}")
        first = text not in self.held
        self.held[text] = time.time()
        if own:
            pass
        elif text in self.holds and self.holds[text]["n"] == 1:
            self.log(f"'{text}'은 다른 사람이 결제 중이에요. 예매 화면을 열어 두고 매진될 때까지 "
                     f"{HOLD_PRESS_SEC:g}초마다 [결제하기]를 다시 눌러요. 풀리면 바로 잡아요.")
        elif first:
            self.log(f"'{text}'은 다른 사람이 결제 중이에요. 결제를 안 하고 풀리면 바로 잡도록 "
                     f"매진될 때까지 {HELD_RETRY_SEC}초마다 다시 눌러 볼게요.")
        if (tell or how != "lost") and first and not own:   # 발견을 알린 경우(또는 사람이 이어받은 뒤)에만 놓쳤다고 알린다
            self.tell(f"😢 {text} 다른 사람이 먼저 잡아 결제 중이에요. 풀리면 바로 잡도록 계속 눌러 볼게요.")
        self.keep_dialogs(False)
        keep = [h["page"] for h in self.holds.values()] + self.armed_pages()
        for p in self.ctx.pages:                # 메인 화면(과 열어 둔 예매 화면)만 남기고 닫는다
            if p != self.page and p not in keep:
                try:
                    p.close()
                except Exception:
                    pass
        return True
