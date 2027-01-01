"""
CGV 자동 예매 (설정 창에서 극장/영화/날짜/시간대/좌석 선택) + 토스 QR 텔레그램 전송
- 실행하면 크롬이 뜨고 설정 창이 열립니다. 고른 설정은 cgv_settings.json 에 저장돼 다음에 그대로 나와요.
- 아래 설명은 기본값(어벤져스: 둠스데이 / 용산 IMAX / 19·20일) 기준이에요.
------------------------------------------------------------------
- '극장별 예매' 화면 용산아이파크몰에서 19일 <-> 20일 날짜 버튼을 번갈아 눌러 상영표를 새로고침합니다.
  (두 날짜는 이미 다른 영화 상영이 있어서 버튼이 눌러져요. 어벤져스 회차가 뜨는 순간 바로 잡음)
- 가끔 16·17·18일도 눌러 보고, 어벤져스가 뜨면 "곧 19·20일 열림" 텔레그램 알림을 보냅니다.
- 예매 규칙:
    회차   : 13:00~15:00 시작 회차 우선 -> 그다음 15:00 이후 회차 (13시 이전 회차는 예매 안 함)
    좌석   : 중앙 블럭(통로로 나뉜 가운데 블럭)만, 2연석만 (떨어진 자리 / 1석은 절대 안 함)
             중앙 블럭 안에서도 8·9·10번(정중앙) 우선
    열     : H > G > F > I > J > E  (이 열이 아니면 예매 안 함)
    장애인석은 절대 선택하지 않습니다.
- 자리를 잡으면 결제수단 toss / 전체 약관 동의 / 결제하기까지 누르고 토스 QR을 텔레그램으로 보냅니다.
  결제가 끝나면 종료(MAX_BOOKINGS), 시간이 지나면 다시 감시로 돌아갑니다.

설치 (처음 한 번):
    pip install playwright
    python -m playwright install chromium

실행:
    python cgv_avengers_imax_watch.py
"""

import datetime
import re
import sys
import json
import os
import time

import cgv_gui
from cgv_gui import hall_match
from playwright.sync_api import sync_playwright
from playwright.sync_api import TimeoutError as PwTimeout

# ============================== 설정 ==============================
MOVIE_KEYWORD = "둠스데이"        # 영화 제목에 이 글자가 들어간 영화 ('어벤져스: 둠스데이')
SCREEN_KEYWORD = "IMAX"          # 상영관 이름에 이 글자가 들어간 회차만
DATES = ["20261219", "20261220"] # 감시·예매할 날짜 (이 두 날짜 버튼을 번갈아 눌러 새로고침)
SIGNAL_DATES = ["20261216", "20261217", "20261218"]
                                 # 예매 신호용 날짜: 여기에 어벤져스가 뜨면 곧 19·20일도 열린다는 뜻이라
                                 # 텔레그램으로 알려줘요 (예매는 안 함)
SIGNAL_EVERY = 5                 # 19·20일을 이 횟수만큼 새로고침할 때마다 신호용 날짜 하나를 확인

THEATERS = [
    {"name": "용산아이파크몰", "site_no": "0013"},
]

# 회차 시간 우선순위 (시작 시각 "HHMM", 이 구간 밖 회차는 예매 안 함)
#   1순위: 13:00 ~ 15:00 시작 / 2순위: 15:00 이후 시작
PRIME_ONLY = False               # True면 프라임존이 있는 관(용산 4DX)에서 프라임존 좌석만. 프라임존이 없는 관에는 아무 영향 없음
TIME_TIERS = [("1300", "1500"), ("1501", "2959")]
# 새벽 회차 빼기: 이 구간 [시작, 끝)에 시작하는 회차는 예매 안 함 (CGV의 '2430' 같은 표기는 '0030'으로 보고 비교).
# None 이면 끔. 2026-12-09 가원 님 요청, 기본 00:00~06:00
NIGHT_SKIP = ("0000", "0600")
# 쉬는 시간: 이 구간 [시작, 끝)에는 CGV에 묻지 않고 쉰다 (로그인 유지를 위해 20분마다 화면만 한 번 새로 엶). None 이면 끔.
# 2026-12-21 깅이 결정: 하루 반 넘게 쉬지 않고 1초마다 물어 두 번째로 이용 제한됨 → 풀리는 좌석이 가장 적은 새벽 4~6시에 쉰다.
REST_HOURS = ("0400", "0600")

# 좌석 조건
SEATS_N = 2                      # 무조건 2연석
ROW_PRIORITY = "HGFIJE"          # 열 우선순위 (여기 없는 열은 예매 안 함)
CENTER_SEATS = (22, 23)          # 정중앙 좌석 번호 (2연석이 전부 이 안이면 최우선: 22-23)
                                 # 그다음은 22.5에 가까운 순 (21-22 / 23-24 -> 20-21 / 24-25 ...)
CENTER_BLOCK = (16, 29)          # 중앙 블럭 좌석 번호 범위 (용산 IMAX: 3~14 | 16~29 | 31~42, 2026-11-29 확인)
                                 # None 으로 두면 좌석 데이터의 통로 정보로 자동 계산
CENTER_FIRST = True              # True : 정중앙(22-23) 2연석을 열 순서(H>G>F>I>J>E)로 먼저 다 찾고,
                                 #        없으면 중앙 블럭의 나머지 2연석을 열 순서로
                                 # False: 열 순서가 먼저 (H열 중앙블럭 아무 자리 > G열 정중앙)
DATE_BEFORE_SEAT = False         # True면 같은 시간 순위 안에서 19일이 좌석보다 우선. False면 좌석이 더 좋은 쪽이 우선

MAX_TRIES = 3                    # 같은 회차·좌석에서 실패하면 최대 몇 번까지 다시 시도할지
SHEET_SETTLE_MS = 100            # '결제 전 확인' 안내창이 뜬 뒤 [결제하기]를 누르기 전 기다리는 시간(ms)
SEAT_PICK_TRIES = 3              # 좌석창에서 '이미 예매 중'이 뜨면 다른 자리로 몇 번까지 바로 다시 고를지
PERSON_LABELS = ["일반", "성인"]   # 인원 선택에서 누를 종류 (앞에서부터 찾음)
GO_TO_TOSS_QR = True             # 안내창 [결제하기] -> 결제수단 toss -> 전체 약관 동의 -> [N원 결제하기]
                                 # -> 토스 QR코드를 텔레그램으로 전송 (휴대폰으로 스캔해서 직접 결제)
DIRECT_ASK = True                # 열린 날짜의 상영표도 날짜 버튼을 누르지 않고 직접 물어봄 (12/21, 요청 절반. 3번 연달아 안 되면 그 실행은 누르기로)
DIRECT_HOLD = True               # 자리를 보면 화면보다 먼저 '자리 잡기 요청'을 바로 보냄 (12/18 실제 확인, 항상 켬. 안 되면 화면 방식으로 넘어감)
VOUCHER = False                  # True: 결제 화면에서 IMAX 영화관람권을 인원수만큼 적용하고, 0원이면 결제까지 (안 되면 토스 QR로)
QR_RESEND_MIN = 3                # QR을 보낸 뒤 결제를 기다리는 시간(분). 지나면 자리를 놓고 감시로 돌아감
MAX_BOOKINGS = 1                 # 결제 완료 1건이면 끝 (0 = 끝없이 계속)
POLL_SEC = 1.0                   # 날짜 하나 새로고침 간격(초)
SLOW_POLL_SEC = 1.0              # 오류가 잦을 때 잠시 쓰는 간격
API_RETRY_SEC = 600              # 직접 묻기가 3번 연달아 안 돼 날짜 누르기로 바꿨으면 이 시간(초) 뒤 직접 묻기를 다시 해 봄 (누르기는 요청이 2배)
SLOW_AFTER_ERRORS, SLOW_WINDOW_SEC, SLOW_FOR_SEC = 3, 300, 600   # 5분 안에 오류 3번 → 10분 동안 천천히
RELOAD_WHEN_CLOSED_SEC = 30      # 날짜가 아직 안 열렸을 때 화면을 새로 여는 간격(초)
CLOSED_CHECK_SEC = 5             # 12/14 가원 님: 안 열린 날짜는 감시 차례를 쓰지 않고 건너뛰고,
                                 # 이 간격(초)마다 날짜 목록만 가볍게 받아 열렸는지 확인 → 열리면 바로 감시에 넣음
FULL_RECHECK_EVERY = 30          # 날짜마다 이 횟수만큼 볼 때마다 그 날짜의 모든 회차 좌석을 다시 확인
FULL_RECHECK_HELD_X = 10         # 12/26 깅이 "결국 보완할 것이 없다고?": 작은 요청의 답에 '결제 중 수'까지 와서(QUICK_HELD) 남은 수가
                                 # 그대로인 변화도 차례마다 알아채는 날짜는 '전체 다시 보기'를 이 배수만큼 드물게 한다 (30번 → 300번에 한 번).
                                 # 12/24~26 기록에서 자리를 알아챈 17번은 모두 남은 수나 결제 중 수가 바뀐 덕이었고, 전체 다시 보기로만 안 건 0번.
                                 # 회차 4개면 좌석표 요청(하나 540KB)이 1시간에 약 430번 준다. 잡는 길은 그대로. 1이면 예전과 똑같음.
PRIO_DATES_N = 0                 # 12/10 가원 님: 모든 날짜를 똑같이 (0). 날짜가 많을 때 앞쪽 날짜 이만큼은 매번, 나머지는 두 번에 한 번씩 확인
                                 # (날짜 버튼 누르는 간격·횟수는 그대로라 요청 수는 같다. 0이면 모든 날짜를 똑같이)
                                 # 2026-12-09: 날짜 6개면 한 바퀴 4.5초 → 앞 2개는 3초마다, 나머지는 6초마다
REST_KEEP_LOGIN = True           # 쉬는 시간에도 로그인 표가 끝나면(30분마다) 새로 받아 둠. False 면 예전처럼 쉬는 시간이 끝난 뒤에 한 번
LOGIN_CHECK_SEC = 300            # 이 시간(초)마다 CGV가 지금 로그인을 받아 주는지 물어봄 (12/24 06:10: 쿠키는 있는데 로그인이 안 통해 I24·I25를 놓침)
REST_WARM_SEC = 25                # 쉬는 시간이 끝나기 이만큼(초) 전에 화면을 미리 새로 열어 둔다 (끝나는 순간 바로 첫 조회가 나가게)
RELOAD_PAGE_EVERY_MIN = 20       # 이 시간(분)마다 극장별 예매 화면을 새로 열기
SUBTITLE_FILTER = None           # None = 상관없음, "자막" 또는 "더빙"
WHEEL_SALFRM = "04"              # 좌석 데이터에서 장애인석 판매형태 코드
PROFILE_DIR = "./cgv_profile"    # 로그인 상태가 저장되는 폴더 (치이카와 때 로그인 그대로 사용)
BROWSER_CHANNEL = "chrome"       # 크롬이 설치돼 있으면 "chrome", 아니면 None

# 알림: 텔레그램·디스코드 중 secret_config.py에 설정된 곳으로 (없으면 알림만 꺼진다, tg_send.py)
TELEGRAM_TEST_ON_START = False   # 시작할 때 테스트 알림 한 번 보내기 (가원 님: 실행 알림은 안 보냄)
KEEP_AWAKE = True                # 프로그램이 켜져 있는 동안 PC가 절전으로 안 들어가게 (화면은 꺼져도 됨)
BEEP_ON = False                  # 소리 알림 (밤에 조용히 하려면 False, 텔레그램 알림은 그대로)

TEST_MODE = False                # (이번 스크립트에선 사용 안 함)
TEST_START_DELAY_SEC = 0
# =================================================================


def _rotation():
    """번갈아 새로고침할 (극장, 날짜, 새로고침용인지) 목록.
    하나뿐이면 새로고침이 되도록 다음 날을 같이 눌러줍니다 (그 날짜는 감시하지 않음)."""
    items = [(th, d, bool(th.get("refresh_only"))) for th in THEATERS for d in DATES]
    if len(items) == 1:      # 극장이 하나뿐이면
        th, d, _ = items[0]
        nxt = (datetime.datetime.strptime(d, "%Y%m%d") + datetime.timedelta(days=1)).strftime("%Y%m%d")
        items.append((th, nxt, True))
    return items


ROTATION = _rotation()


HOLD_BACK_FROM, HOLD_BACK_TO = 295, 380   # 결제 중(04 진행) 자리가 다시 풀리는 때: 잡힌 지 이 초 사이 (12/20 실제 5분14초~6분10초)


def focus_order(rot, hot, t=None):
    """12/20 깅이 '번갈아 집중 보기': 원하는 자리가 결제 중이라 곧 풀릴 수 있는 날짜(hot: 날짜 → (시작, 끝))는
    풀릴 시각 동안 다른 날짜 사이사이에 끼워 본다 (그 날짜는 2초마다, 나머지는 한 바퀴가 그만큼 길어짐).
    요청 간격(POLL_SEC)은 그대로. 해당 없으면 받은 순서 그대로."""
    t = time.time() if t is None else t
    real = [x for x in rot if not x[2]]
    now_hot = [x for x in real if x[1] in hot and hot[x[1]][0] <= t <= hot[x[1]][1]]
    rest = [x for x in real if x not in now_hot]
    if not now_hot or not rest or len(real) != len(rot):
        return rot
    out = []
    for i, x in enumerate(rest):
        out += [now_hot[i % len(now_hot)], x]
    for h in now_hot[len(rest):]:           # 집중할 날짜가 더 많으면 빠진 것도 한 번씩
        out.append(h)
    return out


NEAR_DAYS = 1      # 12/21 깅이: 상영일 전날·당일엔 취소표가 몰리니 그 날짜를 더 자주 본다 (-1 = 끔)


def near_dates(rot, today=None):
    """상영일까지 NEAR_DAYS일 이하(전날·당일)인 날짜들."""
    today = today or datetime.date.today()
    out = []
    for x in rot:
        if x[2]:
            continue
        try:
            gap = (datetime.date(int(x[1][:4]), int(x[1][4:6]), int(x[1][6:8])) - today).days
        except ValueError:
            continue
        if 0 <= gap <= NEAR_DAYS and x[1] not in out:
            out.append(x[1])
    return out


def near_order(rot, near):
    """12/21 깅이: 전날·당일 날짜(near)는 다른 날짜 사이사이에 끼워 더 자주 본다.
    날짜 4개 중 하나면 그 날짜 2초마다·나머지 6초마다, 둘이면 3초마다·6초마다 (간격 1초 기준).
    요청 간격(POLL_SEC)은 그대로라 CGV로 가는 요청 수는 안 늘어요."""
    real = [x for x in rot if not x[2]]
    if NEAR_DAYS < 0 or not near or len(real) != len(rot):
        return rot
    hot = [x for x in real if x[1] in near]
    rest = [x for x in real if x[1] not in near]
    if not rest:
        return rot
    out = []
    for x in rest:
        out += hot + [x]
    return out


FAVOR_FIRST = True     # 12/23 깅이 "왜 다 놓치냐": 전날·당일 날짜를 '더 자주 본다'(12/21 결정)고 해 놓고 날짜가 둘뿐이면 순서가
                       # [24, 25] 그대로라 똑같이 2초마다 보고 있었다. 이제 가까운 날짜 중 가장 이른 날짜를 한 바퀴에 한 번 더 본다
                       # (요청 간격은 그대로). 2날짜면 그 날짜는 1초·2초 번갈아(평균 1.5초), 다른 날짜는 3초마다.
                       # 12/23 원하는 자리(F~I열 16~29)가 4번 나왔는데 전부 24일이었고 4번 다 조회 사이에 남이 잡았다. 배포판에서는 끔.


def favor_on():
    if not FAVOR_FIRST:
        return False
    try:
        import tg_send
        return not tg_send.is_share()
    except Exception:
        return True


def favor_order(rot, near, past=()):
    """전날·당일 날짜(near) 가운데 가장 이른 날짜를 한 바퀴에 한 번 더 끼운다: [24, 25] → [24, 25, 24], [24, 25, 26] → [24, 25, 24, 26].
    near_order가 이미 어떤 날짜를 더 자주 보게 짠 순서(같은 날짜가 두 번 이상), 가까운 날짜가 없을 때, 날짜가 하나뿐일 때,
    새로고침용 날짜가 섞였을 때, 극장이 여럿일 때는 받은 순서 그대로."""
    real = [x for x in rot if not x[2]]
    days = [x[1] for x in real]
    cand = [x for x in real if x[1] in near and x[1] not in past]
    if (not favor_on() or not cand or len(real) != len(rot) or len(days) < 2 or len(set(days)) != len(days)
            or len({id(x[0]) for x in real}) != 1):
        return rot
    fav = min(cand, key=lambda x: x[1])
    others = [x for x in real if x is not fav]
    half = (len(others) + 1) // 2
    return [fav] + others[:half] + [fav] + others[half:]


QUICK_ON = True        # 12/23 깅이 "속도 보완": 남은 수를 그 관 회차만 오는 작은 요청(searchAtktAdncSeatInfo)으로 묻는다. 배포판에서는 끔.
                       # 회사 PC 실측으로 상영표(극장 전체 회차, 195KB)가 0.36초로 가장 느렸다(좌석표 0.16초). 작은 요청은 CGV 화면이
                       # 회차를 고를 때 보내는 것과 같은 주소·값(12/18 예매요청기록)이고 응답은 3KB쯤. 상영표 대신 보내므로 요청 수는 그대로.
QUICK_PER_FULL = 3     # 작은 요청 3번에 상영표 1번 ('결제 중 수'·새 회차 확인용. 아래 QUICK_HELD가 확인되면 QUICK_PER_FULL_HELD)
QUICK_NEED = 3         # 회차마다 상영표와 이만큼 견줘 차이가 늘 같을 때만 믿는다
QUICK_HELD = True      # 12/24 깅이 "원문 하나하나 뜯어서 보완": 작은 요청의 답에는 그 관 회차의 상영표 줄이 통째로 딸려 온다
                       # (data.atktNewScnSseqList.data: frSeatCnt·frtmpSeatCnt·mvSeatCnt까지. 12/23~24 원문 8쌍에서 상영표와 같은 값).
                       # 상영표와 견줘 늘 같으면 '결제 중 수'도 작은 요청에서 읽고, 느린 상영표(0.37초·작은 요청 0.10초)는
                       # QUICK_PER_FULL_HELD번에 한 번만 묻는다. 차례마다 요청 하나인 건 그대로라 요청 수는 같다.
QUICK_PER_FULL_HELD = 19     # 위가 확인된 날짜는 작은 요청 19번에 상영표 1번
QUICK_HELD_NEED = 6          # 상영표와 이만큼 견줘 90% 이상 같을 때만 믿는다
QUICK_HELD_FETCH_MAX = 12    # 작은 요청으로 알아챈 '숨은 잡기' 때문에 좌석표를 다시 받은 게 10분에 이만큼을 넘으면
                             # 값이 흔들리는 것으로 보고 예전 방식(상영표로만 결제 중 수 보기)으로 돌아간다 (평소엔 1시간에 1~3번)

PRE_SEAT = True        # 12/24 깅이 "잡는 과정에서 더 단축": 남은 수가 바뀐 걸 크롬이 답을 받는 그 자리에서 알아채 그 회차 좌석표를
                       # 먼저 청한다. 예전엔 답이 파이썬으로 넘어와 풀린 뒤에야 좌석표를 청했다(진짜 크롬으로 잰 값: 작은 요청 7ms·
                       # 상영표 19ms → 3~4ms). 파이썬이 어차피 바로 청할 좌석표 하나를 일찍 보내는 것이라 요청 수는 그대로이고,
                       # 잡기 요청은 예전처럼 SEAT_JS만 보낸다. 헷갈릴 만한 때는 하지 않는다 (seat_pre). 배포판에서는 끔.
PRE_SEAT_MAX_MS = 400  # 먼저 청한 좌석표는 이 시간 안에 이어 받을 때만 쓴다 (더 오래됐으면 버리고 새로 받는다)

DIRECT_SEAT = True     # 12/26 깅이 "다시 연구해": 볼 회차가 하나만 남았고 그 상영이 가까우면, 남은 수를 묻는 대신 그 회차 좌석표를
                       # 차례마다 바로 받는다 (좌석표를 받은 크롬이 빈 연석을 보는 그 자리에서 잡기 요청까지 보내는 건 예전 그대로).
                       # 예전: 남은 수(0.09초) → 바뀌었으면 좌석표(0.14초) → 잡기. 이제: 좌석표(0.14초) → 잡기. 알아챈 뒤 0.09초쯤 준다.
                       # 회차가 둘 이상이면 남은 수 요청 하나가 회차를 다 알려 줘서 그쪽이 낫다 → 하나만 남았을 때만 한다.
                       # 차례마다 요청 하나인 건 같아서 요청 수는 그대로 (좌석표가 540KB라 받는 양은 늘어남). 배포판에서는 끔 (quick_on).
                       # 가짜 CGV 286번씩: 상대가 풀린 지 0.3/0.5/0.8초 뒤에 잡을 때 우리가 잡는 비율 0→7% / 19→26% / 49→56%. 실제 CGV 미확인.
DIRECT_SEAT_BEFORE_MIN = 240   # 그 회차 시작 이만큼 전부터만 (취소표는 상영 3시간 전부터 몰린다. 좌석표를 며칠씩 차례마다 받지는 않게)
DIRECT_SEAT_PER = 20   # 이 차례에 한 번은 예전처럼 남은 수를 묻는다 (상태 줄의 남은 수를 새로 받고, 이용 제한 화면도 예전 길로 알아채게)
DIRECT_SEAT_SLOW = 0.25   # 그렇게 받는 좌석표가 이보다 느려지면(최근 20번 중간값, 초) 한동안 예전 방식으로 돌아간다
DIRECT_SEAT_OFF_SEC = 600  # 느려졌거나 3번 연달아 못 받았을 때 예전 방식으로 돌아가 있는 시간


def pre_seat_on():
    if not PRE_SEAT:
        return False
    try:
        import tg_send
        return not tg_send.is_share()
    except Exception:
        return True


