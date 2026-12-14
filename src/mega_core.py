"""메가박스 감시 엔진: 극장 상영시간표를 되풀이해 보다가 조건에 맞는 회차가 열리면 좌석을 고른다.

- 상영 조회는 극장 상영시간표 화면(theater/time?brchNo=...)이 날짜를 바꿀 때 쓰는 것과 같은 조회를 쓴다.
- 좌석을 고른 뒤 [다음]은, 그 영화에 봇 확인(reCAPTCHA)이 꺼져 있을 때만 누른다. 켜져 있으면 사람이 누른다.
- 결제는 '스토어 교환권으로 결제'를 켰을 때만: 교환권을 인원수만큼 적용해 최종 금액이 0원일 때 한 번 누른다.
  그 밖에는 결제 화면에서 텔레그램으로 알리고 사람에게 넘긴다.
"""
import datetime
import html
import json
import queue
import random
import re
import threading
import time
from pathlib import Path

from cgv_gui import hall_match
from playwright.sync_api import sync_playwright
from popcon_core import send_telegram
import snap  # noqa: E402  예상 밖 화면 저장

BASE = Path(".")
PROFILE = BASE / "mega_profile"
LOG_FILE = BASE / "감시기록.txt"
HOME = "https://www.megabox.co.kr"
MOBILE = "https://m.megabox.co.kr"
TELL_SEC = 300         # 같은 회차의 텔레그램은 이 시간(초)에 한 번만
RETRY_MAX, RETRY_SEC, COOL_SEC = 3, 2, 60     # 같은 회차를 3번 놓치면 60초 쉰다
RECHECK_SEC = 60       # 맞는 자리가 없던 회차의 좌석을 다시 볼 때까지(초)
COMPARE_MAX = 5        # 좌석을 견줘 고를 때 좌석 화면을 열어 볼 회차 수
QUEUE_MAX_SEC = 15 * 60
PICK_MAX = 3           # 좌석 화면 하나에서 시도할 자리 묶음 수 (못 잡으면 화면을 다시 열지 않고 다음 좋은 자리로)
BAD_SEC = 90           # 사이트가 '이미 선택'이라 한 자리는 이만큼 고르지 않는다 (배치도엔 한동안 빈자리로 보인다)
POLL_MS = 25           # 좌석 화면·[다음] 뒤 화면을 확인하는 간격(ms). 사이트에 요청을 보내지 않는 화면 확인이다
LOST_RE = re.compile(r"이미\s*(선택|예매|판매)|선점|매진|다른\s*(고객|회원)|선택하신\s*좌석|잔여\s*좌석")
BOT_RE = re.compile(r"정상적인 접근이 아닙니다|비정상")

BUSY_MIN, BUSY_MAX = 30, 300      # 사이트가 '요청이 많다'고 하면 30초부터 두 배씩, 최대 5분 쉰다
SLOW_SEC = 10 * 60                # 그 뒤 10분은 감시 간격을 두 배로
BUSY_TELL_SEC = 10 * 60           # 이만큼 계속 막히면 텔레그램으로 한 번 알린다

# 조회는 페이지를 다시 열지 않고 지금 페이지에서 fetch 한 번. JSON이 아니면(과부하 안내 등) __busy로 돌려준다
POST_JS = """async ([url, body]) => {
  const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json; charset=UTF-8',
    'X-Requested-With': 'XMLHttpRequest'}, body: JSON.stringify(body)});
  const t = await r.text();
  try { return JSON.parse(t); } catch (e) { return {__busy: (r.status + ' ' + t.replace(/\\s+/g, ' ')).slice(0, 100)}; }
}"""

SEATS_JS = """() => [...document.querySelectorAll('#seatLayout button[seatuniqno]')].map(b => ({
  row: b.getAttribute('rownm'), no: +b.getAttribute('seatno'), uniq: b.getAttribute('seatuniqno'),
  left: parseFloat(b.style.left) || 0, top: parseFloat(b.style.top) || 0,
  cls: b.getAttribute('seatclasscd') || '', ok: b.classList.contains('common') && !b.disabled &&
    !['finish', 'disabled', 'impossible'].some(c => b.classList.contains(c)) && b.getAttribute('seatclasscd') !== 'DISABLED_CLS'}))"""

# 보이는 안내창: [{text, ok(확인만 있음)}]. press=true면 '확인'만 있는 안내를 닫는다.
LAYERS_JS = """(press) => {
  const vis = e => e.getClientRects().length > 0;
  const out = [];
  for (const b of [...document.querySelectorAll('button, a')].filter(e => vis(e) && e.textContent.trim() === '확인')) {
    const box = b.closest('.modal-layer, .alertStyle, .layer-wrap, [class*=layer], [class*=popup]');
    if (!box) continue;
    const text = box.innerText.replace(/\\s+/g, ' ').trim();
    const ok = ![...box.querySelectorAll('button, a')].some(e => vis(e) && e.textContent.trim() === '취소')
      && !box.querySelector('input:not([type=hidden])');
    if (out.some(o => o.text === text)) continue;
    out.push({text: text.slice(0, 200), ok});
    if (press && ok) b.click();
  }
  return out;
}"""


# 지금 골라진 자리들
CHOSEN_JS = "() => [...document.querySelectorAll('#seatLayout button.choice')].map(b => b.getAttribute('seatuniqno'))"

_LAYER_VIS = """() => [...document.querySelectorAll('button, a')].some(e => e.getClientRects().length > 0
    && e.textContent.trim() === '확인' && e.closest('.modal-layer, .alertStyle, .layer-wrap, [class*=layer], [class*=popup]'))"""

# 인원 n명: 모자란(넘친) 만큼만 [+]([-])를 예전처럼 60ms 간격으로 누르고, 숫자(.now)가 n이 될 때까지(최대 1초) 본다.
# 그래도 안 맞으면(누른 게 무시됨) 다시 모자란 만큼만, 최대 3번. 한 번에 정해진 만큼만 누르므로 늦게 반영돼도 넘치지 않는다.
# 안내창이 뜨면 바로 돌려준다(layer). 숫자 칸이 없는 화면이면 예전처럼 n번 누르기만 → {cur: null}
COUNT_JS = """async (n) => {
  const up = document.querySelector('.seat-count .cell button.up');
  if (!up) return {err: '인원 단추가 없어요'};
  const cell = up.closest('.cell'), down = cell && cell.querySelector('button.down');
  const read = () => { const e = cell && cell.querySelector('.now'); const v = e ? parseInt(e.textContent.trim(), 10) : NaN;
    return isNaN(v) ? null : v; };
  const layer = %s;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let cur = read();
  if (cur === null) { for (let i = 0; i < n; i++) { up.click(); await sleep(60); } return {cur: null}; }
  for (let round = 0; round < 3 && cur !== n; round++) {
    const b = cur < n ? up : down;
    if (!b) break;
    for (let i = 0; i < Math.abs(n - cur); i++) {
      if (i) await sleep(60);
      b.click();
      if (layer()) return {cur: read(), layer: true};
    }
    const end = Date.now() + 1000;
    while (read() !== n && !layer() && Date.now() < end) await sleep(15);
    if (layer()) return {cur: read(), layer: true};
    cur = read();
  }
  return {cur};
}""" % _LAYER_VIS

# 자리 하나를 누르고, 골라진 자리가 바뀌거나 안내창이 뜰 때까지(최대 0.8초) 기다린다.
# (예전엔 0.12초 뒤 그대로면 또 눌렀는데, 사이트가 늦게 반영하면 두 번 눌러 도로 풀릴 수 있다)
CLICK_SEAT_JS = """async (u) => {
  const sel = () => [...document.querySelectorAll('#seatLayout button.choice')].map(b => b.getAttribute('seatuniqno')).sort().join();
  const layer = %s;
  const b = document.querySelector(`#seatLayout button[seatuniqno='${u}']`);
  if (!b) return 'gone';
  const before = sel();
  b.click();
  const end = Date.now() + 800;
  while (Date.now() < end) {
    if (sel() !== before) return 'ok';
    if (layer()) return 'layer';
    await new Promise(r => setTimeout(r, 15));
  }
  return 'same';
}""" % _LAYER_VIS