class QuickCount:
    """한 날짜의 '작은 남은 수 요청'을 믿어도 되는지 재고, 믿을 만하면 상영표 대신 쓰게 한다.
    켜자마자는 상영표와 번갈아 물어 견주기만 한다: 앞뒤 상영표의 남은 수가 같은 때 그 사이 작은 요청 값과의 차이가 늘 같고,
    상영표보다 빠르면 켠다. 값이 어긋나거나, 바뀐 수가 늦게 오거나, 더 느리거나, 답이 이상하면 끄고 상영표만 쓴다."""

    def __init__(self):
        self.mode = "시험"            # 시험 → 켜짐 / 꺼짐
        self.why = ""
        self.rows = []                # 마지막 상영표에서 우리가 보는 회차 줄
        self.full = {}                # 회차 → 마지막 상영표의 남은 수
        self.moved = {}               # 회차 → (바뀌기 전, 바뀐 뒤): 다음 작은 요청이 바뀐 수를 아는지 본다
        self.quick = None             # 마지막 상영표 뒤에 받은 작은 요청 값 {회차: 수} (시험 때 견줄 것)
        self.since = 0                # 마지막 상영표 뒤 작은 요청 횟수
        self.diff = {}                # 회차 → {차이: 횟수}
        self.t_full, self.t_quick = [], []
        self.fail = self.stale = self.fresh = 0
        self.ext = {}                 # 마지막 작은 요청에 딸려 온 회차 → (frtmpSeatCnt, mvSeatCnt) (QUICK_HELD)
        self.held_cmp = [0, 0]        # 그 값이 다음 상영표와 [같았던 횟수, 달랐던 횟수]
        self.held_miss = 0            # 믿기로 한 뒤 그 값이 안 온 횟수 (연달아)
        self.held_stop = ""           # 이번 실행에서 더는 안 믿기로 한 까닭

    def off(self, why):
        self.mode, self.why = "꺼짐", why

    def offset(self, seq):
        """작은 요청 값 - 상영표 남은 수. 아직 믿을 만큼 견주지 못했으면 None."""
        c = self.diff.get(seq) or {}
        if not c:
            return None
        o, n = max(c.items(), key=lambda kv: kv[1])
        return o if n >= QUICK_NEED and n >= sum(c.values()) * 0.8 else None

    def held_ok(self):
        """작은 요청의 답에 딸려 오는 frtmpSeatCnt·mvSeatCnt('결제 중 수'의 재료)를 믿어도 되는가: 상영표와 견준 결과."""
        ok, bad = self.held_cmp
        return bool(QUICK_HELD and not self.held_stop and self.mode == "켜짐"
                    and ok >= QUICK_HELD_NEED and ok >= (ok + bad) * 0.9)

    def due(self):
        """이번 차례에 작은 요청을 보낼 차례인가."""
        if self.mode == "꺼짐" or not self.rows:
            return False
        if self.mode != "켜짐":
            return self.since < 1
        return self.since < (QUICK_PER_FULL_HELD if self.held_ok() else QUICK_PER_FULL)

    def url(self, site):
        x = max(self.rows, key=lambda v: str(v.get("scnsrtTm")))       # 가장 늦은 회차로 묻는다 (지난 회차로 묻지 않게)
        return (f"/api/v1/booking/searchAtktAdncSeatInfo?coCd=A420&siteNo={x.get('siteNo') or site}&scnYmd={x['scnYmd']}&scnsNo={x['scnsNo']}"
                f"&scnSseq={x['scnSseq']}&dblfrRpsntYn={x.get('dblfrRpsntYn') or 'N'}&cxprdYn={x.get('cxprdYn') or 'N'}"
                f"&hotdlYn={x.get('hotdlYn') or 'N'}&movNo={x['movNo']}")

    def on_full(self, rows, took=None):
        """상영표를 받을 때마다: rows = 우리가 보는 회차 줄들. 작은 요청과 견준 결과가 나오면 mode가 바뀐다."""
        if self.mode == "꺼짐":
            return
        if (not rows or len({x.get("scnsNo") for x in rows}) != 1 or len({x.get("scnYmd") for x in rows}) != 1
                or not all(x.get("movNo") and str(x.get("frSeatCnt") or "").isdigit() for x in rows)):
            self.rows, self.quick, self.since = [], None, 0            # 관이 여럿이거나 값이 모자라면 상영표만
            return
        if took is not None:
            self.t_full = (self.t_full + [took])[-40:]
        new = {str(x["scnSseq"]): int(x["frSeatCnt"]) for x in rows}
        if self.quick is not None:
            for k, v in new.items():
                if k in self.quick and self.full.get(k) == v:
                    c = self.diff.setdefault(k, {})
                    c[self.quick[k] - v] = c.get(self.quick[k] - v, 0) + 1
                    if sum(c.values()) > 60:                           # 오래된 것은 반으로 줄여 요즘 것을 더 믿는다
                        self.diff[k] = {o: n // 2 for o, n in c.items() if n // 2}
                    if k in self.ext:                                  # 남은 수가 그대로인 회차만: 작은 요청의 값이 상영표와 같은가
                        x = next(r for r in rows if str(r["scnSseq"]) == k)
                        same = self.ext[k] == (str(x.get("frtmpSeatCnt")), str(x.get("mvSeatCnt")))
                        self.held_cmp[0 if same else 1] += 1
                        if sum(self.held_cmp) > 60:
                            self.held_cmp = [n // 2 for n in self.held_cmp]
        self.moved = {k: (self.full[k], v) for k, v in new.items() if k in self.full and self.full[k] != v}
        self.rows, self.full, self.quick, self.since, self.ext = [dict(x) for x in rows], new, None, 0, {}
        self.judge()

    def judge(self):
        seqs = list(self.full)
        if self.stale >= 3 and self.stale > self.fresh:      # 풀렸다가 바로 다시 잡힌 것도 늦은 것처럼 보여서 3번까지는 봐준다
            return self.off("바뀐 남은 수가 늦게 와요")
        if any(sum(self.diff.get(k, {}).values()) >= 10 and self.offset(k) is None for k in seqs):
            return self.off("상영표의 남은 수와 맞지 않아요")
        if len(self.t_quick) >= 5 and len(self.t_full) >= 3:
            q, f = sorted(self.t_quick)[len(self.t_quick) // 2], sorted(self.t_full)[len(self.t_full) // 2]
            if q > f * 0.8:
                return self.off(f"상영표보다 빠르지 않아요 ({q:.2f}초·상영표 {f:.2f}초)")
            if self.mode == "시험" and seqs and all(self.offset(k) is not None for k in seqs):
                self.mode, self.why = "켜짐", f"{q:.2f}초·상영표 {f:.2f}초"

    def bad(self, why):
        self.since += 1
        self.fail += 1
        if self.fail >= 3:
            self.off(why)

    def mine(self, x):
        """우리가 보는 관의 줄인가 (용산 상영표엔 관 번호가 겹치는 씨네드쉐프 용산 회차도 섞여 온다)."""
        me = self.rows[0]
        return (x.get("scnYmd") == me["scnYmd"] and x.get("scnsNo") == me["scnsNo"]
                and (x.get("siteNo") or me.get("siteNo")) == (me.get("siteNo") or x.get("siteNo")))

    def on_quick(self, text, took):
        """작은 요청의 답을 받았을 때. 켜져 있으면 상영표 줄 모양(남은 수만 새것, _quick 표시)으로 돌려주고, 아니면 None."""
        j = {}
        try:
            j = json.loads(text)["data"]
            got = {str(x["scnSseq"]): int(x["movbktCnt"]) for x in j["atktScnSseqList"]
                   if self.mine(x)}
        except Exception:
            got = {}
        ext = {}                      # 같이 딸려 온 상영표 줄에서 회차 → (frtmpSeatCnt, mvSeatCnt, frSeatCnt). 모양이 다르면 빈 채로 둔다
        if QUICK_HELD and got and not self.held_stop:
            try:
                for x in j["atktNewScnSseqList"]["data"]:
                    if self.mine(x):
                        a, b, c = str(x.get("frtmpSeatCnt")), str(x.get("mvSeatCnt")), str(x.get("frSeatCnt"))
                        if a.isdigit() and b.isdigit() and c.isdigit():
                            ext[str(x["scnSseq"])] = (a, b, int(c))
            except Exception:
                ext = {}
        if not got or any(k not in got for k in self.full):
            self.bad("작은 요청의 답이 달라요")
            return None
        self.fail = 0
        self.since += 1
        self.t_quick = (self.t_quick + [took])[-40:]
        for k, (a, b) in self.moved.items():
            o = self.offset(k)
            if o is not None and got[k] - o in (a, b):
                self.fresh += got[k] - o == b
                self.stale += got[k] - o == a
        self.moved = {}
        self.quick = got if self.quick is None else {k: v for k, v in got.items() if self.quick.get(k) == v}
        self.ext = {k: v[:2] for k, v in ext.items()}
        if self.mode != "켜짐" or any(self.offset(k) is None for k in self.full):
            return None
        held, out = self.held_ok(), []
        for x in self.rows:
            k = str(x["scnSseq"])
            row = dict(x, frSeatCnt=str(max(0, got[k] - self.offset(k))), _quick=True)
            e = ext.get(k)
            if held and e is not None and e[2] == int(row["frSeatCnt"]):
                # 같은 답 안의 남은 수와도 맞을 때만: 이 줄은 '결제 중 수'까지 새것이다 (_qheld)
                row.update(frtmpSeatCnt=e[0], mvSeatCnt=e[1], _qheld=True)
            out.append(row)
        if held:
            self.held_miss = 0 if all(r.get("_qheld") for r in out) else self.held_miss + 1
            if self.held_miss >= 3:
                self.held_stop = "작은 요청의 답에 결제 중 수가 제대로 안 와요"
        return out


def quick_on():
    if not QUICK_ON:
        return False
    try:
        import tg_send
        return not tg_send.is_share()
    except Exception:
        return True


HELD_FETCH_GAP = 5     # '숨은 잡기'를 알아채 좌석표를 다시 받는 건 이 초에 한 번까지만 (요청이 확 늘지 않게)
HELD_FORMS = ("frtmp-fr-mv", "frtmp-fr", "mv")   # 결제 중 좌석 수를 구하는 식 후보 (앞의 것부터 믿어 본다)


def held_guess(x):
    """상영표 한 줄에서 '지금 누가 잡아 결제 중인 좌석 수' 후보들을 구한다 (요청 없음).
    12/18 예매요청기록: 아무도 안 잡았을 때 fr 46·mv 4·frtmp 50, 우리가 2석 잡은 직후 fr 44·mv 4·frtmp 50
    → frtmpSeatCnt - frSeatCnt - mvSeatCnt 가 0 → 2. CGV 화면은 frtmpSeatCnt·mvSeatCnt를 쓰지 않아 뜻은 추정이다."""
    def num(k):
        v = x.get(k)
        return int(v) if str(v if v is not None else "").lstrip("-").isdigit() else None
    fr, mv, ft = num("frSeatCnt"), num("mvSeatCnt"), num("frtmpSeatCnt")
    out = {}
    if ft is not None and fr is not None:
        out["frtmp-fr"] = ft - fr
        if mv is not None:
            out["frtmp-fr-mv"] = ft - fr - mv
    if mv is not None:
        out["mv"] = mv
    return out


def held_form(st):
    """좌석표의 '04 진행' 좌석 수와 '늘 같은 차이'로 움직인다는 게 이번 실행에서 확인된 식. 없으면 None.
    12/21 23:32 실제 IMAX: 결제 중 0석일 때 frtmp-fr 8, 1석일 때 9 (차이 8 = 좌석표 '00 미정/N' 8석으로 보임).
    4DX 실험 땐 차이 4였다. 그래서 값이 같은지가 아니라 '값 - 결제 중 수'가 늘 같은지를 본다.
    5번 넘게 견줬고, 결제 중이 1석 이상일 때 2번 넘게 맞았고, 80% 이상 같은 차이면 믿는다."""
    for f in HELD_FORMS:
        offs = st.get("held_off", {}).get(f, {})
        total = sum(n for n, _ in offs.values())
        if not offs:
            continue
        off, (n, nz) = max(offs.items(), key=lambda kv: kv[1][0])
        if total >= 5 and nz >= 2 and n >= total * 0.8:
            return f
    return None


def held_offset(st, f):
    """식 f의 값에서 빼면 '결제 중 좌석 수'가 되는 수 (지금까지 가장 자주 본 차이). 모르면 0."""
    offs = st.get("held_off", {}).get(f) or {}
    return max(offs.items(), key=lambda kv: kv[1][0])[0] if offs else 0


def held_check(st, guess, n04, label):
    """좌석표를 받은 김에 후보 값들과 '04 진행' 좌석 수의 차이를 적어 둔다 (요청 없음)."""
    if not guess:
        if not st.get("held_none"):
            st["held_none"] = True
            print(f"[{now()}] (확인용) {label} 상영표에 frtmpSeatCnt·mvSeatCnt가 안 와서 결제 중 좌석 수를 셈할 수 없어요")
        return
    was = held_form(st)
    offs = st.setdefault("held_off", {})
    for f, v in guess.items():
        d = offs.setdefault(f, {})
        n, nz = d.get(v - n04, (0, 0))
        d[v - n04] = (n + 1, nz + (n04 > 0))
    n = st["held_n"] = st.get("held_n", 0) + 1
    if n <= 10 or (n04 > 0 and n <= 300):
        print(f"[{now()}] (확인용) {label} 좌석표 결제 중 {n04}석 / 상영표로 셈한 값 "
              + ", ".join(f"{f}={v}" for f, v in guess.items()))
    f_now = held_form(st)
    if f_now and f_now != was:
        d = offs[f_now]
        off, (k, _) = max(d.items(), key=lambda kv: kv[1][0])
        print(f"[{now()}] (확인용) 상영표의 {f_now} 값이 늘 결제 중 좌석 수 +{off}예요 ({sum(x for x, _ in d.values())}번 중 {k}번) "
              f"→ 이제 남은 수가 그대로여도 누가 자리를 잡으면 좌석표를 다시 보고, 원하는 자리면 5분 뒤 풀림을 기다려요")


# 12/21 깅이 결정 '그 초에 4날짜 동시에': CGV는 결제 안 한 임시 잡기를 1분에 한 번 한꺼번에 푼다
# (12/20~21 기록 148건: 발견 시각이 매분 02~10초 1건, 12~15초 43건, 12~24초 62%). 그 직후에 감시 날짜를 한꺼번에 묻고,
# 물은 날짜 수만큼 쉬어서 1분 요청 수는 그대로 둔다. 회사 PC 시계 기준이라 시계가 틀어지면 이 값을 바꿔야 한다. 0보다 작으면 끔.
BURST_AT_SEC = 12.5


def burst_target(t_next, done_t, at=None):
    """다음 요청을 보낼 시각(t_next)이 '매분 풀리는 초'에 걸리면 그 시각(초 단위 시각)을, 아니면 None.
    t_next부터 1.5초 안에 그 초가 오거나 막 지났을(1초 안) 때만. 같은 분에 두 번 하지 않는다(done_t)."""
    at = BURST_AT_SEC if at is None else at
    if at < 0:
        return None
    base = t_next - (t_next % 60)
    for tgt in (base + at, base + 60 + at):
        if -1.0 <= tgt - t_next <= 1.5 and abs(tgt - done_t) > 30:
            return tgt
    return None


def hold_window(seats, prog_t, n, t_now):
    """결제 중(04 진행)인 자리가 풀리면 조건 맞는 n연석이 되는지 보고, 되면 (시작, 끝, 좌석 이름들)을 돌려준다. 아니면 None.
    prog_t: 좌석 loc → (처음 본 시각, 잡히는 순간을 봤는지)."""
    if not any(s.get("stus") == "04" for s in seats):
        return None
    hyp = [dict(s, stus="00", sale="Y") if s.get("stus") == "04" else s for s in seats]
    pick, _ = pick_seats(hyp, n)
    held = [s for s in (pick or []) if prog_t.get(s["loc"])]
    if not held:
        return None
    t0s = [prog_t[s["loc"]] for s in held]
    start = min(t if seen else t_now - HOLD_BACK_FROM for t, seen in t0s) + HOLD_BACK_FROM
    end = max(t for t, _ in t0s) + HOLD_BACK_TO
    if end < t_now:
        return None
    return start, end, [seat_name(s) for s in held]


def rotation_for(cycle, opened):
    """이번 바퀴에 볼 (극장, 날짜, 새로고침용) 목록. 감시 날짜가 다 열렸고 날짜가 많으면
    앞쪽 PRIO_DATES_N개는 매번, 나머지는 반씩 번갈아 본다 (한 바퀴가 짧아져 앞쪽 날짜를 더 자주 본다)."""
    real = [x for x in ROTATION if not x[2]]
    if (PRIO_DATES_N <= 0 or len(real) != len(ROTATION) or len(real) < PRIO_DATES_N + 2
            or not all(x[1] in opened for x in real)):
        return ROTATION
    prio, rest = real[:PRIO_DATES_N], real[PRIO_DATES_N:]
    half = (len(rest) + 1) // 2
    return prio + (rest[:half] if cycle % 2 == 0 else rest[half:])

SETTINGS_FILE = "cgv_settings.json"
LOGIN = {"id": "", "pw": ""}          # 설정 창에서 받은 로그인 정보 (메모리에만)


def current_settings():
    return {
        "theater_name": THEATERS[0]["name"], "site_no": THEATERS[0]["site_no"],
        "movie_keyword": MOVIE_KEYWORD, "screen_keyword": SCREEN_KEYWORD,
        "dates": DATES, "signal_dates": SIGNAL_DATES, "time_tiers": [list(t) for t in TIME_TIERS],
        "night_skip": list(NIGHT_SKIP) if NIGHT_SKIP else None,
        "seats_n": SEATS_N, "row_priority": ROW_PRIORITY,
        "center_block": list(CENTER_BLOCK) if CENTER_BLOCK else None, "center_seats": list(CENTER_SEATS),
        "center_first": CENTER_FIRST, "date_before_seat": DATE_BEFORE_SEAT, "prime_only": PRIME_ONLY,
        "beep_on": BEEP_ON, "max_bookings": MAX_BOOKINGS, "poll_sec": POLL_SEC, "voucher": VOUCHER, "direct_hold": DIRECT_HOLD,
    }


def load_settings():
    import json
    import os
    s = current_settings()
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                s.update(json.load(f))
        except Exception as e:
            print(f"[{now()}] 설정 파일을 못 읽어서 기본값을 써요: {e}")
    return s


def use_job(s):
    """설정 값을 프로그램 설정에 반영합니다 (감시 목록의 항목을 바꿀 때마다)."""
    global PRIME_ONLY
    global THEATERS, MOVIE_KEYWORD, SCREEN_KEYWORD, DATES, SIGNAL_DATES, TIME_TIERS, SEATS_N, ROW_PRIORITY
    global CENTER_BLOCK, CENTER_SEATS, CENTER_FIRST, DATE_BEFORE_SEAT, BEEP_ON, MAX_BOOKINGS, ROTATION, POLL_SEC, NO_CANCEL_MIN
    global NIGHT_SKIP, VOUCHER, DIRECT_HOLD
    VOUCHER = bool(s.get("voucher"))
    DIRECT_HOLD = True
    THEATERS = [{"name": s["theater_name"], "site_no": s["site_no"]}]
    MOVIE_KEYWORD, SCREEN_KEYWORD = s["movie_keyword"], s["screen_keyword"]
    DATES, SIGNAL_DATES = list(s["dates"]), list(s.get("signal_dates") or [])
    TIME_TIERS = [tuple(t) for t in s["time_tiers"]]
    ns = s.get("night_skip", ("0000", "0600"))      # 예전 설정 파일엔 없음 -> 기본값(켜짐)
    NIGHT_SKIP = tuple(ns) if ns else None
    SEATS_N, ROW_PRIORITY = int(s["seats_n"]), s["row_priority"]
    CENTER_BLOCK = tuple(s["center_block"]) if s.get("center_block") else None
    CENTER_SEATS = tuple(s["center_seats"])
    PRIME_ONLY = bool(s.get("prime_only"))      # 예전 설정엔 없음 → 꺼짐
    CENTER_FIRST, DATE_BEFORE_SEAT = bool(s["center_first"]), bool(s["date_before_seat"])
    BEEP_ON, MAX_BOOKINGS = bool(s["beep_on"]), int(s["max_bookings"])
    POLL_SEC = max(0.3, float(s.get("poll_sec", POLL_SEC)))
    m = s.get("no_cancel_min")          # 체크를 껐거나 예전 설정이면 None → 기본값
    NO_CANCEL_MIN = NO_CANCEL_MIN_DEFAULT if m is None else max(0, int(m))
    ROTATION = _rotation()
    CENTER_INFO.clear()
    CENTER_WARNED.clear()


def apply_settings(s):
    """처음 한 번: 설정을 반영하고, 로그인 정보를 받고, 파일로 저장합니다."""
    import json
    use_job(s)
    LOGIN["id"], LOGIN["pw"] = s.get("login_id", ""), s.get("login_pw", "")
    saved = current_settings()
    if s.get("save_login") and LOGIN["id"]:
        from cgv_gui import encrypt_pw
        saved["login_id"] = LOGIN["id"]
        try:
            saved["login_pw_enc"] = encrypt_pw(LOGIN["pw"])   # 이 PC·이 윈도우 계정에서만 풀 수 있음
        except Exception:
            saved["login_pw_enc"] = ""
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(saved, f, ensure_ascii=False, indent=2)
    tiers = ", ".join(tier_name(i) + f"{lo[:2]}:{lo[2:]}~" + (f"{hi[:2]}:{hi[2:]}" if hi < "2900" else "")
                      for i, (lo, hi) in enumerate(TIME_TIERS))
    print(f"[{now()}] 설정: {THEATERS[0]['name']} / '{MOVIE_KEYWORD}' {SCREEN_KEYWORD or '(전체 상영관)'} / "
          f"{', '.join(d[4:6] + '/' + d[6:] for d in DATES)} / {tiers}"
          + (f" / 새벽 {NIGHT_SKIP[0][:2]}:{NIGHT_SKIP[0][2:]}~{NIGHT_SKIP[1][:2]}:{NIGHT_SKIP[1][2:]} 시작 회차 빼기"
             if NIGHT_SKIP else " / 새벽 회차 빼기 꺼짐")
          + (f" / {REST_HOURS[0][:2]}:{REST_HOURS[0][2:]}~{REST_HOURS[1][:2]}:{REST_HOURS[1][2:]} 쉬기" if REST_HOURS else "") + "\n"
          f"            좌석 {SEATS_N}연석, 열 {'>'.join(ROW_PRIORITY)}, "
          f"범위 {('%d~%d번' % CENTER_BLOCK) if CENTER_BLOCK else '자동(가운데 블럭)'}, "
          f"정중앙 {','.join(map(str, CENTER_SEATS))}, {'프라임존만, ' if PRIME_ONLY else ''}감시 간격 {POLL_SEC}초, 상영 {NO_CANCEL_MIN}분 전까지 잡음")
CUR = {"site": None, "date": None}   # 지금 화면에 떠 있는 극장·날짜

BASE = "https://cgv.co.kr"
CINEMA_URL = BASE + "/cnm/movieBook/cinema"

# 12/24 10:36:01 24일 13:10 F17·F18: 좌석표에선 빈자리였는데 95ms 뒤 잡기 요청의 답은 "이미 다른 고객이 예매 중"이었다.
# → hold를 넘기면 좌석표를 풀자마자, 파이썬으로 돌아가기 전에 크롬 안에서 바로 잡기 요청을 보낸다 (요청 수는 그대로).
#   hold.groups: 원하는 연석(좌석 위치 번호 묶음)을 좋은 순서로 적은 목록. 고르는 규칙은 hold_groups(파이썬)가 정하고 여기선 비었는지만 본다.
SEAT_JS = """
async ({site, d, scns, seq, hold, pre_ms}) => {
  let t0 = performance.now();
  const k = site + '_' + d + '_' + scns + '_' + seq;     // 극장 번호까지 같아야 같은 회차 (1/1: 용산과 씨네드쉐프 용산이 같은 관 번호를 씀)
  // 12/24: 남은 수 답을 받은 자리에서 이 회차 좌석표를 먼저 청해 뒀으면(API_PRE_JS) 그 답을 이어 받는다 (요청을 또 보내지 않음)
  const pre = window.__pdSeatPre;
  window.__pdSeatPre = null;
  let text, early = 0, skipped = null;
  if (pre && pre.k === k && t0 - pre.t < (pre_ms || 0)) {
    const got = await pre.p;
    if (got.err) throw new Error(got.err);
    text = got.text;
    early = t0 - pre.t;
    t0 = pre.t;
  } else {
    if (pre) skipped = pre.k + ' ' + Math.round(t0 - pre.t) + 'ms';
    const r = await fetch(`/api/v1/booking/searchIfSeatData?coCd=A420&siteNo=${site}&scnYmd=${d}&scnsNo=${scns}&scnSseq=${seq}`,
                          {credentials: 'include', signal: AbortSignal.timeout(8000)});
    text = await r.text();
  }
  const t1 = performance.now();
  const j = JSON.parse(text);
  const wheel = x => x.seatSalfrmCd === '04' || /장애|휠체어/.test(String(x.stkndNm) + String(x.seatSalfrmNm || ''));
  let sent = null;
  if (hold) {
    const all = j.data.items[0].seats, by = new Map(all.map(x => [x.seatLocNo, x]));
    const free = x => !!x && x.seatStusCd === '00' && x.seatSaleYn === 'Y' && !wheel(x) && x.sbordNo && x.seatAreaNo && x.szoneNo;
    const g = by.size === all.length && hold.groups.find(g => g.every(l => free(by.get(l))));
    if (g) {
      const t2 = performance.now();
      const body = {...hold.body, seatPrmpDataList: g.map(l => by.get(l)).map(x => ({
        seatRowNm: x.seatRowNm, seatNo: String(x.seatNo), seatLocNo: x.seatLocNo,
        sbordNo: x.sbordNo, seatAreaNo: x.seatAreaNo, szoneNo: x.szoneNo}))};
      const done = (o) => ({locs: g, map_ms: Math.round(t1 - t0), gap_ms: Math.round(t2 - t1), ms: Math.round(performance.now() - t2),
                            early_ms: Math.round(early), ...o});
      sent = fetch('/api/v1/content/seatTemp/seatTempPrmp', {
          method: 'POST', credentials: 'include', headers: {'accept': 'application/json', 'content-type': 'application/json'},
          body: JSON.stringify(body)})
        .then(async r => done({status: r.status, text: await r.text()}))
        .catch(e => done({status: 0, text: String(e)}));
    }
  }
  // 바로 잡기용: 이 회차의 마지막 좌석 응답 원문을 창 안에 둔다 (잡은 뒤 화면을 이어 갈 때만 꺼내 씀, 최근 12개)
  const keep = window.__pdSeatRaw || (window.__pdSeatRaw = new Map());
  keep.delete(k);
  keep.set(k, text);
  if (keep.size > 12) keep.delete(keep.keys().next().value);
  // 12/23: 좌석 600여 개를 객체로 돌려주면 Playwright가 값 하나하나를 포장해 옮기느라 0.07~0.2초가 더 걸렸다
  // (실제 크롬으로 잼: 같은 응답에 객체 91ms·느릴 땐 205ms, 글 22ms). 자리를 본 뒤 잡기 요청 직전 단계라 글(JSON)로 돌려주고
  // 파이썬에서 푼다. 값이 없는 칸은 예전처럼 None이 되게 null로 채운다.
  // 프라임존: 용산 4DX E~I열 5~12번 40석이 좌석 종류 12 (영어 이름 10글자 = Prime Zone, 1/1 좌석표 원문). 이름에 '프라임'이 들어도 인정
  const prime = x => x.stkndCd === '12' || /프라임|prime/i.test(String(x.stkndNm) + String(x.stkndExpoNm || '') + String(x.stkndEngExpoNm || ''));
  const hasPrime = j.data.items[0].seats.some(prime);
  const seats = j.data.items[0].seats.map(x => ({
    sb: x.sbordNo, area: x.seatAreaNo, zone: x.szoneNo, no_s: String(x.seatNo),
    row: x.seatRowNm, no: +x.seatNo, loc: x.seatLocNo,
    kind: x.stkndCd, stus: x.seatStusCd, sale: x.seatSaleYn, stnm: x.seatStusNm,
    lp: x.leftPwayYn, rp: x.rghtPwayYn,
    // 12/21: 결제 중(04) 자리에 임시 예매 번호 같은 게 딸려 오는지 알아 두려고 (확인용 기록에만 씀)
    raw4: x.seatStusCd === '04' ? {atkt: x.movAtktNo, sal: x.salNo, resv: x.resvSchdNo, ord: x.ordNo, trmn: x.trmnNo} : undefined,
    wheel: wheel(x),
    plain: hasPrime && !prime(x)          // 프라임존이 있는 관의 일반석 (PRIME_ONLY면 안 잡음)
  }));
  return JSON.stringify({seats, held: await sent, early: early ? Math.round(early * 10) / 10 : 0, skipped},
                        (k, v) => v === undefined ? null : v);
}
"""

THEATER_STATE_JS = """
(name) => {
  const b = [...document.querySelectorAll('button[class*="roundtab_tabTitle"]')]
    .find(x => x.textContent.trim() === name)
    || [...document.querySelectorAll('button[class*="roundtab_tabTitle"]')]
    .find(x => x.textContent.trim().includes(name));
  if (!b) return 'missing';
  const slide = b.closest('[class*="swiper-slide"]') || b;
  const on = /active|selected|on\\b/i.test(String(slide.className) + ' ' + String(b.className))
             || b.getAttribute('aria-selected') === 'true';
  return on ? 'selected' : 'present';
}
"""

CLICK_THEATER_JS = """
(name) => {
  const b = [...document.querySelectorAll('button[class*="roundtab_tabTitle"]')]
    .find(x => x.textContent.trim() === name)
    || [...document.querySelectorAll('button[class*="roundtab_tabTitle"]')]
    .find(x => x.textContent.trim().includes(name));
  if (!b) return false;
  b.click();
  return true;
}
"""

CLICK_DATE_JS = """
(dd) => {
  const b = [...document.querySelectorAll('button[class*="dayScroll_scrollItem"]')]
    .find(x => (x.querySelector('[class*="dayScroll_number"]')?.textContent.trim() || '') === dd);
  if (!b || b.disabled) return false;
  b.click();
  return true;
}
"""

DATE_READY_JS = """
(dd) => {
  // 누르지 않고 그 날짜 버튼이 눌러지는지만 본다 (안 열린 날짜 건너뛰기용, 요청 없음)
  const b = [...document.querySelectorAll('button[class*="dayScroll_scrollItem"]')]
    .find(x => (x.querySelector('[class*="dayScroll_number"]')?.textContent.trim() || '') === dd);
  return !!b && !b.disabled;
}
"""

CLICK_OTHER_DATE_JS = """
(dd) => {
  // dd 가 아닌, 눌러지는 아무 날짜 버튼 (새로고침용)
  const b = [...document.querySelectorAll('button[class*="dayScroll_scrollItem"]')]
    .find(x => !x.disabled && (x.querySelector('[class*="dayScroll_number"]')?.textContent.trim() || '') !== dd);
  if (!b) return false;
  b.click();
  return true;
}
"""

FIND_TIME_JS = """
({movie, screen, hall, hhmm, click}) => {
  const acc = [...document.querySelectorAll('[class*="accordion_container"]')]
    .find(a => a.textContent.includes(movie));
  if (!acc) return 'no-movie';
  // '5관'이 '15관'에 걸리지 않게: 숫자로 시작하는 이름은 바로 앞이 숫자면 다른 관
  const has = (t, k) => {
    for (let i = t.indexOf(k); i >= 0; i = t.indexOf(k, i + 1))
      if (!(/^\\d/.test(k) && i > 0 && /\\d/.test(t[i - 1]))) return true;
    return false;
  };
  const wraps = [...acc.querySelectorAll('[class*="screenInfo_contentWrap"]')];
  const strict = wraps.filter(c => has(c.textContent, screen));
  let cands = (strict.length ? strict : wraps.filter(c => c.textContent.includes(screen)))
    .flatMap(c => [...c.querySelectorAll('button[class*="screenInfo_timeLink"]')])
    .filter(b => b.textContent.trim().startsWith(hhmm));
  if (cands.length > 1 && hall) {
    const byHall = cands.filter(b => has(b.textContent, hall)
      || has(b.closest('[class*="screenInfo_contentWrap"]')?.textContent || '', hall));
    if (byHall.length) cands = byHall;
  }
  const btn = cands[0];
  if (!btn) return 'no-time';
  if (btn.disabled || btn.getAttribute('aria-disabled') === 'true' || btn.textContent.includes('매진')) return 'soldout';
  if (click) btn.click();
  return 'ok';
}
"""

SELECT_COUNT_JS = """
({n, names}) => {
  // 1) '일반' 같은 글자를 가진 요소를 찾고, 2) 숫자 버튼(1~8)이 들어있는 가장 가까운 줄을 찾아
  // 3) 그 줄에서 n 버튼을 누릅니다. 못 찾으면 화면에 있는 인원 종류를 알려줍니다.
  const numBtns = el => [...el.querySelectorAll('button')].filter(b => /^\\d+$/.test(b.textContent.trim()));
  const leaves = [...document.querySelectorAll('body *')]
    .filter(e => e.children.length === 0 || e.matches('[class*="label"]'));
  for (const name of names) {
    const labels = leaves.filter(e => {
      const t = e.textContent.replace(/\\s|\\?/g, '');
      return t === name;
    });
    for (const label of labels) {
      let row = label.parentElement;
      for (let i = 0; i < 5 && row; i++, row = row.parentElement) {
        const btns = numBtns(row);
        if (btns.length >= 2 && btns.length <= 12) {
          const b = btns.find(x => x.textContent.trim() === String(n));
          if (!b) break;
          if (b.disabled || b.getAttribute('aria-disabled') === 'true') return {ok: false, why: name + ' ' + n + '번 버튼이 비활성화돼 있음'};
          b.click();
          return {ok: true, name};
        }
      }
    }
  }
  // 진단용: 숫자 버튼 줄마다 앞에 있는 글자
  const rows = [];
  for (const b of [...document.querySelectorAll('button')].filter(b => b.textContent.trim() === '1')) {
    let row = b.parentElement;
    for (let i = 0; i < 4 && row; i++, row = row.parentElement) {
      const txt = row.textContent.replace(/\\d/g, '').replace(/\\s+/g, ' ').trim();
      if (numBtns(row).length >= 2 && txt) {
        rows.push(txt.slice(0, 20));
        break;
      }
    }
  }
  return {ok: false, why: '인원 종류를 못 찾음', rows};
}
"""

COUNT_STATE_JS = """
({n, names}) => {
  // 인원 줄에서 n 버튼이 '선택된 모양'인지 (다른 숫자 버튼과 class/aria/style이 다른지) 봅니다.
  // 2026-12-10: 좌석창이 0명으로 열렸을 때 인원 버튼이 눌린 상태였는지 기록·판단용
  const numBtns = el => [...el.querySelectorAll('button')].filter(b => /^\\d+$/.test(b.textContent.trim()));
  const leaves = [...document.querySelectorAll('body *')]
    .filter(e => e.children.length === 0 || e.matches('[class*="label"]'));
  for (const name of names) {
    for (const label of leaves.filter(e => e.textContent.replace(/\\s|\\?/g, '') === name)) {
      let row = label.parentElement;
      for (let i = 0; i < 5 && row; i++, row = row.parentElement) {
        const btns = numBtns(row);
        if (btns.length < 2 || btns.length > 12) continue;
        const b = btns.find(x => x.textContent.trim() === String(n));
        if (!b) return {sel: null};
        const sig = x => [x.className, x.getAttribute('style') || '',
                          ['aria-pressed', 'aria-selected', 'aria-checked', 'aria-current'].map(a => x.getAttribute(a)).join()].join('|');
        const cnt = {};
        btns.forEach(x => { const s = sig(x); cnt[s] = (cnt[s] || 0) + 1; });
        const common = Object.keys(cnt).sort((a, c) => cnt[c] - cnt[a])[0];
        const aria = ['aria-pressed', 'aria-selected', 'aria-checked'].some(a => b.getAttribute(a) === 'true');
        return {sel: aria || sig(b) !== common, cls: String(b.className).slice(0, 80),
                other: String((btns.find(x => x !== b) || {}).className || '').slice(0, 80)};
      }
    }
  }
  return {sel: null};
}
"""


class _Tee:
    """화면 출력을 그대로 logs 폴더의 실행 기록 파일에도 남깁니다.
    한 줄을 계속 덮어쓰는 상태 표시(\\r 줄)는 30초에 한 번만 기록해요."""

    def __init__(self, stream, f):
        self.stream, self.f, self.last_status = stream, f, 0.0

    def write(self, s):
        try:
            self.stream.write(s)
        except Exception:
            pass
        try:
            if s.startswith("\r"):
                if time.time() - self.last_status < 30:
                    return len(s)
                self.last_status = time.time()
                s = "\n[상태] " + s.lstrip("\r").rstrip() + "\n"
            self.f.write(s)
            self.f.flush()
        except Exception:
            pass
        return len(s)

    def flush(self):
        for x in (self.stream, self.f):
            try:
                x.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self.stream, name)


LOG_PATH = None


def start_log():
    """logs/cgv_log_날짜_시각.txt 에 실행 기록을 저장합니다 (오래된 기록은 30개만 남김)."""
    global LOG_PATH
    import os
    try:
        os.makedirs("logs", exist_ok=True)
        old = sorted(x for x in os.listdir("logs") if x.startswith("cgv_log_"))
        for x in old[:-29]:
            os.remove(os.path.join("logs", x))
        LOG_PATH = os.path.join("logs", f"cgv_log_{datetime.datetime.now():%Y%m%d_%H%M%S}.txt")
        f = open(LOG_PATH, "a", encoding="utf-8")
        sys.stdout = _Tee(sys.stdout, f)
        sys.stderr = _Tee(sys.stderr, f)
        print(f"[{now()}] 실행 기록 저장: {os.path.abspath(LOG_PATH)}")
    except Exception as e:
        print(f"실행 기록 파일을 못 만들었어요: {e}")


def log_detail(text):
    """화면에는 안 보이고 실행 기록 파일에만 남기는 자세한 내용 (오류 원인 분석용)."""
    try:
        if isinstance(sys.stdout, _Tee):
            sys.stdout.f.write(text if text.endswith("\n") else text + "\n")
            sys.stdout.f.flush()
    except Exception:
        pass


def popup(msg, title="CGV 자동예매"):
    """콘솔 창이 없으니 알림창으로 보여주고 [확인]을 누를 때까지 기다립니다."""
    print(f"\n[{now()}] [알림창] {msg}")
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        messagebox.showinfo(title, msg, parent=r)
        r.destroy()
    except Exception:
        try:
            input()
        except Exception:
            time.sleep(30)


BROWSER_CLOSED = {"v": False}


def browser_gone(e=None):
    return BROWSER_CLOSED["v"] or (e is not None and "has been closed" in str(e))


def now():
    return datetime.datetime.now().strftime("%H:%M:%S")


def beep(times=3):
    return      # 2026-12-01: 소리 알림은 전부 끔 (텔레그램 알림은 그대로)
    if not BEEP_ON:
        return
    try:
        import winsound
        for _ in range(times):
            winsound.Beep(1200, 350)
            time.sleep(0.1)
    except Exception:
        for _ in range(times):
            sys.stdout.write("\a")
            sys.stdout.flush()
            time.sleep(0.3)


def note(text):
    """안내성 알림: 텔레그램으로 보내지 않고 실행기록에만 남긴다.
    텔레그램은 빈자리 발견(+그 자리 결제용 QR·결제 직전 안내)과 예매·새 회차 오픈 때만 (사용자 요청, 2026-12-01).
    놓쳤어요·예매 시도 실패도 텔레그램으로 보냄 (사용자 요청, 2026-12-09).
    원하는 연석이 나왔는데 빈 모습을 보기 전에 남이 잡아 결제 중인 것도 텔레그램으로 보냄 (사용자 요청, 2026-12-23)."""
    print(f"\n[{now()}] (텔레그램 대신 기록) {text}")
    return False


def telegram(text):
    """텔레그램·디스코드로 메시지를 보냅니다 (뒤에서). 실패하면 몇 번 다시 보내고, 그래도 안 되면 기록만 남겨요."""
    import tg_send
    if not tg_send.any_on():
        return False
    text = f"[CGV] {text}"          # 어느 감시에서 온 알림인지 맨 앞에 표시

    def run():      # 다시 보내는 동안 감시·예매가 멈추지 않게 뒤에서 보낸다
        ok, err = tg_send.notify(text)
        print(f"\n[{now()}] " + ((f"알림을 보냈어요. ({err})" if err else "알림을 보냈어요.") if ok
                                  else f"알림 전송 실패: {err}"))
    import threading
    threading.Thread(target=run, daemon=True).start()
    return True


def telegram_photo(png_bytes, caption=""):
    """텔레그램·디스코드로 사진을 보냅니다 (QR코드). 실패해도 프로그램은 멈추지 않아요."""
    import tg_send
    if not tg_send.any_on():
        return False
    caption = f"[CGV] {caption}".strip()
    ok, err = tg_send.notify(caption, png=png_bytes, timeout=20,
                             tries=2)      # QR은 결제 중에 기다리고 있으므로 한 번만 다시 보낸다
    print(f"\n[{now()}] " + ((f"알림 사진을 보냈어요. ({err})" if err else "알림 사진을 보냈어요.") if ok
                              else f"알림 사진 전송 실패: {err}"))
    return ok


def seat_name(s):
    return f"{s['row']}{s['no']}"


def seat_sort(name):
    """'H12' 같은 좌석 이름을 열·번호 순으로 정렬하는 키."""
    i = len(name.rstrip("0123456789"))
    return (name[:i], int(name[i:] or 0))


def in_zone(name):
    """좌석 이름이 원하는 구역(ROW_PRIORITY 열의 중앙 블럭)에 드는지. 확인용 기록에만 써요."""
    i = len(name.rstrip("0123456789"))
    row, no = name[:i], int(name[i:] or 0)
    blk = CENTER_INFO.get(row) if row in ROW_PRIORITY else None
    return bool(blk) and blk[0] <= no <= blk[1]


def tier_name(i):
    """시간대가 여럿일 때만 '1순위 '처럼 붙인다 (2027-01-01부터 화면에서는 시간대를 하나만 적는다)."""
    return f"{i + 1}순위 " if len(TIME_TIERS) > 1 else ""


def time_tier(hhmm):
    """회차 시작 시각의 순위 (0 = 13~15시, 1 = 15시 이후). 예매 대상이 아니면 None."""
    for i, (lo, hi) in enumerate(TIME_TIERS):
        if lo <= hhmm[:4] <= hi:
            return i
    return None


def in_rest(t=None):
    """지금(또는 t, datetime)이 쉬는 시간이면 True. 23:00~01:00처럼 자정을 넘는 구간도 됨."""
    if not REST_HOURS:
        return False
    hm = (t or datetime.datetime.now()).strftime("%H%M")
    lo, hi = REST_HOURS
    return lo <= hm < hi if lo < hi else (hm >= lo or hm < hi)


def rest_left(t=None):
    """쉬는 시간이 끝날 때까지 남은 초 (쉬는 시간이 아니면 0)."""
    t = t or datetime.datetime.now()
    if not in_rest(t):
        return 0.0
    hi = REST_HOURS[1]
    end = t.replace(hour=int(hi[:2]) % 24, minute=int(hi[2:]), second=0, microsecond=0)
    if end <= t:
        end += datetime.timedelta(days=1)
    return (end - t).total_seconds()


def night_skipped(hhmm):
    """새벽 회차 빼기 구간에 시작하는 회차면 True. '2530'(=다음날 01:30) 같은 표기도 처리, 23:00~06:00처럼 자정을 넘는 구간도 됨."""
    if not NIGHT_SKIP:
        return False
    h = int(hhmm[:2])
    t = f"{h - 24:02d}{hhmm[2:4]}" if h >= 24 else hhmm[:4]
    lo, hi = NIGHT_SKIP
    return lo <= t < hi if lo < hi else (t >= lo or t < hi)


NO_CANCEL_MIN = 30   # 시작 30분 전부터는 예매 취소가 안 돼서 예매하지 않는다 (2026-12-08 사용자 요청)
# 12/27 깅이 "체크박스를 만들어줘 상영 몇분전까지 잡기": CGV 탭 [기타]에서 켜면 그 분, 끄면 이 기본값 (use_job)
NO_CANCEL_MIN_DEFAULT = NO_CANCEL_MIN


def too_soon(d, hhmm):
    """d(YYYYMMDD) hhmm 회차가 지금부터 NO_CANCEL_MIN분 안에 시작하면 True. (24시 넘는 '2510' 같은 시각도 처리)"""
    try:
        start = (datetime.datetime.strptime(d, "%Y%m%d")
                 + datetime.timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[2:4])))
    except (ValueError, TypeError):
        return False
    return start - datetime.datetime.now() < datetime.timedelta(minutes=NO_CANCEL_MIN)


def mins_to_start(d, hhmm):
    """d(YYYYMMDD) hhmm 회차 시작까지 남은 분. 시각을 못 읽으면 None."""
    try:
        start = (datetime.datetime.strptime(d, "%Y%m%d")
                 + datetime.timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[2:4])))
    except (ValueError, TypeError):
        return None
    return (start - datetime.datetime.now()).total_seconds() / 60


def date_over(d, slots):
    """그 날짜에서 본 예매 대상 회차(시작 시각 slots)가 전부 끝났으면(시작 NO_CANCEL_MIN분 전부터는 예매 안 함) True. 본 회차가 없으면 날짜가 지났는지만 본다."""
    if too_soon(d, "2959"):          # 날짜 자체가 지났으면 (다음 날 새벽 5시 반 뒤) 본 회차가 없어도 끝
        return True
    return bool(slots) and all(too_soon(d, h) for h in slots)


def is_wheel(s):
    return bool(s.get("wheel"))


CENTER_INFO = {}     # 행 -> (중앙 블럭 첫 번호, 끝 번호)  (처음 좌석 데이터를 받을 때 계산)
CENTER_WARNED = set()


def center_block_of_row(row_seats):
    """한 행의 전체 좌석(팔린 자리 포함)에서 통로로 나뉜 블럭들을 만들고,
    정중앙 좌석(CENTER_SEATS 가운데 번호)이 들어 있는 블럭의 (첫 번호, 끝 번호)를 돌려줍니다."""
    if CENTER_BLOCK:
        return CENTER_BLOCK
    mid = CENTER_SEATS[len(CENTER_SEATS) // 2]
    seats = sorted(row_seats, key=lambda s: s["no"])
    blocks, cur = [], []
    for s in seats:
        if cur:
            prev = cur[-1]
            if prev.get("rp") == "Y" or s.get("lp") == "Y" or s["no"] != prev["no"] + 1:
                blocks.append(cur)
                cur = []
        cur.append(s)
    if cur:
        blocks.append(cur)
    if not blocks:
        return None
    if len(blocks) == 1:
        # 통로 정보가 없어 행 전체가 한 블럭으로 보이면 위험하니 정중앙 좌석만 허용
        return (min(CENTER_SEATS), max(CENTER_SEATS))
    row_mid = (seats[0]["no"] + seats[-1]["no"]) / 2      # 행 전체의 가운데에 가장 가까운 블럭 = 중앙 블럭
    b = min(blocks, key=lambda b: abs((b[0]["no"] + b[-1]["no"]) / 2 - row_mid))
    return (b[0]["no"], b[-1]["no"])


def update_center_info(seats):
    """좌석 데이터로 행별 중앙 블럭을 계산합니다. 처음 계산될 때 화면과 텔레그램으로 알려줘요."""
    by_row = {}
    for s in seats:
        by_row.setdefault(s["row"], []).append(s)
    changed = []
    for row in ROW_PRIORITY:
        if row not in by_row:
            continue
        blk = center_block_of_row(by_row[row])
        if CENTER_INFO.get(row) != blk:
            CENTER_INFO[row] = blk
            changed.append(f"{row}열 {blk[0]}~{blk[1]}번" if blk else f"{row}열 없음")
    if changed and "shown" not in CENTER_WARNED:
        CENTER_WARNED.add("shown")
        msg = ("허용 좌석 범위(직접 지정): " if CENTER_BLOCK else "중앙 블럭(자동 계산): ") + ", ".join(changed)
        print(f"\n[{now()}] {msg}")
        # 텔레그램으로는 보내지 않고 실행기록에만 남긴다 (위 print). 사용자 선택, 2026-12-01.


def seat_score(group):
    """2연석 하나의 점수 (작을수록 좋음)."""
    row = group[0]["row"]
    row_rank = ROW_PRIORITY.index(row)
    nos = {s["no"] for s in group}
    center_rank = 0 if (nos <= set(CENTER_SEATS) or set(CENTER_SEATS) <= nos) else 1
    mid = sum(CENTER_SEATS) / len(CENTER_SEATS)
    dist = abs(sum(s["no"] for s in group) / len(group) - mid)
    if CENTER_FIRST:
        return (center_rank, row_rank, dist)
    return (row_rank, center_rank, dist)


def pick_seats(seats, n=SEATS_N, prime_only=False):
    """판매 가능한 좌석 중 조건에 맞는 n연석 중 가장 좋은 것을 고릅니다. 없으면 None.
    조건: ROW_PRIORITY 열 / 중앙 블럭 안 / 나란히 붙은 n석 / 장애인석 제외. (떨어진 자리는 절대 안 고름)
    seats 는 판매 가능한 좌석만 넘겨도 돼요 (중앙 블럭은 처음 받은 전체 좌석 데이터로 계산해 둔 것 사용)."""
    if seats and not CENTER_INFO:
        update_center_info(seats)
    ok = [s for s in seats
          if s["stus"] == "00" and s["sale"] == "Y" and not is_wheel(s) and s["loc"] not in EXCLUDE_LOCS]
    groups = seat_groups(ok, n)
    return (min(groups, key=seat_score) if groups else None), ok


def seat_groups(ok, n):
    """ok(빈 좌석들) 안에서 조건에 맞는 n연석을 모두 모읍니다."""
    by_row = {}
    for s in ok:
        if s["row"] not in ROW_PRIORITY or not CENTER_INFO.get(s["row"]):
            continue
        if PRIME_ONLY and s.get("plain"):
            continue
        lo, hi = CENTER_INFO[s["row"]]
        if lo <= s["no"] <= hi:
            by_row.setdefault(s["row"], {})[s["no"]] = s
    groups = []
    for row, seats_in_row in by_row.items():
        for start in seats_in_row:
            nums = list(range(start, start + n))
            if not all(x in seats_in_row for x in nums):
                continue
            g = [seats_in_row[x] for x in nums]
            if any(g[i].get("rp") == "Y" or g[i + 1].get("lp") == "Y" for i in range(n - 1)):
                continue
            groups.append(g)
    return groups


def hold_groups(seats, n):
    """이 관에서 원하는 n연석 전부를 좋은 순서로 (좌석이 다 비었다고 보고). 좌석표를 받자마자 크롬 안에서 고를 때 쓴다.
    pick_seats와 같은 규칙·같은 순서라 고르는 자리가 같다."""
    ok = [s for s in seats if not is_wheel(s) and s["loc"] not in EXCLUDE_LOCS]
    return [tuple(s["loc"] for s in g) for g in sorted(seat_groups(ok, n), key=seat_score)]


# ----------------------------- 로그인 -----------------------------
def safe_goto(page, url, timeout=30000):
    """사이트가 다른 주소로 바로 보내버려도(리다이렉트) 오류로 죽지 않게 이동합니다."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    except Exception as e:
        if "interrupted by another navigation" not in str(e):
            raise
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout)
    except Exception:
        pass


class LoggedOut(Exception):
    pass


class DateNotOpen(Exception):
    """날짜 버튼이 아직 없거나 눌러지지 않음 (상영표 미오픈)"""
    pass


class SeatTaken(Exception):
    """다른 사람이 먼저 잡은 자리 (CGV '이미 다른 고객이 예매 중' 안내)"""
    pass


class SeatGone(SeatTaken):
    """잡기 요청에 CGV가 '이미 다른 고객이 예매 중'이라고 답함. 감시 화면을 아직 떠나지 않았으니 화면을 새로 열 필요도 없다."""
    pass


class ServerSlow(Exception):
    """CGV 서버가 답을 못 주거나(HTTP 5xx) 너무 늦음. '직접 묻기'가 안 되는 게 아니라서 방식은 바꾸지 않는다
    (2026-12-22 12:00·16:00 정각에 실제로 1분쯤 느려짐, 504 한 번)"""
    pass


class Blocked(Exception):
    """CGV가 '비정상적으로 접속해 이용이 제한됐어요' 화면으로 막음 (2026-12-17 처음 겪음)"""
    pass


BLOCK_WORDS = ("비정상적으로 CGV에 접속", "이용이 제한되었")


def is_block_text(text):
    return any(w in (text or "") for w in BLOCK_WORDS)


def page_blocked(page):
    """지금 화면이 CGV 이용 제한(차단) 화면인지 봅니다."""
    try:
        return is_block_text(page.evaluate("() => document.body ? document.body.innerText : ''"))
    except Exception:
        return False


def has_login_cookie(page):
    """CGV 로그인 쿠키(accessToken)가 있는지 바로 확인합니다."""
    try:
        return any(c.get("name") == "accessToken" and c.get("value")
                   for c in page.context.cookies("https://cgv.co.kr"))
    except Exception:
        return True          # 확인이 안 되면 화면으로 확인


LOGIN_STATE_JS = """
() => {
  const vis = e => !!(e && (e.offsetParent || e.getClientRects().length));
  const cap = document.getElementById('loginInput3');
  const msgs = [...document.querySelectorAll('[role="dialog"], [class*="modal"], [class*="alert"], [class*="error"], [class*="Error"]')]
    .filter(vis).map(e => e.innerText.replace(/\\s+/g, ' ').trim()).filter(t => t && t.length < 200);
  return {onLogin: /\\/mem\\/login/.test(location.pathname), captcha: vis(cap), captchaFilled: !!(cap && cap.value),
          msgs: [...new Set(msgs)].slice(0, 3)};
}
"""


def auto_login(page, wait_min=15):
    """로그인 화면에 아이디·비밀번호를 자동으로 채웁니다.
    보안문자(자동입력 방지문자)가 있으면 사람이 크롬 창에서 직접 입력하고 [로그인]을 눌러야 해요.
    로그인이 끝나면(로그인 쿠키 + 로그인 화면을 벗어남) 자동으로 감지해서 True."""
    safe_goto(page, BASE + "/mem/login")
    try:
        page.wait_for_selector("#loginInput1", timeout=15000)
    except Exception:
        return has_login_cookie(page)
    page.fill("#loginInput1", LOGIN["id"])
    page.fill("#loginInput2", LOGIN["pw"])
    st = page.evaluate(LOGIN_STATE_JS)
    if st["captcha"]:
        page.focus("#loginInput3")
        try:
            page.bring_to_front()
        except Exception:
            pass
        beep(2)
        print(f"\n[{now()}] 🔐 아이디·비밀번호를 채웠어요. 크롬 창에서 보안문자(자동입력 방지문자)만 입력하고 "
              f"[로그인]을 누르세요. (로그인되면 자동으로 감시를 시작해요)")
        note("🔐 CGV 로그인이 필요해요. 컴퓨터 크롬 창에서 보안문자만 입력하고 [로그인]을 눌러주세요.")
    else:
        page.locator("button[type=submit]", has_text="로그인").first.click(timeout=5000)
    end = time.time() + wait_min * 60
    last_msgs = None
    while time.time() < end:
        page.wait_for_timeout(1000)
        try:
            st = page.evaluate(LOGIN_STATE_JS)
        except Exception:
            continue                       # 페이지가 넘어가는 중
        if not st["onLogin"] and has_login_cookie(page):
            print(f"[{now()}] ✅ 로그인 완료")
            return True
        if st["msgs"] and st["msgs"] != last_msgs:
            last_msgs = st["msgs"]
            print(f"\n[{now()}] 로그인 화면 안내: {' / '.join(st['msgs'])}")
        try:
            if st["onLogin"] and not page.input_value("#loginInput1", timeout=1000):
                page.fill("#loginInput1", LOGIN["id"])
            if st["onLogin"] and not page.input_value("#loginInput2", timeout=1000):
                page.fill("#loginInput2", LOGIN["pw"])   # 보안문자가 틀려서 칸이 비워졌으면 다시 채움
        except Exception:
            pass
    return False


# 2026-12-24 06:10:23 24일 16:15 I24·I25: 발견 0.03초 만에 잡기 요청을 보냈는데 CGV가 "정상적인 비회원 로그인 정보가
# 아닙니다"(-401)로 거절해서 놓쳤다. 로그인 쿠키는 남아 있어서 프로그램은 로그인된 줄 알았다(쿠키가 있는지만 봤음).
# → 회원번호를 안 보내도 로그인만으로 내 정보를 주는 주소에 물어서 진짜로 통하는지 확인한다.
# 07:39 새로 로그인해 보니 로그인 표(accessToken)가 30분짜리였다. CGV 화면은 요청이 401/-1001로 거절되면 새 표를 받아
# 한 번 더 보내는데(화면 프로그램 2036-….js), 우리가 바로 보내는 요청은 그러지 않아 30분 뒤부터는 늘 거절됐다.
# → 표가 끝나자마자 CGV 화면의 요청 함수로 물어서, 화면과 같은 방식으로 새 표를 받아 둔다.
SITE_REQ_JS = """
  // CGV 화면이 쓰는 요청 함수 (화면이 스스로 로그인을 이어 가는 일이 있으면 이 함수 안에서 한다)
  const siteMod = (...words) => {
    try {
      if (!window.__pdReq) {
        const k = Object.keys(window).find(x => x.startsWith('webpackChunk'));
        if (!k) return null;
        window[k].push([['pd' + Date.now()], {}, r => { window.__pdReq = r; }]);
      }
      const req = window.__pdReq, memo = window.__pdIds || (window.__pdIds = {}), key = words.join('|');
      if (memo[key] === undefined) memo[key] = Object.keys(req.m).find(i => {     // 처음 한 번만 찾는다
        const t = Function.prototype.toString.call(req.m[i]);
        return words.every(w => t.includes(w));
      });
      return memo[key] === undefined ? null : req(memo[key]);
    } catch (e) { return null; }
  };
  const siteFetch = () => {
    const m = siteMod('bffPrefix', '/api/v1/content', '/cnm/atkt');
    return m ? Object.values(m).find(f => typeof f === 'function') || null : null;
  };
"""

# 내 정보는 화면 밖으로 꺼내지 않는다 (통하는지, 언제까지인지만)
LOGIN_CHECK_JS = """
async () => {""" + SITE_REQ_JS + """
  const path = '/bznsCom/user/searchUserInfo?coCd=A420';
  const read = async (p) => {
    try {
      const r = await p, t = await r.text();
      let j = null;
      try { j = JSON.parse(t); } catch (e) {}
      const d = j && j.data;
      return {status: r.status, code: j ? j.statusCode : null, msg: String((j && j.statusMessage) || '').slice(0, 80),
              ok: r.status === 200 && !!j && j.statusCode === 0 && !!d && typeof d === 'object' && Object.keys(d).length > 0};
    } catch (e) { return {status: (e && e.status) || 0, code: null, msg: String(e).slice(0, 80), ok: false}; }
  };
  const opt = () => ({cache: 'no-store', credentials: 'include', signal: AbortSignal.timeout(8000)});
  const out = {raw: await read(fetch('/api/v1/common' + path, opt())), site: null, exp: null, iat: null};
  const f = siteFetch();
  out.fn = !!f;
  if (!out.raw.ok) {
    if (f) {
      out.site = await read(f('https://api.cgv.co.kr/com' + path, {cache: 'no-store'}));
      out.raw = await read(fetch('/api/v1/common' + path, opt()));
    }
  }
  try {
    const m = siteMod('Token decode error');
    for (const f of Object.values(m || {})) {
      const v = typeof f === 'function' ? await f() : null;
      if (v && v.exp) { out.exp = v.exp; out.iat = v.iat || null; break; }
    }
  } catch (e) {}
  return out;
}
"""

LOGIN_OK_ONCE = [False]      # 이번 실행에서 로그인 확인이 한 번이라도 '통함'으로 나왔는지 (그 뒤에만 '안 통함'을 믿는다)
LOGIN_BAD = [False]          # 잡기 요청이 로그인 때문에 거절됨
LOGIN_SAID = [None]
LOGIN_EXP = [0.0]            # 로그인 표가 끝나는 때 (모르면 0)
LOGIN_AT = [0.0]             # 로그인 확인을 마지막으로 한 때


def login_check(page):
    """CGV가 지금 로그인을 받아 주는지: True 통함 / False 안 통함 / None 모름 (서버가 느리거나 답 모양이 다름)."""
    LOGIN_AT[0] = time.time()
    try:
        r = page.evaluate(LOGIN_CHECK_JS)
    except Exception as e:
        if browser_gone(e):
            raise
        r = {"raw": {"status": 0, "code": None, "msg": str(e)[:80], "ok": False}}
    if not isinstance(r, dict):
        return None
    raw, site = r["raw"], r.get("site")
    try:
        LOGIN_EXP[0] = float(r.get("exp") or 0)
    except (TypeError, ValueError):
        LOGIN_EXP[0] = 0.0

    def hm(t):
        try:
            return f"{datetime.datetime.fromtimestamp(int(t)):%m/%d %H:%M}"
        except Exception:
            return "모름"
    if raw["ok"]:
        LOGIN_OK_ONCE[0], res = True, True
    elif raw["status"] in (0, 403, 404, 429) or raw["status"] >= 500 or not LOGIN_OK_ONCE[0]:
        res = None
    else:
        res = False
    said = (res, r.get("exp"), raw["status"], raw["code"], bool(site), r.get("fn"))
    if said != LOGIN_SAID[0]:              # 바뀐 때만 적는다
        LOGIN_SAID[0] = said
        print(f"\n[{now()}] (확인용) CGV 로그인 확인: {'통함' if res else '안 통함' if res is False else '모름'} "
              f"(상태 {raw['status']}, 코드 {raw['code']}" + (f", {hide_private(raw['msg'])}" if raw["msg"] and not raw["ok"] else "")
              + (f", CGV 화면 방식으로 물으면 상태 {site['status']}·코드 {site['code']}" if site else "")
              + (f", 로그인 표 {hm(r.get('iat'))}~{hm(r['exp'])}" if r.get("exp") else "")
              + ("" if r.get("fn") else ", CGV 화면 함수 못 찾음") + ")")
    return res


# 12/24 깅이 "껐다 켜려면 내가 직접 로그인을 해야 되잖아": 크롬 창을 닫으면 크롬이 '창을 닫을 때까지만 쓰는 쿠키'(CGV 로그인)를
# 지운다. 풍뎅이의 [멈추기]로 끄면 크롬이 강제로 꺼져서 남는다(기록에서 54번 중 53번이 로그인 없이 바로 시작).
# → 로그인 쿠키를 비밀번호와 같은 방식으로 암호화해서 이 PC에만 적어 두고, 켤 때 빠진 게 있으면 되살린다. CGV에 보내는 요청은 없다.
LOGIN_FILE = "cgv_login.dat"
LOGIN_KEEP_DAYS = 7
KEEP_LOGIN = {"id": "", "next": 0.0, "last": None}      # id가 비어 있으면 적어 두지 않음 ('이 PC에 저장'이 꺼진 경우)


def login_cookies(ctx):
    """크롬에 있는 CGV 로그인 쿠키 (창을 닫으면 지워지는 것 + 로그인 표). Cloudflare 쿠키는 건드리지 않는다."""
    out = []
    for c in ctx.cookies():
        host, name = c["domain"].lstrip("."), c["name"]
        if ((host == "cgv.co.kr" or host.endswith(".cgv.co.kr"))
                and (c["expires"] == -1 or name in ("accessToken", "refresh_token", "autoLogin", "autoLoginYmd"))
                and not name.lower().startswith(("cf_", "_cf", "__cf"))):
            out.append({k: c[k] for k in ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite") if k in c})
    return sorted(out, key=lambda c: (c["domain"], c["path"], c["name"]))


def forget_login():
    """적어 둔 로그인을 지웁니다."""
    KEEP_LOGIN["last"] = None
    try:
        os.remove(LOGIN_FILE)
    except OSError:
        pass


def keep_login(ctx, gap=2):
    """지금 로그인을 적어 둡니다. gap초에 한 번만 보고, 바뀌었을 때만 씁니다."""
    if not KEEP_LOGIN["id"] or time.time() < KEEP_LOGIN["next"]:
        return
    KEEP_LOGIN["next"] = time.time() + gap
    try:
        cs = login_cookies(ctx)
        if cs == KEEP_LOGIN["last"] or not any(c["name"] == "accessToken" and c["value"] for c in cs):
            return
        from cgv_gui import encrypt_pw
        box = encrypt_pw(json.dumps({"id": KEEP_LOGIN["id"], "t": time.time(), "cookies": cs}))
        with open(LOGIN_FILE + ".tmp", "w", encoding="ascii") as f:
            f.write(box)
        os.replace(LOGIN_FILE + ".tmp", LOGIN_FILE)      # 쓰다가 꺼져도 앞의 것이 남게
        KEEP_LOGIN["last"] = cs
    except Exception as e:
        if browser_gone(e):
            return
        KEEP_LOGIN["next"] = time.time() + 600
        print(f"\n[{now()}] (확인용) 로그인 적어 두기 실패: {e.__class__.__name__}")


def revive_login(ctx, login_id=None):
    """켤 때 크롬에 빠진 로그인 쿠키가 있으면 적어 둔 것을 되살립니다. CGV 화면을 열기 전에 불러야 합니다
    (로그인 쿠키가 반만 있으면 CGV 화면이 나머지까지 지우는 것으로 보인다). 되살린 로그인이 통하는지는 ensure_login이 CGV에 확인한다."""
    try:
        with open(LOGIN_FILE, encoding="ascii") as f:
            enc = f.read()
        from cgv_gui import decrypt_pw
        box = json.loads(decrypt_pw(enc) or "{}")
        if (not box.get("cookies") or (login_id is not None and box["id"] != login_id)
                or time.time() - box["t"] > LOGIN_KEEP_DAYS * 86400):
            return ""
        key = lambda c: (c["domain"], c["path"], c["name"])      # noqa: E731
        have = {key(c) for c in login_cookies(ctx)}
        lost = [c for c in box["cookies"] if key(c) not in have]
        if lost:
            ctx.add_cookies(box["cookies"])
            print(f"[{now()}] 🔑 지난번 로그인을 되살렸어요 ({datetime.datetime.fromtimestamp(box['t']):%m/%d %H:%M}에 적어 둔 것). CGV가 받아 주는지 확인해요.")
        return box["id"]
    except FileNotFoundError:
        return ""
    except Exception as e:
        print(f"[{now()}] (확인용) 지난번 로그인 되살리기 실패: {e.__class__.__name__}")
        return ""


def drop_login(page):
    """안 통하는 로그인 쿠키를 지워서 로그인 화면이 새로 뜨게 합니다."""
    forget_login()
    try:
        page.context.clear_cookies(name="accessToken")
    except Exception:          # 옛 Playwright엔 name이 없음 → CGV 화면이 로그아웃할 때와 같은 방식으로
        try:
            page.evaluate("() => { document.cookie = 'accessToken=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/;'; }")
        except Exception as e:
            print(f"[{now()}] (확인용) 옛 로그인 지우기 실패: {str(e)[:100]}")


class ReLogin:
    """감시를 멈추지 않고 새 탭에서 다시 로그인하게 합니다. 상영표·좌석은 로그인 없이도 보이므로 그동안에도 자리 발견 알림은 간다.
    아이디·비밀번호는 채워 두고, 보안문자는 사람이 넣는다."""

    def __init__(self, page):
        self.page, self.tab, self.next, self.on, self.tries = page, None, 0.0, False, 0

    def begin(self, why):
        if self.on:
            return
        self.on, self.next, self.tries = True, 0.0, 0
        print(f"\n[{now()}] 🔐 CGV 로그인이 안 통해요 ({why}). 새 탭에 로그인 화면을 띄울게요. 감시는 계속해요.")
        telegram("🔐 CGV 로그인이 안 통해서 지금은 자리가 나와도 못 잡아요.\n"
                 "컴퓨터의 CGV 크롬 창에 로그인 화면을 띄워 뒀으니 보안문자만 넣고 [로그인]을 눌러 주세요.\n"
                 "그때까지 감시는 계속하고, 자리가 나오면 여기로 알려드려요 (그땐 휴대폰 CGV 앱에서 직접 잡아 주세요).")
        drop_login(self.page)

    def _open(self):
        self.tries += 1
        self.tab = self.page.context.new_page()
        safe_goto(self.tab, BASE + "/mem/login", timeout=15000)
        self.tab.wait_for_selector("#loginInput1", timeout=8000)
        self._fill()
        st = self.tab.evaluate(LOGIN_STATE_JS)
        if st["captcha"]:
            self.tab.focus("#loginInput3")
        elif LOGIN["id"] and LOGIN["pw"]:
            self.tab.locator("button[type=submit]", has_text="로그인").first.click(timeout=3000)
        self.tab.bring_to_front()
        print(f"[{now()}] 🔐 새 탭에 로그인 화면을 띄웠어요. 보안문자만 넣고 [로그인]을 눌러 주세요.")

    def _fill(self):
        for box, v in (("#loginInput1", LOGIN["id"]), ("#loginInput2", LOGIN["pw"])):
            if v and not self.tab.input_value(box, timeout=500):
                self.tab.fill(box, v, timeout=500)

    def close(self):
        self.on = False
        try:
            if self.tab and not self.tab.is_closed():
                self.tab.close()
        except Exception:
            pass
        self.tab = None

    def tick(self):
        """감시 한 바퀴마다 부릅니다. 로그인이 끝났으면 True."""
        if not self.on or time.time() < self.next:
            return False
        self.next = time.time() + 2
        try:
            if self.tab is None or self.tab.is_closed():
                if has_login_cookie(self.page):      # 원래 창에서 로그인했을 때
                    self.close()
                    return True
                self._open()
                return False
            st = self.tab.evaluate(LOGIN_STATE_JS)
            if st["onLogin"]:
                self._fill()                   # 보안문자가 틀려 칸이 비워졌으면 다시 채움
                return False
            if not has_login_cookie(self.page):
                return False
        except Exception as e:
            if browser_gone(e) and not self.page_alive():
                raise
            self.next = time.time() + min(300, 10 * max(1, self.tries))
            print(f"\n[{now()}] (다시 로그인) 로그인 화면 확인 실패, 조금 뒤 다시 해요: {str(e)[:100]}")
            return False
        self.close()
        return True

    def page_alive(self):
        try:
            return not self.page.is_closed()
        except Exception:
            return False


def ensure_login(page):
    """로그인돼 있으면 바로 극장별 예매 화면으로, 아니면 바로 로그인 화면을 띄웁니다. 저장된 로그인이 정말 통하는지도 봅니다."""
    old = has_login_cookie(page)
    ensure_login_screen(page)
    LOGIN_BAD[0] = False
    ok = login_check(page)
    if ok is not True and old and LOGIN["id"] and LOGIN["pw"]:      # 저장돼 있던 로그인이 안 통함 → 새로 로그인
        print(f"[{now()}] 저장된 로그인을 CGV가 받아 주는지 확인되지 않아서 새로 로그인할게요.")
        drop_login(page)
        ensure_login_screen(page)
        ok = login_check(page)
    if ok is not True:
        print(f"[{now()}] ⚠ 로그인이 통하는지 CGV에서 확인하지 못했어요. 자리를 잡을 때 거절되면 바로 알려드릴게요.")


def ensure_login_screen(page):
    """로그인돼 있으면 바로 극장별 예매 화면으로, 아니면 바로 로그인 화면을 띄웁니다."""
    if has_login_cookie(page) and open_cinema_page(page):
        print(f"[{now()}] 로그인 상태 확인됨")
        return
    if LOGIN["id"] and LOGIN["pw"]:
        while True:
            if auto_login(page) and open_cinema_page(page):
                print(f"[{now()}] 로그인 상태 확인됨")
                return
            print(f"[{now()}] 로그인이 확인되지 않았어요. 다시 시도해요.")
    safe_goto(page, BASE + "/mem/login")
    while True:
        popup("크롬 창에서 CGV에 로그인하세요.\n로그인이 끝나면 다른 곳은 누르지 말고 [확인]을 눌러주세요.")
        if open_cinema_page(page):
            print(f"[{now()}] 로그인 상태 확인됨")
            return
        print(f"[{now()}] 아직 로그인이 확인되지 않았어요. 다시 로그인해 주세요.")
        safe_goto(page, BASE + "/mem/login")


# ------------------------- 극장별 예매 화면 -------------------------
# 12/21 깅이 '그 초에 4날짜 동시에': 여러 날짜 상영표를 한꺼번에 받는다 (하나가 안 돼도 나머지는 받음)
API_BURST_JS = """
async (urls) => Promise.all(urls.map(async (u) => {
  try {
    const r = await fetch(u, {credentials: 'include', signal: AbortSignal.timeout(8000)});
    const h = {};
    for (const k of ['cf-cache-status', 'age', 'cache-control', 'x-cache', 'x-nextjs-cache', 'etag', 'last-modified']) {
      const v = r.headers.get(k);
      if (v) h[k] = v;
    }
    return {status: r.status, text: await r.text(), headers: h};
  } catch (e) {
    return {status: 0, text: String(e), headers: {}};
  }
}))
"""

API_STATUS_JS = """
async (url) => {
  try {
    const r = await fetch(url, {credentials: 'include', signal: AbortSignal.timeout(8000)});
    const h = {};
    for (const k of ['cf-cache-status', 'age', 'cache-control', 'x-cache', 'x-nextjs-cache', 'etag', 'last-modified', 'date']) {
      const v = r.headers.get(k);
      if (v) h[k] = v;
    }
    return {status: r.status, text: await r.text(), headers: h};
  } catch (e) {
    return {status: 0, text: String(e), headers: {}};     // 8초 넘게 답이 없거나 인터넷이 끊김
  }
}
"""


# 12/24: API_STATUS_JS와 같은 요청 하나 + 남은 수가 바뀐 회차가 있으면 그 좌석표를 그 자리에서 먼저 청해 둔다 (PRE_SEAT).
# 먼저 청한 것은 window.__pdSeatPre에 두고, 바로 뒤에 파이썬이 부르는 SEAT_JS가 같은 회차면 이어 받는다.
# 어느 회차를 볼지는 파이썬과 같은 규칙(show_order: 늘어난 회차 먼저, 그다음 시작 시각 순으로 처음 바뀐 회차).
# 답 모양이 조금이라도 다르면 아무것도 먼저 보내지 않는다 (그러면 예전과 똑같이 움직임).
API_PRE_JS = """
async ({url, pre}) => {
  try {
    const old = window.__pdSeatPre;       // 먼저 청해 놓고 쓰지 않은 좌석표가 남아 있으면 치우고 알려 준다
    window.__pdSeatPre = null;
    const r = await fetch(url, {credentials: 'include', signal: AbortSignal.timeout(8000)});
    const h = {};
    for (const k of ['cf-cache-status', 'age', 'cache-control', 'x-cache', 'x-nextjs-cache', 'etag', 'last-modified', 'date']) {
      const v = r.headers.get(k);
      if (v) h[k] = v;
    }
    const text = await r.text();
    let early = null;
    try {
      if (pre && r.status === 200) {
        const j = JSON.parse(text);
        const list = pre.small ? j.data.atktScnSseqList : j.data;
        const num = v => /^\\d+$/.test(String(v)) ? Number(v) : NaN;
        const row = seq => list.find(x => (!x.siteNo || x.siteNo === pre.site) && x.scnYmd === pre.d && x.scnsNo === pre.scns && String(x.scnSseq) === seq);
        const fr = pre.rows.map(w => {
          const x = row(w.seq);
          if (!x) return NaN;
          if (pre.small) return Math.max(0, num(x.movbktCnt) - w.off);
          return x.frSeatCnt ? num(x.frSeatCnt) : 0;
        });
        const whole = !pre.small || pre.need.every(q => { const x = row(q); return !!x && !Number.isNaN(num(x.movbktCnt)); });
        if (whole && fr.length && fr.every(v => Number.isFinite(v))) {
          const ch = pre.rows.map((w, i) => ({w, fr: fr[i]})).filter(o => o.fr !== o.w.known);
          const o = ch.find(o => o.fr > o.w.known) || ch[0];
          if (o) {
            const k = pre.site + '_' + pre.d + '_' + pre.scns + '_' + o.w.seq;
            window.__pdSeatPre = {k, t: performance.now(),
              p: fetch(`/api/v1/booking/searchIfSeatData?coCd=A420&siteNo=${pre.site}&scnYmd=${pre.d}&scnsNo=${pre.scns}&scnSseq=${o.w.seq}`,
                       {credentials: 'include', signal: AbortSignal.timeout(8000)})
                 .then(async r => ({text: await r.text()}))
                 .catch(e => ({err: String(e)}))};
            early = k;
          }
        }
      }
    } catch (e) {}
    return {status: r.status, text, headers: h, early, unused: old ? old.k : null};
  } catch (e) {
    return {status: 0, text: String(e), headers: {}};     // 8초 넘게 답이 없거나 인터넷이 끊김
  }
}
"""


def is_sched_response(resp, site_no, d):
    u = resp.url
    return ("searchMovScnInfo" in u and f"siteNo={site_no}" in u
            and f"scnYmd={d}" in u and "scnsNo=" not in u)


def open_cinema_page(page):
    """극장별 예매 화면을 열고, 감시할 극장 탭이 다 있는지 확인한 뒤 첫 극장·날짜를 띄워 둡니다.
    로그인 상태면 True (화면이 보내는 상영표 요청에 회원번호가 붙는지로 판단)."""
    safe_goto(page, CINEMA_URL)
    page.wait_for_selector('button[class*="dayScroll_scrollItem"]', timeout=20000)
    CUR["site"] = CUR["date"] = None
    # 극장 탭(자주가는 CGV)은 로그인돼 있어야 떠요. 탭이 하나도 없으면 로그인이 필요한 상태예요.
    deadline = time.time() + 6            # 극장 탭은 조금 늦게 뜰 때가 있어요
    n_tabs = 0
    while time.time() < deadline:
        n_tabs = page.evaluate("() => document.querySelectorAll('button[class*=\"roundtab_tabTitle\"]').length")
        if n_tabs:
            break
        page.wait_for_timeout(300)
    if not n_tabs:
        return False
    for th in THEATERS:
        state = page.evaluate(THEATER_STATE_JS, th["name"])
        if state == "missing":
            popup(f"크롬 화면의 극장 탭에 '{th['name']}'이(가) 없어요.\n"
                  f"+ 버튼(자주가는 CGV)으로 이 극장을 추가한 다음 [확인]을 눌러주세요.")
    for th, d, _ in ROTATION:
        try:
            _, logged_in = refresh(page, th, d, check_login=False)
            return logged_in
        except DateNotOpen:
            continue
    # 감시할 날짜가 아직 하나도 안 열렸어요. 극장 탭이 떠 있으니 로그인 쿠키로 판단
    return has_login_cookie(page)


def resolve_site_nos(page):
    """site_no 가 비어 있는 극장은 탭을 눌러 화면이 보내는 상영표 요청에서 극장 번호를 알아냅니다."""
    for th in THEATERS:
        if th.get("site_no"):
            continue
        with page.expect_response(lambda r: "searchMovScnInfo" in r.url and "siteNo=" in r.url,
                                  timeout=10000) as info:
            if not page.evaluate(CLICK_THEATER_JS, th["name"]):
                raise RuntimeError(f"극장 탭 '{th['name']}'을 찾지 못했어요.")
        m = re.search(r"siteNo=(\d+)", info.value.url)
        if not m:
            raise RuntimeError(f"'{th['name']}' 극장 번호를 알아내지 못했어요.")
        th["site_no"] = m.group(1)
        print(f"[{now()}] {th['name']} 극장 번호 확인: {th['site_no']}")
    CUR["site"] = CUR["date"] = None


def refresh(page, th, d, timeout_ms=6000, check_login=True):
    """상영표를 새로 받아옵니다. 화면이 받은 응답 그대로 반환. 반환: (상영 목록, 로그인 여부)
    - 다른 극장으로 바꿀 때: 극장 탭만 누릅니다 (날짜는 그대로 24일 고정).
    - 처음 시작할 때(또는 날짜가 다를 때)만 날짜 버튼을 한 번 누릅니다."""
    site_no = th["site_no"]
    match = lambda r: is_sched_response(r, site_no, d)
    any_date = lambda r: ("searchMovScnInfo" in r.url and f"siteNo={site_no}" in r.url
                          and "scnsNo=" not in r.url)
    resp = None
    if CUR["site"] != site_no:
        # 극장 탭이 이미 선택돼 있으면 눌러도 상영표를 새로 받지 않아요 -> 짧게 기다리고 넘어감
        try:
            with page.expect_response(any_date, timeout=3000) as info:
                if not page.evaluate(CLICK_THEATER_JS, th["name"]):
                    raise RuntimeError(f"극장 탭 '{th['name']}'을 찾지 못했어요.")
            first = info.value
            m = re.search(r"scnYmd=(\d{8})", first.url)
            CUR["date"] = m.group(1) if m else "?"
            if CUR["date"] == d:
                resp = first
        except PwTimeout:
            CUR["date"] = "?"                  # 이미 선택된 탭이었어요. 지금 떠 있는 날짜는 모름
        CUR["site"] = site_no
    if resp is None:
        if CUR["date"] in (d, "?"):
            # 이미 선택된 날짜 버튼은 다시 눌러도 새로고침이 안 돼요 -> 다른 날짜를 먼저 한 번 누름
            try:
                with page.expect_response(any_date, timeout=3000):
                    if not page.evaluate(CLICK_OTHER_DATE_JS, d[6:]):
                        raise PwTimeout("다른 날짜 버튼 없음")
            except PwTimeout:
                pass
        with page.expect_response(match, timeout=timeout_ms) as info:
            if not page.evaluate(CLICK_DATE_JS, d[6:]):
                raise DateNotOpen(d)       # 아직 그 날짜 상영표가 안 열렸어요
        resp = info.value
        CUR["date"] = d
    logged_in = re.search(r"[?&]custNo=\d+", resp.url) is not None
    if check_login and not logged_in:
        raise LoggedOut()
    try:
        j = resp.json()
    except ValueError:
        # 2026-12-08 0.5초 간격에서 2시간 넘게 'Expecting value'만 남았다 → 사이트가 대신 무엇을 보냈는지 남긴다
        try:
            full = resp.text()
            body = re.sub(r"\s+", " ", full)[:160]
        except Exception as e:
            full, body = "", f"(본문 못 읽음: {e.__class__.__name__})"
        if resp.status == 403 and is_block_text(full):
            raise Blocked(f"HTTP 403 이용 제한 화면")
        raise RuntimeError(f"상영표 대신 다른 응답이 왔어요 (HTTP {resp.status}): {body!r}") from None
    return (j.get("data") or []), logged_in


def ensure_view(page, th, d):
    """예매하려는 극장·날짜가 화면에 떠 있게 합니다."""
    if CUR["site"] == th["site_no"] and CUR["date"] == d:
        return
    try:
        refresh(page, th, d)
    except DateNotOpen:
        # 12/18: 방금 열린 날짜는 직접 물어봐서 찾았기 때문에 화면에 날짜 버튼이 아직 없다 → 화면을 새로 열고 다시
        open_cinema_page(page)
        if not (CUR["site"] == th["site_no"] and CUR["date"] == d):
            refresh(page, th, d)


def quick_html(page, why):
    """예매 중 이상한 화면을 빨리(사진 없이 HTML만) 화면기록 폴더에 남깁니다. 실행기가 실행기록으로 올려요.
    같은 이유는 1분에 한 번. 실패해도 그냥 넘어가요."""
    import os
    t = time.time()
    if t - QUICK_HTML_AT.get(why, 0) < 60:
        return
    QUICK_HTML_AT[why] = t
    try:
        os.makedirs("화면기록", exist_ok=True)
        path = os.path.join("화면기록", f"CGV_{datetime.datetime.now():%Y%m%d_%H%M%S}_{why}.html")
        head = f"<!-- 이유: {why} | 주소: {page.url} | {datetime.datetime.now():%Y-%m-%d %H:%M:%S} -->\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(head + page.content()[:300_000])
    except Exception:
        pass


QUICK_HTML_AT = {}


def dump_debug(page, tag):
    """실패한 화면을 파일로 저장합니다 (원인 분석용)."""
    stamp = datetime.datetime.now().strftime("%H%M%S")
    try:
        page.screenshot(path=f"debug_{tag}_{stamp}.png", full_page=True)
    except Exception:
        pass
    try:
        with open(f"debug_{tag}_{stamp}.html", "w", encoding="utf-8") as f:
            f.write(page.content())
        print(f"\n[{now()}] 화면 저장: debug_{tag}_{stamp}.png / .html (이 파일들을 보내주세요)")
    except Exception:
        pass


CLICK_TEXT_BUTTON_JS = """
({text, exact}) => {
  // 화면에 보이는 버튼 중 글자가 맞는 것을 누릅니다 (가려져 있어도 JS로 눌러서 확실하게)
  const vis = b => !!(b.offsetParent) && !b.disabled;
  const btns = [...document.querySelectorAll('button')].filter(b => {
    const t = b.textContent.trim();
    return exact ? t === text : t.includes(text);
  });
  const b = btns.filter(vis).pop();
  if (!b) return {ok: false, total: btns.length};
  b.click();
  return {ok: true, text: b.textContent.trim()};
}
"""

SEAT_MAP_INFO_JS = """
() => {
  // 좌석 배치도에서 장애인석(Preferential) 좌석 번호 목록
  const pref = [...document.querySelectorAll('button[data-seatlocno]')]
    .filter(b => /Preferential/i.test(String(b.className)));
  return {
    count: [...document.querySelectorAll('button[data-seatlocno]')]
      .filter(x => !x.closest('[class*="miniMap"], [class*="mini-map"]')).length,
    // 배치도 아래 '일반 N' (좌석창이 인식한 인원 수)
    people: [...document.querySelectorAll('[class*="leftContent"] b')]
      .filter(x => x.offsetParent).map(x => +x.textContent.trim()).reduce((a, b) => a + b, 0),
    // 지금 실제로 누를 수 있는 좌석 (팔린 좌석, 한 칸 띄우기 금지로 막힌 좌석, 장애인석 제외)
    enabled: [...new Set([...document.querySelectorAll('button[data-seatlocno]')]
      .filter(x => !x.closest('[class*="miniMap"], [class*="mini-map"]'))
      .filter(x => !x.disabled && !/Preferential/i.test(String(x.className)))
      .map(x => x.getAttribute('data-seatlocno')))],
    pref: [...new Set(pref.map(b => b.getAttribute('data-seatlocno')))],
    prefNames: [...new Set(pref.map(b => b.textContent.trim()))],
  };
}
"""

CLICK_SEAT_JS = """
(loc) => {
  // 같은 좌석 버튼이 미니맵(작은 그림)과 실제 배치도에 두 번 있어요. 실제 배치도 쪽만 누릅니다.
  const all = [...document.querySelectorAll(`button[data-seatlocno="${loc}"]`)]
    .filter(x => !x.closest('[class*="miniMap"], [class*="mini-map"]'));
  const b = all.find(x => !x.disabled);
  if (!b) return {ok: false, why: all.length ? '이미 팔린 좌석' : '좌석 버튼 없음'};
  if (/Preferential|장애|휠체어|wheel|handi/i.test(String(b.className) + ' ' + (b.title || ''))) {
    return {ok: false, why: '장애인석', name: b.textContent.trim()};
  }
  b.click();
  return {ok: true, name: b.textContent.trim()};
}
"""

ACTIVE_SEATS_JS = """
() => {
  // 지금 선택돼 있는(초록/활성) 좌석들 - 실제 배치도 기준
  const seen = new Set(), out = [];
  for (const x of document.querySelectorAll('button[data-seatlocno]')) {
    if (x.closest('[class*="miniMap"], [class*="mini-map"]')) continue;
    if (!/active/i.test(String(x.className))) continue;
    const loc = x.getAttribute('data-seatlocno');
    if (seen.has(loc)) continue;
    seen.add(loc);
    out.push({loc, name: x.textContent.trim(), pref: /Preferential/i.test(String(x.className)),
              prime: /seatPrime/i.test(String(x.className))});
  }
  return out;
}
"""

AFTER_SELECT_DONE_JS = """
() => {
  // 선택완료를 누른 뒤 상태: 'taken'(이미 다른 고객이 예매 중), 'ok'(결제하기 버튼 활성), 'wait'
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const msg = [...document.querySelectorAll('body *')]
    .some(e => e.children.length === 0 && vis(e) && /이미 다른 고객이 예매|이미 선택된 좌석|이미 판매된 좌석|다른 좌석을 선택/.test(e.textContent));
  if (msg) return 'taken';
  const pay = [...document.querySelectorAll('button')]
    .some(b => /원\\s*결제하기/.test(b.textContent) && vis(b) && !b.disabled && !/^0원/.test(b.textContent.trim()));
  return pay ? 'ok' : 'wait';
}
"""

CLOSE_TAKEN_POPUP_JS = """
() => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const msgEl = [...document.querySelectorAll('body *')]
    .find(e => e.children.length === 0 && vis(e) && /이미 다른 고객이 예매|이미 선택된 좌석|이미 판매된 좌석|다른 좌석을 선택/.test(e.textContent));
  let box = msgEl;
  for (let i = 0; i < 6 && box; i++) {
    const b = [...box.querySelectorAll('button')].find(x => x.textContent.trim() === '확인' && vis(x));
    if (b) { b.click(); return true; }
    box = box.parentElement;
  }
  const any = [...document.querySelectorAll('button')].filter(x => x.textContent.trim() === '확인' && vis(x)).pop();
  if (any) { any.click(); return true; }
  return false;
}
"""

CLOSE_PEOPLE_POPUP_JS = """
() => {
  // 인원 없이 좌석을 눌렀을 때 뜨는 '인원을 선택' 같은 안내창만 닫습니다 (다른 [확인]은 안 누름). 닫았으면 그 글자.
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const msg = [...document.querySelectorAll('body *')]
    .find(e => e.children.length === 0 && vis(e) && /인원/.test(e.textContent) && /선택|입력|먼저/.test(e.textContent)
               && !e.closest('[class*="leftContent"]'));
  let box = msg;
  for (let i = 0; i < 6 && box; i++) {
    const b = [...box.querySelectorAll('button')].find(x => /^(확인|닫기)$/.test(x.textContent.trim()) && vis(x)
                                                       && !x.closest('.modal-title'));
    if (b) { b.click(); return msg.textContent.trim().slice(0, 40); }
    box = box.parentElement;
  }
  return '';
}
"""

CLOSE_SEAT_MAP_JS = """
() => {
  const x = [...document.querySelectorAll('button')]
    .find(b => b.textContent.trim() === '닫기' && b.offsetParent && b.closest('.modal-title'));
  if (!x) return false;
  x.click();
  return true;
}
"""

SEAT_MAP_OPEN_JS = """
() => {
  // 좌석창이 아직 떠 있는지 (닫기를 누른 뒤 닫혔는지 확인용): 보이는 좌석 버튼이나 보이는 [닫기]가 있으면 열림
  const seats = [...document.querySelectorAll('button[data-seatlocno]')]
    .filter(x => !x.closest('[class*="miniMap"], [class*="mini-map"]'));
  if (!seats.length) return false;
  if (seats.some(x => x.offsetParent)) return true;
  return [...document.querySelectorAll('.modal-title button')].some(b => b.textContent.trim() === '닫기' && b.offsetParent);
}
"""

SELECT_TOSS_JS = """
() => {
  const b = [...document.querySelectorAll('button')].find(x => x.querySelector('img[alt="toss" i]'));
  if (!b) return {ok: false, why: 'toss 버튼 없음'};
  const li = b.closest('li');
  if (!(li && /active/i.test(String(li.className)))) b.click();
  return {ok: true};
}
"""

TOSS_ACTIVE_JS = """
() => {
  const b = [...document.querySelectorAll('button')].find(x => x.querySelector('img[alt="toss" i]'));
  const li = b && b.closest('li');
  return !!(li && /active/i.test(String(li.className)));
}
"""

AGREE_ALL_JS = """
() => {
  const all = document.getElementById('chkAll');
  if (!all) return {ok: false, why: '전체 약관 동의 체크박스 없음'};
  if (!all.checked) {
    const lbl = document.querySelector('label[for="chkAll"]');
    (lbl || all).click();
  }
  return {ok: true, checked: all.checked};
}
"""

CONFIRM_SHEET_JS = """
() => /결제 전 확인해 주세요/.test(document.body.innerText)
"""

# 2027-01-01 스크린X관: 상영관 안내창(그림 + [확인])이 '결제 전 확인' 창 위에 남아 [결제하기]를 가려 결제 화면으로 못 갔다.
# 누를 자리를 실제로 가리고 있는 창만 [확인]으로 닫는다. 가리는 게 없으면 아무것도 안 한다.
# 14:43 LUX관: 안내창이 사라지는 사이(0.12초 뒤)에 한 번 더 눌러 예매 화면이 닫혔다 → 같은 버튼은 다시 안 누르고 사라지길 기다린다.
# [닫기]는 예매 화면 자체를 닫는 버튼일 수 있어 누르지 않는다. 버튼이 여럿인 창도 건드리지 않는다.
# 답: '' 안 가림 / 'closed' [확인]을 누름 / 'wait' 누른 창이 사라지는 중 / 'stuck' 가렸는데 안내창이 아님 / 'none' [결제하기]가 안 보임
UNCOVER_PAY_JS = """
(first) => {
  if (first) window.__pdClosed = new WeakSet();
  const vis = e => !!e.getClientRects().length && (!e.checkVisibility || e.checkVisibility({checkVisibilityCSS: true}));
  const pay = [...document.querySelectorAll('button')].filter(b => b.textContent.trim() === '결제하기' && vis(b)).pop();
  if (!pay) return 'none';
  const r = pay.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!top || pay.contains(top) || top.contains(pay)) return '';
  for (let box = top; box && box !== document.body && !box.contains(pay); box = box.parentElement) {
    const all = [...box.querySelectorAll('button'), ...(box.tagName === 'BUTTON' ? [box] : [])].filter(vis);
    if (!all.length) continue;                       // 어두운 배경 등: 버튼이 든 바깥 상자까지 올라간다
    if (all.length !== 1 || all[0].textContent.trim() !== '확인') return 'stuck';
    if (window.__pdClosed.has(all[0])) return 'wait';
    if (all[0].disabled) return 'wait';
    window.__pdClosed.add(all[0]);
    all[0].click();
    return 'closed';
  }
  return 'stuck';
}
"""


def uncover_pay(page, sec=2.5):
    """'결제 전 확인' 창의 [결제하기]를 가리는 안내창을 닫습니다. 아직 가려져 있으면 True."""
    st, n, end = "", 0, time.time() + sec
    try:
        while time.time() < end:
            st = page.evaluate(UNCOVER_PAY_JS, st == "" and n == 0)
            if st == "closed":
                n += 1
            elif st in ("", "none"):
                break
            page.wait_for_timeout(80)
    except Exception as e:
        st = str(e)[:60]
    if n or st:
        print(f"[{now()}] [결제하기]를 가리던 안내창 닫기: [확인] {n}번" + (f", 마지막 상태 {st}" if st else ", 다 닫혔어요"))
    return st in ("closed", "wait", "stuck")


EXCLUDE_LOCS = set()     # 실제 배치도에서 장애인석으로 확인된 좌석 (자동으로 채워짐)


PAGE_STATE_JS = """
() => {
  // 지금 화면 상태 요약: 떠 있는 팝업/대기열(NetFunnel) 글자, 결제하기 버튼 수
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const big = e => { const r = e.getBoundingClientRect(); return r.width > 50 && r.height > 30; };
  const nf = [...document.querySelectorAll('[id^="NetFunnel"], [class*="NetFunnel"]')].filter(e => vis(e) && big(e));
  const queueText = [...document.querySelectorAll('body *')]
    .filter(e => e.children.length === 0 && vis(e) && /접속\\s*대기|대기\\s*인원|대기\\s*순|예상\\s*대기/.test(e.textContent));
  const modals = [...document.querySelectorAll('[role="dialog"], [class*="modal"], [class*="popup"], [class*="toast"], [class*="alert"]')]
    .filter(vis).map(e => e.innerText.replace(/\\s+/g, ' ').trim()).filter(t => t && t.length < 300);
  return {
    url: location.href,
    netfunnel: nf.length > 0 || queueText.length > 0,
    modals: [...new Set(modals)].slice(0, 4),
    payButtons: [...document.querySelectorAll('button')].filter(b => b.textContent.includes('결제하기')).length,
  };
}
"""


def page_state(page):
    try:
        st = page.evaluate(PAGE_STATE_JS)
        st["modals"] = [re.sub(r"\d{9,}", "(번호)", m) for m in st.get("modals") or []]    # 관람권 번호 같은 긴 숫자는 기록에 안 남긴다
        return st
    except Exception as e:
        return {"url": getattr(page, "url", "?"), "error": str(e)[:100]}


def wait_through_queue(page, max_sec=60):
    """CGV 접속 대기(NetFunnel) 화면이 떠 있으면 사라질 때까지 기다립니다."""
    end = time.time() + max_sec
    shown = False
    while time.time() < end:
        st = page_state(page)
        if not st.get("netfunnel"):
            return
        if not shown:
            print(f"\n[{now()}] 접속 대기(대기열) 화면 → 기다리는 중...")
            shown = True
        page.wait_for_timeout(500)


def click_text(page, text, exact=True, timeout=6):
    deadline = time.time() + timeout
    res = None
    while time.time() < deadline:
        res = page.evaluate(CLICK_TEXT_BUTTON_JS, {"text": text, "exact": exact})
        if res.get("ok"):
            return res
        page.wait_for_timeout(40)
    st = page_state(page)
    raise RuntimeError(f"'{text}' 버튼을 찾지 못했어요 ({res}) / 화면: {st}")


def check_seat_taken_modal(page):
    """'이미 다른 고객이 예매 중' 안내창이 떠 있으면 SeatTaken 으로 처리합니다 (이 창이 결제하기 버튼을 가려요)."""
    try:
        if page.get_by_text("이미 다른 고객이 예매 중", exact=False).count():
            raise SeatTaken("결제 전 안내창에서 '선택하신 좌석은 이미 다른 고객이 예매 중' 안내가 떴어요")
    except SeatTaken:
        raise
    except Exception:
        pass


# ---- IMAX 영화관람권 결제 (2026-12-18 녹화로 확인한 결제 화면 /mpy/main) ----
#   [CGV영화관람권/기프트콘] -> 창에서 관람권 체크(input[name=movGft], id mov-0, mov-1 …) -> [N원 적용하기]
#   -> 최종결제금액 0원 -> 전체 약관 동의 -> [0원 결제하기] -> /mpy/purchase/… '결제완료'
VOUCHER_OPEN_TEXT = "CGV영화관람권/기프트콘"

# 12/24 12:16·12:22 실제 화면에서 두 번 실패한 뒤 고친 것 (깅이가 보낸 화면 파일로 확인):
#  - 결제 화면에는 닫힌 창(.cgv-modal)이 28개나 남아 있고 저마다 [적용하기]·[닫기] 버튼이 있다. 예전엔 문서 맨 끝의 버튼을 눌러서
#    관람권 창의 [적용하기]는 못 누르고(4초 뒤 실패), 창도 못 닫아 [결제하기]를 가렸다 → 버튼은 떠 있는 관람권 창(.active) 안에서만 찾는다.
#  - 창이 뜨는 순간 한 번만 읽어 관람권 2장을 0장으로 봤다 → 글자는 textContent로 읽고(창이 나타나는 중엔 innerText가 비어 있을 수 있음),
#    쓸 수 있는 장수가 찰 때까지 여러 번 읽는다.
VOUCHER_MODAL_JS = """
  // 12/24 12:36: 관람권이 0장이면 창에 관람권 줄(movGft)이 하나도 없다. 그 창을 못 알아봐서 닫지 못했고 [결제하기]가 또 가려졌다
  // → 제목에 '관람권'이 든 떠 있는 창, 그것도 없으면 떠 있는 아래쪽 창(.cgv-bot-modal.active)을 관람권 창으로 본다.
  const vmodal = () => {
    const all = [...document.querySelectorAll('.cgv-modal.active')].filter(m => !/modal-alert/.test(String(m.className)));
    const act = all.filter(m => m.querySelector('input[name="movGft"]')).pop()
      || all.filter(m => /관람권/.test(((m.querySelector('.modal-title') || m.querySelector('h2') || {}).textContent) || '')).pop()
      || all.filter(m => /cgv-bot-modal/.test(String(m.className))).pop();
    if (act) return act;
    const i = [...document.querySelectorAll('input[name="movGft"]')].filter(e => e.getClientRects().length &&
      (!e.checkVisibility || e.checkVisibility({checkVisibilityCSS: true}))).pop();
    return i ? (i.closest('.cgv-modal') || i.closest('[role="dialog"]')) : null;
  };