# 예매 화면(바깥): 로그인 창·접속 대기열이 보이는지
PAGE_STATE_JS = """() => { const vis = e => e.getClientRects().length > 0;
  return {login: [...document.querySelectorAll("input[placeholder='비밀번호']")].some(vis),
          queue: [...document.querySelectorAll('[id*=NetFunnel i]')].some(e => vis(e) && e.innerText.trim())}; }"""

SEATS_READY_JS = "() => [document.querySelectorAll('#seatLayout button[seatuniqno]').length," \
                 " (document.getElementById('playSchdlNo') || {}).value]"

# 결제 화면(2026-11-29 녹화): 스토어 교환권 n장 적용. 'ok' 또는 멈춘 이유
VOUCHER_JS = """async (n) => {
  const wait = async (f, ms) => { const end = Date.now() + ms; for (;;) { const r = f(); if (r) return r;
    if (Date.now() > end) return null; await new Promise(r => setTimeout(r, 50)); } };
  const vis = e => !!e && e.getClientRects().length > 0;
  const open = await wait(() => { const b = document.querySelector("#dcBtnList li[paydcmeancd='popup_201003']");
    return vis(b) && !b.classList.contains('disab') ? b : null; }, 10000);
  if (!open) return '스토어 교환권 버튼을 못 찾았어요';
  open.click();
  const boxes = await wait(() => { const c = [...document.querySelectorAll('#layer_201003 input[name=chkSCpon]')]
    .filter(e => vis(e) && !e.disabled); return c.length ? c : null; }, 8000);
  if (!boxes || boxes.length < n) return `쓸 수 있는 스토어 교환권이 ${boxes ? boxes.length : 0}장이에요 (필요 ${n}장)`;
  for (const c of boxes) {
    if (document.querySelectorAll('#layer_201003 input[name=chkSCpon]:checked').length >= n) break;
    if (!c.checked) { c.click(); await new Promise(r => setTimeout(r, 120)); }
  }
  const k = document.querySelectorAll('#layer_201003 input[name=chkSCpon]:checked').length;
  if (k !== n) return `교환권을 ${n}장 고르지 못했어요 (${k}장)`;
  document.querySelector('#btn_apply_scoupon').click();
  await wait(() => !vis(document.querySelector('#layer_201003 .wrap')), 1500);
  const close = document.querySelector('#btn_close_scoupon');
  if (vis(close)) close.click();
  await new Promise(r => setTimeout(r, 300));
  return 'ok';
}"""

# 최종결제금액(원). 못 읽으면 null
AMOUNT_JS = """() => { const m = document.body.innerText.replace(/\\s+/g, ' ').match(/최종\\s*결제\\s*금액\\s*([\\d,]+)\\s*원/);
  return m ? Number(m[1].replace(/,/g, '')) : null; }"""


def fmt(d):
    return f"{int(d[4:6])}/{int(d[6:])}"


def learn(seats):
    """좌석 배치에서 추천 열·허용 좌석·정중앙."""
    seats = [s for s in seats if s["cls"] != "DISABLED_CLS"]
    if not seats:
        return None
    mid = (min(s["left"] for s in seats) + max(s["left"] for s in seats)) / 2
    rows = {}
    for s in seats:
        rows.setdefault(s["row"], []).append(s)
    good = []
    for r in sorted(rows, key=lambda r: min(s["top"] for s in rows[r])):
        blocks = split_blocks(rows[r])
        b = next((b for b in blocks if b[0]["left"] <= mid + 12 and b[-1]["left"] >= mid - 12), None)
        if not b:
            continue            # 가운데가 빈 행
        best = min(abs(s["left"] - mid) for s in b)
        center = tuple(s["no"] for s in b if abs(s["left"] - mid) <= best + 1)
        good.append((r, (b[0]["no"], b[-1]["no"], center)))
    if not good:
        return None
    keys = [k for _, k in good]
    main = max(set(keys), key=keys.count)
    names = [r for r, k in good if k[2] == main[2] and abs(k[0] - main[0]) <= 1 and abs(k[1] - main[1]) <= 1]
    t = round((len(names) - 1) * 0.6)
    pref = [names[i] for i in (t, t - 1, t - 2, t + 1, t + 2, t - 3) if 0 <= i < len(names)]
    return {"rows": "".join(pref), "block": [main[0], main[1]], "center": list(main[2])}


def split_blocks(row):
    """한 행을 통로(간격)로 나눈다."""
    ss = sorted(row, key=lambda s: s["no"])
    out, cur = [], []
    for s in ss:
        if cur and (s["no"] != cur[-1]["no"] + 1 or s["left"] - cur[-1]["left"] > 22):
            out.append(cur)
            cur = []
        cur.append(s)
    return out + [cur]


def seats_text(seats):
    """행별 통로 블럭 글자 ('H열: 1~8 | 9~16 | 17~24')."""
    rows = {}
    for s in seats:
        rows.setdefault(s["row"], []).append(s)
    return "\n".join(f"{r}열: " + " | ".join(f"{b[0]['no']}~{b[-1]['no']}" for b in split_blocks(rows[r]))
                     for r in sorted(rows, key=lambda r: min(s["top"] for s in rows[r])))


def seat_score(g, pref):
    """붙은 자리 하나의 점수 (작을수록 좋음)."""
    center = set(pref["center"])
    nos = {s["no"] for s in g}
    c = 0 if nos <= center or center <= nos else 1
    dist = abs(sum(nos) / len(nos) - sum(center) / len(center))
    row = pref["rows"].index(g[0]["row"])
    return (c, row, dist) if pref.get("center_first", True) else (row, c, dist)


def pick_seats(seats, pref, n):
    """조건에 맞는 붙은 n석 중 가장 좋은 것. 없으면 None."""
    rows, (lo, hi) = pref["rows"], pref["block"]
    groups = []
    for r in rows:
        for b in split_blocks([s for s in seats if s["row"] == r]) if any(s["row"] == r for s in seats) else []:
            for i in range(len(b) - n + 1):
                g = b[i:i + n]
                if all(s["ok"] and lo <= s["no"] <= hi for s in g):
                    groups.append(g)
    return min(groups, key=lambda g: seat_score(g, pref)) if groups else None


def show_match(job, x):
    """영화 제목(들어갈 글자 / 빠져야 할 글자)과 상영관이 맞는 회차인지."""
    return (job["movie_keyword"] in x["movie"] and not any(w in x["movie"] for w in job.get("exclude", ()))
            and hall_match(job["screen_keyword"], x["hall"]))


def to_min(hhmm):
    return int(hhmm[:2]) * 60 + int(hhmm[2:])


def tier_of(hhmm, tiers, anchor):
    """(시간대 순위, 기준 시각과의 차이). 대상이 아니면 None."""
    for i, (lo, hi) in enumerate(tiers):
        if lo <= hhmm <= hi:
            return i, abs(to_min(hhmm) - to_min(anchor)) if anchor else 0
    return None