"""

VOUCHER_LIST_JS = """
() => {""" + VOUCHER_MODAL_JS + """
  const modal = vmodal();
  if (!modal) return [];
  return [...modal.querySelectorAll('input[name="movGft"]')].filter(e => e.id && e.id !== 'mov-none').map(e => {
    const l = modal.querySelector('label[for="' + e.id + '"]');
    return {id: e.id, imax: /IMAX/i.test(l ? l.textContent : ''), checked: e.checked, disabled: e.disabled,
            vis: !!(l && l.getClientRects().length)};
  });
}
"""

# 관람권 창이 떠 있는지, 그 창의 [N원 적용하기]·[닫기] 버튼 (누를 버튼에 표시를 남겨 그 버튼만 누른다)
VOUCHER_STATE_JS = """
() => {""" + VOUCHER_MODAL_JS + """
  const norm = t => t.replace(/\\s+/g, ' ').trim();
  const vis = e => e.getClientRects().length > 0;
  for (const k of ['data-pd-apply', 'data-pd-close'])
    document.querySelectorAll('[' + k + ']').forEach(e => e.removeAttribute(k));
  const modal = vmodal();
  if (!modal) return {open: false, apply: '', close: false, ready: false, rows: 0, title: ''};
  const btns = [...modal.querySelectorAll('button')].filter(vis);
  const ap = btns.filter(b => /적용하기$/.test(norm(b.textContent))).pop();
  const cl = btns.filter(b => /btn-close/.test(String(b.className))).shift();
  if (ap) ap.setAttribute('data-pd-apply', '1');
  if (cl) cl.setAttribute('data-pd-close', '1');
  // ready: 창이 실제로 눈에 보이는 상태인지 ('적용안함' 줄, 없으면 제목이나 닫기 버튼으로 본다)
  const mark = modal.querySelector('label[for="mov-none"]') || modal.querySelector('.modal-title') || cl || modal;
  const ready = mark.getClientRects().length > 0 && (!mark.checkVisibility || mark.checkVisibility({checkVisibilityCSS: true}));
  return {open: true, apply: ap ? norm(ap.textContent) : '', close: !!cl, ready, rows: modal.querySelectorAll('input[name="movGft"]').length,
          title: norm(((modal.querySelector('.modal-title') || {}).textContent) || '').slice(0, 30)};
}
"""

# 화면에 보이는 '…원 결제하기' 버튼 글자와 최종결제금액. 딱 0원일 때만 그 버튼에 표시를 남겨요.
ZERO_PAY_JS = """
() => {
  const norm = t => t.replace(/\\s+/g, ' ').trim();
  const vis = e => e.getClientRects().length > 0 && !e.disabled;
  document.querySelectorAll('[data-pd-pay]').forEach(e => e.removeAttribute('data-pd-pay'));
  const b = [...document.querySelectorAll('button')].filter(x => vis(x) && /원\\s*결제하기$/.test(norm(x.textContent))).pop();
  // 금액은 '최종결제금액' 칸에서 먼저 읽는다 (안내문에도 '최종 결제금액'이라는 글이 있어 섞이지 않게)
  const last = [...document.querySelectorAll('[class*="lastPayment"] strong')].filter(vis).map(e => norm(e.textContent).match(/^([\\d,]+)\\s*원$/)).filter(Boolean).pop();
  const m = last || norm(document.body.innerText).match(/최종\\s*결제\\s*금액\\s*([\\d,]+)\\s*원/);
  const btn = b ? norm(b.textContent) : '';
  const zero = /^0원\\s*결제하기$/.test(btn) && !!m && m[1] === '0';
  if (zero) b.setAttribute('data-pd-pay', '1');
  return {btn, total: m ? m[1] : null, zero};
}
"""

ALERT_TEXT_JS = """
() => [...document.querySelectorAll('.cgv-modal.modal-alert')].filter(e => e.getClientRects().length)
  .map(e => e.innerText.replace(/\\s+/g, ' ').trim()).pop() || ''
"""


def close_voucher_modal(page):
    """관람권 창을 닫습니다. 닫혔으면 True. (12/24 12:16: 창이 안 닫힌 채 남아 [결제하기]를 가려서 토스 QR도 못 보냈다)"""
    for how in ("버튼", "화면 안에서", "Esc", "숨김"):
        try:
            st = page.evaluate(VOUCHER_STATE_JS)
            if not st["open"]:
                return True
            if how == "버튼" and st["close"]:
                page.locator('button[data-pd-close="1"]').click(timeout=1500)
            elif how == "화면 안에서" and st["close"]:
                page.evaluate("() => { const b = document.querySelector('button[data-pd-close=\"1\"]'); if (b) b.click(); }")
            elif how == "Esc":
                page.keyboard.press("Escape")
            elif how == "숨김":       # 끝까지 안 닫히면 [결제하기]를 가리지 않게만 한다
                page.evaluate("() => {" + VOUCHER_MODAL_JS + " const m = vmodal(); if (m) m.classList.remove('active'); }")
            end = time.time() + 1.0
            while time.time() < end and page.evaluate(VOUCHER_STATE_JS)["open"]:
                page.wait_for_timeout(80)
        except Exception:
            pass
    try:
        return not page.evaluate(VOUCHER_STATE_JS)["open"]
    except Exception:
        return False


def voucher_note(items):
    im = [x for x in items if x["imax"]]
    return (f"IMAX 관람권 {len(im)}장(고른 것 {sum(1 for x in im if x['checked'])}, 잠긴 것 {sum(1 for x in im if x['disabled'])})"
            f", 다른 관람권 {len(items) - len(im)}장")


def dump_voucher(page):
    """관람권 창이 예상과 다를 때 그 창만 화면기록에 남깁니다 (관람권 번호는 가림)."""
    import os
    try:
        html = page.evaluate("() => {" + VOUCHER_MODAL_JS + " const m = vmodal(); return m ? m.outerHTML : ''; }")
        if not html:
            return
        os.makedirs("화면기록", exist_ok=True)
        path = os.path.join("화면기록", f"CGV_{datetime.datetime.now():%Y%m%d_%H%M%S}_관람권창.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(re.sub(r"\d{9,}", "(번호)", html)[:300_000])
        print(f"[{now()}] (확인용) 관람권 창을 남겼어요 → {path}")
    except Exception:
        pass


def pay_with_voucher(page, n):
    """IMAX 영화관람권 n장으로 결제. ('paid' 결제 완료 / 'check' 결제를 눌렀는데 완료 화면을 못 봄 / None 누르지 않음, 까닭)
    최종결제금액이 0원일 때만 [0원 결제하기]를 딱 한 번 눌러요. 그 전에 뭔가 다르면 누르지 않고 까닭을 돌려줘요."""
    if "IMAX" not in (SCREEN_KEYWORD or "").upper():
        return None, "IMAX관이 아니라서 관람권을 쓰지 않았어요"
    try:
        page.locator("button", has_text=VOUCHER_OPEN_TEXT).first.click(timeout=5000)
    except Exception:
        return None, "[CGV영화관람권/기프트콘] 버튼을 못 찾았어요"
    t0, items, ok, first, ready_t = time.time(), [], [], "", None
    # 쓸 수 있는 n장이 보일 때까지 읽는다 (창이 뜨는 순간엔 덜 준비돼 있을 수 있다).
    # 창이 눈에 보인 뒤 3초(관람권 줄이 아예 없으면 2.5초)가 지나도 모자라면 정말 없는 것으로 본다
    # (관람권이 없을 때 토스 QR이 너무 늦어지지 않게). 길어도 8초.
    while time.time() - t0 < 8:
        items = [x for x in page.evaluate(VOUCHER_LIST_JS) if x["vis"]]
        ok = [x for x in items if x["imax"] and (x["checked"] or not x["disabled"])]
        if items and not first:
            first = f"{time.time() - t0:.1f}초에 {voucher_note(items)}"
        if len(ok) >= n:
            break
        vst = page.evaluate(VOUCHER_STATE_JS)
        if ready_t is None and vst["ready"]:
            ready_t = time.time()
        if ready_t and time.time() - ready_t > (3 if items else 2.5):
            break
        page.wait_for_timeout(100)
    note = voucher_note(items)
    print(f"[{now()}] (확인용) 관람권 창을 연 지 {time.time() - t0:.1f}초: {note}"
          + (f" (처음 보인 건 {first})" if first and not first.endswith(note) else ""))
    if len(ok) < n:
        dump_voucher(page)
        if not close_voucher_modal(page):
            print(f"[{now()}] 관람권 창이 닫히지 않았어요")
        return None, f"쓸 수 있는 IMAX 영화관람권이 {len(ok)}장이에요 (필요 {n}장)"
    if any(x["checked"] and not x["imax"] for x in items):
        close_voucher_modal(page)
        return None, "IMAX가 아닌 관람권이 이미 골라져 있어요"
    for x in ok:
        now_on = [y for y in page.evaluate(VOUCHER_LIST_JS) if y["checked"]]
        if len(now_on) >= n:
            break
        if any(y["id"] == x["id"] for y in now_on):
            continue
        page.locator(f'label[for="{x["id"]}"]').click(timeout=3000)
        end = time.time() + 4           # 누르면 잠깐 잠겼다가(disabled) 체크돼요
        while time.time() < end:
            if any(y["id"] == x["id"] and y["checked"] for y in page.evaluate(VOUCHER_LIST_JS)):
                break
            page.wait_for_timeout(80)
    on = [y for y in page.evaluate(VOUCHER_LIST_JS) if y["checked"]]
    if len(on) != n or not all(y["imax"] for y in on):
        dump_voucher(page)
        close_voucher_modal(page)
        return None, f"관람권을 {n}장 고르지 못했어요 ({len(on)}장)"
    st = page.evaluate(VOUCHER_STATE_JS)
    if not st["apply"]:
        dump_voucher(page)
        close_voucher_modal(page)
        return None, "관람권 창에서 [적용하기] 버튼을 못 찾았어요"
    page.locator('button[data-pd-apply="1"]').click(timeout=4000)       # 관람권 창 안의 버튼만 (닫힌 다른 창에도 [적용하기]가 있다)
    print(f"[{now()}] IMAX 영화관람권 {n}장을 고르고 [{st['apply']}]를 눌렀어요")
    st, end = {}, time.time() + 6
    while time.time() < end:
        st = page.evaluate(ZERO_PAY_JS)
        if st["zero"] and not page.evaluate(VOUCHER_STATE_JS)["open"]:
            break
        page.wait_for_timeout(100)
    if not st.get("zero"):
        return None, f"관람권을 적용했는데 0원이 아니에요 (최종결제금액 {st.get('total') or '?'}원 · 버튼 '{st.get('btn')}')"
    return finish_zero_pay(page, n)


def finish_zero_pay(page, n):
    """관람권이 적용돼 최종 0원인 결제 화면에서 약관에 동의하고 [0원 결제하기]를 딱 한 번 누릅니다."""
    res = page.evaluate(AGREE_ALL_JS)
    page.wait_for_timeout(300)
    if not page.evaluate("() => !!document.getElementById('chkAll')?.checked"):
        return None, f"전체 약관 동의를 체크하지 못했어요 ({res})"
    st = page.evaluate(ZERO_PAY_JS)         # 누르기 바로 전에 한 번 더 확인
    if not st["zero"]:
        return None, f"누르기 직전에 0원이 아니었어요 (버튼 '{st.get('btn')}')"
    btn = page.locator('button[data-pd-pay="1"]')
    btn.scroll_into_view_if_needed(timeout=3000)
    btn.click(timeout=4000)                 # 딱 한 번. 이 뒤로는 다시 누르지 않아요
    print(f"[{now()}] IMAX 영화관람권 {n}장 적용, 최종 0원 → [0원 결제하기]를 눌렀어요")
    alert, end = "", time.time() + 25
    while time.time() < end:
        try:
            if "/mpy/purchase/" in page.url or page.locator("h1", has_text="결제완료").count():
                print(f"[{now()}] 🎉 결제완료 화면 확인 → {hide_private(page.url)[:80]}")
                return "paid", ""
            alert = page.evaluate(ALERT_TEXT_JS)
            if alert:
                break
        except Exception:
            pass
        page.wait_for_timeout(200)
    dump_debug(page, "voucher_pay")
    return "check", alert[:120]


def pay_with_toss(page, reason, seat_line, n=None):
    """결제 전 확인 안내창 -> 결제 페이지 -> (관람권 결제) -> toss -> 약관 동의 -> 결제하기 -> 토스 QR 텔레그램 전송."""
    # 7) 안내창 [결제하기] -> 결제 페이지
    #    안내창이 뜨자마자 누르면 CGV가 예매 선택을 초기화해버려요 (실제 확인).
    #    안내창이 완전히 뜨고 뒤쪽 처리가 끝나도록 기다린 뒤, 실제 마우스 클릭으로 누릅니다.
    page.wait_for_timeout(SHEET_SETTLE_MS)
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except Exception:
        pass
    check_seat_taken_modal(page)           # 다른 고객이 먼저 잡은 자리면 바로 놓치고 감시로
    uncover_pay(page)                      # 상영관 안내창이 위에 남아 있으면 닫고 누른다
    sheet_btn = page.get_by_role("button", name="결제하기", exact=True).last
    try:
        sheet_btn.click(timeout=5000)      # Playwright 클릭: 버튼이 멈춰 있고 보일 때까지 기다렸다가 누름
    except Exception as e:
        check_seat_taken_modal(page)       # 클릭이 안 된 이유가 '이미 예매 중' 안내창이면 다시 누르지 않음
        print(f"\n[{now()}] 안내창 [결제하기] 클릭 실패 → 바로 한 번 더 눌러요: {str(e)[:80]}")
        sheet_btn = page.get_by_role("button", name="결제하기", exact=True).last
        if uncover_pay(page):               # 끝내 못 치우면 마우스는 가린 창에 눌리므로 버튼에 직접
            sheet_btn.evaluate("b => b.click()", timeout=3000)
        else:
            sheet_btn.click(timeout=3000, force=True)   # 다시 찾아서 상태 확인 없이 바로 클릭
    try:
        page.wait_for_url("**/mpy/**", timeout=15000)
    except Exception:
        check_seat_taken_modal(page)
        st = page_state(page)
        dump_debug(page, "sheet_click")
        raise RuntimeError(f"안내창 [결제하기] 후 결제 페이지로 안 넘어갔어요 → {st.get('url')} / 결제버튼: {st.get('payButtons')}")
    try:
        page.wait_for_selector('img[alt="toss" i]', timeout=15000)
    except Exception:
        st = page_state(page)
        dump_debug(page, "payment_page")
        raise RuntimeError(f"결제 페이지가 제대로 안 열렸어요 (예매 정보가 초기화됨) → {st.get('url')}")
    page.wait_for_timeout(500)

    if VOUCHER:
        n = n or SEATS_N
        try:
            how, why = pay_with_voucher(page, n)
        except Exception as e:      # [0원 결제하기]를 누르기 전에만 여기로 와요 (누른 뒤는 안에서 다 받음)
            how, why = None, f"관람권 화면이 예상과 달랐어요 ({e.__class__.__name__}: {str(e)[:80]})"
            dump_debug(page, "voucher")
            dump_voucher(page)
        if how is None:
            # 관람권 창이 남아 있으면 [결제하기]를 가린다 → 꼭 닫고, 관람권이 이미 적용돼 0원이면 0원 결제로 마무리한다
            closed = close_voucher_modal(page)
            if not closed:
                print(f"[{now()}] 관람권 창이 닫히지 않았어요")
            try:
                if closed and page.evaluate(ZERO_PAY_JS)["zero"]:
                    print(f"[{now()}] 관람권은 적용돼 최종 0원이에요 ({why}) → 0원 결제로 마무리해요")
                    how, why2 = finish_zero_pay(page, n)
                    why = why2 if how else f"{why} / {why2}"
            except Exception as e:
                print(f"[{now()}] 0원 결제 마무리 실패: {str(e)[:100]}")
        if how == "paid":
            return "paid"
        if how == "check":
            telegram(f"⚠ CGV 관람권 결제를 눌렀는데 완료 화면을 못 봤어요 ({reason})\n{seat_line}\n"
                     + (f"화면 안내: {why}\n" if why else "") + "CGV 앱 예매내역을 확인해 주세요!")
            return "check"
        print(f"\n[{now()}] 관람권 결제를 하지 않았어요: {why} → 토스 QR로 넘어가요")
        telegram(f"ℹ CGV 관람권 결제를 못 했어요: {why}\n토스 QR을 보낼게요.")

    # 8) 결제수단 toss
    res = page.evaluate(SELECT_TOSS_JS)
    if not res.get("ok"):
        dump_debug(page, "payment")
        raise RuntimeError(f"결제수단 toss 선택 실패: {res}")
    deadline = time.time() + 4
    while not page.evaluate(TOSS_ACTIVE_JS):
        if time.time() > deadline:
            dump_debug(page, "payment")
            raise RuntimeError("toss가 선택되지 않았어요.")
        page.wait_for_timeout(200)

    # 9) 전체 약관 동의
    res = page.evaluate(AGREE_ALL_JS)
    page.wait_for_timeout(400)
    if not page.evaluate("() => !!document.getElementById('chkAll')?.checked"):
        dump_debug(page, "payment")
        raise RuntimeError(f"전체 약관 동의 체크 실패: {res}")
    print(f"[{now()}] 결제수단 toss / 전체 약관 동의 완료")

    # 10) 'N원 결제하기' (토스 창이 막히지 않게 실제 마우스 클릭으로)
    pay_btn = page.locator("button", has_text=re.compile(r"원\s*결제하기")).last
    pay_btn.scroll_into_view_if_needed(timeout=5000)
    before_pages = set(page.context.pages)
    try:
        pay_btn.click(timeout=5000)
    except Exception as e:                 # 12/24 12:16: 남아 있던 관람권 창이 버튼을 가려 5초 뒤 실패했다
        print(f"[{now()}] [결제하기]가 안 눌려요 ({str(e)[:60]}) → 가리는 창을 닫고 한 번 더 눌러요")
        close_voucher_modal(page)
        pay_btn.click(timeout=4000)

    # 11) 토스 QR 화면 찾기 (같은 탭으로 넘어가거나 새 창으로 열림)
    toss = None
    deadline = time.time() + 25
    while time.time() < deadline and toss is None:
        for pg in [page] + [x for x in page.context.pages if x not in before_pages]:
            try:
                if "toss.im" in pg.url:
                    toss = pg
                    break
            except Exception:
                pass
        page.wait_for_timeout(300)
    if toss is None:
        dump_debug(page, "toss")
        raise RuntimeError("토스 결제창이 뜨지 않았어요.")
    toss.bring_to_front()
    qr = toss.locator('img[alt="QR코드"]').first
    try:
        qr.wait_for(state="visible", timeout=8000)
    except Exception:
        try:
            toss.get_by_text("QR코드", exact=True).first.click(timeout=3000)
        except Exception:
            pass
        qr.wait_for(state="visible", timeout=10000)
    toss.wait_for_timeout(500)
    png = qr.screenshot(timeout=5000)
    with open(f"toss_qr_{datetime.datetime.now():%H%M%S}.png", "wb") as f:
        f.write(png)
    caption = (f"🎟 CGV 결제 QR ({reason})\n{seat_line}\n"
               f"휴대폰 기본 카메라로 찍어서 토스에서 결제하세요! (좌석 점유 시간이 짧아요)")
    sent = telegram_photo(png, caption)
    print(f"[{now()}] ✅ 토스 QR 화면 도착 → 텔레그램 전송 {'완료' if sent else '실패'}")

    # 결제를 기다립니다. QR이 새로 바뀌면 다시 보내고, 결제가 끝나거나 시간이 지나면 감시로 돌아가요.
    last_src = qr.get_attribute("src") or ""
    end = time.time() + QR_RESEND_MIN * 60
    result = "timeout"
    while time.time() < end:
        toss.wait_for_timeout(2000)
        try:
            if "toss.im" not in toss.url:
                toss.wait_for_timeout(4000)          # CGV 완료 화면이 뜰 시간
                try:
                    body = toss.inner_text("body", timeout=5000)
                except Exception:
                    body = ""
                if re.search(r"예매\s*완료|결제\s*완료|예매가\s*완료|예매번호", body):
                    result = "paid"
                    print(f"[{now()}] 🎉 결제 완료 화면 확인 → {toss.url}")
                else:
                    result = "left"
                    print(f"[{now()}] 토스 화면을 벗어났어요 → {toss.url}")
                break
            src = qr.get_attribute("src", timeout=2000) or ""
            if src and src != last_src:
                last_src = src
                telegram_photo(qr.screenshot(timeout=5000), "🔄 QR이 새로 바뀌었어요. 이걸로 스캔하세요.")
                print(f"[{now()}] QR 갱신 → 다시 전송")
        except Exception:
            result = "left"
            break
    # 토스가 새 창으로 열렸던 경우 그 창은 닫아요
    if toss is not page:
        try:
            toss.close()
        except Exception:
            pass
    return result


# 예매 단계별 시간 (2026-12-09: 발견→좌석 선택에 3초쯤 걸려서 어디서 드는지 다음 예매 때 확인용)
BOOK_T, BOOK_MARKS = [0.0], []
FOUND_T = [None]        # 이번 자리를 발견한 시각 (발견 → 예매 진입까지 걸린 시간 기록용)
FOUND_NOTE = [""]       # 발견까지 걸린 시간 (그 날짜를 직전에 본 뒤 몇 초 / 상영표 받고 자리를 고르기까지 몇 초)


def show_order(shows, known, d):
    """회차를 볼 순서: 남은 좌석 수가 늘어난(자리가 풀린) 회차 먼저, 그다음 시작 시각 순.
    12/23: 줄어든 회차의 좌석표를 먼저 받느라 풀린 회차 자리를 0.1~0.2초 늦게 잡지 않게."""
    def up(x):
        k = (d, x["scnSseq"])
        return k in known and int(x.get("frSeatCnt") or 0) > known[k]
    return sorted(shows, key=lambda x: (not up(x), x["scnsrtTm"]))


def bmark(name):
    BOOK_MARKS.append(f"{name} {time.time() - BOOK_T[0]:.2f}")


def bmarks_line():
    return "⏱ 단계별 시간(진입부터 초): " + ", ".join(BOOK_MARKS)


PRIVATE_KEY = re.compile(r'(\\?"?([A-Za-z]*(?:[Nn]m|[Nn]ame|[Tt]el|[Pp]hone|[Hh]p|[Mm]obl|[Mm]obile|[Mm]blt|[Bb]irth|[Bb]rdy|[Bb]ymd|[Ee]mail|[Cc]ard|[Cc]rd|[Aa]cct'
                         r'|[Pp]w|[Pp]wd|[Tt]oken|[Ss]sn|[Jj]umin|[Mm]br[Nn]o|[Mm]ember[Nn]o|[Uu]ser|[Cc]ust[Nn]o|[Ii]p[Aa]ddr|[Ii]pin|[Vv]rify|[Cc]rtf)[A-Za-z]*)'
                         r'\\?"?\s*[:=]\s*)(\\?"(?:[^"\\]|\\[^"])*\\?"|[^,&}\s]*)')
SHOW_KEY = ("seatRowNm",)      # 가리지 않을 값 (좌석 열 이름: 바로 잡기 요청에 필요)


def hide_private(text):
    """요청·응답 글에서 이름·전화·생일·이메일·카드·비밀번호·토큰·회원번호처럼 보이는 값을 ***(글자 수)로 바꿉니다.
    (영화·관 이름도 가려질 수 있음. 글자 수는 빈 값인지 알아보려고 남김)"""
    def sub(m):
        if m.group(2) in SHOW_KEY:
            return m.group(0)
        v = m.group(3)
        q = '\\"' if v.startswith('\\"') else '"' if v.startswith('"') else ""
        return f"{m.group(1)}{q}***({len(v) - 2 * len(q)}){q}"
    return PRIVATE_KEY.sub(sub, text or "")


class NetWatch:
    """예매하는 동안 사이트 API 요청(fetch/xhr, 주소에 /api/)이 진행 중인지 지켜봅니다.
    2026-12-10 08:16: 인원 버튼을 누르고 300ms 뒤 [선택]을 눌렀더니 좌석창이 인원 0명으로 열려
    닫고 다시 여느라 3초를 잃고 자리를 놓쳤다. 이제 인원을 누른 뒤 사이트 요청이 끝날 때까지 보고 [선택]을 누른다."""

    def __init__(self, page):
        self.page, self.live, self.done, self.all = page, {}, [], []
        self.dumped = False
        try:
            self.host = (re.match(r"https?://([^/:]+)", page.url) or [None, ""])[1]
        except Exception:
            self.host = ""
        self.handlers = (("request", self._start), ("requestfinished", self._end), ("requestfailed", self._end))
        for ev, fn in self.handlers:
            try:
                page.on(ev, fn)
            except Exception:
                pass

    def _mine(self, url):
        m = re.match(r"https?://([^/:]+)[^/]*(/[^?#]*)", url)
        if not m or "/api/" not in m[2]:
            return False
        h = m[1]
        return not self.host or h == self.host or h.endswith("." + self.host) or self.host.endswith("." + h)

    def _start(self, r):
        try:
            if r.resource_type in ("fetch", "xhr") and self._mine(r.url):
                self.live[r] = time.time()
                self.all.append((time.time(), r))      # 바로 보내기 연구용 원문 기록 (예매 끝난 뒤에 읽음)
        except Exception:
            pass

    def dump(self, t0):
        """예매 동안 사이트가 보낸 /api/ 요청·응답 원문을 화면기록에 남깁니다 (좌석을 잡은 뒤나 예매가 끝난 뒤라 속도와 상관없음).
        2026-12-18 깅이 "네이버·팝콘 방식에서 수용할 건 수용해서 더 빠르게": 좌석을 잡는 요청을 화면 없이
        바로 보내려면 실제 요청·응답 모양이 필요해서 남긴다. 이름·전화·회원번호 같은 값은 가리고,
        결제(/payment/)·내 정보(/mypage/, /member/) 요청은 주소만 남긴다. 한 번의 예매에 한 번만."""
        import os
        if self.dumped:
            return
        self.dumped = True
        out = []
        for t, r in self.all:
            url = re.sub(r"^https?://[^/]+", "", r.url)
            item = {"t": round(t - t0, 3), "method": r.method, "url": hide_private(url)}
            if re.search(r"/(payment|mypage|member)/", url):
                out.append(item)
                continue
            try:
                if r.post_data:
                    item["body"] = hide_private(r.post_data)[:4000]
                resp = r.response()
                if resp:
                    item["status"] = resp.status
                    try:
                        item["resp"] = hide_private(resp.text())[:8000 if "seatTemp" in url else 3000]
                    except Exception as e:
                        item["resp_err"] = repr(e)[:120]
            except Exception as e:
                item["err"] = repr(e)[:200]
            out.append(item)
        if not out:
            return
        try:
            os.makedirs("화면기록", exist_ok=True)
            path = os.path.join("화면기록", f"CGV_{datetime.datetime.now():%Y%m%d_%H%M%S}_예매요청기록.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"marks": list(BOOK_MARKS), "requests": out}, f, ensure_ascii=False, indent=1)
            print(f"[{now()}] (확인용) 예매 중 요청 {len(out)}개를 기록했어요 → {path}")
        except Exception:
            pass

    def _end(self, r):
        t = self.live.pop(r, None)
        if t is not None:
            self.done.append((t, time.time(), r.url))

    def busy(self, stale=1.2):
        """지금 진행 중인 요청 (stale초 넘게 안 끝난 건 상관없는 오래 걸리는 요청으로 보고 뺌)"""
        t = time.time()
        return [r for r, t0 in self.live.items() if t - t0 < stale]

    def since(self, t0, limit=4):
        """t0 뒤에 끝난 요청: '경로 걸린ms' 목록 (기록용, t0 전에 시작한 건 '(앞)' 표시)"""
        out = []
        for t1, t2, u in self.done:
            if t2 >= t0:
                path = re.sub(r"^https?://[^/]+", "", u).split("?")[0]
                path = re.sub(r"^/api/(v\d+/)?", "", path)
                out.append(f"{path} {int((t2 - t1) * 1000)}ms" + ("(앞)" if t1 < t0 else ""))
        return out[-limit:]

    def close(self):
        for ev, fn in self.handlers:
            try:
                self.page.remove_listener(ev, fn)
            except Exception:
                pass


NET = [None]       # 예매 중에만 켜 두는 NetWatch


def wait_settled(page, t0, min_ms=80, max_ms=1000):
    """t0(인원 버튼 누른 때)부터 최소 min_ms, 그리고 사이트 API 요청이 하나도 진행 중이 아닐 때까지 기다립니다 (최대 max_ms).
    돌려주는 값: (기다린 초, 요청이 다 끝나서 멈췄는지)"""
    nw = NET[0]
    while True:
        el = time.time() - t0
        busy = nw.busy() if nw else []
        if el * 1000 >= min_ms and not busy:
            return el, True
        if el * 1000 >= max_ms:
            return el, False
        page.wait_for_timeout(20)


def wait_active_more(page, before, ms=300):
    """좌석을 누른 뒤 선택된 좌석 수가 before보다 늘 때까지 (보통 수십 ms). 안 늘면 ms 뒤에 그대로 돌려줌."""
    end = time.time() + ms / 1000
    while True:
        active = page.evaluate(ACTIVE_SEATS_JS)
        if len(active) > before or time.time() >= end:
            return active
        page.wait_for_timeout(25)


# ----------------------------- 자리 바로 잡기 (시험) -----------------------------
# 2026-12-18 깅이: "네이버 팝콘 방식에서 수용할 거는 수용해서 더 속도 빠르게".
# 화면으로는 회차 → 인원 → 배치도 → 좌석 → [선택완료]까지 1.3~3초가 걸리는데, 자리를 실제로 잡는 건
# [선택완료] 때 나가는 요청 하나(seatTempPrmp)다 (12/18 12:00·12:06 실험 기록으로 확인: 약 5분 잡힘).
# → 자리를 본 순간 그 요청을 같은 모양으로 한 번 먼저 보내 자리를 잡고, 그다음 화면을 평소대로 이어 간다.
#   화면을 이어 갈 때: 잡기 전 좌석표를 화면에 그대로 보여 주고(내가 잡은 자리가 '팔림'으로 보이지 않게),
#   화면이 보내는 같은 자리의 잡기 요청에는 아까 받은 진짜 응답을 돌려준다 (서버에는 잡기 요청이 한 번만 감).
# 요청은 자리를 볼 때 한 번뿐이고(다시 보내지 않음), 안 되면 예전처럼 화면으로 한다.
CUSGD = ["02"]         # 회원 등급 값
CUST = [None]          # 회원 번호 (사이트가 보내는 요청 주소에서 읽음. 기록에 남기지 않음)
HELD = [None]          # 바로 잡은 자리: {"locs", "resp", "raw", "until"}
DIRECT_OFF = [False]   # 잡은 뒤 화면 이어 가기가 안 되면 이 실행에선 바로 잡기를 끔

HOLD_JS = """
async (body) => {
  const t0 = performance.now();
  try {
    const r = await fetch('/api/v1/content/seatTemp/seatTempPrmp', {
      method: 'POST', credentials: 'include',
      headers: {'accept': 'application/json', 'content-type': 'application/json'},
      body: JSON.stringify(body)});
    return {status: r.status, text: await r.text(), ms: Math.round(performance.now() - t0)};
  } catch (e) {
    return {status: 0, text: String(e), ms: Math.round(performance.now() - t0)};
  }
}
"""


HOLD_SITE_JS = """
async (body) => {""" + SITE_REQ_JS + """
  const t0 = performance.now();
  try {
    const f = siteFetch();
    if (!f) return null;
    const r = await f('https://api.cgv.co.kr/cnm/seatTemp/seatTempPrmp', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    return {status: r.status, text: await r.text(), ms: Math.round(performance.now() - t0)};
  } catch (e) {        // 화면 함수는 거절(422 등)을 오류로 던진다
    return {status: (e && e.status) || 0, text: String(e), ms: Math.round(performance.now() - t0)};
  }
}
"""


def login_refused(res):
    """잡기 요청이 로그인 때문에 거절됐는지 (12/24 06:10 실제 답: 상태 422, statusCode -401)."""
    try:
        return res.get("status") == 401 or json.loads(res.get("text") or "").get("statusCode") == -401
    except Exception:
        return False


CUST_JS = """
() => {
  for (const st of [sessionStorage, localStorage]) {
    for (let i = 0; i < st.length; i++) {
      const m = /"custNo"\\s*:\\s*"(\\d{5,})"/.exec(st.getItem(st.key(i)) || '');
      if (m) return m[1];
    }
  }
  return null;
}
"""


API_LIST_JS = r"""
async () => {
  // 이미 받아 둔 CGV 화면 프로그램(js) 안에 적힌 /api/ 주소를 모은다 (API 요청은 안 보냄, js는 브라우저 저장본)
  const urls = [...new Set(performance.getEntriesByType('resource').map(e => e.name)
      .concat([...document.scripts].map(s => s.src)).filter(u => u && /\.js(\?|$)/.test(u)))];
  const out = {};
  const seen = performance.getEntriesByType('resource').map(e => e.name).filter(u => u.includes('/api/'))
      .map(u => u.replace(/^https?:\/\/[^/]+/, '').replace(/=[^&]*/g, '='));
  for (const u of urls) {
    let t = '';
    try { t = await (await fetch(u, {cache: 'force-cache'})).text(); } catch (e) { continue; }
    // '/api/…' 이 든 글과, '…/searchXxx'·'…/selectXxx' 처럼 앞에 /api/v1 을 따로 붙이는 글 둘 다
    for (const re of [/["'`]([^"'`\s]{0,40}\/api\/[A-Za-z0-9_\/\-]+)["'`]/g,
                      /["'`](\/?[A-Za-z0-9_\-\/${}.]*\/(?:search|select|get|find|list|inq)[A-Za-z0-9_]*)["'`]/g]) {
      let m;
      while ((m = re.exec(t))) {
        const k = m[1];
        if (out[k] || k.length > 120) continue;
        out[k] = t.slice(Math.max(0, m.index - 120), m.index + k.length + 200).replace(/\s+/g, ' ');
      }
    }
  }
  return {scripts: urls.length, seen: [...new Set(seen)], found: out};
}
"""


JS_FILES_JS = r"""
async (skip) => {
  // 상영표(scnYmd)를 다루는 CGV 화면 프로그램 파일을 브라우저 저장본에서 읽어 온다 (API 요청 아님)
  const urls = [...new Set(performance.getEntriesByType('resource').map(e => e.name)
      .concat([...document.scripts].map(s => s.src)).filter(u => u && /\.js(\?|$)/.test(u)))];
  const out = [];
  for (const u of urls) {
    const base = u.split('?')[0].split('/').pop();
    if (skip.includes(base)) continue;
    let t = '';
    try { t = await (await fetch(u, {cache: 'force-cache'})).text(); } catch (e) { continue; }
    if (t.includes('scnYmd') || t.includes('/cnm/atkt/') || t.includes('bffPrefix') || t.includes('autologinUpdateAccessToken')) out.push({base, url: u, text: t.slice(0, 1400000)});
  }
  return out;
}
"""


def dump_js_files(page):
    """12/20 깅이 "감시 간격 안 줄이고 날짜를 더 빨리 조회할 방법 연구": 상영표를 다루는 CGV 화면 프로그램 파일을
    화면기록에 한 번씩만 남긴다 (실행기가 올림 → 코드를 읽어 여러 날짜를 한 번에 받는 길이 있는지 확인). 실패해도 감시는 그대로."""
    import os
    try:
        mark = "js_받음.txt"
        done = open(mark, encoding="utf-8").read().split() if os.path.exists(mark) else []
        files = page.evaluate(JS_FILES_JS, done)
        os.makedirs("화면기록", exist_ok=True)
        ts = f"{datetime.datetime.now():%Y%m%d_%H%M%S}"
        for i, f in enumerate(files[:20]):
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", f["base"])[:60]
            with open(os.path.join("화면기록", f"CGV_{ts}_js{i:02d}_{safe}.txt"), "w", encoding="utf-8") as w:
                w.write(f"// {f['url']}\n" + f["text"])
            done.append(f["base"])
        with open(mark, "w", encoding="utf-8") as w:
            w.write("\n".join(done))
        if files:
            print(f"[{now()}] (확인용) CGV 화면 프로그램 파일 {len(files[:20])}개를 남겼어요 → 화면기록")
    except Exception as e:
        print(f"[{now()}] (확인용) CGV 화면 프로그램 파일 못 남김: {str(e)[:100]}")


def dump_api_list(page):
    """12/19 깅이 "여러 날짜를 한 번에 받는 주소를 찾아": 켤 때 한 번, CGV 화면 프로그램에 적힌 /api/ 주소 목록을
    화면기록/CGV_<시각>_API목록.txt 로 남긴다 (실행기가 올림). 실패해도 감시는 그대로."""
    import os
    try:
        r = page.evaluate(API_LIST_JS)
        os.makedirs("화면기록", exist_ok=True)
        path = os.path.join("화면기록", f"CGV_{datetime.datetime.now():%Y%m%d_%H%M%S}_API목록.txt")
        lines = [f"js 파일 {r['scripts']}개, 주소 {len(r['found'])}개", "", "[화면이 실제로 부른 주소 (값은 지움)]"]
        lines += sorted(r["seen"])
        lines += ["", "[js에 적힌 주소]"] + sorted(r["found"])
        lines += ["", "[주소 앞뒤 글 (매개변수 이름 확인용)]"]
        lines += [f"{k}\n    {v}" for k, v in sorted(r["found"].items())]
        with open(path, "w", encoding="utf-8") as f:
            f.write(hide_private("\n".join(lines))[:400_000])
        print(f"[{now()}] (확인용) CGV 주소 목록 {len(r['found'])}개를 남겼어요 → {path}")
    except Exception as e:
        print(f"[{now()}] (확인용) CGV 주소 목록 못 뽑음: {str(e)[:100]}")


RAW_SAVED = set()    # 이번 실행에서 이미 남긴 원문 종류


def dump_raw(kind, text):
    """12/21 깅이 "원문 더 뒤져보자": CGV 응답 원문을 종류마다 한 번씩 화면기록에 남긴다 (요청 없음, 이미 받은 것만).
    예매요청기록은 응답을 3,000자에서 잘라 뒤쪽 항목을 못 봤다. 실패해도 감시는 그대로."""
    import os
    if kind in RAW_SAVED or not text:
        return
    RAW_SAVED.add(kind)
    try:
        os.makedirs("화면기록", exist_ok=True)
        path = os.path.join("화면기록", f"CGV_{datetime.datetime.now():%Y%m%d_%H%M%S}_{kind}.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(hide_private(text)[:1_500_000])
        print(f"[{now()}] (확인용) CGV 응답 원문({kind})을 남겼어요 → {path}")
    except Exception as e:
        print(f"[{now()}] (확인용) CGV 응답 원문({kind}) 못 남김: {str(e)[:100]}")


def watch_cust(page):
    """사이트가 보내는 요청 주소의 custNo(회원 번호)를 한 번 읽어 둡니다 (바로 잡기 요청에 필요)."""
    def grab(r):
        try:
            if CUST[0] is None and "custNo=" in r.url:
                m = re.search(r"[?&]custNo=(\d+)", r.url)
                if m:
                    CUST[0] = m.group(1)
            if "cusgdCd=" in r.url:           # 회원 등급 값 (좌석 화면이 보내는 주소에 있음. 못 보면 12/18 기록의 02)
                m = re.search(r"[?&]cusgdCd=(\w+)", r.url)
                if m:
                    CUSGD[0] = m.group(1)
                    if CUST[0]:
                        page.remove_listener("request", grab)
        except Exception:
            pass
    try:
        page.on("request", grab)
    except Exception:
        pass


PRE_HELD = [None]        # 좌석표를 받자마자 크롬 안에서 보낸 잡기 요청의 답 (SEAT_JS의 held)


def show_site(show):
    """이 회차의 극장 번호. 용산 상영표에는 '씨네드쉐프 용산'(P013) 회차도 섞여 오는데 관 번호는 용산(0013) 것과 겹친다.
    (2027-01-01: LUX관 30석을 0013으로 물어 204석짜리 1관 좌석표를 받고, 1관 자리를 잡았다)"""
    return str(show.get("siteNo") or THEATERS[0]["site_no"])


def raw_key(show, d=None):
    """창 안에 둔 좌석표(__pdSeatRaw·__pdSeatPre)의 이름. SEAT_JS·API_PRE_JS의 k와 같아야 한다."""
    return f"{show_site(show)}_{d or show['scnYmd']}_{show.get('scnsNo')}_{show.get('scnSseq')}"


def hold_body(show):
    """잡기 요청에서 좌석을 뺀 나머지"""
    return {"coCd": "A420", "bymd": "", "mbltNo": "", "siteNo": show_site(show), "scnYmd": show["scnYmd"],
            "scnsNo": show["scnsNo"], "scnSseq": str(show["scnSseq"]), "movAtktNo": "", "custNo": CUST[0],
            "cusgdCd": CUSGD[0], "nmbrCrtfNo": "", "smsCrtfSno": "", "sachlCd": "10", "atktChnlCd": "03",
            "sachlTypCd": "01", "rtctlScopCd": "08"}


def seat_gone(res):
    """잡기 요청의 답이 '이미 다른 고객이 예매 중인 좌석'인지 (12/24 10:36 실제 답: 상태 422, statusCode -1)."""
    try:
        return "이미 다른 고객이 예매" in str(json.loads(res.get("text") or "").get("statusMessage"))
    except Exception:
        return False


def direct_hold(page, show, seats):
    """자리 잡기 요청을 바로 한 번 보냅니다. 잡혔으면 True (HELD에 적어 둠), 아니면 False (화면으로 진행).
    이미 남이 잡은 자리라고 하면 SeatGone (화면으로 다시 해도 같은 답이라 바로 감시로 돌아간다)."""
    pre, PRE_HELD[0] = PRE_HELD[0], None
    if not DIRECT_HOLD or DIRECT_OFF[0]:
        return False
    if not CUST[0]:
        try:        # 아직 주소에서 못 읽었으면 창 저장소에서 한 번 찾아본다
            CUST[0] = page.evaluate(CUST_JS) or None
        except Exception:
            pass
    if not CUST[0] or any(not s.get(k) for s in seats for k in ("sb", "area", "zone", "no_s", "row", "loc")):
        print(f"[{now()}] ⚡ (바로 잡기) 건너뜀: {'회원 번호를 아직 못 읽음' if not CUST[0] else '좌석 값이 모자람'} → 화면으로 해요")
        return False
    body = {**hold_body(show),
            "seatPrmpDataList": [{"seatRowNm": s["row"], "seatNo": s["no_s"], "seatLocNo": s["loc"],
                                  "sbordNo": s["sb"], "seatAreaNo": s["area"], "szoneNo": s["zone"]} for s in seats]}
    names = ", ".join(seat_name(s) for s in seats)
    try:
        if pre and pre["sig"] == ((show["scnYmd"], show["scnSseq"]), tuple(s["loc"] for s in seats)):   # 회차까지 같아야 그 답
            res = pre
            print(f"[{now()}] ⚡ (바로 잡기) {names}: 좌석표({pre.get('map_ms')}ms)를 받고 {pre.get('gap_ms')}ms 만에 크롬 안에서 보냈어요"
                  + (f" (좌석표는 {pre['early_ms']}ms 먼저 청함)" if pre.get("early_ms") else ""))
        else:
            res = page.evaluate(HOLD_JS, body)
        if login_refused(res):
            LOGIN_BAD[0] = True
            print(f"[{now()}] ⚡ (바로 잡기) CGV가 로그인을 안 받아 줬어요 ({res.get('ms')}ms, 상태 {res.get('status')}) → CGV 화면 방식으로 한 번 더 보내요")
            again = page.evaluate(HOLD_SITE_JS, body)
            if again:
                res = again
                LOGIN_BAD[0] = again.get("status") != 200      # 자리가 이미 나간 것일 수도 있어 다시 로그인하기 전에 login_check로 확인
        data = (json.loads(res["text"]).get("data") or {}) if res.get("status") == 200 else {}
    except Exception as e:
        print(f"[{now()}] ⚡ (바로 잡기) {names} → 요청 실패 ({str(e)[:80]}) → 화면으로 해요")
        return False
    got = {x.get("seatLocNo") for x in data.get("reservedSeatDataList") or []}
    if seat_gone(res):
        print(f"[{now()}] ⚡ (바로 잡기) {names} → 남이 먼저 잡았어요 ({res.get('ms')}ms, 상태 {res.get('status')}) → 바로 감시로 돌아가요")
        raise SeatGone(f"{names} 자리는 CGV에 요청이 닿았을 때 이미 다른 사람이 예매 중이었어요.")
    if str(data.get("resultCode")) != "0" or not data.get("movAtktNo") or got != {s["loc"] for s in seats}:
        print(f"[{now()}] ⚡ (바로 잡기) {names} → 안 잡힘 ({res.get('ms')}ms, 상태 {res.get('status')}, "
              f"답: {hide_private(res.get('text') or '')[:200]}) → 화면으로 해요")
        return False
    raw = None
    try:
        raw = page.evaluate("k => (window.__pdSeatRaw && window.__pdSeatRaw.get(k)) || null",
                            raw_key(show))
    except Exception:
        pass
    until = str(data.get("seatTempPrmpLimitDt") or "")
    HELD[0] = {"locs": {s["loc"] for s in seats}, "resp": res["text"], "raw": raw, "until": until, "names": names,
               "seq": str(show["scnSseq"]), "scns": str(show["scnsNo"]), "site": show_site(show)}
    bmark(f"바로 잡기({res.get('ms')}ms)")
    print(f"[{now()}] ⚡ (바로 잡기) {names} → 잡았어요 ({res.get('ms')}ms"
          + (f", {until[8:10]}:{until[10:12]}:{until[12:14]}까지" if len(until) >= 14 else "") + ") → 화면을 이어 가요")
    return True


def held_routes(page, on):
    """잡은 자리로 화면을 이어 가는 동안: 좌석표는 잡기 전 것을, 같은 자리의 잡기 요청에는 받은 응답을 돌려줍니다."""
    pats = ("**/api/v1/booking/searchIfSeatData**", "**/api/v1/content/seatTemp/seatTempPrmp**",
            "**/api/v1/booking/searchMovScnInfo**")
    if not on:
        for pat in pats:
            try:
                page.unroute(pat)
            except Exception:
                pass
        return
    h = HELD[0]

    def seat_data(route):
        try:
            if h.get("raw"):
                return route.fulfill(status=200, content_type="application/json", body=h["raw"])
        except Exception:
            pass
        route.fallback()

    def prmp(route):
        try:
            want = {x.get("seatLocNo") for x in json.loads(route.request.post_data or "{}").get("seatPrmpDataList") or []}
            if want == h["locs"]:
                h["used"] = True
                return route.fulfill(status=200, content_type="application/json", body=h["resp"])
        except Exception:
            pass
        route.fallback()
    def scn_info(route):
        # 내가 잡아서 남은 좌석이 0이 된 회차를 화면이 '매진'으로 막지 않게, 잡은 수만큼 더해 보여 준다 (미확인: 12/18)
        try:
            resp = route.fetch()
            j = json.loads(resp.text())
            for x in j.get("data") or []:
                if (str(x.get("scnSseq")) == h["seq"] and str(x.get("scnsNo")) == h["scns"]
                        and str(x.get("siteNo") or h["site"]) == h["site"] and x.get("frSeatCnt") is not None):
                    x["frSeatCnt"] = str(int(x["frSeatCnt"]) + len(h["locs"]))
            return route.fulfill(status=resp.status, content_type="application/json", body=json.dumps(j, ensure_ascii=False))
        except Exception:
            pass
        try:
            route.fallback()
        except Exception:
            pass
    page.route(pats[0], seat_data)
    page.route(pats[1], prmp)
    page.route(pats[2], scn_info)


def book(page, th, show, seats, *a, **k):
    """자리를 잡으러 갑니다. '바로 잡기'가 켜져 있으면 요청을 먼저 한 번 보내고, 화면은 그 뒤에 이어 갑니다."""
    BOOK_T[0] = time.time()
    BOOK_MARKS.clear()
    if FOUND_T[0]:
        BOOK_MARKS.append(f"(발견→진입 {BOOK_T[0] - FOUND_T[0]:.2f}" + (f", {FOUND_NOTE[0]}" if FOUND_NOTE[0] else "") + ")")
        FOUND_T[0] = None
    FOUND_NOTE[0] = ""
    HELD[0] = None
    if direct_hold(page, show, seats):
        try:
            held_routes(page, True)
        except Exception as e:
            print(f"[{now()}] ⚡ (바로 잡기) 화면 이어 가기 준비 실패: {str(e)[:100]}")
    try:
        return book_ui(page, th, show, seats, *a, **k)
    except BaseException as e:
        if HELD[0] and not HELD[0].get("done") and not isinstance(e, (KeyboardInterrupt, SystemExit)):
            h = HELD[0]
            DIRECT_OFF[0] = True
            u = h["until"]
            msg = (f"⚠ CGV 바로 잡기: {h['names']} 자리는 잡았는데 화면을 결제까지 이어 가지 못했어요 ({str(e)[:120]}). "
                   + (f"자리는 {u[8:10]}:{u[10:12]}쯤 풀려요. " if len(u) >= 14 else "자리는 몇 분 뒤 풀려요. ")
                   + "이번 실행에선 바로 잡기를 끄고 예전 방식으로 해요.")
            print(f"\n[{now()}] {msg}")
            try:
                telegram(msg)
            except Exception:
                pass
        raise
    finally:
        if HELD[0]:
            held_routes(page, False)
            HELD[0] = None


def book_ui(*a, **k):
    NET[0] = NetWatch(a[0] if a else k["page"])
    try:
        return _book(*a, **k)
    except BaseException:
        if BOOK_MARKS:
            print(f"[{now()}] {bmarks_line()} (중간에 멈춤)")
        raise
    finally:
        NET[0].close()
        NET[0].dump(BOOK_T[0])
        NET[0] = None


def _book(page, th, show, seats, reason="취소표", all_seats=None, prime_only=False):
    """극장별 예매 화면에서 바로 회차를 눌러 결제하기까지 진행합니다.
    (확인한 실제 흐름: 회차 -> 일반 N -> 선택 -> 좌석 -> 선택완료 -> 'N원 결제하기'
     -> '결제 전 확인해 주세요' 안내창. 이 시점에 좌석이 '진행' 상태로 잡힙니다.)"""
    d = show["scnYmd"]
    hhmm = f"{show['scnsrtTm'][:2]}:{show['scnsrtTm'][2:]}"
    names = ", ".join(seat_name(s) for s in seats)
    for s in seats:   # 안전장치: 장애인석이 섞여 있으면 진행 안 함
        if is_wheel(s):
            raise RuntimeError(f"장애인석 {seat_name(s)}이 포함돼 있어 진행하지 않아요.")
    print(f"\n[{now()}] ▶ 예매 진입: {th['name']} {d[4:6]}/{d[6:]} {hhmm} {show.get('sbtdivNm', '')} / 좌석 {names}")

    ensure_view(page, th, d)
    bmark("화면준비")

    # 1) 회차 클릭
    hall = show.get("expoScnsNm") or show.get("scnsNm") or ""
    args = {"movie": MOVIE_KEYWORD, "screen": SCREEN_KEYWORD, "hall": hall, "hhmm": hhmm, "click": False}
    deadline = time.time() + 8
    while True:
        found = page.evaluate(FIND_TIME_JS, args)
        if found == "ok":
            break
        if found == "soldout":       # 그 사이 매진돼서 회차 버튼이 눌러지지 않아요
            raise SeatTaken(f"{hhmm} 회차가 그 사이 매진됐어요")
        if time.time() > deadline:
            raise RuntimeError(f"{hhmm} 회차 버튼을 찾지 못했어요.")
        page.wait_for_timeout(40)
    if page.evaluate(FIND_TIME_JS, {**args, "click": True}) == "soldout":
        raise SeatTaken(f"{hhmm} 회차가 그 사이 매진됐어요")
    try:
        page.wait_for_url("**/selectVisitorCnt**", timeout=15000, wait_until="commit")   # 화면이 다 로드될 때까지 안 기다림
    except Exception:
        if page.evaluate(FIND_TIME_JS, {**args, "click": False}) == "soldout":
            raise SeatTaken(f"{hhmm} 회차가 그 사이 매진됐어요")
        raise
    bmark("인원화면")

    # 2) 일반 N명
    res = None
    deadline = time.time() + 8
    count_args = {"n": len(seats), "names": PERSON_LABELS}
    t_count = time.time()
    while time.time() < deadline:
        t_count = time.time()           # 누른 때 (이 evaluate 안에서 버튼을 누름)
        res = page.evaluate(SELECT_COUNT_JS, count_args)
        if res.get("ok"):
            break
        page.wait_for_timeout(25)       # 2026-12-09: 250 → 40, 12-10: 40 → 25 (확인 간격만 줄임)
    if not res or not res.get("ok"):
        dump_debug(page, "visitor")
        raise RuntimeError(f"일반 인원 버튼을 찾지 못했어요: {res}")
    bmark("인원선택")
    # 인원 수가 사이트에 반영될 때까지: 예전엔 그냥 300ms 기다렸는데(12/10 08:16엔 모자라서 좌석창이 0명으로 열림),
    # 이제 누른 뒤 사이트 요청(/api/)이 다 끝날 때까지 본다 (최소 0.08초, 최대 1초. 어떤 요청을 기다렸는지 ⏱ 줄에 남김)
    _, quiet = wait_settled(page, t_count)
    count_reqs = NET[0].since(t_count) if NET[0] else []
    bmark(("인원반영" if quiet else "인원반영(시간끝)") + (f"[{', '.join(count_reqs)}]" if count_reqs else ""))

    # 3) 좌석 배치도 열기. 좌석창이 인원을 0명으로 인식하면 바로 닫고 다시 연다
    #    (2026-12-10: 예전엔 0명이면 2초 기다리고 닫은 뒤 1초 쉬고 다시 열어서 3초 넘게 잃었다 → 이제 0.5초 안팎)
    info = None
    reopen = 0
    for attempt in range(4):
        click_text(page, "선택")
        deadline = time.time() + 8          # 배치도가 뜰 때까지
        while time.time() < deadline:
            info = page.evaluate(SEAT_MAP_INFO_JS)
            if info["count"] > 0:
                break
            page.wait_for_timeout(25)
        grace = time.time() + (0.3 if attempt == 0 else 0.6)    # 인원 숫자가 좌석보다 늦게 뜰 때를 위한 짧은 여유
        while info and info["count"] > 0 and info["people"] != len(seats) and time.time() < grace:
            page.wait_for_timeout(25)
            info = page.evaluate(SEAT_MAP_INFO_JS)
        if info and info["count"] > 0 and info["people"] == len(seats):
            break
        if attempt == 3:
            break
        if attempt == 0 and info and info["count"] > 0:
            # 2026-12-18 09:55: 인원 요청이 다 끝났는데도 0명으로 열려, 다시 여느라 2초를 잃고 H28·H29를 놓쳤다.
            # 다시 열기 전에 원인 확인용 HTML만 빨리 남기고(화면 사진은 느려서 안 찍음),
            # 고른 좌석을 한 번 눌러 본다. 선택 표시가 뜨면 인원 숫자만 늦게 뜬 것이라 그대로 진행한다.
            t_try = time.time()
            quick_html(page, "인원0명")
            tgt = next((s for s in seats if s["loc"] in set(info["enabled"])), None)
            got = False
            if tgt:
                before = len(page.evaluate(ACTIVE_SEATS_JS))
                r = page.evaluate(CLICK_SEAT_JS, tgt["loc"])
                if r.get("ok"):
                    got = len(wait_active_more(page, before, 300)) > before
                if not got:
                    closed = page.evaluate(CLOSE_PEOPLE_POPUP_JS)
                    if closed:
                        print(f"[{now()}] 인원 안내창 닫음: {closed}")
            people_now = page.evaluate(SEAT_MAP_INFO_JS)["people"]
            print(f"\n[{now()}] 좌석창 인원 {info['people']}명 → 좌석 {seat_name(tgt) if tgt else '(고른 자리 이미 없음)'} "
                  f"한 번 눌러 봄: {'선택됨 → 그대로 진행' if got else '안 됨 → 다시 열기'} "
                  f"({time.time() - t_try:.2f}초, 지금 인원 {people_now}명)")
            if got:
                bmark("인원0명인데 좌석 눌림")
                info["people"] = len(seats)
                break
        reopen += 1
        st = page.evaluate(COUNT_STATE_JS, count_args)
        print(f"\n[{now()}] 좌석창 인원 {info and info['people']}명 → 바로 다시 열기 ({reopen}번째, "
              f"인원 버튼 {'눌린 모양' if st.get('sel') else '안 눌린 모양' if st.get('sel') is False else '못 찾음'}"
              f", 인원 뒤 요청: {', '.join(count_reqs) or '없음'})")
        page.evaluate(CLOSE_SEAT_MAP_JS)
        end = time.time() + 1.0             # 좌석창이 닫힐 때까지 (최대 1초)
        while time.time() < end and page.evaluate(SEAT_MAP_OPEN_JS):
            page.wait_for_timeout(25)
        if attempt >= 1 and st.get("sel") is False:
            # 두 번 열어도 0명이고 인원 버튼도 안 눌린 모양이면 인원을 다시 누른다 (첫 클릭이 안 먹은 경우)
            r2 = page.evaluate(SELECT_COUNT_JS, count_args)
            print(f"[{now()}] 인원 버튼 다시 누름: {r2}")
        wait_settled(page, time.time(), min_ms=50, max_ms=800)
    if not info or info["count"] == 0 or info["people"] != len(seats):
        dump_debug(page, "seatmap")
        raise RuntimeError(f"좌석 배치도가 제대로 열리지 않았어요 (인원 {info and info['people']}명).")
    bmark(f"배치도(다시 열기 {reopen}번)" if reopen else "배치도")

    # 고른 자리가 지금 화면에서 못 누르는 자리면(한 칸 띄우기 금지 등) 누를 수 있는 자리 중에서 다시 고르기
    enabled = set(info["enabled"])
    if HELD[0] and any(s["loc"] not in enabled for s in seats):
        # 바로 잡은 자리는 다른 자리로 바꾸지 않는다 (바꾸면 자리를 두 번 잡게 됨)
        raise RuntimeError("바로 잡은 자리가 배치도에서 눌러지지 않아요")
    if any(s["loc"] not in enabled for s in seats) and all_seats:
        usable = [x for x in all_seats if x["loc"] in enabled]
        new_pick, _ = pick_seats(usable, len(seats), prime_only=prime_only)
        if not new_pick:
            gone = ", ".join(seat_name(x) for x in seats if x["loc"] not in enabled)
            raise SeatTaken(f"배치도를 열었을 땐 {gone} 자리를 이미 다른 사람이 잡았고, 누를 수 있는 다른 연석이 없어요.")
        print(f"[{now()}] 좌석 다시 고름: {', '.join(seat_name(x) for x in seats)} → "
              f"{', '.join(seat_name(x) for x in new_pick)}")
        seats = new_pick
        names = ", ".join(seat_name(x) for x in seats)

    # 장애인석 최종 확인 (배치도에 표시된 것 기준)
    new_pref = set(info["pref"]) - EXCLUDE_LOCS
    if new_pref:
        EXCLUDE_LOCS.update(new_pref)
    for s in seats:
        if s["loc"] in EXCLUDE_LOCS:
            raise RuntimeError(f"{seat_name(s)}은 배치도상 장애인석이라 선택하지 않았어요. 다른 자리로 다시 시도해요.")

    # 4)~5) 좌석 클릭 -> 선택완료
    #    CGV 배치도는 2명일 때 한 자리만 눌러도 옆자리까지 2석이 자동으로 선택되고,
    #    이미 선택된 상태에서 또 누르면 선택이 풀려요. 그래서 '선택된 좌석 수'를 보면서 누릅니다.
    #    선택완료 때 "이미 다른 고객이 예매 중인 좌석" 창이 뜨면 [확인]을 누르고
    #    배치도에서 누를 수 있는 다른 프라임석으로 바로 다시 시도합니다 (최대 SEAT_PICK_TRIES번).
    # 배치도가 막 열렸을 땐 클릭이 안 먹을 수 있는데, 예전엔 그래서 늘 0.3초(100+200ms)를 쉬고 눌렀다.
    # 2026-12-10: 쉬지 않고 바로 누르고, 0.3초 안에 선택 표시가 안 뜨면 아래에서 다시 누른다.
    n = len(seats)
    taken = set()
    for pick_try in range(SEAT_PICK_TRIES):
        # 2명이면 한 자리만 눌러도 옆자리가 자동으로 같이 잡히는데, 원하지 않는 쪽 옆자리가 잡힐 수 있어요.
        # 그래서 '정확히 고른 2자리'가 선택됐는지 확인하고, 아니면 선택을 풀고 반대쪽 자리부터 다시 눌러요.
        want = {s["loc"] for s in seats}
        active = []
        for order in (list(seats), list(reversed(seats)), list(seats), list(reversed(seats))):
            for attempt in range(2):
                for s in order:
                    active = page.evaluate(ACTIVE_SEATS_JS)
                    if len(active) >= n:
                        break
                    if any(a["loc"] == s["loc"] for a in active):
                        continue
                    r = page.evaluate(CLICK_SEAT_JS, s["loc"])
                    if not r.get("ok"):
                        if r.get("why") == "장애인석":
                            EXCLUDE_LOCS.add(s["loc"])
                        raise RuntimeError(f"{seat_name(s)} 선택 실패: {r.get('why')}")
                    wait_active_more(page, len(active), 300)   # 2026-12-10: 고정 150ms → 선택 표시가 뜨면 바로
                active = page.evaluate(ACTIVE_SEATS_JS)
                if len(active) >= n:
                    break
                page.wait_for_timeout(150)   # 클릭이 안 먹었으면 잠깐 기다렸다가 다시 (12/9: 500 → 250, 12/10: → 150)
            if {a["loc"] for a in active} == want:
                break
            if active:
                print(f"\n[{now()}] 원하지 않는 자리가 선택됨 {[a['name'] for a in active]} → 풀고 다시 선택")
            for _ in range(6):               # 선택 모두 풀기
                active = page.evaluate(ACTIVE_SEATS_JS)
                if not active:
                    break
                page.evaluate(CLICK_SEAT_JS, active[0]["loc"])
                page.wait_for_timeout(250)
            active = page.evaluate(ACTIVE_SEATS_JS)
        if {a["loc"] for a in active} != want:
            dump_debug(page, "seat_select")
            raise RuntimeError(f"고른 2연석({', '.join(seat_name(s) for s in seats)})이 정확히 선택되지 않아 진행하지 않아요 "
                               f"(지금 {[a['name'] for a in active]})")
        if prime_only and not all(a.get("prime") for a in active):
            raise RuntimeError(f"자동 선택된 좌석에 일반석이 섞여 있어 진행하지 않아요: {[a['name'] for a in active]}")
        if any(a["pref"] or a["loc"] in EXCLUDE_LOCS for a in active):
            raise RuntimeError(f"자동 선택된 좌석에 장애인석이 섞여 있어 진행하지 않아요: {[a['name'] for a in active]}")
        names = ", ".join(a["name"] for a in active)
        bmark("좌석선택")
        print(f"[{now()}] 선택된 좌석: {names}")

        try:
            click_text(page, "선택완료", timeout=4)
        except RuntimeError:
            dump_debug(page, "seat_select")
            raise RuntimeError("좌석을 눌렀는데 선택완료가 활성화되지 않았어요.")

        # 결과 기다리기: 결제하기 버튼이 활성화되면 성공 / '이미 예매 중' 창이면 다른 자리로
        result = None
        deadline = time.time() + 10
        while time.time() < deadline:
            result = page.evaluate(AFTER_SELECT_DONE_JS)
            if result in ("ok", "taken"):
                break
            if page_state(page).get("netfunnel"):
                deadline = time.time() + 10      # 대기열 화면이면 더 기다려요
            page.wait_for_timeout(40)
        bmark(f"선택완료({result})")
        if result == "ok":
            break
        if result != "taken":
            dump_debug(page, "after_select_done")
            st = page_state(page)
            raise RuntimeError(f"선택완료 후 결제하기 버튼이 안 나왔어요 → {st.get('url')} / 팝업: {st.get('modals')}")

        if HELD[0]:
            page.evaluate(CLOSE_TAKEN_POPUP_JS)
            raise RuntimeError("바로 잡은 자리인데 [선택완료]에서 '이미 예매 중'이 떴어요")
        # 다른 사람이 먼저 잡은 자리
        taken.update(a["loc"] for a in active)
        page.evaluate(CLOSE_TAKEN_POPUP_JS)
        print(f"[{now()}] ✋ {names}: 다른 사람이 먼저 예매 중 → 다른 자리 찾는 중")
        page.wait_for_timeout(500)
        info = page.evaluate(SEAT_MAP_INFO_JS)
        enabled = set(info["enabled"]) - taken
        usable = [x for x in (all_seats or []) if x["loc"] in enabled]
        new_pick, _ = pick_seats(usable, n, prime_only=prime_only)
        if not new_pick:
            raise SeatTaken(f"{names}은(는) 다른 사람이 먼저 예매 중이고, 조건에 맞는 남은 자리가 없어요.")
        seats = new_pick
        print(f"[{now()}] 다시 시도: {', '.join(seat_name(x) for x in seats)}")
    else:
        raise SeatTaken("고른 자리마다 다른 사람이 먼저 예매 중이었어요.")

    # 6) 'N원 결제하기'
    pay = click_text(page, "결제하기", exact=False, timeout=8)
    wait_through_queue(page)
    deadline = time.time() + 8
    while time.time() < deadline and not page.evaluate(CONFIRM_SHEET_JS):
        page.wait_for_timeout(40)
    sheet = page.evaluate(CONFIRM_SHEET_JS)
    bmark("결제하기")
    print(f"[{now()}] ✅ '{pay.get('text')}' 클릭 완료"
          + (" → '결제 전 확인해 주세요' 안내창 (좌석 잡힘)" if sheet else f" → {page.url}"))
    print(f"[{now()}] {bmarks_line()}")
    if HELD[0]:
        HELD[0]["done"] = True      # 결제 직전까지 이어 갔음 (이 뒤의 문제는 바로 잡기 탓이 아님)
        print(f"[{now()}] ⚡ (바로 잡기) 화면 이어 가기 성공"
              + ("" if HELD[0].get("used") else " (화면이 잡기 요청을 따로 보내지 않았어요)"))
    if NET[0]:
        NET[0].dump(BOOK_T[0])      # 좌석을 잡은 뒤, 크롬이 닫히기 전에 응답까지 읽어 둔다 (12/18: 끝난 뒤엔 응답을 못 읽었음)
    BOOK_MARKS.clear()      # 뒤(토스 QR 등)에서 멈춰도 같은 줄을 또 남기지 않게

    if not sheet:
        dump_debug(page, "after_pay")
        raise RuntimeError("결제하기를 눌렀는데 '결제 전 확인' 안내창이 안 떴어요.")

    seat_line = (f"{th['name']} · {MOVIE_KEYWORD} {hall} ({show.get('sbtdivNm', '')})\n"
                 f"{int(d[4:6])}/{int(d[6:])} {hhmm} · 일반 {len(seats)}명\n좌석: {names}")
    if not GO_TO_TOSS_QR:
        telegram(f"🎟 CGV 결제 직전 도착! ({reason})\n{seat_line}\n"
                 f"컴퓨터에서 '결제 전 확인' 창의 [결제하기]를 누르고 결제를 마무리하세요!")
        return "sheet"

    return pay_with_toss(page, reason, seat_line, len(seats))


# ------------------------------ 메인 ------------------------------
def keep_awake(on=True):
    """윈도우에서 프로그램 실행 중에는 절전 모드로 안 들어가게 합니다. 화면 끄기는 그대로 허용."""
    if not KEEP_AWAKE:
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if on else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
        if on:
            print(f"[{now()}] 절전 방지 켜짐 (화면은 꺼져도 감시는 계속돼요)")
    except Exception:
        pass


def launch(p):
    """CGV 전용 크롬을 연다."""
    kwargs = dict(user_data_dir=PROFILE_DIR, headless=False, viewport={"width": 600, "height": 950},
                  locale="ko-KR",
                  chromium_sandbox=True,   # '--no-sandbox' 경고 제거
                  # 화면 잠금/최소화/다른 창에 가려져도 페이지가 멈추거나 느려지지 않게
                  args=["--disable-backgrounding-occluded-windows",
                        "--disable-renderer-backgrounding",
                        "--disable-background-timer-throttling"])
    if BROWSER_CHANNEL:
        kwargs["channel"] = BROWSER_CHANNEL
    try:
        ctx = p.chromium.launch_persistent_context(**kwargs)
    except Exception:
        kwargs.pop("channel", None)
        ctx = p.chromium.launch_persistent_context(**kwargs)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.on("dialog", lambda dlg: (print(f"\n[{now()}] 알림창: {dlg.message}"), dlg.accept()))
    return ctx, page


def query(job):
    """CGV 탭의 [불러오기]·[좌석 배치 보기]: 크롬을 잠깐 열어 목록만 가져오고 닫는다."""
    import cgv_gui
    with sync_playwright() as p:
        ctx, page = launch(p)
        try:
            KEEP_LOGIN["id"] = revive_login(ctx)      # 적어 둔 로그인이 있을 때만 (여기서도 크롬을 닫으면 로그인이 지워진다)
            safe_goto(page, CINEMA_URL)
            if job["mode"] == "seatmap":
                return cgv_gui.seat_map(page, job["site_no"], job["screen"])
            return cgv_gui.catalog(page, job.get("site_no"))
        finally:
            keep_login(ctx, 0)
            ctx.close()


def stop_blocked(page, why):
    """CGV가 이용 제한 화면으로 막았을 때: 계속 두드리면 차단이 길어질 수 있어 감시를 멈추고 알립니다.
    2026-12-17 회사 PC: 0.75초 간격으로 5시간 20분 조회한 뒤 403 → 20분 넘게 30초마다 다시 시도만 했다."""
    print(f"\n[{now()}] ⛔ CGV가 이 컴퓨터의 접속을 막았어요 ({why}). 감시를 멈출게요.")
    try:
        import traceback
        log_detail(f"  화면: {page_state(page)}\n" + traceback.format_exc())
    except Exception:
        pass
    telegram("⛔ CGV가 '비정상 접속'으로 이용을 제한해서 감시를 멈췄어요. "
             "한동안 이 컴퓨터에서 CGV에 접속하지 말고, 풀린 뒤 다시 켜 주세요.")
    popup("CGV가 '비정상적으로 접속했다'며 이용을 제한했어요.\n"
          "계속 접속하면 차단이 길어질 수 있어서 감시를 멈췄어요.\n\n"
          "한동안 기다렸다가 크롬에서 cgv.co.kr이 정상으로 열리면 다시 켜 주세요.\n"
          "오래 안 풀리면 고객센터(1544-1122)에 문의해 주세요.")


def main(chosen=None, jobs=None):
    if chosen is None:              # 이 파일을 직접 실행한 경우: 마지막에 저장한 설정 그대로
        from cgv_gui import decrypt_pw
        chosen = load_settings()
        chosen.update(login_pw=decrypt_pw(chosen.get("login_pw_enc", "")), save_login=bool(chosen.get("login_id")))
    keep_awake(True)
    with sync_playwright() as p:
        ctx, page = launch(p)
        watch_cust(page)
        ctx.on("close", lambda *_: BROWSER_CLOSED.__setitem__("v", True))
        if chosen.get("save_login") and chosen.get("login_id"):
            KEEP_LOGIN["id"] = chosen["login_id"]
            revive_login(ctx, chosen["login_id"])
        else:
            forget_login()
        safe_goto(page, CINEMA_URL)
        jobs = jobs or [chosen]
        for s in jobs[1:]:
            print(f"[{now()}] 함께 감시: {s['theater_name']} / '{s['movie_keyword']}' {s['screen_keyword'] or '(전체 상영관)'} / "
                  f"{', '.join(d[4:6] + '/' + d[6:] for d in s['dates'])}")
        apply_settings(chosen)
        ensure_login(page)            # 극장별 예매 화면 + 첫 날짜까지 열어 둠
        resolve_site_nos(page)        # 극장 번호가 비어 있는 극장(의정부) 번호 확인
        dump_api_list(page)
        dump_js_files(page)
        if TELEGRAM_TEST_ON_START:
            mode = " [테스트 모드]" if TEST_MODE else ""
            names = " / ".join(f"{s['movie_keyword']} {s['screen_keyword']}".strip() for s in jobs)
            if note(f"✅ CGV {names} 감시를 시작했어요{mode}. "
                        f"결제 화면까지 가면 여기로 알려드릴게요."):
                print(f"[{now()}] 텔레그램 테스트 알림 전송 완료")
        if TEST_MODE and TEST_START_DELAY_SEC:
            print(f"\n[테스트] {TEST_START_DELAY_SEC}초 뒤에 예매를 시도해요. 지금 Win+L로 화면을 잠그고 휴대폰 텔레그램을 보세요.")
            for left in range(TEST_START_DELAY_SEC, 0, -5):
                print(f"\r[테스트] {left}초 남음...   ", end="", flush=True)
                time.sleep(5)
            print()
            open_cinema_page(page)
        page_opened_at = time.time()

        th = THEATERS[0]
        site = th["site_no"]
        # 감시 목록의 항목마다 따로 갖는 기록:
        #   known (날짜, 회차) -> 마지막 잔여석 수 / tried (회차, 좌석) -> 시도 횟수 / recheck 좌석을 다시 볼 회차
        #   cache (날짜, 회차) -> 마지막 좌석 판정 / opened 상영표가 열린 날짜 / announced 회차를 알린 날짜
        #   signal 신호용 날짜 중 영화가 뜬 것 / summary 상태 줄 / center 중앙 블럭 / done 결제 건수
        states = [{"known": {}, "tried": {}, "recheck": set(), "cache": {}, "opened": set(), "announced": set(), "looked": set(),
                   "signal": set(), "summary": {}, "center": {}, "warned": set(), "done": 0, "cycle": 0,
                   "reset": time.time(), "over": False} for _ in jobs]
        turn = -1
        errors = 0
        last_closed_reload = 0.0
        print(f"[{now()}] 감시 시작: {th['name']} {SCREEN_KEYWORD} / "
              f"{', '.join(d[6:] + '일' for d in DATES)} / 열 {'>'.join(ROW_PRIORITY)} / 중앙블럭 2연석 (Ctrl+C로 종료)\n")

        last_click = [time.time()]             # 시작 화면이 방금 날짜를 하나 띄웠어요
        resting = [False]                      # 쉬는 시간(REST_HOURS) 안인지
        rest_warm = [False]                    # 쉬는 시간이 끝나기 직전에 화면을 미리 새로 열어 뒀는지
        # (확인용, 12/21) CGV로 실제 나간 요청 수를 주소별로 세어 처음 10분 뒤, 그 뒤 1시간마다 적는다.
        # 요청을 더 보내지 않고 세기만 한다. 날짜 한 번 누를 때 화면이 몇 개를 보내는지 알아서 줄일 곳을 찾으려는 것.
        req_n, req_from, req_next = {}, [time.time()], [time.time() + 600]
        cache_hdr = [None, []]          # 상영표 응답 머리말(마지막으로 찍은 것), age 값들
        burst_off = [BURST_AT_SEC < 0]  # 한꺼번에 묻기가 한 번이라도 탈이 나면 이번 실행에선 끔
        burst_fail = [0]
        burst_tried = set()             # 한꺼번에 받은 것 중 이미 차례를 준 (극장, 날짜)
        burst_box, burst_done, burst_n = {}, [0.0], [0]   # 한꺼번에 받아 둔 상영표 (극장, 날짜) → (시각, 응답) / 마지막으로 한 때 / 횟수
        sweep_secs = []                 # 5분 넘겨 풀린 자리를 발견한 시각의 초 (확인용, 매분 풀리는 초가 맞는지)
        life_n = []                     # 풀린 좌석이 다시 잡히기까지 걸린 초 (확인용, 한 시간마다 요약)
        lat = {"상영표": [], "남은 수": [], "좌석표": []}   # CGV 답을 받는 데 걸린 초 (확인용, 한 시간마다 요약. 자리를 얼마나 늦게 보는지 알려고)
        gaps = {}                       # 날짜 → 같은 날짜를 다시 본 간격(초)들 (확인용)

        def pct(v, q):
            v = sorted(v)
            return v[min(len(v) - 1, int(len(v) * q))]

        hold_said = [None, 0.0, time.time()]    # 바로 잡기 준비 상태를 적었는지 / 마지막으로 찾아본 때 / 시작한 때

        def hold_ready():
            """바로 잡기는 회원 번호를 알아야 보낼 수 있다. 모르면 예전 화면 방식(1.5초~)으로 떨어지는데 지금까진 그걸 자리를
            발견한 순간에야 알았다 → 미리 확인해 기록에 남긴다 (12/23). CGV로 요청을 보내지 않고 창 저장소만 읽는다."""
            if not DIRECT_HOLD or hold_said[0] is True:
                return
            if not CUST[0] and time.time() - hold_said[1] > 30:
                hold_said[1] = time.time()
                try:
                    CUST[0] = page.evaluate(CUST_JS) or None
                except Exception:
                    pass
            if CUST[0]:
                hold_said[0] = True
                print(f"\n[{now()}] ⚡ 바로 잡기 준비됐어요 (회원 번호 확인)")
            elif hold_said[0] is None and time.time() - hold_said[2] > 90:
                hold_said[0] = False
                print(f"\n[{now()}] ⚠ 바로 잡기 준비가 안 됐어요 (회원 번호를 아직 못 읽음). "
                      f"이대로면 자리를 봐도 화면 방식으로 느리게 잡아요. 화면을 새로 열 때마다 다시 찾아봐요.")

        def count_req(r):
            try:
                u = r.url
                if "cgv.co.kr" not in u:
                    return
                k = u.split("?")[0].rstrip("/").rsplit("/", 1)[-1][:40] if "/api/" in u else "(화면 파일)"
                req_n[k] = req_n.get(k, 0) + 1
            except Exception:
                pass

        def report_req():
            if time.time() < req_next[0]:
                return
            mins = max(1, round((time.time() - req_from[0]) / 60))
            top = sorted(req_n.items(), key=lambda kv: -kv[1])
            print(f"\n[{now()}] (확인용) 지난 {mins}분 동안 CGV로 나간 요청 {sum(req_n.values())}번: "
                  + ", ".join(f"{k} {v}" for k, v in top[:8]) + (f", 그 밖 {sum(v for _, v in top[8:])}" if len(top) > 8 else ""))
            req_n.clear()
            req_from[0], req_next[0] = time.time(), time.time() + 3600
            if cache_hdr[1]:
                ages = cache_hdr[1]
                print(f"[{now()}] (확인용) 상영표 age 값 {len(ages)}번 중 0이 아닌 것 {sum(1 for a in ages if a not in ('0', ''))}번, "
                      f"가장 큰 값 {max(ages, key=lambda a: int(a) if a.isdigit() else -1)}")
                cache_hdr[1].clear()
            if sweep_secs:
                cnt = {}
                for v in sweep_secs:
                    cnt[v] = cnt.get(v, 0) + 1
                print(f"[{now()}] (확인용) 5분 넘겨 풀린 자리를 발견한 초 {len(sweep_secs)}건: "
                      + ", ".join(f"{k}초×{v}" for k, v in sorted(cnt.items()))
                      + (f" / 한꺼번에 묻기 {burst_n[0]}번" if burst_n[0] else ""))
                sweep_secs.clear()
            if life_n:
                b = [0, 0, 0, 0, 0]
                for v in life_n:
                    b[0 if v < 5 else 1 if v < 10 else 2 if v < 30 else 3 if v < 120 else 4] += 1
                print(f"[{now()}] (확인용) 풀린 좌석이 다시 잡히기까지 {len(life_n)}건: 5초 안 {b[0]}, 5~10초 {b[1]}, "
                      f"10~30초 {b[2]}, 30초~2분 {b[3]}, 2분 넘게 {b[4]} (좌석을 다시 보는 간격만큼 오차 있음)")
                life_n.clear()
            if lat["상영표"]:
                print(f"[{now()}] (확인용) CGV 답 걸린 시간: " + " / ".join(
                    f"{k} 중간 {pct(v, 0.5):.2f}초·느린 5% {pct(v, 0.95):.2f}초·가장 느림 {max(v):.2f}초 ({len(v)}번)"
                    for k, v in lat.items() if v))
                for v in lat.values():
                    v.clear()
            if gaps:
                print(f"[{now()}] (확인용) 같은 날짜를 다시 본 간격: " + " / ".join(
                    f"{int(k[6:])}일 평균 {sum(v) / len(v):.2f}초·긴 5% {pct(v, 0.95):.2f}초·가장 김 {max(v):.1f}초"
                    for k, v in sorted(gaps.items()) if v))
                gaps.clear()

        try:
            page.context.on("request", count_req)
        except Exception:
            pass
        err_times, slow_until = [], [0.0]      # 오류가 잦으면 잠시 천천히 (아래 except)

        def paced_refresh(page, th, d):
            """날짜 버튼을 누를 때마다 직전 클릭과 POLL_SEC초 간격을 둡니다 (19 -1초- 20 -1초- 19 ...).
            오류가 잦아 천천히 하는 중이면 SLOW_POLL_SEC 이상."""
            gap = max(POLL_SEC, SLOW_POLL_SEC) if time.time() < slow_until[0] else POLL_SEC
            wait = gap - (time.time() - last_click[0])
            if wait > 0:
                page.wait_for_timeout(int(wait * 1000))
            last_click[0] = time.time()          # 클릭 시점 기준 (응답 기다리는 시간은 간격에 포함)
            return refresh(page, th, d)

        def paced_api(page, th, d, pre=None):
            """날짜 버튼이 아직 없는(안 열린) 날짜의 상영표를 화면을 거치지 않고 직접 물어봅니다 (12/18 깅이).
            날짜 버튼 누르기와 같은 간격(POLL_SEC)을 지켜요. 주소는 설정 화면(cgv_gui)이 상영표를 받을 때 쓰는 것과 같아요."""
            t_ask = time.time()
            url_of = lambda x: ("/api/v1/booking/searchMovScnInfo?coCd=A420"                     # noqa: E731
                                f"&siteNo={th['site_no']}&scnYmd={x}&rtctlScopCd=08")
            box_key = (th["site_no"], d)
            r = None
            from_box = False
            if box_key in burst_box and time.time() - burst_box[box_key][0] < 1.5:
                r = burst_box.pop(box_key)[1]          # 방금 한꺼번에 받아 둔 것 (요청 없음)
                from_box = True
            slow = time.time() < slow_until[0]
            gap = max(POLL_SEC, SLOW_POLL_SEC) if slow else POLL_SEC
            if r is None and not slow:
                # 매분 자리가 한꺼번에 풀리는 초가 다가왔으면 그때까지 기다렸다가 열린 날짜를 한꺼번에 묻는다.
                t_next = max(time.time(), last_click[0] + gap)
                tgt = burst_target(t_next, burst_done[0])
                ds = [x for x in DATES if x in st.get("btn", ()) and x not in st.get("past", ())]
                if tgt is not None and d in ds and len(ds) > 1 and not burst_off[0]:
                    try:
                        if tgt > time.time():
                            page.wait_for_timeout(int((tgt - time.time()) * 1000))
                        burst_done[0] = tgt
                        t_b = t_ask = time.time()
                        res = page.evaluate(API_BURST_JS, [url_of(x) for x in ds])
                        # 물은 날짜 수만큼 쉰다: 다음 요청은 (날짜 수 × 간격) 뒤 → 1분 요청 수는 그대로
                        last_click[0] = t_b + (len(ds) - 1) * gap
                        burst_box.clear()
                        burst_tried.clear()
                        for x, rx in zip(ds, res):
                            if rx.get("status") == 403 and is_block_text(rx.get("text") or ""):
                                raise Blocked("HTTP 403 이용 제한 화면")
                            if rx.get("status") == 200 and x != d:
                                burst_box[(th["site_no"], x)] = (time.time(), rx)
                        burst_n[0] += 1
                        if burst_n[0] == 1:
                            print(f"\n[{now()}] ⚡ 매분 {int(BURST_AT_SEC)}초쯤(결제 안 한 자리가 한꺼번에 풀리는 때)에는 "
                                  f"{len(ds)}날짜를 동시에 봐요 → 그 뒤 {len(ds) - 1}초는 쉬어서 요청 수는 그대로예요")
                        r = res[ds.index(d)]
                    except Blocked:
                        raise
                    except Exception as e:
                        if browser_gone(e):
                            raise
                        # 한꺼번에 묻기가 3번 안 되면 이번 실행에선 끄고 예전처럼 하나씩 묻는다 (직접 묻기 실패로 세지 않게)
                        burst_fail[0] += 1
                        burst_off[0] = burst_fail[0] >= 3
                        burst_box.clear()
                        r = None
                        print(f"\n[{now()}] (한꺼번에 묻기) 못 받았어요 {burst_fail[0]}/3: {str(e)[:120]}"
                              + (" → 이번 실행에선 하나씩 물어요" if burst_off[0] else ""))
            if r is None:
                wait = gap - (time.time() - last_click[0])
                if wait > 0:
                    page.wait_for_timeout(int(wait * 1000))
                last_click[0] = t_ask = time.time()
                pre = pre() if pre else None
                r = page.evaluate(API_PRE_JS, {"url": url_of(d), "pre": pre}) if pre else page.evaluate(API_STATUS_JS, url_of(d))
                pre_note(r, d)
            if r["status"] == 403 and is_block_text(r["text"]):
                raise Blocked("HTTP 403 이용 제한 화면")
            took = time.time() - t_ask
            if r.get("status") == 200 and not from_box:
                lat["상영표"].append(took)
            if r.get("status") == 0 or r.get("status", 0) >= 500:
                why = f"HTTP {r['status']}" if r.get("status") else str(r.get("text"))[:80]
                raise ServerSlow(f"{why}, {took:.1f}초 걸림")
            if took >= 3 and time.time() - slow_said[0] > 60:
                slow_said[0] = time.time()
                print(f"\n[{now()}] 🐢 CGV 답이 느려요: {d[6:]}일 상영표 {took:.1f}초 (그동안은 자리를 늦게 볼 수 있어요)")
            if r.get("status") == 200:
                dump_raw("상영표원문", r.get("text"))
            # 12/21: 상영표가 중간(Cloudflare·CGV 서버)에 몇 초씩 저장돼 나오는지 알아 두려고 응답 머리말을 남긴다 (요청 추가 없음).
            # 저장돼 나온다면 같은 날짜를 그보다 자주 물어도 새 소식이 없다는 뜻이라, 여러 날짜 순서를 정할 근거가 돼요.
            try:
                hd = {k: v for k, v in (r.get("headers") or {}).items() if k != "date"}
                sig_h = tuple(sorted((k, v) for k, v in hd.items() if k not in ("age", "etag", "last-modified")))
                if sig_h != cache_hdr[0]:
                    cache_hdr[0] = sig_h
                    print(f"[{now()}] (확인용) 상영표 응답 머리말: " + (", ".join(f"{k}={v}" for k, v in sorted(hd.items())) or "저장 관련 표시 없음"))
                if "age" in hd:
                    cache_hdr[1].append(hd["age"])
            except Exception:
                pass
            try:
                return json.loads(r["text"]).get("data") or []
            except ValueError:
                body = re.sub(r"\s+", " ", r["text"])[:160]
                raise RuntimeError(f"상영표 대신 다른 응답이 왔어요 (HTTP {r['status']}): {body!r}") from None

        def is_mine(x):
            return (MOVIE_KEYWORD in (x.get("movNm") or x.get("prodNm") or "") and hall_match(SCREEN_KEYWORD, x.get("scnsNm"))
                    and (not SUBTITLE_FILTER or x.get("sbtdivNm") == SUBTITLE_FILTER))

        def is_wanted(x, d):
            """우리가 자리를 보는 회차인가 (영화·관·시간대가 맞고 아직 안 지난 것)."""
            hhmm = str(x.get("scnsrtTm") or "")[:4]
            return is_mine(x) and time_tier(hhmm) is not None and not night_skipped(hhmm) and not too_soon(d, hhmm)

        def recheck_every(th, d):
            """이 날짜의 '전체 다시 보기'(보는 회차 좌석표를 모두 다시 받기)를 몇 번 볼 때마다 할지.
            작은 요청으로 '결제 중 수'까지 차례마다 보고(held_ok) 그 값이 좌석표와 맞는 것도 확인된(held_form) 날짜는
            FULL_RECHECK_HELD_X배 드물게 한다. 원하는 자리가 결제 중이거나(⏳) 👀로 알린 자리가 있는 동안은 예전 간격 그대로
            (풀림 예상 시각과 🔒 알림이 늦지 않게)."""
            base = every.get(d, FULL_RECHECK_EVERY)
            try:
                q = st.get("quick", {}).get((th["site_no"], d))
                if (FULL_RECHECK_HELD_X <= 1 or q is None or not q.held_ok() or not held_form(st)
                        or any(k[0] == d for k in st.get("hot", ())) or any(k[0] == d for k in st.get("miss_said", ()))):
                    return base
                if d not in st.setdefault("recheck_said", set()):
                    st["recheck_said"].add(d)
                    print(f"\n[{now()}] ⚡ {int(d[6:])}일은 남은 수와 결제 중 수를 차례마다 보고 있어서, 좌석표 전체 다시 받기를 "
                          f"{base}번에 한 번에서 {base * FULL_RECHECK_HELD_X}번에 한 번으로 줄여요 "
                          f"(수가 바뀌면 그때 바로 받는 건 그대로, 요청 수가 줄어요)")
                return base * FULL_RECHECK_HELD_X
            except Exception:
                return base

        def seat_pre(th, d, q, small):
            """(12/24) 남은 수 답을 받은 크롬이 그 자리에서 '바뀐 회차의 좌석표'를 먼저 청하게 할 거리 (PRE_SEAT, API_PRE_JS).
            파이썬이 이번 차례에 꼭 그 좌석표부터 청할 때만 만든다: 보는 회차를 다 알고 있고, 따로 다시 볼 회차가 없고,
            전체 다시 보기 차례가 아닐 때. 그 밖에는 None (예전과 똑같이 움직임)."""
            try:
                if not pre_seat_on() or not q.rows or q.mode != "켜짐":
                    return None
                known, recheck = st["known"], st["recheck"]
                if (st.get("visits", {}).get(d, 0) + 1) % recheck_every(th, d) == 0:
                    return None
                if any(k[0] == d for k in recheck) or any(k[0] == d for k in st.get("held_wait", ())):
                    return None
                rows = []
                for x in sorted(q.rows, key=lambda v: str(v["scnsrtTm"])):
                    hhmm = str(x["scnsrtTm"])[:4]
                    if time_tier(hhmm) is None or night_skipped(hhmm) or too_soon(d, hhmm):
                        continue
                    key = (d, x["scnSseq"])
                    off = q.offset(str(x["scnSseq"])) if small else 0
                    if key not in known or off is None:
                        return None
                    rows.append({"seq": str(x["scnSseq"]), "known": known[key], "off": off})
                if not rows or (small and any(q.offset(k) is None for k in q.full)):
                    return None
                return {"site": show_site(q.rows[0]), "d": d, "scns": q.rows[0]["scnsNo"], "small": bool(small),
                        "need": list(q.full), "rows": rows}
            except Exception:
                return None

        def pre_note(r, d):
            """좌석표를 먼저 청했는지·지난번 것을 못 썼는지 적어 둔다 (확인용, 처음 몇 번만)."""
            try:
                st["pre_key"] = r.get("early")
                if r.get("early"):
                    st["pre_n"] = st.get("pre_n", 0) + 1
                if r.get("unused"):
                    st["pre_lost"] = st.get("pre_lost", 0) + 1
                    if st["pre_lost"] <= 20:
                        print(f"[{now()}] (확인용) 먼저 청한 좌석표({r['unused']})를 쓰지 않았어요 (요청 1번 덤, 지금까지 {st['pre_lost']}번)")
            except Exception:
                pass

        def direct_seat(th, d, q):
            """(12/26) 이번 차례에 남은 수를 묻는 대신 좌석표를 바로 받을 회차 줄. 그럴 때가 아니면 None (DIRECT_SEAT).
            볼 회차가 딱 하나 남았고(날짜도 하나), 그 상영이 DIRECT_SEAT_BEFORE_MIN분 안쪽이고, 그 회차 좌석표를 한 번은 받아 둔 때만.
            DIRECT_SEAT_PER번에 한 번, 로그인을 새로 받는 중, 천천히 보는 중, 여러 항목을 번갈아 볼 때는 예전 그대로."""
            try:
                if (not DIRECT_SEAT or time.time() < st.get("ds_off_t", 0) or len(jobs) > 1 or not quick_on()
                        or q.mode != "켜짐" or not q.rows or relogin.on or time.time() < slow_until[0]
                        or (th["site_no"], d) in burst_box):
                    return None
                if [x for x in DATES if x not in st.get("past", ())] != [d]:
                    return None
                rows = [x for x in q.rows if is_wanted(x, d)]
                if len(rows) != 1:
                    return None
                x = rows[0]
                key = (d, x["scnSseq"])
                left = mins_to_start(d, str(x["scnsrtTm"])[:4])
                if left is None or left > DIRECT_SEAT_BEFORE_MIN or key not in st["known"] or key not in st.get("groups", {}):
                    return None
                if st.get("ds_run", 0) >= DIRECT_SEAT_PER - 1:
                    st["ds_run"] = 0            # 이번 차례는 예전처럼 남은 수를 묻는다
                    return None
                return x
            except Exception:
                return None

        def ds_took(took):
            """바로 받은 좌석표에 걸린 시간. 차례마다 받다가 CGV가 좌석표를 느리게 주기 시작하면 이득이 없으니 예전 방식으로 돌아간다."""
            st["ds_fail"] = 0
            v = st["ds_lat"] = (st.get("ds_lat", []) + [took])[-20:]
            mid = sorted(v)[len(v) // 2]
            if len(v) >= 20 and mid > DIRECT_SEAT_SLOW:
                st["ds_off_t"], st["ds_lat"] = time.time() + DIRECT_SEAT_OFF_SEC, []
                print(f"\n[{now()}] ⚡ 차례마다 바로 받는 좌석표가 느려져서(최근 20번 중간 {mid:.2f}초) "
                      f"{DIRECT_SEAT_OFF_SEC // 60}분 동안은 예전처럼 남은 수부터 물어요")

        def ds_failed():
            st["ds_fail"] = st.get("ds_fail", 0) + 1
            if st["ds_fail"] >= 3:
                st["ds_off_t"], st["ds_fail"] = time.time() + DIRECT_SEAT_OFF_SEC, 0
                print(f"\n[{now()}] ⚡ 좌석표를 바로 받는 게 3번 연달아 안 돼서 "
                      f"{DIRECT_SEAT_OFF_SEC // 60}분 동안은 예전처럼 남은 수부터 물어요")

        def ask_data(page, th, d):
            """이 날짜의 회차별 남은 수를 한 번 묻는다: 작은 요청(QuickCount)을 믿을 수 있으면 그것으로, 아니면 상영표로.
            어느 쪽이든 요청 한 번이고 간격(POLL_SEC)도 같아요."""
            q = st.setdefault("quick", {}).setdefault((th["site_no"], d), QuickCount())
            st["ds_key"] = None
            x = direct_seat(th, d, q)
            if x is not None:
                # 볼 회차가 하나뿐: 남은 수를 묻지 않고 간격만 지킨 뒤, 아래에서 이 회차 좌석표를 바로 받게 한다 (요청은 그 좌석표 하나)
                wait = POLL_SEC - (time.time() - last_click[0])
                if wait > 0:
                    page.wait_for_timeout(int(wait * 1000))
                last_click[0] = time.time()
                key = (d, x["scnSseq"])
                st["ds_key"] = key
                st["ds_run"] = st.get("ds_run", 0) + 1
                st["ds_n"] = st.get("ds_n", 0) + 1
                st["recheck"].add(key)
                if st["ds_n"] == 1:
                    hhmm = str(x["scnsrtTm"])[:4]
                    print(f"\n[{now()}] ⚡ 볼 회차가 {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} 하나만 남아서, 남은 수를 묻는 대신 "
                          f"좌석표를 차례마다 바로 봐요 (빈 연석이 보이면 그 자리에서 잡아요. 차례마다 요청 하나인 건 그대로, "
                          f"{DIRECT_SEAT_PER}번에 한 번은 남은 수도 물어요)")
                return [dict(x, frSeatCnt=str(st["known"][key]), _quick=True, _direct=True)]
            was, was_h = q.mode, q.held_ok()
            if quick_on() and q.due() and time.time() >= slow_until[0] and (th["site_no"], d) not in burst_box:
                t_next = max(time.time(), last_click[0] + POLL_SEC)
                ds = [x for x in DATES if x in st.get("btn", ()) and x not in st.get("past", ())]
                if len(ds) < 2 or burst_off[0] or burst_target(t_next, burst_done[0]) is None:
                    wait = POLL_SEC - (time.time() - last_click[0])
                    if wait > 0:
                        page.wait_for_timeout(int(wait * 1000))
                    last_click[0] = t_ask = time.time()
                    pre = seat_pre(th, d, q, True)
                    r = (page.evaluate(API_PRE_JS, {"url": q.url(th["site_no"]), "pre": pre}) if pre
                         else page.evaluate(API_STATUS_JS, q.url(th["site_no"])))
                    pre_note(r, d)
                    took = time.time() - t_ask
                    if r["status"] == 403 and is_block_text(r["text"]):
                        raise Blocked("HTTP 403 이용 제한 화면")
                    rows = None
                    if r["status"] == 200:
                        lat["남은 수"].append(took)
                        dump_raw("남은수원문", r["text"])
                        rows = q.on_quick(r["text"], took)
                    else:
                        q.bad(f"작은 요청을 못 받아요 (HTTP {r['status']})")
                    quick_say(q, was, d)
                    held_say(q, was_h, d)
                    if rows is not None:
                        return rows
                    if r["status"] == 0 or r["status"] >= 500:
                        raise ServerSlow(f"남은 수 요청 {'HTTP ' + str(r['status']) if r['status'] else str(r['text'])[:80]}, {took:.1f}초 걸림")
                    was, was_h = q.mode, q.held_ok()   # 견주는 중이거나 답이 이상함 → 이어서 상영표를 묻는다 (간격은 paced_api가 지킴)
            n_lat = len(lat["상영표"])
            data = paced_api(page, th, d, pre=(lambda: seat_pre(th, d, q, False)) if quick_on() else None)
            if quick_on():
                q.on_full([x for x in data if is_wanted(x, d)], lat["상영표"][-1] if len(lat["상영표"]) > n_lat else None)
                quick_say(q, was, d)
                held_say(q, was_h, d)
            return data

        def qheld_fetched(th, d):
            """작은 요청으로 알아챈 '숨은 잡기' 때문에 좌석표를 다시 받을 때마다 센다. 평소엔 1시간에 1~3번인데 10분에
            QUICK_HELD_FETCH_MAX번을 넘으면 값이 흔들리는 것으로 보고 이번 실행에선 예전 방식으로 돌아간다 (요청이 늘지 않게)."""
            qf = st["qheld_f"] = [t for t in st.get("qheld_f", []) if time.time() - t < 600] + [time.time()]
            qq = st.get("quick", {}).get((th["site_no"], d))
            if len(qf) > QUICK_HELD_FETCH_MAX and qq is not None and not qq.held_stop:
                qq.held_stop = f"작은 요청의 결제 중 수가 10분에 {len(qf)}번 늘었다고 나와요 (값이 흔들리는 듯)"
                print(f"\n[{now()}] (작은 요청) {int(d[6:])}일은 다시 {QUICK_PER_FULL + 1}번에 한 번 상영표로 "
                      f"'결제 중 수'를 봐요: {qq.held_stop}")

        def held_say(q, was_h, d):
            now_h = q.held_ok()
            if now_h == was_h:
                return
            if now_h:
                print(f"\n[{now()}] ⚡ {int(d[6:])}일은 작은 요청의 답에 '결제 중 수'도 같이 와요 (상영표와 {q.held_cmp[0]}번 견줘 같음) "
                      f"→ 이제 매번 그것까지 보고, 느린 상영표는 {QUICK_PER_FULL_HELD + 1}번에 한 번만 물어요 (요청 수는 그대로)")
            elif q.mode == "켜짐":      # 작은 요청을 아예 끈 때는 quick_say가 따로 알린다
                print(f"\n[{now()}] (작은 요청) {int(d[6:])}일은 다시 {QUICK_PER_FULL + 1}번에 한 번 상영표로 '결제 중 수'를 봐요: "
                      f"{q.held_stop or '상영표와 값이 달라요'}")

        def quick_say(q, was, d):
            if q.mode == was:
                return
            if q.mode == "켜짐":
                print(f"\n[{now()}] ⚡ {int(d[6:])}일은 {SCREEN_KEYWORD} 회차만 묻는 작은 요청으로 남은 수를 봐요 "
                      f"({q.why}, {QUICK_PER_FULL}번에 한 번은 상영표로 확인, 요청 수는 그대로)")
            else:
                print(f"\n[{now()}] (작은 요청) {int(d[6:])}일은 상영표로만 볼게요: {q.why}")

        slow_said = [0.0]              # '답이 느려요'를 마지막으로 적은 때

        def server_slow(st, d, e):
            """CGV 서버가 답을 못 준 것: 같은 간격으로 계속 묻고, 방식(직접 묻기)은 그대로 둔다. 기록은 처음과 30번마다."""
            n = st["srv_fail"] = st.get("srv_fail", 0) + 1
            if n == 1 or n % 30 == 0:
                print(f"\n[{now()}] 🐢 CGV 서버가 답을 못 줬어요 (연달아 {n}번): {d[6:]}일 {str(e)[:120]} → 계속 물어봐요")
            if n % 30 == 0:
                back_to_watch()        # 화면 쪽 문제일 수도 있어 가끔 새로 연다

        def server_ok(st):
            if st.get("srv_fail"):
                print(f"\n[{now()}] ✅ CGV 서버가 다시 답해요 (못 받은 것 {st['srv_fail']}번)")
                st["srv_fail"] = 0

        def api_failed(st):
            st["api_fail"] = st.get("api_fail", 0) + 1
            st["api_fail_t"] = time.time()

        relogin = ReLogin(page)
        login_next = [time.time() + LOGIN_CHECK_SEC]
        login_no = [0]
        login_exp_done = [0.0]

        def watch_login():
            """로그인이 통하는지 LOGIN_CHECK_SEC마다 확인하고, 안 통하면 감시를 이어 가면서 새 탭에서 다시 로그인하게 한다."""
            if not relogin.on:
                keep_login(page.context)
            if relogin.tick():
                LOGIN_BAD[0], login_no[0], CUST[0] = False, 0, None
                watch_cust(page)
                back_to_watch()
                if relogin.on:                 # 새로 로그인했는데도 화면이 로그인을 모름 → 로그인 화면을 다시 띄움
                    return
                for s_ in states:              # 로그인이 안 통하는 동안 나온 자리가 아직 있으면 바로 잡게
                    for k_ in ("tried", "known", "cache"):
                        s_[k_].clear()
                login_next[0] = time.time() + LOGIN_CHECK_SEC
                good = login_check(page)
                print(f"\n[{now()}] ✅ 다시 로그인했어요" + ("" if good else " (통하는지는 아직 확인 못 함)"))
                telegram("✅ CGV에 다시 로그인했어요. 이제 자리가 나오면 바로 잡아요." if good
                         else "ℹ CGV에 다시 로그인했는데 통하는지는 확인하지 못했어요. 감시는 계속해요.")
                return
            if relogin.on:
                return
            ended = 0 < LOGIN_EXP[0] <= time.time() and login_exp_done[0] != LOGIN_EXP[0]    # 로그인 표가 막 끝남
            if in_rest() and not (REST_KEEP_LOGIN and (ended or login_no[0]
                                                       or (0 < LOGIN_EXP[0] <= time.time() >= login_next[0]))):
                # 쉬는 시간엔 5분마다 하는 확인은 쉰다. 다만 30분짜리 로그인 표가 끝나면 그때마다 새로 받아 둔다:
                # 12/24까지는 쉬는 2시간 동안 표가 끝난 채로 있다가 06:00에야 새로 받았는데, 끝난 지 1시간 반 넘은 표를
                # CGV가 이어 주는지는 본 적이 없다(낮에는 늘 끝나자마자 받음). 안 이어 주면 자는 사이라 보안문자를 넣을 사람이 없다.
                return
            if LOGIN_BAD[0]:
                LOGIN_BAD[0] = False
                if login_check(page) is not True:
                    relogin.begin("잡기 요청이 로그인 때문에 거절됨")
                login_next[0] = time.time() + LOGIN_CHECK_SEC
            elif ended or time.time() >= login_next[0]:
                if ended:
                    login_exp_done[0] = LOGIN_EXP[0]
                login_next[0] = time.time() + LOGIN_CHECK_SEC
                if login_check(page) is False:
                    login_no[0] += 1
                    login_next[0] = time.time() + 5         # 한 번 어긋난 걸로 로그인을 지우지 않게 바로 다시 확인
                    if login_no[0] >= 2:
                        relogin.begin("CGV가 내 로그인을 모른다고 답함")
                else:
                    login_no[0] = 0
                    if 0 < LOGIN_EXP[0] <= time.time():      # PC 시계가 조금 빨라 CGV에선 아직 안 끝났을 때
                        login_next[0] = time.time() + (300 if in_rest() else 5)     # 쉬는 시간엔 CGV가 답을 못 해도 5분에 한 번만 다시 묻는다
            if not relogin.on and LOGIN["id"] and LOGIN["pw"] and not has_login_cookie(page):
                # 새 로그인 표를 못 받으면 CGV 화면이 쿠키를 지우고 로그인 화면으로 보낸다 → 감시는 이어 가고 새 탭에서 로그인
                relogin.begin("로그인이 끝났고 CGV가 이어 주지 않음")
                back_to_watch()

        view_bad = [0]

        def back_to_watch():
            nonlocal page_opened_at
            if not relogin.on and not open_cinema_page(page):
                # 12/24 09:40:13 로그인 표가 끝나는 순간에 화면을 새로 열어 로그인 표시만 안 보였는데 '로그인이 풀렸다'고 잘못 알렸다
                # (2초 뒤엔 통함). → CGV에 물어보고 화면을 한 번 더 열어 본 다음에 판단한다.
                if page_blocked(page):
                    raise Blocked("극장별 예매 화면에 이용 제한 표시")
                print(f"\n[{now()}] (확인용) 새로 연 화면에 로그인 표시가 안 보여서 한 번 더 확인해요")
                ok = login_check(page)
                if has_login_cookie(page) and open_cinema_page(page):
                    print(f"[{now()}] (확인용) 로그인은 그대로예요. 감시를 이어 가요.")
                elif ok is not False and has_login_cookie(page) and view_bad[0] < 3:
                    # CGV가 로그인을 받아 주거나(통함) 느려서 답을 못 함(모름): 로그인을 지우지 않고 감시를 이어 가며 1분 뒤 다시 연다
                    view_bad[0] += 1
                    print(f"[{now()}] (확인용) 화면에 로그인 표시가 아직 안 보여요 ({view_bad[0]}번째). 감시는 이어 가고 1분 뒤 다시 열어 볼게요.")
                    page_opened_at = time.time() - RELOAD_PAGE_EVERY_MIN * 60 + 60
                    last_click[0] = time.time()
                    return
                elif LOGIN["id"] and LOGIN["pw"]:
                    relogin.begin("화면에서도 로그인이 안 보임")
                else:
                    raise LoggedOut()
            view_bad[0] = 0
            if relogin.on:                      # 다시 로그인하는 중: 로그인 없이 화면만 열어 두고 감시는 계속
                safe_goto(page, CINEMA_URL)
                CUR["site"] = CUR["date"] = None
            page_opened_at = time.time()
            last_click[0] = time.time()          # 화면을 새로 열면서 날짜를 하나 눌렀어요

        while True:
            t0 = time.time()
            if all(s["over"] for s in states):
                print(f"[{now()}] 모든 항목이 끝나서 감시를 마칠게요.")
                break
            turn = (turn + 1) % len(jobs)
            while states[turn]["over"]:
                turn = (turn + 1) % len(jobs)
            st = states[turn]
            if len(jobs) > 1:                         # 이번 차례의 설정으로 바꾼다
                use_job(jobs[turn])
                CENTER_INFO.update(st["center"])
                CENTER_WARNED.update(st["warned"])
                if THEATERS[0]["site_no"] != site:
                    CUR["site"] = CUR["date"] = None
            th, site = THEATERS[0], THEATERS[0]["site_no"]
            known, tried, recheck, seat_cache = st["known"], st["tried"], st["recheck"], st["cache"]
            free_seen = st.setdefault("free", {})      # (날짜, 회차) -> 지난번 본 판매 가능 좌석 이름 (풀린 좌석 기록용)
            opened, announced, signal_seen, last_summary = st["opened"], st["announced"], st["signal"], st["summary"]
            st["cycle"] += 1
            cycle = st["cycle"]
            if time.time() - st["reset"] > 600:       # 10분마다 시도 기록 초기화
                tried.clear()
                st["reset"] = time.time()
            try:
                watch_login()                 # 로그인 표가 끝났으면 화면을 새로 열기 전에 먼저 새로 받는다
                if (not relogin.on and time.time() - page_opened_at > RELOAD_PAGE_EVERY_MIN * 60
                        and not -5 < LOGIN_EXP[0] - time.time() < 15):      # 여는 도중에 로그인 표가 끝나지 않게 잠깐 미룬다
                    back_to_watch()
                report_req()
                hold_ready()
                if in_rest():
                    # 쉬는 시간: 상영표·좌석을 묻지 않는다. 위의 20분마다 화면 새로 열기만 남겨 로그인이 풀리는 걸 막는다.
                    if not resting[0]:
                        resting[0] = True
                        rest_warm[0] = False
                        print(f"\n[{now()}] 😴 쉬는 시간이에요 ({REST_HOURS[0][:2]}:{REST_HOURS[0][2:]}~{REST_HOURS[1][:2]}:{REST_HOURS[1][2:]}). "
                              f"CGV에 묻지 않고 기다렸다가 끝나면 저절로 다시 감시해요.")
                    left = rest_left()
                    if (0 < left <= REST_WARM_SEC and not rest_warm[0] and not relogin.on
                            and not -5 < LOGIN_EXP[0] - time.time() < 15):
                        # 12/24 06:00:12: 20초 단위로 깨어난 다음에 화면을 새로 열어서 첫 조회가 12~15초 늦게 나갔다.
                        # → 끝나기 직전에 화면을 미리 열어 두고 끝나는 순간에 맞춰 깬다 (하던 일의 때만 당긴 것, 요청 수는 그대로)
                        rest_warm[0] = True
                        back_to_watch()
                        left = rest_left()
                    if left > REST_WARM_SEC:
                        wait = min(20.0, left - REST_WARM_SEC)
                    elif rest_warm[0] or relogin.on:
                        wait = min(20.0, left + 0.02)
                    else:
                        wait = min(1.0, left + 0.02)        # 로그인 표가 막 끝나는 참이라 미뤘다 → 1초 뒤 다시 본다
                    page.wait_for_timeout(int(max(50, wait * 1000)))
                    continue
                if resting[0]:
                    resting[0] = False
                    for s_ in states:              # 쉬는 동안 바뀐 좌석을 '방금 풀림'으로 잘못 재지 않게
                        for k_ in ("prog", "gone", "free", "known", "cache", "seen_d", "full_t", "held"):   # 좌석도 처음부터 다시 받는다 (2시간 전 좌석으로 예매 시도하지 않게)
                            s_.get(k_, {}).clear()
                    print(f"\n[{now()}] ⏰ 쉬는 시간이 끝나서 다시 감시해요."
                          + (" (화면은 끝나기 직전에 미리 열어 둠)" if rest_warm[0] else ""))
                    if not rest_warm[0]:
                        back_to_watch()
                    rest_warm[0] = False
                    if time.time() - LOGIN_AT[0] > 60:      # 이번 차례에 막 확인했으면 한 번 더 묻지 않는다 (첫 조회를 늦추지 않게)
                        login_next[0] = 0
                if st.pop("want_reload", False):
                    back_to_watch()             # 직접 물어봐서 찾은 새 날짜의 버튼을 화면에 띄운다

                # 신호용 날짜(16~18일) 확인: 어벤져스가 뜨면 곧 19·20일도 열려요
                # 감시 날짜 상영표가 이미 다 열렸으면 그 날짜를 직접 보면 되니 신호용 날짜는 안 봐요
                all_open = all(d in opened for d in DATES)
                pending_signal = [] if all_open else [d for d in SIGNAL_DATES if d not in signal_seen]
                if all_open:
                    last_summary.pop("sig", None)
                if pending_signal and cycle % SIGNAL_EVERY == 0:
                    sd = pending_signal[(cycle // SIGNAL_EVERY) % len(pending_signal)]
                    first_sig = sd not in st["looked"]
                    st["looked"].add(sd)
                    try:
                        sdata, _ = paced_refresh(page, th, sd)
                        mv = [x for x in sdata if MOVIE_KEYWORD in (x.get("movNm") or x.get("prodNm") or "")]
                        if mv:
                            signal_seen.add(sd)
                            imax = sorted({f"{x['scnsrtTm'][:2]}:{x['scnsrtTm'][2:4]}" for x in mv
                                           if hall_match(SCREEN_KEYWORD, x.get("scnsNm"))})
                            beep(3)
                            scr = SCREEN_KEYWORD or "전체"
                            print(f"\n[{now()}] 🚨 {int(sd[6:])}일 '{MOVIE_KEYWORD}' 예매 오픈! ({scr} {', '.join(imax) or '없음'})")
                            first_sig or telegram(f"🚨 CGV {th['name']} '{MOVIE_KEYWORD}' {int(sd[6:])}일 예매가 열렸어요! "
                                     f"({scr} {', '.join(imax) or '회차 없음'})\n"
                                     f"곧 {'·'.join(str(int(x[6:])) for x in DATES)}일도 열릴 거예요. 계속 지켜볼게요.")
                    except DateNotOpen:
                        pass
                    last_summary["sig"] = ("신호 " + ",".join(f"{d[6:]}일" for d in sorted(signal_seen)) + " 오픈"
                                           if signal_seen else "신호 " + ",".join(x[6:] for x in SIGNAL_DATES) + "일 아직")

                candidates = []       # (prio, show, pick, sig, seats)
                closed = []
                fresh_t = None        # 이번 바퀴에 새로 찾은 자리가 있으면 그 시각
                visits = st.setdefault("visits", {})    # 날짜 → 본 횟수 (FULL_RECHECK_EVERY)
                need_reload = []      # 직접 물어봐서 방금 열린 걸 안 날짜 (화면엔 날짜 버튼이 아직 없음)
                btn = st.setdefault("btn", set())       # 화면에 날짜 버튼이 있는 걸 본 날짜
                hot = st.setdefault("hot", {})          # (날짜, 회차) → (시작, 끝, 좌석): 결제 중인 원하는 자리가 풀릴 수 있는 때
                hot = {k: v for k, v in hot.items() if v[1] >= time.time()}
                st["hot"] = hot
                hot_dates = {}
                for (hd, _), (a, b, _n) in hot.items():
                    pa, pb = hot_dates.get(hd, (a, b))
                    hot_dates[hd] = (min(pa, a), max(pb, b))
                if st.get("api_fail", 0) >= 3 and time.time() - st.get("api_fail_t", 0) > API_RETRY_SEC:
                    st["api_fail"] = 2          # 한 번 더 직접 물어본다 (되면 0, 안 되면 다시 누르기)
                # 예매 대상 회차가 다 끝난 날짜는 더 묻지 않는다 → 남은 날짜를 그만큼 자주 본다 (요청 간격은 그대로)
                past = st.setdefault("past", set())
                for d in DATES:
                    if d not in past and date_over(d, st.get("slots", {}).get(d)):
                        past.add(d)
                        last_summary[d] = f"{d[6:]}일 끝"
                        print(f"\n[{now()}] 🌙 {int(d[6:])}일은 볼 회차가 다 지나서 이제 안 물어봐요"
                              + ("" if set(DATES) <= past else " → 남은 날짜를 더 자주 봐요"))
                if set(DATES) <= past:
                    st["over"] = True
                    note(f"🌙 {MOVIE_KEYWORD}: 고른 날짜의 회차가 다 지나서 감시를 마쳐요.")
                    continue
                rot_now = [x for x in rotation_for(cycle, opened) if x[2] or x[1] not in past]
                near = near_dates(rot_now) if NEAR_DAYS >= 0 else []
                if near != st.get("near_said"):
                    st["near_said"] = near
                    if near:
                        print(f"\n[{now()}] 📅 상영일이 가까운 {', '.join(str(int(x[6:])) + '일' for x in near)}을(를) "
                              f"다른 날짜 사이사이에 끼워 더 자주 봐요 (요청 수는 그대로)")
                rot_near = near_order(rot_now, near)
                rot_fav = favor_order(rot_near, near, past)
                every = {}            # 날짜 → '전체 다시 보기'를 몇 번 볼 때마다 할지 (없으면 FULL_RECHECK_EVERY)
                if len(rot_fav) != len(rot_near):
                    # 자주 보는 날짜라고 '전체 다시 보기'까지 잦아지지 않게 날짜마다 횟수를 맞춘다 (좌석표 요청 수는 그대로: 날짜마다 약 1분에 한 번)
                    occ = {}
                    for x in rot_fav:
                        occ[x[1]] = occ.get(x[1], 0) + 1
                    # (+1: 매분 동시 보기 때 날짜마다 한 번씩 더 보는 몫. 가짜 CGV 1시간 시험에서 좌석표 요청이 예전보다 늘지 않게 맞춘 값)
                    every = {k: max(5, round(FULL_RECHECK_EVERY * v * len(occ) / len(rot_fav)) + 1) for k, v in occ.items()}
                    fav_d = rot_fav[0][1]
                    if st.get("favor_said") != fav_d:
                        st["favor_said"] = fav_d
                        cyc_s = len(rot_fav) * POLL_SEC
                        print(f"\n[{now()}] 📅 그중 가장 이른 {int(fav_d[6:])}일을 한 바퀴에 한 번 더 봐요 "
                              f"({int(fav_d[6:])}일 평균 {cyc_s / 2:g}초·다른 날짜 {cyc_s:g}초마다, 요청 간격은 그대로)")
                rot_q, qi = list(focus_order(rot_fav, hot_dates)), 0
                while qi < len(rot_q):
                    _th, d, dummy = rot_q[qi]
                    qi += 1
                    # 방금 한꺼번에 받아 둔 날짜가 있으면 식기 전에 그것부터 본다 (지금 차례는 그다음에)
                    fresh = [k for k, v in burst_box.items()
                             if k[0] == site and time.time() - v[0] < 1.5 and k not in burst_tried]
                    if fresh and (dummy or (site, d) not in fresh):
                        qi -= 1
                        d, dummy = fresh[0][1], False
                    burst_tried.add((site, d))
                    if dummy:
                        if (not btn or DIRECT_ASK) and st.get("api_fail", 0) < 3 and cycle > 1:
                            continue               # 직접 묻는 중 → 눌러 둘 필요 없음
                        # 날짜를 하나만 골랐을 때: 다음 날을 한 번 눌러 둬야 다시 눌렀을 때 새로고침돼요
                        if pending_signal and cycle % SIGNAL_EVERY == 0:
                            continue               # 방금 신호용 날짜를 눌렀으니 생략
                        try:
                            paced_refresh(page, th, d)
                        except DateNotOpen:
                            fallback = next((x for x in SIGNAL_DATES), None)
                            if fallback:
                                try:
                                    paced_refresh(page, th, fallback)
                                except DateNotOpen:
                                    pass
                        continue
                    first_look = d not in st["looked"]      # 켜자마자 이미 열려 있던 건 알리지 않음
                    st["looked"].add(d)
                    # 12/18 깅이: 안 열린 날짜도 차례마다 직접 물어본다 (날짜 버튼 누르기와 같은 간격, 화면 새로 열기 없음).
                    # 예전엔 5초마다 날짜 목록 확인 → 화면 새로 열기라 열린 뒤 3~9초(하나도 안 열렸으면 30초) 늦었다.
                    if d not in btn and page.evaluate(DATE_READY_JS, d[6:]):
                        btn.add(d)
                    # 12/21 깅이: 열린 날짜도 날짜 버튼을 누르지 않고 직접 물어본다. 날짜를 누르면 CGV 화면이
                    # searchSscnsSchdExistList를 같이 보내 요청이 2배가 됐다(10분에 597+597). 간격은 그대로.
                    # 직접 묻기가 3번 연달아 안 되면 API_RETRY_SEC 동안은 예전처럼 날짜를 누른다.
                    ask = DIRECT_ASK and st.get("api_fail", 0) < 3
                    if d in btn and ask:
                        if not relogin.on and not has_login_cookie(page):
                            raise LoggedOut()
                        try:
                            data = ask_data(page, th, d)
                            if d in announced and not any(MOVIE_KEYWORD in (x.get("movNm") or x.get("prodNm") or "")
                                                          and hall_match(SCREEN_KEYWORD, x.get("scnsNm")) for x in data):
                                raise RuntimeError("전에 보이던 회차가 하나도 안 왔어요")   # 빈 답을 '회차 없음'으로 믿지 않게
                            st["api_fail"] = 0
                            server_ok(st)
                        except Blocked:
                            raise
                        except ServerSlow as e:
                            server_slow(st, d, e)
                            continue
                        except Exception as e:
                            if browser_gone(e):
                                raise
                            api_failed(st)
                            print(f"\n[{now()}] (직접 묻기) {d[6:]}일 상영표를 못 받았어요 {st['api_fail']}/3: {str(e)[:120]}"
                                  + (f" → {API_RETRY_SEC // 60}분 동안은 날짜를 눌러서 확인해요" if st["api_fail"] >= 3 else ""))
                            continue
                        if CUR["date"] == d:
                            CUR["date"] = "?"      # 화면의 이 날짜 상영표는 오래된 것 → 예매할 땐 날짜를 다시 눌러 새로 받게
                        if not st.get("ask_said"):
                            st["ask_said"] = True
                            print(f"\n[{now()}] ⚡ 날짜를 누르지 않고 상영표를 직접 물어봐요 (요청 줄이기)")
                    elif d in btn:
                        try:
                            data, _ = paced_refresh(page, th, d)
                        except DateNotOpen:
                            btn.discard(d)
                            last_summary[d] = f"{d[6:]}일 아직 안 열림"
                            continue
                    elif st.get("api_fail", 0) >= 3:
                        # 직접 묻기가 연달아 안 되면 API_RETRY_SEC 동안은 예전 방식(5초마다 날짜 목록 → 화면 새로 열기)으로
                        closed.append(d)
                        last_summary[d] = f"{d[6:]}일 아직 안 열림"
                        continue
                    else:
                        try:
                            data = paced_api(page, th, d)
                            st["api_fail"] = 0
                            server_ok(st)
                        except Blocked:
                            raise
                        except ServerSlow as e:
                            server_slow(st, d, e)
                            continue
                        except Exception as e:
                            if browser_gone(e):
                                raise
                            api_failed(st)
                            print(f"\n[{now()}] (직접 묻기) {d[6:]}일 상영표를 못 받았어요 {st['api_fail']}/3: {str(e)[:120]}"
                                  + (f" → {API_RETRY_SEC // 60}분 동안은 예전 방식으로 확인해요" if st["api_fail"] >= 3 else ""))
                            closed.append(d)
                            last_summary[d] = f"{d[6:]}일 아직 안 열림"
                            continue
                        if not any(MOVIE_KEYWORD in (x.get("movNm") or x.get("prodNm") or "")
                                   and hall_match(SCREEN_KEYWORD, x.get("scnsNm")) for x in data):
                            last_summary[d] = f"{d[6:]}일 아직 안 열림"
                            continue
                        need_reload.append(d)
                        if d not in opened:
                            print(f"\n[{now()}] ⚡ {d[6:]}일이 열린 걸 직접 물어봐서 알았어요 → 화면을 새로 열지 않고 바로 자리를 봐요")
                    if errors >= 15:       # 막혔다가 풀린 때를 남긴다 (얼마나 막혔는지 확인용)
                        print(f"\n[{now()}] ✅ 오류 {errors}번 뒤에 다시 정상으로 조회돼요.")
                    errors = 0
                    if d not in opened:
                        opened.add(d)
                        print(f"\n[{now()}] 📅 {d[6:]}일 상영표가 열렸어요")
                    shows = [x for x in data
                             if MOVIE_KEYWORD in (x.get("movNm") or x.get("prodNm") or "")
                             and hall_match(SCREEN_KEYWORD, x.get("scnsNm"))]
                    if SUBTITLE_FILTER:
                        shows = [x for x in shows if x.get("sbtdivNm") == SUBTITLE_FILTER]
                    if shows and d not in announced:
                        announced.add(d)
                        times = ", ".join(f"{x['scnsrtTm'][:2]}:{x['scnsrtTm'][2:4]}" for x in
                                          sorted(shows, key=lambda s: s["scnsrtTm"]))
                        beep(2)
                        print(f"\n[{now()}] 🆕 {d[6:]}일 {SCREEN_KEYWORD} 회차 오픈: {times}")
                        first_look or telegram(f"🆕 CGV {th['name']} {SCREEN_KEYWORD} '{MOVIE_KEYWORD}' {int(d[6:])}일 회차 오픈: {times}\n"
                                 f"조건에 맞는 자리 찾는 중...")
                    summary = []
                    visits[d] = visits.get(d, 0) + 1
                    t_data = time.time()                     # 이 날짜 상영표를 받은 때
                    seen_d = st.setdefault("seen_d", {})     # 날짜 → 직전에 상영표를 받은 때 (발견이 얼마나 늦을 수 있었는지 기록용)
                    t_prev_d, seen_d[d] = seen_d.get(d), t_data
                    t_prev_f = st.setdefault("full_t", {}).get(d)      # 직전에 상영표(결제 중 수가 있는 것)를 받은 때
                    if not any(x.get("_quick") and not x.get("_qheld") for x in shows):
                        st["full_t"][d] = t_data
                    if t_prev_d and t_data - t_prev_d < 600:
                        gaps.setdefault(d, []).append(t_data - t_prev_d)
                    order = show_order(shows, known, d)
                    pk = st.pop("pre_key", None)
                    if pk:      # 크롬이 좌석표를 먼저 청해 둔 회차부터 본다 (다른 회차가 '숨은 잡기'로 앞에 끼면 그 좌석표를 못 쓰고 요청이 1번 늘어서)
                        order = sorted(order, key=lambda v: raw_key(v, d) != pk)
                    for x in order:
                        hhmm = x["scnsrtTm"][:4]
                        tier = time_tier(hhmm)
                        if tier is None or night_skipped(hhmm):
                            continue
                        st.setdefault("slots", {}).setdefault(d, set()).add(hhmm)
                        if too_soon(d, hhmm):
                            continue
                        key = (d, x["scnSseq"])
                        fr = int(x.get("frSeatCnt") or 0)
                        summary.append(f"{hhmm[:2]}:{hhmm[2:]}={fr}")
                        # 12/21 깅이 "더 파고들어": 상영표 응답의 frtmpSeatCnt·mvSeatCnt(CGV 화면은 안 쓰는 값)로 '결제 중(04) 좌석 수'를 셈할 수 있어 보인다 (held_guess).
                        # 맞다면 남은 수가 그대로여도(풀리자마자 4초 안에 남이 잡은 경우) 누가 잡았다는 걸 상영표만으로 안다.
                        # → 좌석표를 한 번 받아 그 자리가 원하는 자리면 5분 뒤 풀림 집중 보기(⏳)를 건다. 같은지 확인되기 전엔 적기만 한다.
                        quick = bool(x.get("_quick"))       # 작은 요청으로 받은 줄: 남은 수만 새것이라 '결제 중 수'는 견주지 않는다
                        qheld = bool(x.get("_qheld"))       # 12/24: 다만 작은 요청에 '결제 중 수'도 같이 온 게 확인된 줄은 견준다 (QUICK_HELD)
                        guess = held_guess(x) if (qheld or not quick) else {}
                        held_seen = st.setdefault("held", {})
                        g_prev = held_seen.get(key) or {}
                        if qheld or not quick:
                            held_seen[key] = guess
                        f_ok = held_form(st)
                        f_use = f_ok or next((f for f in HELD_FORMS if f in guess), None)
                        if (f_use and f_use in g_prev and f_use in guess and guess[f_use] > g_prev[f_use]
                                and key in known and fr == known[key]):
                            go = bool(f_ok) and time.time() - st.get("held_fetch_t", 0) >= HELD_FETCH_GAP
                            st["held_hidden"] = st.get("held_hidden", 0) + 1
                            if st["held_hidden"] <= 100 or go:
                                print(f"[{now()}] (확인용) {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} 남은 수는 {fr}석 그대로인데 "
                                      f"결제 중으로 보이는 수({f_use}) {g_prev[f_use]}→{guess[f_use]}"
                                      + (" → 좌석표를 다시 봐요" if go else ""))
                            if go:
                                st["held_fetch_t"] = time.time()
                                recheck.add(key)
                                if qheld:
                                    qheld_fetched(th, d)
                            elif f_ok:
                                st.setdefault("held_wait", set()).add(key)    # 5초 제한에 걸린 건 버리지 않고 제한이 풀리면 본다
                        elif (key in st.get("held_wait", ()) and time.time() - st.get("held_fetch_t", 0) >= HELD_FETCH_GAP):
                            st["held_wait"].discard(key)
                            st["held_fetch_t"] = time.time()
                            recheck.add(key)
                            if qheld:
                                qheld_fetched(th, d)
                        same = (key in known and fr == known[key] and key not in recheck
                                and visits[d] % recheck_every(th, d) != 0)
                        if fresh_t and not same:
                            # 12/23: 이번 차례에 이미 잡을 자리를 찾았으면 다른 회차 좌석표(하나에 0.1~0.2초)는 받지 않고
                            # 바로 잡으러 간다. 이 회차는 다음 차례에 본다. (12/7~18 놓친 5번 모두 발견 뒤 1.9~4.8초 안에 남이 잡음)
                            recheck.add(key)
                            continue
                        if same:
                            if key in seat_cache:
                                candidates.append(seat_cache[key])
                            continue
                        recheck.discard(key)
                        st.get("held_wait", set()).discard(key)
                        fr_was = known.get(key)
                        known[key] = fr
                        seat_cache.pop(key, None)
                        try:
                            t_sq = time.time()
                            # 방금 '이미 예매 중'이라던 자리는 뒤로 (좌석표에 잠깐 더 빈자리로 남아 있으면 다른 연석부터)
                            groups = sorted((g for g in st.setdefault("groups", {}).get(key) or () if tried.get((key, g), 0) < MAX_TRIES),
                                            key=lambda g: tried.get((key, g), 0))
                            fast = bool(groups and DIRECT_HOLD and not DIRECT_OFF[0] and CUST[0] and not relogin.on)
                            PRE_HELD[0] = None
                            got = json.loads(page.evaluate(SEAT_JS, {
                                "site": show_site(x), "d": d, "scns": x["scnsNo"], "seq": x["scnSseq"], "pre_ms": PRE_SEAT_MAX_MS,
                                "hold": {"groups": groups, "body": hold_body(x)} if fast else None}))
                            seats, held = got["seats"], got.get("held")
                            early = (got.get("early") or 0) / 1000       # 좌석표를 먼저 청해 둔 덕에 번 시간(초)
                            lat["좌석표"].append(time.time() - t_sq + early - (held["ms"] / 1000 if held else 0))
                            if st.get("ds_key") == key:
                                ds_took(time.time() - t_sq - (held["ms"] / 1000 if held else 0))
                            if early:
                                st["pre_used"] = st.get("pre_used", 0) + 1
                                if st["pre_used"] <= 5 or st["pre_used"] % 200 == 0:
                                    print(f"[{now()}] (확인용) {int(d[6:])}일 {x['scnsrtTm'][:2]}:{x['scnsrtTm'][2:4]} 좌석표를 "
                                          f"남은 수 답을 받은 자리에서 {early * 1000:.0f}ms 먼저 청했어요 (요청 수는 그대로, {st['pre_used']}번째)")
                            if got.get("skipped"):
                                st["pre_lost"] = st.get("pre_lost", 0) + 1
                                if st["pre_lost"] <= 20:
                                    print(f"[{now()}] (확인용) 먼저 청한 좌석표({got['skipped']})를 쓰지 않았어요 "
                                          f"(요청 1번 덤, 지금까지 {st['pre_lost']}번)")
                        except Exception:
                            if st.get("ds_key") == key:
                                ds_failed()
                            # 좌석표를 못 받았으면 다음 차례에 꼭 다시 받는다. 예전엔 남은 수만 새 값으로 남아 '그대로'로 보고
                            # 최대 1~2분(FULL_RECHECK_EVERY) 동안 풀린 자리를 안 봤다 (12/23)
                            recheck.add(key)
                            if fr_was is None:
                                known.pop(key, None)
                            else:
                                known[key] = fr_was
                            raise
                        if not CENTER_INFO:
                            update_center_info(seats)
                        pick, ok = pick_seats(seats, SEATS_N)
                        if held:                    # 크롬이 이미 잡기 요청을 보냈다 → 꼭 그 자리로 이어 간다
                            by_loc = {sx["loc"]: sx for sx in seats}
                            pick = [by_loc[lc] for lc in held["locs"]]
                            PRE_HELD[0] = {**held, "sig": (key, tuple(held["locs"]))}
                        elif key not in st["groups"]:
                            st["groups"][key] = hold_groups(seats, SEATS_N)
                        free_locs = {sx["loc"] for sx in ok}
                        gone_sig = st.setdefault("gone_sig", set())
                        for sg in [sg for sg in gone_sig if sg[0] == key and not free_locs.issuperset(sg[1])]:
                            gone_sig.discard(sg)    # '이미 예매 중'으로 거절된 자리가 한 번 사라졌으면, 다시 풀릴 때 새로 시도한다
                            tried.pop(sg, None)     # (결제 단계 실패는 예전처럼 같은 자리 3번까지만)
                        # 12/20: 결제 중(04 진행)인 자리를 적어 두고, 풀리면 조건 맞는 자리가 되면 그 시각에 이 날짜를 더 자주 본다
                        try:
                            t_seat = time.time()
                            prog = st.setdefault("prog", {}).setdefault(key, {})
                            first_map = key not in free_seen
                            now04 = {sx["loc"] for sx in seats if sx.get("stus") == "04"}
                            raw_kind = "좌석표원문_결제중있음" if now04 else "좌석표원문"
                            if raw_kind not in RAW_SAVED and not pick:     # 잡을 자리가 있을 땐 원문 남기기(0.1초쯤)를 미룬다
                                dump_raw(raw_kind, page.evaluate(
                                    "(k) => (window.__pdSeatRaw && window.__pdSeatRaw.get(k)) || ''",
                                    raw_key(x, d)))
                            if guess or not quick:       # 작은 요청 차례에 '결제 중 수'가 없는 건 당연한 일이라 적지 않는다
                                held_check(st, guess, len(now04), f"{int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]}")
                            if quick and f_ok:
                                # 작은 요청으로 안 변화는 좌석표로 이미 봤으니, 다음 상영표가 그걸 '숨은 잡기'로 다시 세지 않게 맞춰 둔다
                                held_seen[key] = {f_ok: len(now04) + held_offset(st, f_ok)}
                            for loc in list(prog):
                                if loc not in now04:
                                    del prog[loc]
                            for sx in seats:
                                # 12/21: 결제 중 자리에 딸려 오는 값(임시 예매 번호 등)을 처음 40번만 적는다. 번호가 시간 순서라면
                                # 처음 본 게 늦었어도 언제 잡혔는지(=언제 풀릴지) 알 수 있다. 남의 번호라 끝 9자리만, 나머지는 있음/없음만.
                                if sx["loc"] in now04 and sx["loc"] not in prog and st.get("raw4_n", 0) < 40:
                                    st["raw4_n"] = st.get("raw4_n", 0) + 1
                                    r4 = sx.get("raw4") or {}
                                    print(f"[{now()}] (확인용) 결제 중 자리 {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} {seat_name(sx)}: "
                                          f"임시번호 끝 {str(r4.get('atkt'))[-9:] if r4.get('atkt') else '없음'}, "
                                          + ", ".join(f"{k} {'있음(' + str(len(str(r4[k]))) + '자)' if r4.get(k) else '없음'}"
                                                      for k in ("sal", "resv", "ord", "trmn"))
                                          + (" (처음 받은 좌석표)" if first_map else " (방금 잡힘)"))
                            missed = []
                            if not first_map:
                                # 지난번 좌석표에선 팔린 자리였는데 지금은 남이 결제 중 = 빈 모습을 한 번도 못 보고 빼앗긴 자리 (휠체어석은 원래 안 봄)
                                missed = [seat_name(sx) for sx in seats if sx["loc"] in now04 and sx["loc"] not in prog
                                          and not is_wheel(sx) and seat_name(sx) not in free_seen[key]]
                                if missed:
                                    bits = []
                                    if t_prev_d:
                                        bits.append(f"이 날짜 직전 조회 {t_data - t_prev_d:.2f}초 전")
                                    bits.append(f"남은 수 {fr_was}→{fr}")
                                    if f_use and f_use in guess and f_use in g_prev:
                                        off = held_offset(st, f_use)
                                        bits.append(f"결제 중 수 {g_prev[f_use] - off}→{guess[f_use] - off}"
                                                    + (f", {'결제 중 수를 직전에 본 지' if qheld else '직전 상영표'} "
                                                       f"{t_data - t_prev_f:.2f}초{'' if qheld else ' 전'}" if t_prev_f else ""))
                                    if x.get("_direct"):
                                        bits.append("좌석표를 차례마다 바로 보는 중이라 남은 수는 마지막으로 물어본 값")
                                    elif quick:
                                        bits.append("작은 요청으로 봄")
                                    bits.append(f"상영표 받고 {t_seat - t_data:.2f}초 뒤 좌석표")
                                    print(f"[{now()}] (확인용) 빈 모습을 못 보고 잡힌 자리 {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]}: "
                                          + ", ".join(sorted(missed, key=seat_sort))
                                          + (" ← 원하는 구역" if any(in_zone(nm) for nm in missed) else "")
                                          + f" ({', '.join(bits)})")
                            for loc in now04:
                                prog.setdefault(loc, (t_seat, not first_map))
                            win = None if pick else hold_window(seats, prog, SEATS_N, t_seat)
                            if win:
                                if key not in hot or hot[key][2] != win[2]:
                                    f_t = lambda v: datetime.datetime.fromtimestamp(v).strftime("%H:%M:%S")   # noqa: E731
                                    print(f"\n[{now()}] ⏳ 원하는 자리 {', '.join(win[2])}이(가) 결제 중이에요 ({int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]}) "
                                          f"→ 풀릴 수 있는 {f_t(max(win[0], t_seat))}~{f_t(win[1])}에 다시 풀리는지 지켜봐요")
                                    just = [nm for nm in win[2] if nm in missed] if not first_map else []
                                    if len(just) >= SEATS_N and st.get("miss_said", {}).get(key) != tuple(just):
                                        # 깅이 12/23 "왜 알림조차 안왔어": 원하는 자리가 나왔는데 빈 모습을 보기 전에 남이 잡은 것도 알린다
                                        st.setdefault("miss_said", {})[key] = tuple(just)
                                        # 12/24 깅이 "왜 취소표 잡지를 못하니": 남은 수가 그대로였으면 빈자리로 보일 틈이 없던 것이라 그렇게 적는다
                                        head = ("👀 원하는 자리가 빈자리로 나올 틈 없이 다른 사람에게 넘어갔어요 (지금 그 사람이 결제 중)"
                                                if fr_was == fr else "👀 원하는 자리가 나왔는데 이미 다른 사람이 결제 중이에요")
                                        # 12/24 깅이 "방금 또 놓쳤어": 늦어서 진 게 아니라 빈자리로 보인 순간이 없던 것임을 잰 값과 함께 적는다
                                        fact = (f"\n풍뎅이가 {t_data - t_prev_d:.1f}초 전에 봤을 때까지 팔린 자리였고 남은 수도 {fr}석 그대로였어요. "
                                                f"빈자리로 보인 순간이 없어서 잡을 수 없던 자리예요."
                                                if fr_was == fr and t_prev_d else "")
                                        if x.get("_direct"):
                                            # 좌석표를 차례마다 바로 볼 땐 남은 수를 안 물었으니 '남은 수 그대로'라고 하지 않는다
                                            t_pm = st.get("free_t", {}).get(key)
                                            head = "👀 원하는 자리가 풀리자마자 다른 사람에게 넘어갔어요 (지금 그 사람이 결제 중)"
                                            fact = (f"\n풍뎅이가 {t_seat - t_pm:.1f}초 전에 받은 좌석표에선 팔린 자리였고, 이번 좌석표에선 "
                                                    f"이미 다른 사람이 결제 중이었어요. 그 사이에 풀렸다가 바로 잡혀서 빈자리로 보인 순간이 없었어요."
                                                    if t_pm else "")
                                        st.setdefault("miss_t", {})[key] = t_seat
                                        telegram(f"{head}: {th['name']} {int(d[6:])}일 "
                                                 f"{hhmm[:2]}:{hhmm[2:]} {', '.join(just)}{fact}\n결제를 안 하면 "
                                                 f"{f_t(max(win[0], t_seat))[:5]}~{f_t(win[1])[:5]}쯤 다시 풀릴 수 있어요. 그때 나오면 바로 잡을게요.")
                                hot[key] = win
                            else:
                                hot.pop(key, None)
                            said = st.get("miss_said", {}).get(key)
                            if said and not first_map:
                                # 👀로 알린 자리가 풀리지 않고 '판매'가 됐으면 = 잡은 사람이 결제를 마침. 알림이 그 뒤로 끊기면
                                # 어떻게 됐는지 알 수 없어서 한 번 알려 준다 (좌석표는 이미 받은 것, 요청 없음)
                                s_of = {seat_name(sx): sx.get("stus") for sx in seats}
                                if all(s_of.get(nm) == "01" for nm in said):
                                    st["miss_said"].pop(key, None)
                                    took = t_seat - st.get("miss_t", {}).pop(key, t_seat)
                                    took = f"{took:.0f}초 안에 " if took >= 1 else ""       # 좌석표를 다시 본 때라 실제 결제는 이보다 빨랐을 수 있다
                                    print(f"[{now()}] (확인용) 👀로 알린 {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} {', '.join(said)}: "
                                          f"다시 풀리지 않고 {took}'판매'로 바뀜 (잡은 사람이 결제를 마친 것)")
                                    telegram(f"🔒 아까 알린 {th['name']} {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} {', '.join(said)}은(는) "
                                             f"잡은 사람이 {took}결제를 마쳤어요 (다시 풀리지 않음).")
                                elif not any(s_of.get(nm) == "04" for nm in said):
                                    st["miss_said"].pop(key, None)       # 풀렸거나 일부만 팔림 → 따로 알리지 않는다
                                    st.get("miss_t", {}).pop(key, None)
                        except Exception as e:
                            log_detail(f"  결제 중 자리 확인 실패: {str(e)[:120]}")
                        # 기록용: 지난번 좌석표와 견줘 새로 풀린 좌석 (요청 없음, 이미 받은 좌석표만 씀)
                        free_now = {seat_name(s) for s in ok}
                        free_before = free_seen.get(key)
                        free_seen[key] = free_now
                        seen_t = st.setdefault("free_t", {})    # 이 회차 좌석표를 지난번 받은 시각 (확인용)
                        prev_t, seen_t[key] = seen_t.get(key), time.time()
                        # 12/20: 사라진 때를 적어 두고, 다시 풀리면 얼마 만인지 같이 남긴다 (CGV 임시 잡기 5분 뒤 풀림을 재려고. 요청 없음)
                        gone_at = st.setdefault("gone", {})
                        back = ""
                        # 12/20: 좌석 상태 종류(00 판매 가능 말고 01·02·03·04가 무엇인지)를 알아 두려고 처음 보는 종류를 남긴다
                        kinds_seen = st.setdefault("stus_seen", set())
                        kinds = {}
                        for sx in seats:
                            kk = (sx.get("stus"), sx.get("stnm"), sx.get("sale"))
                            kinds[kk] = kinds.get(kk, 0) + 1
                        if set(kinds) - kinds_seen:
                            kinds_seen |= set(kinds)
                            print(f"[{now()}] (확인용) 좌석 상태 종류 {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]}: "
                                  + ", ".join(f"{a} {b}/{c} ×{n}" for (a, b, c), n in sorted(kinds.items(), key=str)))
                        if free_before is not None:
                            t_now = time.time()
                            stus_of = {seat_name(sx): f"{sx.get('stus')} {sx.get('stnm')}" for sx in seats}
                            born = st.setdefault("born", {})     # 12/21: 풀린 좌석이 언제 다시 잡히는지 재려고 (요청 없음)
                            for nm in free_before - free_now:
                                gone_at[(key, nm)] = (t_now, stus_of.get(nm, "?"))
                                t_b = born.pop((key, nm), None)
                                if t_b is not None:
                                    life = t_now - t_b
                                    life_n.append(life)
                                    if in_zone(nm):
                                        print(f"[{now()}] (확인용) 원하는 구역 {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} {nm}이(가) "
                                              f"풀린 지 {int(life)}초 만에 다시 잡혔어요 (좌석표를 다시 본 간격 약 {int(t_now - (prev_t or t_now))}초)")
                            for nm in free_now - free_before:
                                born[(key, nm)] = t_now
                            if len(born) > 3000:
                                for k in [k for k, v in born.items() if t_now - v > 3600]:
                                    del born[k]
                            hit = [gone_at.pop((key, nm)) for nm in free_now - free_before if (key, nm) in gone_at]
                            hit = [(t_now - t0, sn) for t0, sn in hit if t_now - t0 < 1800]
                            if hit:
                                a, sn = min(hit)
                                if 290 <= a <= 420:
                                    sweep_secs.append(datetime.datetime.now().second)
                                back = f", 사라진 지 {int(a) // 60}분 {int(a) % 60}초 만에 다시 풀림(그동안 상태 {sn})"
                            if len(gone_at) > 2000:
                                for k in [k for k, v in gone_at.items() if t_now - v[0] > 1800]:
                                    del gone_at[k]
                        if not pick:
                            if free_before is not None and free_now - free_before:
                                print(f"[{now()}] 🔓 풀린 좌석: {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} "
                                      f"{', '.join(sorted(free_now - free_before, key=seat_sort))} "
                                      f"(조건 밖, 남은 {fr}석{back})")
                            continue
                        if back:
                            print(f"[{now()}] (확인용) 이 자리{back[1:]}")
                        sig = (key, tuple(s["loc"] for s in pick))
                        if DATE_BEFORE_SEAT:
                            prio = (tier, d, seat_score(pick), hhmm)
                        else:
                            prio = (tier, seat_score(pick), d, hhmm)
                        print(f"\n[{now()}] ✔ 조건 맞는 자리: {int(d[6:])}일 {hhmm[:2]}:{hhmm[2:]} "
                              f"{', '.join(seat_name(s) for s in pick)}")
                        seat_cache[key] = (prio, x, pick, sig, seats)
                        candidates.append(seat_cache[key])
                        if tried.get(sig, 0) < MAX_TRIES and not fresh_t:
                            fresh_t = time.time()
                            FOUND_NOTE[0] = ((f"이 날짜 직전 조회 {t_data - t_prev_d:.1f}초 전, " if t_prev_d else "")
                                             + f"상영표→발견 {fresh_t - t_data:.2f}")
                    summary.sort()         # 볼 순서를 바꿔도 상태 줄은 시작 시각 순
                    last_summary[d] = f"{d[6:]}일 " + (" ".join(summary) or "대상 회차 없음")
                    if fresh_t:
                        # 새로 찾은 자리가 있으면 남은 날짜를 다 돌기 전에 바로 예매한다.
                        # (2026-12-09: 예전엔 날짜를 끝까지 다 본 뒤 예매해서, 날짜 6개면 발견 뒤 최대 3.75초를 그냥 보냈다)
                        break

                tried_at = st.setdefault("open_reload", {})
                if [d for d in need_reload if time.time() - tried_at.get(d, 0) > RELOAD_WHEN_CLOSED_SEC]:
                    for d in need_reload:
                        tried_at[d] = time.time()
                    st["want_reload"] = True

                print(f"\r[{now()}] #{cycle} " + " | ".join(last_summary.get(d, "") for d in DATES + ["sig"]) + "   ",
                      end="", flush=True)

                st["center"], st["warned"] = dict(CENTER_INFO), set(CENTER_WARNED)
                if len(closed) == len(DATES) and len([s for s in states if not s["over"]]) > 1:
                    continue                # 다른 항목을 먼저 본다 (날짜 클릭 간격은 paced_refresh가 지킴)
                if len(closed) == len(DATES):
                    # 날짜가 아직 하나도 안 열림 -> 천천히 화면을 새로 열어 확인
                    if time.time() - last_closed_reload > RELOAD_WHEN_CLOSED_SEC:
                        last_closed_reload = time.time()
                        back_to_watch()
                    time.sleep(RELOAD_WHEN_CLOSED_SEC / 3)
                    continue
                if closed and time.time() - st.get("closed_check", 0) > CLOSED_CHECK_SEC:
                    # 한쪽 날짜만 열림 -> 화면을 새로 열지 않고 날짜 목록만 가볍게 받아 확인,
                    # 안 열린 날짜가 목록에 생기면 그때 화면을 새로 열어 날짜 버튼을 띄우고 바로 감시에 넣는다
                    st["closed_check"] = time.time()
                    try:
                        txt = page.evaluate(cgv_gui.FETCH_JS, "/api/v1/booking/searchSiteScnscYmdListBySite"
                                                              f"?coCd=A420&siteNo={site}")
                        ymds = {x.get("scnYmd") for x in (json.loads(txt).get("data") or [])}
                        tried_at = st.setdefault("open_reload", {})   # 같은 날짜로 화면을 너무 자주 새로 열지 않게
                        now_open = [d for d in closed if d in ymds
                                    and time.time() - tried_at.get(d, 0) > RELOAD_WHEN_CLOSED_SEC]
                        if now_open:
                            for d in now_open:
                                tried_at[d] = time.time()
                            print(f"\n[{now()}] 📅 {', '.join(d[6:] + '일' for d in now_open)} 날짜가 열렸어요 → 바로 감시에 넣어요")
                            last_closed_reload = time.time()
                            back_to_watch()
                    except Exception as e:
                        # 날짜 목록을 못 받으면 예전처럼 30초마다 화면을 새로 열어 확인
                        log_detail(f"  날짜 목록 확인 실패: {str(e)[:120]}")
                        if time.time() - last_closed_reload > RELOAD_WHEN_CLOSED_SEC:
                            last_closed_reload = time.time()
                            back_to_watch()

                candidates = [c for c in candidates if tried.get(c[3], 0) < MAX_TRIES]
                if PRE_HELD[0]:                     # 이미 잡기 요청을 보낸 자리부터
                    candidates = [c for c in candidates if c[3] == PRE_HELD[0]["sig"]] or candidates
                if candidates:
                    _, show, pick, sig, all_seats = min(candidates, key=lambda c: c[0])
                    key = sig[0]
                    FOUND_T[0] = fresh_t
                    tried[sig] = tried.get(sig, 0) + 1
                    tier = time_tier(show["scnsrtTm"][:4])
                    lo, hi = TIME_TIERS[tier]
                    reason = (f"{tier_name(tier)}{lo[:2]}:{lo[2:]}~" + (f"{hi[:2]}:{hi[2:]}" if hi < "2900" else "")
                              + f" · {SEATS_N}연석")
                    beep(3)
                    when = (f"{th['name']} {MOVIE_KEYWORD} {show.get('scnsNm') or SCREEN_KEYWORD} {int(show['scnYmd'][6:])}일 "
                            f"{show['scnsrtTm'][:2]}:{show['scnsrtTm'][2:4]} "
                            f"{show.get('sbtdivNm', '')} {', '.join(seat_name(x) for x in pick)}")
                    if relogin.on:
                        tried[sig] = MAX_TRIES
                        print(f"\n[{now()}] 🔔 자리를 봤지만 로그인이 안 통해서 못 잡아요: {when}")
                        telegram(f"🔔 CGV 자리 발견! ({reason}) {when}\n로그인이 안 통해서 프로그램은 못 잡아요. "
                                 f"지금 휴대폰 CGV 앱에서 직접 잡아 주세요!")
                        continue
                    if tried[sig] == 1:
                        telegram(f"🔔 CGV 자리 발견! ({reason}) {when} → 예매 시도 중 "
                                 + ("(IMAX 관람권으로 결제할게요)" if VOUCHER else "(곧 QR 보내드릴게요)"))
                    try:
                        outcome = book(page, th, show, pick, reason, all_seats)
                        LOGIN_BAD[0] = False              # 화면에서 자리를 잡았으면 로그인은 통하는 것
                        seat_cache.pop(key, None)
                        if outcome == "paid":
                            st["done"] += 1
                            beep(5)
                            telegram(f"🎉 결제 완료! {when} (지금까지 {st['done']}건)\n"   # 깅이 12/18: 결제 성공·실패도 알림
                                     f"CGV 앱에서 예매 내역을 꼭 확인하세요.")
                        elif outcome == "left":
                            telegram(f"ℹ 토스 화면이 넘어갔어요 ({when}). 결제됐는지 CGV 앱에서 확인해 주세요. "
                                     f"(결제가 안 됐으면 감시는 계속돼요)")
                        elif outcome == "timeout":
                            telegram(f"❌ 결제 실패: {QR_RESEND_MIN}분 동안 결제가 안 돼서 자리를 놓아줬어요 ({when}). 감시를 다시 시작해요.")
                        elif outcome == "check":
                            beep(5)
                            popup("관람권 결제를 눌렀는데 완료 화면을 못 봤어요.\nCGV 예매내역을 확인한 뒤 [확인]을 누르면 감시를 다시 시작해요.")
                        elif outcome == "sheet":
                            beep(5)
                            popup("결제 직전 안내창에서 멈췄어요. 결제를 마친 뒤 [확인]을 누르면 감시를 다시 시작해요.")
                        print(f"\n[{now()}] ↩ 감시로 돌아갑니다 (결제 완료 {st['done']}건)")
                        if MAX_BOOKINGS and st["done"] >= MAX_BOOKINGS:
                            st["over"] = True
                            left = sum(not s["over"] for s in states)
                            note(f"✅ {MOVIE_KEYWORD} 목표 {MAX_BOOKINGS}건 예매를 마쳤어요. "
                                     + (f"나머지 {left}개는 계속 감시해요." if left else "감시를 끝낼게요."))
                            print(f"[{now()}] {MOVIE_KEYWORD} 목표 {MAX_BOOKINGS}건 달성")
                            if not left:
                                break
                        tried.pop(sig, None)
                        recheck.add(key)
                        back_to_watch()
                    except SeatTaken as e:
                        print(f"\n[{now()}] ✋ 놓쳤어요: {e} → 감시 계속")
                        telegram(f"✋ 놓쳤어요 ({when}): {str(e)[:200]} 감시는 계속해요.")   # 사용자 요청(12/9): 놓친 것도 알림
                        seat_cache.pop(key, None)
                        recheck.add(key)
                        if isinstance(e, SeatGone):
                            st.setdefault("gone_sig", set()).add(sig)
                        else:                                # 감시 화면 그대로면 새로 열지 않는다 (12/24 10:36엔 여기까지 7초 비었음)
                            back_to_watch()
                    except LoggedOut:
                        raise
                    except Exception as e:
                        print(f"\n[{now()}] ⚠ 예매 진행 실패 ({tried[sig]}/{MAX_TRIES}번째): {e}")
                        import traceback
                        log_detail(f"  화면: {page_state(page)}\n" + traceback.format_exc())
                        dump_debug(page, "fail")
                        telegram(f"⚠ 예매 시도 실패 {tried[sig]}/{MAX_TRIES} ({reason}, {when})\n"
                                 f"{str(e)[:300]}\n"
                                 + ("바로 다시 시도해요." if tried[sig] < MAX_TRIES else "감시는 계속해요."))
                        seat_cache.pop(key, None)
                        recheck.add(key)
                        back_to_watch()
            except KeyboardInterrupt:
                raise
            except Blocked as e:
                stop_blocked(page, e)
                break
            except LoggedOut:
                relogin.close()
                if page_blocked(page):
                    stop_blocked(page, "로그인 화면에 이용 제한 표시")
                    break
                beep(3)
                print(f"\n[{now()}] ⚠ 로그인이 풀렸어요. (다른 기기/브라우저에서 같은 아이디로 로그인하면 풀릴 수 있어요)")
                telegram("⚠ CGV 로그인이 풀려서 감시가 멈췄어요. 컴퓨터에서 다시 로그인해 주세요.")   # 사용자 요청으로 유지
                ensure_login(page)
                page_opened_at = time.time()
                errors = 0
            except Exception as e:
                if browser_gone(e):
                    print(f"\n[{now()}] 크롬 창이 닫혀서 프로그램을 끝낼게요.")
                    break
                errors += 1
                print(f"\n[{now()}] 오류({errors}): {e}")
                if page_blocked(page):
                    stop_blocked(page, e)
                    break
                # 간격을 짧게(예: 0.5초) 했을 때 CGV가 막기 시작하면 잠시 천천히 (2026-12-08 날짜 6개·0.5초로 바꾸며 추가)
                err_times[:] = [t for t in err_times if time.time() - t < SLOW_WINDOW_SEC] + [time.time()]
                if POLL_SEC < SLOW_POLL_SEC and len(err_times) >= SLOW_AFTER_ERRORS and time.time() >= slow_until[0]:
                    slow_until[0] = time.time() + SLOW_FOR_SEC
                    print(f"[{now()}] {SLOW_WINDOW_SEC // 60}분 안에 오류가 {len(err_times)}번 나서 "
                          f"{SLOW_FOR_SEC // 60}분 동안 {SLOW_POLL_SEC:g}초 간격으로 천천히 볼게요.")
                import traceback
                log_detail(f"  화면: {page_state(page)} / CUR={CUR}\n" + traceback.format_exc())
                CUR["site"] = CUR["date"] = None
                if errors % 3 == 0:
                    try:
                        open_cinema_page(page)
                        page_opened_at = time.time()
                    except Exception:
                        pass
                if errors >= 15:
                    beep(2)
                    print("오류가 계속돼요. 로그인 상태를 확인해 주세요. 30초 후 다시 시도합니다.")
                    time.sleep(30)

            try:
                page.wait_for_timeout(10)   # 간격 조절은 날짜 클릭마다 paced_refresh() 에서
            except Exception as e:
                if browser_gone(e):
                    print(f"\n[{now()}] 크롬 창이 닫혀서 프로그램을 끝낼게요.")
                    break
                raise

if __name__ == "__main__":
    # exe로 실행하면 exe가 있는 폴더를 기준으로 (로그인 정보 cgv_profile 폴더를 그대로 사용)
    if getattr(sys, "frozen", False):
        import os
        os.chdir(os.path.dirname(sys.executable))
    # 윈도우 콘솔(cp949)에서 이모지/특수문자 출력 때문에 죽지 않도록
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    start_log()
    # 두 번 켜지지 않게 (같은 로그인 프로필을 두 프로그램이 같이 쓰면 오류가 나요)
    try:
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "CGV_AutoBooking_SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:
            popup("CGV 자동예매가 이미 실행 중이에요.\n먼저 켜 둔 프로그램의 크롬 창을 닫고 다시 실행하세요.")
            sys.exit(0)
    except SystemExit:
        raise
    except Exception:
        pass
    try:
        main()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    except Exception as e:
        import traceback
        msg = traceback.format_exc()
        if browser_gone(e):
            print(f"\n[{now()}] 크롬 창이 닫혀서 프로그램을 끝낼게요.")
            sys.exit(0)
        print("\n\n===== 오류로 종료됐어요 =====")
        print(msg)
        with open("error_log.txt", "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.datetime.now()}]\n{msg}")
        print("위 내용이 error_log.txt에도 저장됐어요. 이 내용을 그대로 보내주세요.")
        popup(f"오류로 프로그램이 멈췄어요.\n\n{str(e)[:300]}\n\n자세한 내용은 logs 폴더의 실행 기록에 있어요.")