class Worker(threading.Thread):
    def __init__(self, ui):
        super().__init__(daemon=True)
        self.ui = ui
        self.cmds = queue.Queue()
        self.monitoring = threading.Event()
        self.ctx = self.page = None
        self.told, self.misses, self.skip_until = {}, {}, {}
        self.no_fit = {}            # 회차 → (조건에 맞는 자리가 없던 때의 남은 좌석 수, 그 시각)
        self.opened = set()         # 열렸다고 알린 (영화, 날짜)
        self.looked = set()         # 한 번이라도 조회한 (영화, 날짜): 켜자마자 이미 열려 있던 건 텔레그램으로 안 알림
        self.last_dialog = None
        self.view_date = None
        self.mobile_bad = set()     # 모바일 조회가 엉뚱한 답을 준 조회 주소 (그 뒤로는 www만)
        self.bad = {}               # 회차 → {자리: 이때까지 안 고름}  사이트가 '이미 선택'이라 한 자리
        self.pref = None            # 마지막으로 본 좌석 화면의 자리 조건
        self.counted = None         # 인원 숫자를 읽을 수 있는 화면인지 (True/None=못 읽음)

    def log(self, msg):
        now = datetime.datetime.now()
        self.ui.q.put(("log", f"[{now:%H:%M:%S}] {msg}"))
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"[{now:%Y-%m-%d %H:%M:%S}] {msg}\n")
        except OSError:
            pass

    def tell(self, msg):
        """텔레그램을 뒤에서 보내고(실패하면 몇 번 다시) 결과를 기록에 남긴다.
        (2026-12-03 11:43 예매 완료 때 알림이 갔는지 기록만으로 알 수 없었다)"""
        def run():
            sent, err = send_telegram(msg, "메가박스")
            self.log((f"알림을 보냈어요. ({err})" if err else "알림을 보냈어요.") if sent else f"알림 실패: {err}")
        threading.Thread(target=run, daemon=True).start()

    def state(self, text, kind="run"):
        self.ui.q.put(("state", (text, kind)))

    # ---------- 브라우저 ----------
    def alive(self):
        try:
            return bool(self.ctx.pages) and not self.page.is_closed()
        except Exception:
            return False

    def open_browser(self, p):
        if self.alive():
            return
        PROFILE.mkdir(parents=True, exist_ok=True)
        kw = dict(headless=False, locale="ko-KR", chromium_sandbox=True, no_viewport=True,
                  args=["--window-size=1300,950"])
        try:
            self.ctx = p.chromium.launch_persistent_context(str(PROFILE), channel="chrome", **kw)
        except Exception:
            self.ctx = p.chromium.launch_persistent_context(str(PROFILE), **kw)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.on("dialog", self.on_dialog)
        self.page.on("framenavigated", lambda f: f == self.page.main_frame and setattr(self, "view_date", None))
        self.view_date = None       # 날짜 버튼으로 지금 띄워 둔 날짜 (페이지가 바뀌면 모름)

    def on_dialog(self, d):
        self.last_dialog = d.message[:200]
        self.log(f"사이트 안내창: {self.last_dialog}")
        if d.type == "alert":
            d.accept()          # 확인만 있는 안내. 확인/취소를 고르는 창은 사람에게 남긴다

    def goto_time(self, brch):
        """상영시간표 화면. 'Workload is so high'만 뜨면 잠깐 쉬고 다시 연다 (이 PC에선 몇 번 만에 열려요)."""
        url = f"{HOME}/theater/time?brchNo={brch}"
        if self.page.url == url and self.page.locator("button[date-data]").count():
            return
        for i in range(8):
            self.page.goto(url, wait_until="domcontentloaded")
            if "Workload" not in self.page_text():
                try:        # 화면 속 날짜 목록 조회가 막혀도 버튼이 안 생긴다 → 짧게 보고 다시 연다
                    self.page.wait_for_selector("button[date-data]", timeout=8000)
                    return
                except Exception:
                    if not self.alive():
                        raise
            self.page.wait_for_timeout(1500 + 500 * i)
        raise Busy("상영시간표 화면이 계속 'Workload is so high'예요")

    def logged_in(self):
        # 로그인 전에도 숨은 [로그아웃]이 있으므로 보이는 것만
        return bool(self.page.evaluate("""() => { const vis = t => [...document.querySelectorAll('a, button')]
            .some(e => e.textContent.trim() === t && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden');
            return vis('로그아웃') && !document.querySelector("input[placeholder='비밀번호']")?.getClientRects().length; }"""))

    def auto_login(self, uid, pw):
        """저장된 아이디·비밀번호로 한 번 로그인. 보안 확인은 사람이."""
        if not uid or not pw:
            return False
        self.log("저장된 아이디로 로그인하는 중…")
        try:
            self.page.evaluate("""() => [...document.querySelectorAll('a, button')]
                .find(e => e.textContent.trim() === '로그인' && e.getClientRects().length).click()""")
            self.page.locator("input[placeholder='아이디']:visible").first.fill(uid, timeout=8000)
            box = self.page.locator("input[placeholder='비밀번호']:visible").first
            box.fill(pw)
            # [로그인] 단추 누르기. 2026-12-02 20:19: 단추를 5초 동안 못 눌러 TimeoutError → 비밀번호 칸에서 Enter로 대신 보낸다
            try:
                self.page.locator("button:visible").filter(has_text=re.compile(r"^\s*로그인\s*$")).last.click(timeout=3000)
            except Exception:
                box.press("Enter")
            for _ in range(24):
                self.page.wait_for_timeout(500)
                if self.logged_in():
                    self.log("자동 로그인했어요.")
                    return True
            self.log("자동 로그인이 안 됐어요. 로그인 창을 직접 확인해 주세요.")
        except Exception as e:
            self.log(f"자동 로그인 실패 ({e.__class__.__name__}: {str(e).strip().splitlines()[0][:80] if str(e).strip() else ''})")
        try:
            if self.logged_in():            # 오류가 났어도 실제로는 로그인됐으면 성공
                self.log("자동 로그인했어요.")
                return True
        except Exception:
            pass
        # 어디서 막혔는지 다음에 고칠 수 있게 화면을 남긴다
        snap.save(self.page, BASE, "메가박스", "자동로그인실패", self.log)
        return False

    # ---------- 조회 ----------
    def post(self, url, body, need=None, good=None):
        """조회. 이 PC에서 www는 'Workload is so high'로 절반 넘게 막히지만(2026-11-30) 모바일 사이트(m.)의
        같은 조회는 정상이라 모바일 쪽을 먼저 쓴다. 브라우저의 쿠키를 그대로 쓰고 페이지는 건드리지 않는다."""
        try:
            r = self.ctx.request.post(MOBILE + url, data=json.dumps(body), timeout=10000, headers={
                "Content-Type": "application/json; charset=UTF-8", "X-Requested-With": "XMLHttpRequest",
                "Referer": MOBILE + "/", "Origin": MOBILE})
            if url not in self.mobile_bad:
                j = json.loads(r.text())
                if (not need or j.get(need)) and (not good or good(j)):    # 모바일이 그 항목을 안 주면 www로
                    return j
                if good and isinstance(j, dict):
                    self.mobile_bad.add(url)
                    self.log("모바일 사이트 조회가 고른 날짜의 상영표를 주지 않아서, 이제부터 www 사이트로 조회해요.")
        except Exception:
            pass                        # 모바일도 안 되면 www 페이지에서
        j = self.page.evaluate(POST_JS, [url, body])
        if isinstance(j, dict) and "__busy" in j:
            raise Busy(j["__busy"])
        return j

    def on_site(self, brch):
        """조회용 페이지: 메가박스 페이지 아무거나면 된다 (조회에 극장 번호가 들어가므로 극장마다 열 필요 없음)."""
        if not self.page.url.startswith(HOME):
            self.page.goto(f"{HOME}/theater/time?brchNo={brch}", wait_until="domcontentloaded")

    def page_text(self):
        try:
            return self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 200)")
        except Exception:
            return ""

    def rest(self, sec):
        """멈춤 버튼에 바로 반응하며 쉰다."""
        end = time.time() + sec
        while self.monitoring.is_set() and time.time() < end:
            self.page.wait_for_timeout(int(min(1, end - time.time()) * 1000) + 1)

    def schedule(self, brch, d):
        """그 날짜의 회차 목록 (페이지는 그대로 두고 조회만)."""
        return self.parse_schedule(self.post("/on/oh/ohc/Brch/schedulePage.do", {
            "masterType": "brch", "detailType": "area", "brchNo": brch, "brchNo1": brch, "firstAt": "N",
            "playDe": d, "crtDe": d}, good=lambda j: self.answers(j, d)), d)

    @staticmethod
    def answers(j, d):
        """정말 그 날짜의 상영표인지. 날짜 목록이 없거나, 회차가 있는데 모두 다른 날짜면 엉뚱한 답이다
        (모바일 조회가 날짜를 무시하고 오늘 것을 주면 고른 날짜는 늘 '아직 없음'으로 보인다)."""
        if not isinstance(j, dict):
            return False
        m = j.get("megaMap") or j
        if "movieFormDeList" not in m and "movieFormList" not in m:
            return False
        rows = m.get("movieFormList") or []
        return not rows or any(x.get("playDe") == d for x in rows)

    def click_date(self, d, timeout=6000):
        """상영시간표 화면의 날짜 버튼을 눌러, 화면이 스스로 보내는 조회의 응답을 받는다. 버튼이 없거나 막혀 있으면 None."""
        sel = f"button[date-data='{d[:4]}.{d[4:6]}.{d[6:]}']"
        if not self.page.evaluate("s => { const b = document.querySelector(s); return !!b && !b.disabled }", sel):
            return None
        is_sched = lambda r: "schedulePage.do" in r.url and r.request.method == "POST"
        with self.page.expect_response(lambda r: is_sched(r) and d in (r.request.post_data or ""),
                                       timeout=timeout) as info:
            self.page.evaluate("s => document.querySelector(s).click()", sel)
        self.view_date = d
        t = info.value.text()
        try:
            return json.loads(t)
        except ValueError:
            raise Busy(f"{info.value.status} {' '.join(t.split())[:80]}")

    def near_date(self, d):
        """d 말고 누를 수 있는 날짜 중 가장 가까운 날 (같은 거리면 앞날: 12/5면 12/4, 없으면 12/6 …)."""
        days = self.page.evaluate("""() => [...document.querySelectorAll('button[date-data]')]
            .filter(b => !b.disabled).map(b => b.getAttribute('date-data').replace(/\\./g, ''))""")
        base = datetime.datetime.strptime(d, "%Y%m%d")
        dist = lambda x: (abs((datetime.datetime.strptime(x, "%Y%m%d") - base).days), x > d)
        others = sorted((x for x in days if x != d and re.fullmatch(r"\d{8}", x)), key=dist)
        return others[0] if others else None

    def schedule_click(self, brch, d, gap):
        """극장 하나만 볼 때: 화면의 날짜 버튼을 눌러 새로고침 (CGV와 같은 방식). 화면에 그 날짜가 그대로 보인다.
        이미 떠 있는 날짜는 다시 눌러도 조회가 안 나가므로, 그 날짜가 떠 있으면 가까운 날(12/5면 12/4)을
        한 번 눌렀다가 돌아온다. 날짜 버튼이 아직 없거나 www가 막히면 조회만 한다. (회차 목록, 어떻게 봤는지)"""
        try:
            self.goto_time(brch)
            if self.view_date in (d, None):     # None: 처음엔 무엇이 떠 있는지 모른다
                other = self.near_date(d)
                if other:
                    try:
                        self.click_date(other, timeout=4000)
                    except Busy:
                        raise
                    except Exception:
                        self.view_date = None
                    self.rest(gap)
            j = self.click_date(d)
        except Busy:
            return self.schedule(brch, d)[0], "조회"
        except Exception:
            if not self.alive() or not self.monitoring.is_set():
                raise
            self.view_date = None
            return self.schedule(brch, d)[0], "조회"
        if j is None:                   # 그 날짜 버튼이 아직 없음 → 조회만
            return self.schedule(brch, d)[0], "조회"
        return self.parse_schedule(j, d)[0], "화면"

    def parse_schedule(self, j, d):
        m = j.get("megaMap") or j
        out = []
        for x in m.get("movieFormList") or []:
            if x.get("playDe") != d:
                continue
            out.append({"no": x["playSchdlNo"], "movie": html.unescape(x.get("movieNm") or ""),
                        "hall": html.unescape(x.get("theabExpoNm") or ""), "date": d,
                        "kind": html.unescape(x.get("playKindNm") or ""),
                        "hhmm": x["playStartTime"].replace(":", ""), "rest": int(x.get("restSeatCnt") or 0),
                        "able": x.get("bokdAbleAt") != "N"})
        days = [x["playDe"] for x in m.get("movieFormDeList") or [] if x.get("formAt") == "Y"]
        return out, days

    def catalog(self, brch):
        today = datetime.date.today().strftime("%Y%m%d")
        j = self.post("/on/oh/ohb/SimpleBooking/selectBokdList.do", {
            "arrMovieNo": "", "playDe": today, "brchNoListCnt": 0, "brchNo1": "", "areaCd1": "", "spclbYn1": "",
            "theabKindCd1": "", "movieNo1": "", "sellChnlCd": "ONLINE"}, need="areaBrchList")
        out = {"areas": [], "sites": [], "site_no": brch, "dates": [], "shows": {},
               "movies": [html.unescape(m["movieNm"]) for m in j.get("movieList") or []]}
        for b in j.get("areaBrchList") or []:
            if [b["areaCd"], b["areaCdNm"]] not in out["areas"]:
                out["areas"].append([b["areaCd"], b["areaCdNm"]])
            out["sites"].append([b["areaCd"], b["brchNo"], html.unescape(b["brchNm"])])
        if brch:
            days = []
            for i in range(1, 8):       # 오늘 날짜로 물으면 날짜 목록이 비어 올 때가 있다
                _, days = self.schedule(brch, (datetime.date.today() + datetime.timedelta(days=i)).strftime("%Y%m%d"))
                if days:
                    break
            out["dates"] = [d for d in days if d >= today]
            for d in out["dates"]:
                out["shows"][d] = sorted({(x["movie"], x["hall"]) for x in self.schedule(brch, d)[0]})
                self.page.wait_for_timeout(150)
        return out

    # ---------- 예매 ----------
    def seat_frame(self):
        return next((f for f in self.page.frames if "selectPcntSeatChoi" in f.url), None)

    def show_cell(self, show):
        """상영시간표 화면의 그 회차 칸. 그 날짜가 떠 있는데 칸이 없으면 옛 목록이라(같은 날짜는 다시 눌러도
        조회가 안 나간다) 가까운 날짜를 거쳐 새로 받는다. 예전엔 옛 목록이면 15초 기다리다 실패했다."""
        d = show["date"]
        cell = self.page.locator(f"td[play-schdl-no='{show['no']}'] a").first
        shown = self.view_date == d         # 방금 그 날짜를 눌러 받은 목록이면 칸은 곧바로 있다
        for i in range(2):
            try:
                if i == 0 and not shown:
                    self.page.evaluate("d => document.querySelector(`button[date-data='${d}']`)?.click()",
                                       f"{d[:4]}.{d[4:6]}.{d[6:]}")
                    self.view_date = d
                elif i:
                    other = self.near_date(d)
                    if other:
                        self.click_date(other, timeout=4000)
                    self.click_date(d)
            except Exception:
                if not self.alive():
                    raise
            try:
                cell.wait_for(state="attached", timeout=8000 if i else 1500 if shown else 6000)
                return cell
            except Exception:
                if not self.alive():
                    raise
        raise RuntimeError("상영시간표에 그 회차가 안 보여요")

    def seats_ready(self, f, no):
        try:
            n, cur = f.evaluate(SEATS_READY_JS)
            return bool(n) and cur == no
        except Exception:
            return False

    def ready_frame(self, no, sec):
        """그 회차 좌석 배치가 다 그려진 좌석 프레임. sec초 안에 안 되면 None."""
        end = time.time() + sec
        while self.monitoring.is_set():
            f = self.seat_frame()
            if f and self.seats_ready(f, no):
                return f
            if time.time() > end:
                return None
            self.page.wait_for_timeout(POLL_MS)
        return None

    def enter_seats(self, brch, show):
        """회차를 눌러 좌석 화면까지. 좌석 프레임을 돌려준다.
        좌석 배치는 25ms마다, 로그인 창·대기열·안내창은 75ms마다 본다 (예전엔 모두 100ms마다, 화면 확인이라 사이트 요청은 없음)."""
        self.goto_time(brch)
        cell = self.show_cell(show)
        cell.evaluate("e => { setTimeout(() => e.click(), 0) }")
        end, queued, k = time.time() + 25, False, 0
        while time.time() < end and self.monitoring.is_set():
            self.page.wait_for_timeout(POLL_MS)
            f = self.seat_frame()
            if f and self.seats_ready(f, show["no"]):
                self.close_info(f)
                return f
            k += 1
            if k % 3:
                continue
            try:
                st = self.page.evaluate(PAGE_STATE_JS)
                if st["login"]:
                    raise LoggedOut()
                if st["queue"]:
                    if not queued:
                        queued = True
                        end = time.time() + QUEUE_MAX_SEC
                        self.log("접속 대기열이 떠서 차례를 기다려요. (새로고침하지 않아요)")
                        self.state("대기열", "warn")
                    continue
                for la in self.page.evaluate(LAYERS_JS, True):
                    if not la["ok"]:
                        raise RuntimeError("선택이 필요한 안내: " + la["text"][:80])
            except (LoggedOut, RuntimeError):
                raise
            except Exception:
                pass                # 화면이 바뀌는 중
        raise RuntimeError("좌석 화면이 안 열렸어요")

    def close_info(self, frame):
        """관람 등급 같은 단순 안내('확인'만 있는 창) 닫기. 닫은 안내 글들을 돌려준다."""
        out = []
        for _ in range(8):
            las = [la for la in frame.evaluate(LAYERS_JS, True) if la["ok"]]
            if not las:
                break
            out += [la["text"] for la in las if la["text"] not in out]
            self.page.wait_for_timeout(40)
        if self.last_dialog and self.last_dialog not in out:       # 브라우저 안내창(alert)은 on_dialog가 이미 닫음
            out.append(self.last_dialog)
        self.last_dialog = None
        return out

    def set_count(self, frame, n):
        """인원 n명. (True=n명 확인 / None=숫자를 못 읽는 화면이라 예전처럼 누르기만 함 / False=안 맞춰짐, 읽은 숫자)"""
        cur = None
        for _ in range(3):
            r = frame.evaluate(COUNT_JS, n)
            if r.get("err"):
                return False, r["err"]
            cur = r.get("cur")
            if r.get("layer"):
                self.close_info(frame)      # 등급 안내 같은 창이 [+]를 막는다 → 닫고 마저
                if cur != n:
                    continue
            if cur is None:
                return None, None
            return (True, n) if cur == n else (False, f"{cur}명")
        return False, f"{cur}명"

    def choose(self, frame, group, n, count=True):
        """인원 n명(count일 때), 좌석 group 선택.
        (골랐는지, 못 고른 까닭, 못 잡은 자리 uniq들, 사이트가 '이미 선택/판매'라고 했는지)"""
        if count:
            ok, cur = self.set_count(frame, n)
            self.counted = ok if ok is not False else self.counted
            if ok is False:
                return False, f"인원을 {n}명으로 못 맞췄어요 ({cur})", set(), False
        want = {s["uniq"] for s in group}
        texts, tries, lost_at = [], {}, None
        self.last_dialog = None
        for _ in range(8):
            new = [t for t in self.close_info(frame) if t not in texts]
            texts += new
            if lost_at and any(LOST_RE.search(t) for t in new):
                break                       # 방금 누른 자리를 사이트가 '이미 선택'이라 함 → 다른 자리로
            got = set(frame.evaluate(CHOSEN_JS))
            if got == want:
                return True, "", set(), False
            wrong = got - want
            target = next(iter(wrong)) if wrong else next(s["uniq"] for s in group if s["uniq"] not in got)
            tries[target] = tries.get(target, 0) + 1
            if tries[target] > 2:
                break
            lost_at = None if wrong else target
            if frame.evaluate(CLICK_SEAT_JS, target) == "gone":
                break
        texts += [t for t in self.close_info(frame) if t not in texts]
        got = set(frame.evaluate(CHOSEN_JS))
        lost = [t for t in texts if LOST_RE.search(t)]
        why = (lost or texts or ["눌러도 골라지지 않아요"])[-1][:60]
        if lost and lost_at:
            return False, why, {lost_at}, True
        return False, why, (want - got) or want, bool(lost)

    def press_next(self, frame):
        """[다음]. (결과, 글) 결과: pay / lost / human"""
        adopt = frame.evaluate("() => { try { return String(adoptAt) } catch (e) { return '?' } }")
        if adopt != "N":
            return "human", "좌석을 골라 뒀어요. 이 영화는 봇 확인이 켜져 있어서 [다음]을 직접 눌러야 해요!"
        self.last_dialog = None
        frame.evaluate("() => setTimeout(() => document.querySelector('#pageNext').click(), 0)")
        return self.after_next(frame)

    def after_next(self, frame, sec=20):
        end = time.time() + sec
        while time.time() < end and self.alive():
            self.page.wait_for_timeout(POLL_MS)
            if self.paying():
                return "pay", "자리를 잡고 결제 화면까지 왔어요. 제한 시간 안에 직접 결제하세요!"
            texts = [self.last_dialog] if self.last_dialog else []
            for f in (self.page, frame):
                try:
                    texts += [la["text"] for la in f.evaluate(LAYERS_JS, False)]
                except Exception:
                    pass
            for t in texts:
                if BOT_RE.search(t):
                    return "human", f"사이트가 접근을 막았어요. 감시를 멈추고 직접 확인하세요: {t[:80]}"
                if LOST_RE.search(t):
                    return "lost", t[:80]
            if texts:
                return "human", f"안내가 떴어요. 직접 확인하세요: {texts[0][:80]}"
        return "human", "[다음]을 눌렀는데 화면이 그대로예요. 직접 확인하세요!"

    def paying(self):
        try:
            return bool(self.page.evaluate("() => { const f = document.getElementById('framePayBooking');"
                                           " return !!f && f.getClientRects().length > 0 }"))
        except Exception:
            return False

    def pay_vouchers(self, n, phone):
        """스토어 교환권 n장으로 결제. (done=예매 완료 / human=사람에게, 글)"""
        pay = next((f for f in self.page.frames if "PayBooking" in f.url), None)
        if not pay:
            return "human", "결제 화면을 못 찾았어요. 직접 결제하세요!"
        why = pay.evaluate(VOUCHER_JS, n)
        if why != "ok":
            return "human", f"자리는 잡았어요. {why}. 제한 시간 안에 직접 결제하세요!"
        amount = None
        for _ in range(40):
            amount = pay.evaluate(AMOUNT_JS)
            if amount == 0:
                break
            self.page.wait_for_timeout(100)
        if amount != 0:
            return "human", f"교환권을 적용했는데 최종 금액이 {'확인되지 않아요' if amount is None else f'{amount:,}원이에요'}. " \
                            "직접 확인하고 결제하세요!"
        ok = pay.evaluate("""() => { const c = document.querySelector('#refundAgree');
            if (!c) return false; if (!c.checked) c.click(); return c.checked; }""")
        if not ok:
            return "human", "취소/환불 정책 동의를 체크하지 못했어요. 직접 체크하고 결제하세요!"
        self.last_dialog = None
        pay.evaluate("() => { setTimeout(() => document.querySelector('#btn_booking_pay').click(), 0) }")   # 딱 한 번
        self.log("교환권 적용, 최종 금액 0원 → [결제]를 눌렀어요.")
        return self.after_pay(pay, phone)

    def finished(self):
        return "payment-successcomplete" in self.page.url

    def after_pay(self, pay, phone):
        """[결제] 뒤: 현금영수증 창이 뜨면 번호를 넣고 즉시발급, 예매완료 화면까지 확인."""
        end, bill = time.time() + 40, False
        note = ""
        while time.time() < end and self.alive():
            self.page.wait_for_timeout(60)
            if self.finished():
                return "done", "예매 완료!" + note
            try:
                up = pay.evaluate("() => { const e = document.querySelector('#cashBillPhoneNo');"
                                  " return !!e && e.getClientRects().length > 0 }")
            except Exception:
                up = False              # 화면이 넘어가는 중
            if up and not bill:
                bill = True
                if not phone:
                    return "human", "결제했어요. 현금영수증 번호가 저장돼 있지 않으니 창에서 직접 마무리하세요!"
                try:
                    pay.locator("#cashBillPhoneNo").fill(phone, timeout=5000)
                    pay.evaluate("() => { setTimeout(() => document.querySelector('#btn_bill_print').click(), 0) }")
                    note = " (현금영수증 즉시발급을 눌렀어요)"
                    end = time.time() + 30
                except Exception as e:
                    return "human", f"결제했어요. 현금영수증을 못 넣었어요({e.__class__.__name__}). 창에서 마무리하세요!"
        if bill:
            return "human", "결제하고 현금영수증 발급을 눌렀는데 완료 화면이 안 나와요. 예매내역을 확인하세요!" \
                            + (f" “{self.last_dialog}”" if self.last_dialog else "")
        return "human", "[결제]를 눌렀는데 결과를 확인하지 못했어요. 다시 누르지 말고 예매내역부터 확인하세요!" \
                        + (f" “{self.last_dialog}”" if self.last_dialog else "")

    def attend(self, frame):
        """사람이 마칠 때까지 기다린다. "lost"=자리를 놓침(다시 감시) / "done"=사람이 예매를 마침 / "human"=그대로 끝."""
        end = time.time() + 20 * 60
        while time.time() < end and self.monitoring.is_set() and self.alive():
            self.page.wait_for_timeout(400)
            if self.finished():
                return "done"
            if not self.paying():
                try:
                    if any(LOST_RE.search(la["text"]) for la in self.page.evaluate(LAYERS_JS, False)):
                        return "lost"
                except Exception:
                    pass
        return "human"

    def head(self, job, show):
        return f"메가박스 {job['theater_name']} {show['hall']} '{show['movie']}' {fmt(show['date'])} " \
               f"{show['hhmm'][:2]}:{show['hhmm'][2:]}"

    def look(self, job, show):
        """좌석 화면을 열어 맞는 자리를 찾는다. (프레임, 자리 또는 None, 점수)"""
        frame = self.enter_seats(job["site_no"], show)
        seats = self.drop_bad(show["no"], frame.evaluate(SEATS_JS))
        known = learn(seats)
        self.ui.q.put(("hall", {"site_no": job["site_no"], "hall": show["hall"], "learned": known and dict(known),
                                "text": f"[{show['hall']}] 행별 통로 블럭 (좌석 번호)\n" + seats_text(seats)}))
        pref = job["seat"] if job["seat"].get("rows") else known
        if not pref:
            self.log("좌석 배치를 알 수 없어 건너뛰어요.")
            self.no_fit[show["no"]] = (show["rest"], time.time())
            return frame, None, None
        if not job["seat"].get("rows"):
            pref["center_first"] = job.get("center_first", True)
        self.pref = pref
        group = pick_seats(seats, pref, job["seats_n"])
        if not group:
            if show["no"] not in self.no_fit or self.no_fit[show["no"]][0] != show["rest"]:
                self.log(f"{self.head(job, show)}: 조건에 맞는 {job['seats_n']}연석이 없어요. (남은 좌석 {show['rest']})")
            self.no_fit[show["no"]] = (show["rest"], time.time())
            return frame, None, None
        return frame, group, seat_score(group, pref)

    def best_show(self, job, cand):
        """같은 시간 순위의 회차들 좌석을 견줘 가장 좋은 (회차, 연 좌석 화면과 자리 또는 None). 없으면 (None, None)"""
        top = min(c[0][0] for c in cand)
        cand = sorted((c for c in cand if c[0][0] == top), key=lambda c: c[:3])[:COMPARE_MAX]
        best = opened = None
        for i, c in enumerate(cand):
            if not self.monitoring.is_set():
                return None, None
            if i:
                self.page.goto(f"{HOME}/theater/time?brchNo={job['site_no']}", wait_until="domcontentloaded")
            try:
                frame, group, score = self.look(job, c[4])
            except LoggedOut:
                raise
            except Exception as e:          # 한 회차가 안 열려도 다른 회차는 본다
                if not self.alive():
                    raise
                self.log(f"{self.head(job, c[4])}: 좌석 화면을 못 열었어요. ({str(e)[:60]})")
                self.skip_until[c[4]["no"]] = time.time() + COOL_SEC
                continue
            if group and (best is None or score < best[0]):
                best, opened = (score, c[4]), (i, frame, group)
            if group and score[:2] == (0, 0):
                break                       # 더 좋은 자리는 없다
        if best is None:
            return None, None
        return best[1], (opened[1:] if opened[0] == i else None)      # 마지막에 연 화면이면 그대로 쓴다

    def mark_bad(self, no, uniqs):
        until = time.time() + BAD_SEC
        self.bad.setdefault(no, {}).update({u: until for u in uniqs})

    def drop_bad(self, no, seats, also=()):
        """사이트가 '이미 선택'이라 한 자리(BAD_SEC 동안)와 also는 빈자리로 치지 않는다.
        2026-12-03 11:42 오픈 때 H12·H13을 못 골랐는데 배치도엔 계속 빈자리로 보여 같은 자리만 3번 시도했다."""
        now = time.time()
        bad = {u for u, t in self.bad.get(no, {}).items() if t > now} | set(also)
        for x in seats:
            if x["uniq"] in bad:
                x["ok"] = False
        return seats

    @staticmethod
    def names(group):
        return ", ".join(f"{s['row']}{s['no']}" for s in group)

    def snap_seat(self, frame, why):
        """화면(스크린샷+HTML)에 좌석 프레임 HTML도 같이 남긴다 (좌석 화면은 프레임 안이라 바깥 HTML엔 없다)."""
        name = snap.save(self.page, BASE, "메가박스", why, self.log)
        if name and frame:
            try:
                (BASE / "화면기록" / f"{name}_좌석.html").write_text(frame.content()[:300_000], encoding="utf-8")
            except Exception:
                pass

    def try_book(self, job, show, opened=None, t_found=None):
        """lost=다시 감시 / none=맞는 자리 없음 / human=사람에게 넘김 / done=예매 완료
        자리를 못 고르거나 [다음]에서 '이미 선택'이면 좌석 화면을 다시 열지 않고 같은 화면에서 다음 좋은 자리를
        바로 시도한다 (PICK_MAX 묶음까지)."""
        t0 = t_found or time.time()
        head = self.head(job, show)
        frame, group = opened or self.look(job, show)[:2]
        if not group:
            return "none"
        pref, n = self.pref, job["seats_n"]
        t_seat = time.time()
        names = self.names(group)
        told = time.time() - self.told.get(show["no"], 0) > TELL_SEC
        if told:
            self.told[show["no"]] = time.time()
            self.tell(f"🔔 자리 발견! {head} {names} → 예매를 시도해요.")
        how, note, tried, count, t_pick, t_next, k = "lost", "", set(), True, None, None, 0
        for k in range(1, PICK_MAX + 1):
            names = self.names(group)
            t1 = time.time()
            ok, why, bad, sure = self.choose(frame, group, n, count)
            t_pick = time.time() - t1
            if ok:
                t1 = time.time()
                how, note = self.press_next(frame)
                t_next = time.time() - t1
                if how != "lost":
                    break
                why, bad, sure = note, {s["uniq"] for s in group}, True
            tried |= {s["uniq"] for s in group}
            if sure:
                self.mark_bad(show["no"], bad)
            # 같은 화면에서 다시: 사이트가 '이미 선택'이라 했거나, 인원 숫자를 확인할 수 있는 화면일 때만
            # (숫자를 못 읽는 화면에서 까닭 없이 안 골라지면 인원이 안 맞았을 수 있어 예전처럼 화면을 다시 연다)
            again = bool(bad) and (sure or self.counted is True) and k < PICK_MAX and self.monitoring.is_set()
            nxt = None
            if again:
                try:
                    self.page.evaluate(LAYERS_JS, True)         # [다음] 뒤 바깥 화면에 뜬 안내도 닫는다
                except Exception:
                    pass
                f2 = self.ready_frame(show["no"], 3)
                if f2:
                    frame = f2
                    self.close_info(frame)
                    seats = self.drop_bad(show["no"], frame.evaluate(SEATS_JS), tried)
                    nxt = pick_seats(seats, pref, n)
            if not nxt:
                self.log(f"{names} 자리를 못 잡았어요: {why}" + (" (같은 화면엔 맞는 다른 자리가 없어요)" if again else ""))
                break
            self.log(f"{names} 자리를 못 잡았어요: {why} → 같은 화면에서 {self.names(nxt)}(으)로 바로 다시 해요.")
            group, count = nxt, self.counted is True
        names = self.names(group)
        if how == "pay" and job.get("voucher"):
            self.tell(f"💺 {head} {names} 자리를 잡았어요. 스토어 교환권 {job['seats_n']}장으로 결제할게요.")
            try:
                how, note = self.pay_vouchers(job["seats_n"], job.get("phone", ""))
            except Exception as e:
                how, note = "human", f"자동 결제가 막혔어요 ({e.__class__.__name__}). 예매내역을 먼저 확인하고 직접 진행하세요!"
        if how == "lost":
            self.log(f"{head}: 자리를 잡지 못했어요. 계속 감시해요. (발견 뒤 {time.time() - t0:.1f}초)")
        else:
            self.log(f"{head} {names}: {note} (발견 뒤 {time.time() - t0:.1f}초)")
        self.log(f"⏱ 발견→좌석 화면 {t_seat - t0:.2f}초 · 자리 고름 {t_pick or 0:.2f}초"
                 + (f" · [다음]→결제 화면 {t_next:.2f}초" if t_next and how != "lost" else "")
                 + (f" · 같은 화면에서 {k}번 시도" if k > 1 else ""))
        if how == "lost":
            self.snap_seat(frame, "자리못잡음")
            if told:
                self.tell(f"😢 {head} {names} 놓쳤어요. 계속 감시해요.")
            return "lost"
        if how == "done":
            self.tell(f"🎉 예매 완료! {head} {names}\n{note}\n메가박스 예매내역을 꼭 확인하세요.")
            self.ui.q.put(("alert", f"예매 완료!\n{head} {names}\n{note}"))
            return "done"
        try:
            self.page.bring_to_front()
        except Exception:
            pass
        self.state("직접 결제하세요!" if how == "pay" else "직접 확인하세요!", "ok" if how == "pay" else "warn")
        self.tell(f"👉 {head} {names}\n{note}")
        self.ui.q.put(("alert", f"{head} {names}\n{note}"))
        end = self.attend(frame)
        if end == "done":
            self.log(f"{head} {names}: 직접 예매를 마친 것을 확인했어요.")
            self.tell(f"🎉 예매 완료! {head} {names} (직접 결제)")
        return end

    # ---------- 감시 ----------
    def candidates(self, job, d, shows):
        kw = job["movie_keyword"]
        first_look = (kw, d) not in self.looked
        self.looked.add((kw, d))
        mine = [x for x in shows if show_match(job, x)]
        if mine and (kw, d) not in self.opened:
            self.opened.add((kw, d))
            times = ", ".join(f"{x['hhmm'][:2]}:{x['hhmm'][2:]}" for x in sorted(mine, key=lambda x: x["hhmm"]))
            self.log(f"🆕 {fmt(d)} '{kw}' {job['screen_keyword']} 회차: {times}")
            if not first_look:
                self.tell(f"🆕 메가박스 {job['theater_name']} {fmt(d)} '{kw}' {job['screen_keyword']} 회차가 열려 있어요: {times}")
        out = []
        for x in mine:
            t = tier_of(x["hhmm"], job["tiers"], job["anchor"])
            if t and x["able"] and x["rest"] >= job["seats_n"] and not self.seen_empty(x) \
                    and time.time() >= self.skip_until.get(x["no"], 0):
                out.append((t, d, x["hhmm"], job, x))
        return out

    def seen_empty(self, x):
        """방금 봤을 때 맞는 자리가 없던 회차. 남은 좌석 수가 같아도 자리는 바뀔 수 있어 RECHECK_SEC마다 다시 본다."""
        rest, at = self.no_fit.get(x["no"], (None, 0))
        return rest == x["rest"] and time.time() - at < RECHECK_SEC

    def wait_login(self, cfg, then="감시를 시작해요"):
        if self.logged_in() or self.auto_login(cfg.get("id"), cfg.get("pw")):
            return True
        self.log(f"메가박스에 로그인해 주세요. 로그인되면 {then}.")
        self.state("로그인해 주세요", "warn")
        while self.monitoring.is_set():
            self.page.wait_for_timeout(1000)
            try:
                if self.logged_in():
                    return True
            except Exception as e:
                if not self.alive():
                    raise e
        return False

    def watch(self, p, cfg):
        self.state("브라우저 여는 중")
        self.open_browser(p)
        jobs = list(cfg["jobs"])
        i = 0
        while True:                     # 사이트가 과부하 안내를 띄우면 열릴 때까지 쉬었다가 다시 연다 (멈춤 누를 때까지)
            try:
                self.goto_time(jobs[0]["site_no"])
                break
            except Exception:
                if not self.alive() or not self.monitoring.is_set():
                    raise
                i += 1
                wait = min(60, 15 * i)
                nxt = datetime.datetime.now() + datetime.timedelta(seconds=wait)
                busy_txt = "과부하 안내(Workload is so high)" if "Workload" in self.page_text() else "응답 없음"
                self.log(f"메가박스 화면이 안 열려요 ({busy_txt}). {nxt:%H:%M:%S}에 다시 열어 볼게요. ({i}번째)")
                self.state(f"사이트 과부하 · {nxt:%H:%M:%S} 다시 시도", "warn")
                self.rest(wait)
                if not self.monitoring.is_set():
                    return
                self.page.goto("about:blank")
        if not self.wait_login(cfg):
            return
        for j in jobs:
            self.log(f"감시 시작: {j['theater_name']} '{j['movie_keyword']}' {j['screen_keyword'] or '(전체 관)'} "
                     f"{', '.join(fmt(d) for d in j['dates'])}")
        self.state("감시 중")
        n, errors, summary = 0, 0, {}
        busy, busy_since, busy_told, slow_until = 0, 0.0, False, 0.0
        while self.monitoring.is_set():
            n += 1
            try:
                cand, seen, t_hit = [], {}, None
                many = len({j["site_no"] for j in jobs}) > 1
                for j in jobs:                      # 목록 위쪽이 먼저
                    site = j["site_no"]
                    for di, d in enumerate(j["dates"]):
                        if not self.monitoring.is_set():
                            return
                        if (site, d) not in seen:
                            gap = cfg["poll_sec"] * (2 if time.time() < slow_until else 1)
                            if many:            # 극장 여럿: 페이지는 그대로 두고 조회만 (모바일 먼저, 안 되면 www)
                                shows, how_seen = self.schedule(site, d)[0], ""
                            else:               # 극장 하나: 날짜 버튼으로 새로고침 (그 날짜가 떠 있으면 근처 날짜를 거쳐서)
                                shows, how_seen = self.schedule_click(site, d, gap * random.uniform(0.85, 1.15) / 2)
                                how_seen = " (화면 막혀 조회로)" if how_seen == "조회" else ""
                            seen[site, d] = shows
                            hit = sum(show_match(k, x) for k in jobs if k["site_no"] == site and d in k["dates"]
                                      for x in shows)
                            name = (f"{j['theater_name'][:4]} " if many else "") + fmt(d)
                            summary[site, d] = (f"{name} 회차 {hit}개" if hit else f"{name} 아직 없음") + how_seen
                            cand += self.candidates(j, d, shows)
                            if not cand:            # 찾았으면 남은 날짜는 기다리지 않고 마저 본다
                                self.rest(gap * random.uniform(0.85, 1.15))
                        else:
                            cand += self.candidates(j, d, seen[site, d])
                        if cand and t_hit is None:
                            t_hit = time.time()
                        # 날짜 먼저 고르는 설정에서 가장 앞 시간대 회차를 찾았으면, 남은 뒤 날짜는 이길 수 없다
                        # → 마저 보지 않고 바로 예매 (예전엔 남은 날짜마다 약 1초씩 더 보고 갔다)
                        if cand and j.get("date_first", True) and min(c[0][0] for c in cand) == 0 \
                                and all(x > d for x in j["dates"][di + 1:]):
                            break
                    if cand:
                        break                       # 이 항목에서 찾으면 바로 예매로
                errors = 0
                if busy:
                    self.log(f"메가박스 조회가 다시 돼요. ({(time.time() - busy_since) / 60:.0f}분 쉼) "
                             f"10분 동안은 감시 간격을 두 배로 해요.")
                    busy, slow_until = 0, time.time() + SLOW_SEC
                    self.state("감시 중")
                if n == 1 or n % 30 == 0:
                    self.log(f"#{n} " + " · ".join(summary.values()))
                self.ui.q.put(("status", f"#{n} " + " · ".join(summary.values())))
                if not cand:
                    continue
                job, opened = cand[0][3], None
                if job.get("date_first", True):     # 시간 순위 → 앞 날짜 → 기준 시각에 가까운 회차
                    show = min(cand, key=lambda c: (c[0][0], c[1], c[0][1], c[2]))[4]
                elif len(cand) == 1:
                    show = cand[0][4]
                else:                               # 시간 순위 → 좋은 좌석
                    show, opened = self.best_show(job, cand)
                how = self.try_book(job, show, opened, t_hit) if show else "none"
                if how == "human":
                    return
                if how == "done":
                    self.ui.q.put(("booked", {"site_no": job["site_no"], "theater": job["theater_name"],
                                              "what": f"{show['movie']} {fmt(show['date'])} "
                                                      f"{show['hhmm'][:2]}:{show['hhmm'][2:]}"}))
                    if cfg.get("per_site", True):       # 극장마다 하나: 그 극장의 다른 항목도 모두 끝
                        jobs = [j for j in jobs if j["site_no"] != job["site_no"]]
                        self.log(f"{job['theater_name']}은 예매했으니 더 예매하지 않아요.")
                    else:
                        jobs = [j for j in jobs if j is not job]
                    if not jobs:
                        self.log("모두 예매해서 감시를 끝내요.")
                        return
                    self.log(f"나머지 {len(jobs)}개는 계속 감시해요: "
                             + ", ".join(sorted({j['theater_name'] for j in jobs})))
                if how == "lost":
                    k = show["no"]
                    self.misses[k] = self.misses.get(k, 0) + 1
                    cool = self.misses[k] >= RETRY_MAX
                    self.skip_until[k] = time.time() + (COOL_SEC if cool else RETRY_SEC)
                    if cool:
                        self.misses[k] = 0
                        self.log(f"이 회차는 {RETRY_MAX}번 놓쳐서 {COOL_SEC}초 쉬고 다른 회차를 봐요.")
                self.page.goto(f"{HOME}/theater/time?brchNo={jobs[0]['site_no']}", wait_until="domcontentloaded")
                self.state("감시 중")
            except LoggedOut:
                self.log("로그인이 풀렸어요.")
                self.goto_time(jobs[0]["site_no"])
                self.page.reload(wait_until="domcontentloaded")
                if not self.logged_in():
                    self.tell("⚠️ 메가박스 로그인이 풀렸어요. 컴퓨터에서 다시 로그인해 주세요.")
                if not self.wait_login(cfg):
                    return
                self.state("감시 중")
            except Busy as e:
                # 사이트가 요청이 많다고 할 때 새로고침하면 더 막힌다. 페이지는 그대로 두고 점점 길게 쉰다
                busy += 1
                if busy == 1:
                    busy_since, busy_told = time.time(), False
                wait = min(BUSY_MAX, BUSY_MIN * 2 ** (busy - 1))
                nxt = datetime.datetime.now() + datetime.timedelta(seconds=wait)
                self.log(f"#{n} 메가박스가 요청이 많다고 해요 (Workload is so high). "
                         f"{nxt:%H:%M:%S}에 다시 볼게요. 멈춘 게 아니에요.")
                self.state(f"사이트 과부하 · {nxt:%H:%M:%S} 다시 확인", "warn")
                if not busy_told and time.time() - busy_since >= BUSY_TELL_SEC:
                    busy_told = True
                    self.tell("⚠️ 메가박스가 10분 넘게 조회를 막고 있어요. 감시는 계속 쉬엄쉬엄 다시 시도해요.")
                self.rest(wait)
            except Exception as e:
                if not self.alive():
                    self.log("브라우저 창이 닫혀서 감시를 멈췄어요.")
                    return
                errors += 1
                self.log(f"#{n} 확인 실패({errors}): {e.__class__.__name__}: {str(e)[:120]}")
                snap.save(self.page, BASE, "메가박스", f"확인실패_{e.__class__.__name__}", self.log)
                self.page.wait_for_timeout(min(30, 2 * errors) * 1000)
                try:
                    self.page.goto(f"{HOME}/theater/time?brchNo={jobs[0]['site_no']}", wait_until="domcontentloaded")
                except Exception:
                    pass

    def seat_map(self, brch, hall_kw):
        """상영관의 좌석 배치와 추천값. 좌석 화면을 열어 보기만 하고 아무것도 고르지 않는다."""
        today = f"{datetime.datetime.now():%Y%m%d}"
        days = []
        for i in range(1, 8):
            _, days = self.schedule(brch, (datetime.date.today() + datetime.timedelta(days=i)).strftime("%Y%m%d"))
            if days:
                break
        tried, why = 0, "그 상영관의 예매할 수 있는 회차가 없어서 배치를 못 불러왔어요."
        for d in [x for x in days if x >= today][:14]:
            now = f"{datetime.datetime.now():%H%M}"
            for x in [x for x in self.schedule(brch, d)[0] if hall_match(hall_kw, x["hall"]) and x["able"] and x["rest"]
                      and (d > today or x["hhmm"] > now)][:2]:
                if tried >= 4:
                    raise RuntimeError(why)
                tried += 1
                try:
                    frame = self.enter_seats(brch, x)
                    seats = frame.evaluate(SEATS_JS)
                except LoggedOut:
                    raise RuntimeError("메가박스에 먼저 로그인해 주세요. (열린 창에서 로그인한 뒤 다시 누르세요)")
                except Exception as e:
                    if not self.alive() or not self.monitoring.is_set():
                        raise
                    why = f"좌석 화면을 못 열었어요. ({str(e)[:80]})"
                    self.page.goto(f"{HOME}/theater/time?brchNo={brch}", wait_until="domcontentloaded")
                    continue
                self.page.goto(f"{HOME}/theater/time?brchNo={brch}", wait_until="domcontentloaded")
                return {"site_no": brch, "hall": x["hall"], "learned": learn(seats),
                        "text": f"[{x['hall']}] 행별 통로 블럭 (좌석 번호)\n" + seats_text(seats)}
            self.page.wait_for_timeout(150)
        raise RuntimeError(why)

    def run(self):
        with sync_playwright() as p:
            while True:
                cmd, cfg = self.cmds.get()
                try:
                    if cmd == "watch":
                        self.monitoring.set()
                        self.watch(p, cfg)
                    elif cmd == "load":
                        self.open_browser(p)
                        self.goto_time(cfg["site_no"] or "1351")
                        self.ui.q.put(("catalog", self.catalog(cfg["site_no"])))
                    elif cmd == "seatmap":
                        self.monitoring.set()
                        self.open_browser(p)
                        self.goto_time(cfg["site_no"])
                        if self.wait_login(cfg, "좌석 배치를 보여드려요"):      # 좌석 화면은 로그인해야 열린다
                            self.state("불러오는 중")
                            self.goto_time(cfg["site_no"])
                            self.ui.q.put(("seatmap", self.seat_map(cfg["site_no"], cfg["screen"])))
                    elif cmd == "quit":
                        break
                except Exception as e:
                    self.log("브라우저 창이 닫혔어요." if self.ctx and not self.alive()
                             else f"오류: {e.__class__.__name__}: {str(e)[:150]}")
                    self.ui.q.put(("failed", None))
                    if cmd == "seatmap" and self.alive():
                        self.ui.q.put(("alert", str(e)[:200]))
                if cmd == "watch":
                    self.log("감시를 멈췄어요.")
                self.monitoring.clear()
                self.ui.q.put(("stopped", None))


class LoggedOut(Exception):
    pass


class Busy(Exception):
    """사이트가 JSON 대신 과부하 안내('Workload …')를 돌려줌."""
