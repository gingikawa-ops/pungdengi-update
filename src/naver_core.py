"""네이버예약 오픈 시각 새로고침 도우미

[로그인용 창 열기]      → 자동화 없는 평범한 창에서 직접 네이버 로그인하고 창을 닫는다(로그인은 폴더에 남음).
[1. 브라우저 3개 열기] → 로그인해 둔 엣지·크롬·웨일 예약창을 나란히 띄운다.
[2. 예약 대기 시작]     → 네이버 서버 시간에 맞춰 정해진 시각마다 3개 창을 동시에 새로고침.
대기열(나의 대기 순서)이 뜨면 그 창은 새로고침하지 않고 차례가 올 때까지 기다린다.
[마지막 버튼까지 자동]을 켜면 먼저 준비된 한 창만 마지막 버튼을 누르고, 끄면 사용자가 직접 누른다. 보안 확인(캡차)·대기열은 우회하지 않는다.
[취소표 잡기]          → 열린 예약창을 몇 초마다 번갈아 새로고침하며 원하는 날짜·시간에 빈자리가 생겼는지 보고,
                         생기면 바로 그 시간을 골라 '네'까지 (켜 두면 마지막 버튼까지) 진행한다.
"""
import asyncio
import copy
import ctypes
import datetime
import http.client
import json
import os
import platform
import queue
import random
import re
import statistics
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import async_playwright

BASE = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
PROFILES = BASE / "브라우저_프로필"
LOG_FILE = BASE / "새로고침기록.txt"
# 예상 밖 화면(마감 안내·오류·막힘 등)의 스크린샷(jpg)과 HTML → BASE/화면기록 (BASE는 탭이 작업 폴더로 바꾼다).
# 실행기가 2분마다 실행기록과 같이 올린다.
SNAP_GAP_SEC = 60         # 같은 이유로는 1분에 한 장만
SNAP_DAY_MAX = 40         # 하루 최대 장 수 (용량 제한)
SNAP_PER_WHY = 8          # 이유 하나당 하루 최대 장 수
SNAP_HTML_MAX = 300_000   # HTML은 앞쪽 300KB까지만
SNAP_KEEP = 200           # 이 폴더에 남겨 둘 최대 파일 수 (오래된 것부터 지움)
# 화면 HTML (page.content()는 따로 마련된 실행 공간을 써서 새 화면에선 그걸 만드느라 더 걸릴 수 있다 → 화면에서 바로 읽음. 15차)
SNAP_JS = """(max) => { try { const d = document.doctype ? new XMLSerializer().serializeToString(document.doctype) : '';
    return (d + document.documentElement.outerHTML).slice(0, max); } catch (e) { return ''; } }"""
DEFAULT_URL = "https://booking.naver.com/booking/12/bizes/1595334/items/8311623"   # 12/14 2차 오픈 (1차는 8255196)
TIME_HOST = "booking.naver.com"
LOGIN_URL = "https://nid.naver.com/nidlogin.login?url=https%3A%2F%2Fbooking.naver.com%2F"

def telegram(text):
    """알림 (텔레그램·디스코드 중 설정된 곳, 맨 앞에 [네이버]). 실패하면 몇 번 다시 보내고,
    그래도 안 되면 False. 멈추지 않는다. (없으면 알림 없이 동작)"""
    import tg_send
    if not tg_send.any_on():
        return False
    return tg_send.notify(f"[네이버] {text}")[0]

def telegram_bg(text, log=None):
    """텔레그램을 따로 보내고 바로 돌아온다 (예약 진행을 한순간도 늦추지 않게). 결과는 log로 남긴다."""
    def run():
        ok = telegram(text)
        if log:
            log("알림을 보냈어요." if ok else "알림 실패 (몇 번 다시 보내도 안 됐어요).")
    threading.Thread(target=run, daemon=True).start()


BROWSERS = [  # (이름, Playwright channel, 실행 파일 후보)
    ("엣지", "msedge", [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                       r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]),
    ("크롬", "chrome", [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                       r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                       os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")]),
    ("웨일", None, [r"C:\Program Files\Naver\Naver Whale\Application\whale.exe",
                   r"C:\Program Files (x86)\Naver\Naver Whale\Application\whale.exe",
                   os.path.expandvars(r"%LOCALAPPDATA%\Naver\Naver Whale\Application\whale.exe")]),
]


# 원하는 시간 기본값: 16:00부터 30분 간격으로 21:00까지, 그다음은 아무 시간이나
DEFAULT_TIMES = ", ".join(f"{h}:{m:02d}" for h in range(16, 22) for m in (0, 30) if (h, m) <= (21, 0)) + ", 아무거나"


def clean_url(url):
    """붙여넣은 주소를 그대로 쓴다 ('&amp;'만 '&'로).
    인스타 링크의 fbclid·utm 꼬리도 떼지 않는다: 이 업체는 그 링크로 들어와야 예약 화면이 열릴 때가 있다.
    단, 이미 지난 날짜를 가리키는 startDateTime 은 뺀다 (fresh_url 참고)."""
    return fresh_url(url.strip().replace("&amp;", "&"))


def today_y(m):
    """달 m이 올해인지 내년인지 (12월에 1월을 고르면 내년)."""
    t = datetime.date.today()
    return t.year + 1 if int(m) < t.month - 2 else t.year


def with_start(url, day):
    """주소의 startDateTime을 day('2026-12-25') 0시로 바꾼다(없으면 붙인다). 네이버 예약 화면은 이 날짜를 골라진 채로 연다
    (12/14 19:42 기록: 새로고침 뒤 그 날짜가 켜지길 기다렸다 누르느라 화면 확인 1.2초 → 빈자리 날짜로 바로 연다)."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    try:
        parts = urlsplit(url)
        q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "startDateTime"]
        q.append(("startDateTime", f"{day}T00:00:00+09:00"))
        return urlunsplit(parts._replace(query=urlencode(q)))
    except Exception:
        return url


def fresh_url(url):
    """주소의 startDateTime(예: 2026-11-30T00:00…)이 오늘보다 앞이면 그 꼬리만 뺀다.
    2026-12-01 기록: 11/30 날짜가 박힌 인스타 링크로 자정을 넘겨 다시 열자, 열자마자 '운영하지 않는 예매 페이지'가
    2시간 넘게 계속되고(07:46~10:01) 풀린 뒤에도 한 번 확인이 1.6초 → 7초로 느려졌다. 지난 날짜를 빼면 오늘 기준 달력이 열린다."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    try:
        parts = urlsplit(url)
        q = parse_qsl(parts.query, keep_blank_values=True)
        keep = []
        for k, v in q:
            if k == "startDateTime":
                try:
                    if datetime.date.fromisoformat(v[:10]) < datetime.date.today():
                        continue
                except ValueError:
                    pass
            keep.append((k, v))
        if len(keep) == len(q):
            return url
        return urlunsplit(parts._replace(query=urlencode(keep)))
    except Exception:
        return url


def profile_logged_in(name):
    """그 브라우저 프로필 폴더에 네이버 로그인 쿠키(NID_AUT)가 저장돼 있는지. 브라우저를 건드리지 않고 파일만 본다.
    (쿠키 값은 암호화돼 있어 읽지 않고, 있는지와 만료 시각만 본다)"""
    import shutil
    import sqlite3
    import tempfile
    base = PROFILES / name / "Default"
    db = next((p for p in (base / "Network" / "Cookies", base / "Cookies") if p.exists()), None)
    if db is None:
        return False
    tmp = Path(tempfile.gettempdir()) / f"nbk_cookies_{os.getpid()}"
    try:
        shutil.copyfile(db, tmp)            # 브라우저가 쓰는 중이어도 읽을 수 있게 복사본으로
        con = sqlite3.connect(str(tmp))
        try:
            now = int((time.time() + 11644473600) * 1_000_000)   # 크롬 시각(1601년부터 µs)
            n = con.execute("SELECT COUNT(*) FROM cookies WHERE host_key LIKE '%naver.com' AND name='NID_AUT' "
                            "AND (expires_utc = 0 OR expires_utc > ?)", (now,)).fetchone()[0]
        finally:
            con.close()
        return n > 0
    except Exception:
        return False
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def limited_page(url):
    """12/16 22:5x 회사 PC 실제: '지금은 서비스에 접속할 수 없습니다. 과다한 요청 시도로 접속을 제한하였습니다'
    (booking.naver.com/error/too-many-requests). 예약 페이지 닫힘과 달리 우리가 너무 자주 두드려서 막힌 것 → 쉬어야 풀린다."""
    return "/error/too-many-requests" in url


def blocked_page(url):
    """'운영하지 않는 예매 페이지' 오류 화면 (네이버가 잠깐 막아 둔 것). 새로고침으로는 안 풀리고 원래 주소로 다시 열어야 한다.
    '과다한 요청' 막힘(limited_page)은 닫힘이 아니다 (열림·닫힘 통계에도 넣지 않는다)."""
    return "booking.naver.com/error" in url and not limited_page(url)


def parse_days(day_text):
    """'12/4, 12/5' → [(12, '4'), (12, '5')]. 달을 안 적으면 (None, '4')."""
    days = []
    for d in day_text.replace("，", ",").split(","):
        d = d.strip().replace(".", "/").replace("-", "/").replace("월", "/").replace("일", "").replace(" ", "")
        if not d:
            continue
        parts = [p for p in d.split("/") if p.strip()]
        if not all(p.strip().isdigit() for p in parts) or len(parts) not in (1, 2):
            raise ValueError
        days.append((int(parts[0]), str(int(parts[1]))) if len(parts) == 2 else (None, str(int(parts[0]))))
    return days


def parse_day_until(text):
    """날짜별 마지막 시간 글('12/18 17:00, 12/19 15:30') → {(12, 18): (17, 0), ...}. 틀린 조각은 건너뛴다.
    (2026-12-14 가원 님: 팝콘처럼 네이버도 날짜마다 시간을 고르게)"""
    out = {}
    for part in re.split(r"[,\n，]+", text or ""):
        m = re.fullmatch(r"\s*(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*~?\s*(\d{1,2})\s*[:시]?\s*(\d{2})?.*", part)
        if m:
            out[(int(m[1]), int(m[2]))] = (int(m[3]), int(m[4] or 0))
    return out


def slot_hm(label):
    """사이트 시간 표기('오후 4:30')·'16:30' → (16, 30). 모르면 None."""
    m = re.search(r"(오전|오후)?\s*(\d{1,2}):(\d{2})", label or "")
    if not m:
        return None
    h, mi = int(m[2]), int(m[3])
    if m[1] == "오후" and h < 12:
        h += 12
    elif m[1] == "오전" and h == 12:
        h = 0
    return h, mi


def day_limit(cfg, month, day):
    """그 날짜의 마지막 시간 (h, m). 없으면 None (그날 모든 시간)."""
    lim = cfg.get("day_until") or {}
    if not lim or not day:
        return None
    for (mm, dd), hm in lim.items():
        if dd == int(day) and (month is None or mm == int(month)):
            return hm
    return None


def site_times(times_text):
    """'16:30, 아무거나' → ['오후 4:30', '*'] (사이트 표기, 적은 순서 그대로)."""
    times = []
    for s in times_text.replace("，", ",").split(","):
        s = s.strip()
        if not s:
            continue
        if s in ("아무거나", "*", "아무"):
            times.append("*")
        elif s.startswith(("오전", "오후")):
            times.append(f"{s[:2]} {s[2:].strip()}")
        else:
            h, m = (int(x) for x in s.split(":"))
            ap = "오전" if h < 12 else "오후"
            h12 = h if h <= 12 else h - 12
            times.append(f"{ap} {h12}:{m:02d}")
    return times


def parse_day_times(day_times):
    """날짜별 원하는 시간 {'12/18': '16:00, 16:30', '12/19': ''} → {(12, 18): ['오후 4:00', '오후 4:30']}.
    비어 있는 날짜는 빠진다 (그 날짜는 공통 '원하는 시간'을 쓴다). 2026-12-14 가원 님: 날짜마다 시간 목록을 따로."""
    out = {}
    for k, v in (day_times or {}).items():
        m = re.fullmatch(r"\s*(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*", str(k))
        t = site_times(str(v or "")) if m else []
        if t:
            out[(int(m[1]), int(m[2]))] = t
    return out


def times_for(cfg, month, day):
    """그 날짜에 노릴 시간 목록: 날짜별로 따로 고른 게 있으면 그것, 없으면 공통 '원하는 시간'."""
    own = cfg.get("day_times") or {}
    if own and day:
        for (mm, dd), t in own.items():
            if dd == int(day) and (month is None or mm == int(month)):
                return t
    return cfg.get("times") or ["*"]


def hhmm_of(site_time):
    """'오후 4:30' → '16:30'. 모양이 다르면 None ('*'는 그대로)."""
    if site_time == "*":
        return "*"
    m = re.fullmatch(r"\s*(오전|오후)\s*(\d{1,2}):(\d{2})\s*", site_time or "")
    if not m:
        return None
    h = int(m[2]) % 12 + (12 if m[1] == "오후" else 0)
    return f"{h:02d}:{m[3]}"


def site_of(hhmm):
    """'16:30' → '오후 4:30' (기록·알림에 쓰는 사이트 표기)."""
    h, m = int(hhmm[:2]), hhmm[3:5]
    return f"{'오전' if h < 12 else '오후'} {h if h <= 12 else h - 12}:{m}"


def open_targets(open_dt, wins):
    """오픈 전 새로고침 시각: 창 k는 오픈 k초 전에 한 번 (창 3개면 3·2·1초 전) + 마지막 = 오픈 시각.
    12/14 가원 님: "새로고침 시각도 없애줘 그냥 당연한거야 오픈시간 전 1초 2초 3초. 만약 창2개면 1초 2초"."""
    wins = max(1, min(int(wins or 3), 6))
    return [open_dt - datetime.timedelta(seconds=k) for k in range(wins, 0, -1)] + [open_dt]


def parse_auto_cfg(auto, day_text, times_text, submit=False, day_until="", day_times=None):
    """'12/4' → (12, 4), '16:30' → '오후 4:30' 처럼 사이트 표기로. '아무거나' → '*'.
    날짜를 쉼표로 여러 개 적으면 오픈런은 첫 날짜만, 취소표 잡기는 모두 본다.
    day_until: 날짜별 마지막 시간 글 (예: '12/19 17:00' → 12/19는 17:00 회차까지만 잡음). 비우면 예전처럼 모든 시간.
    day_times: 날짜별 원하는 시간 {'12/18': '16:00, 16:30'}. 고른 날짜는 공통 시간 대신 그 목록을 쓴다."""
    days = parse_days(day_text)
    month, day = days[0] if days else (None, "")
    times = site_times(times_text)
    return {"auto": auto, "month": month, "day": day, "days": days, "times": times or ["*"],
            "submit": bool(auto and submit), "day_until": parse_day_until(day_until),
            "day_times": parse_day_times(day_times)}


def until_text(cfg):
    """기록용: ' (날짜별 마지막 시간 12/19 17:00)' (없으면 '')."""
    lim = cfg.get("day_until") or {}
    out = f" (날짜별 마지막 시간 {', '.join(f'{m}/{d} {h}:{mi:02d}' for (m, d), (h, mi) in sorted(lim.items()))})" if lim else ""
    for (m, d), t in sorted((cfg.get("day_times") or {}).items()):
        out += f" · {m}/{d}만 따로: " + ", ".join("아무거나" if x == "*" else x for x in t[:4]) + (" …" if len(t) > 4 else "")
    return out


# ---------------- 네이버 서버 시간 ----------------
def measure_offset(log=None, seconds=3.0, fine=7):
    """네이버 서버 응답의 Date 헤더(초 단위)가 바뀌는 순간을 촘촘히 잡아 서버-내PC 시간차를 구한다.
    반환: (offset초, 오차추정초). 서버시간 = time.time() + offset"""
    conn = http.client.HTTPSConnection(TIME_HOST, timeout=5)
    samples = []  # (보낸시각, 받은시각, 서버 초)
    end = time.time() + seconds
    hard = end + 12         # Date가 안 오는 응답만 계속 오면 끝없이 돌던 것 (12/12 훈련에서 찾음) → 그만둠
    try:
        while (time.time() < end or len(samples) < 2) and time.time() < hard:
            t0 = time.time()
            conn.request("HEAD", "/", headers={"Connection": "keep-alive", "Cache-Control": "no-cache"})
            r = conn.getresponse()
            r.read()
            t1 = time.time()
            d = r.getheader("Date")
            if d:
                srv = datetime.datetime.strptime(d, "%a, %d %b %Y %H:%M:%S GMT") \
                    .replace(tzinfo=datetime.timezone.utc).timestamp()
                samples.append((t0, t1, srv))
            time.sleep(0.02)
    finally:
        conn.close()
    if not samples:
        raise RuntimeError("서버 응답에 시각(Date)이 없어요")
    best = None
    for (a0, a1, s_prev), (b0, b1, s_new) in zip(samples, samples[1:]):
        if s_new == s_prev + 1:
            # 서버가 s_new초로 넘어간 순간은 앞 응답과 뒤 응답 사이 어딘가
            lo, hi = (a0 + a1) / 2, (b0 + b1) / 2
            boundary = (lo + hi) / 2
            err = (hi - lo) / 2 + (b1 - b0) / 2
            cand = (s_new - boundary, err)
            if best is None or cand[1] < best[1]:
                best = cand
    if best is None:  # 초가 안 바뀌었으면 대략값
        t0, t1, s = samples[-1]
        best = (s + 0.5 - (t0 + t1) / 2, 0.6)
    coarse = best
    if fine and best[1] < 0.3:
        try:
            # 46차: 정밀 맞춤이 처음 값보다 정확할 때만 쓴다 (12/14 14:42 실제: ±0.046초를 ±0.374초로 덮어썼다)
            fined = _refine_offset(best, samples, fine)
            best = fined if fined and fined[1] <= coarse[1] else coarse
        except Exception:
            best = coarse
    if log:
        log(f"네이버 서버시간 맞춤: 내 PC보다 {best[0]:+.3f}초 (오차 약 ±{best[1]:.3f}초, 표본 {len(samples)}개"
            + (f", 정밀 맞춤 전 ±{coarse[1]:.3f}초" if best is not coarse else "") + ")")
    return best


CLOCK_DRIFT = 3e-5         # PC 시계가 1초에 어긋나는 정도(넉넉히): 오래된 측정값일수록 이만큼 덜 믿는다 (1시간 0.1초)


def best_offset(hist, now=None):
    """46차: 잰 값들 [(차이, 오차, 잰 때의 time(), 그때의 perf_counter())] 중 지금 가장 믿을 만한 (차이, 오차).
    12/14 실제: 오픈 1분 전엔 네이버가 붐벼 ±0.588초로 재졌는데, 18분 전에 ±0.046초로 잰 값을 버리고 그걸 써서 약 0.1초 어긋났다.
    그 사이 윈도우가 시계를 조금 고쳤으면(time()과 perf_counter()의 벌어짐) 그만큼 차이 값을 옮기고, 0.5초 넘게 벌어졌으면
    (시계를 크게 고침·절전) 그 전에 잰 값은 안 쓴다. 마지막에 잰 값은 늘 후보."""
    wall, perf = now or (time.time(), time.perf_counter())
    best = None
    for i, (off, err, w0, p0) in enumerate(hist):
        shift = (wall - w0) - (perf - p0)
        if abs(shift) > 0.5 and i < len(hist) - 1:
            continue
        cand = (off - shift, err + CLOCK_DRIFT * max(0.0, perf - p0))
        if best is None or cand[1] < best[1]:
            best = cand
    return best


def _sleep_to(t):
    """t(내 PC 시각)까지 기다린다. 마지막 3ms는 바쁜 대기 (윈도우 sleep 오차를 피하려고)."""
    while True:
        left = t - time.time()
        if left <= 0:
            return
        time.sleep(left - 0.003 if left > 0.006 else 0)


def _refine_offset(best, samples, rounds):
    """서버 시계가 다음 초로 넘어가는 순간을 겨냥해 1초에 한 번씩 요청을 보내 범위를 반씩 줄인다 (이분 탐색).
    처음 값(오차 ±20~70ms)을 ±수 ms까지 좁힌다. 응답 중간 시각에 서버가 Date를 찍었다고 본다.
    돌려주는 값: (offset, 오차) 또는 None(흔들림이 커서 못 좁힘)."""
    off, err = best
    rtts = sorted(b - a for a, b, _ in samples)
    rtt = rtts[len(rtts) // 2]
    if rtt > 0.25:
        return None
    lo, hi = -err * 1.5 - 0.005, err * 1.5 + 0.005     # 진짜 offset = off + c, c는 [lo, hi] 안 (처음 오차보다 넉넉히)
    conn = http.client.HTTPSConnection(TIME_HOST, timeout=5)
    used = 0
    try:
        conn.request("HEAD", "/", headers={"Connection": "keep-alive", "Cache-Control": "no-cache"})
        conn.getresponse().read()       # 연결을 미리 열어 둔다 (첫 요청의 연결 시간이 섞이지 않게)
        for _ in range(rounds):
            c = (lo + hi) / 2
            # 다음 서버 초 경계(내 시각) = S - (off + c). 응답 중간이 그 순간이 되게 rtt/2 먼저 보낸다
            S = int(time.time() + off + c + rtt / 2 + 0.25) + 1
            t_send = S - (off + c) - rtt / 2
            _sleep_to(t_send)
            t0 = time.time()
            conn.request("HEAD", "/", headers={"Connection": "keep-alive", "Cache-Control": "no-cache"})
            r = conn.getresponse()
            r.read()
            t1 = time.time()
            d = r.getheader("Date")
            if not d or t1 - t0 > rtt * 2 + 0.02:   # 이번 응답이 유난히 느렸으면 버린다
                continue
            srv = datetime.datetime.strptime(d, "%a, %d %b %Y %H:%M:%S GMT") \
                .replace(tzinfo=datetime.timezone.utc).timestamp()
            cm = S - (t0 + t1) / 2 - off        # 이 응답으로 알게 된 경계 값
            if srv >= S:
                lo = max(lo, cm)        # 이미 넘어감 → 경계는 중간 시각보다 앞 → offset이 cm보다 큼
            else:
                hi = min(hi, cm)
            used += 1
            if lo > hi:                 # 흔들림 때문에 엇갈림 → 처음 값으로
                return None
    finally:
        conn.close()
    if used < 2:
        return None
    jitter = (rtts[int(len(rtts) * 0.8)] - rtts[len(rtts) // 5]) / 2
    return off + (lo + hi) / 2, max((hi - lo) / 2 + jitter, 0.002)


# ---------------- 대기열 ----------------
QUEUE_RE = re.compile(r"나의\s*대기\s*순서|차례대로\s*입장\s*중|대기\s*순번\s*:?\s*[\d,]+|앞에\s*[\d,]+\s*명"
                      r"|접속자가\s*많아|잠시\s*대기\s*중|예상\s*대기\s*순번")   # waiting.booking.naver.com/.../entrance
QUEUE_NO_RE = re.compile(r"(?:나의\s*대기\s*순서|대기\s*순번|앞에)\s*:?\s*([\d,]+)")
# 대기열 입구: '예약하기를 눌러 대기순번을 발급받으세요' + [예약하기] → 눌러야 순번이 나온다
GATE_RE = re.compile(r"대기\s*순번을\s*발급|예약하기를\s*눌러")
GATE_BTN_RE = re.compile(r"^\s*예약하기\s*$")
GATE_RES_KO = {"clicked": "초록 → 누름", "grey": "회색", "none": "아직 안 그려짐", "no": "입구 아님", "ready": "초록",
               "errpage": "오류 화면 (단추 없음)", "held": "초록 → 정시에 누르려고 준비"}
# 12/11 실수 찾기 훈련(가짜 서버에 사이트 오류를 넣어 봄)에서 찾은 것: 붐빌 때 사이트가 '일시적인 오류' 안내를 띄우면
#   - 입구가 오류 화면이면 '단추가 아직 안 그려짐'으로 알고 6초를 기다렸다 (5.8초 늦게 누름)
#   - 순번 발급이 오류면 '누른 요청이 아직 안 끝남'으로 알고 15초를 기다렸다 (18초 늦게 누름)
#   - [다음]이 오류면 예약 화면을 15초 기다렸다, 마지막 예약 요청이 오류면 10초 뒤 '완료 화면 안 보임'으로 모두 멈췄다
# → 오류 안내(새로 뜬 것만)를 알아보고 [확인]으로 닫은 뒤 바로 다시 누른다.
ERR_RE = re.compile(r"일시적(인|으로)?\s*(오류|장애|문제)|오류가\s*(발생|있)|잠시\s*후\s*다시|접속이\s*(원활하지|지연|많)"
                    r"|요청이\s*(많|지연|폭주)|서비스\s*(점검|이용이\s*원활)|네트워크\s*(오류|상태|연결)|처리\s*중\s*(오류|문제)"
                    r"|Service\s*Unavailable|Bad\s*Gateway|Gateway\s*Time")
# '이미 예약하신 내역이 있습니다' (1인 1회): 앞서 누른 예약이 응답만 오류였고 실제로는 된 경우 → 더 누르지 않고 확인하라고 알림
DUP_RE = re.compile(r"이미\s*(예약|신청)(하신|한|된|되어|이)|중복\s*(예약|신청)|예약\s*가능\s*(횟수|수량|인원|매수)[^\n]{0,4}초과"
                    r"|1인\s*1(회|매|건)만")
# 12/12 2차 훈련에서 찾은 것:
#   - 체크박스형 질문('네, 확인했습니다 (필수)')·[필수] 약관 동의 칸이 있으면 못 채워 '필수 항목' 안내만 반복 → 모두 멈춤
#   - 인원 칸이 0명이면 [다음]이 꺼져 있어 '그 사이 마감'으로 알고 계속 건너뜀
#   - [다음] 응답 15초·예약 응답 10초가 넘으면 기다리기를 그만둠 (붐비면 더 걸릴 수 있음)
#   - 보안문자(자동입력 방지)가 떠도 아무 알림이 없었음
CAPTCHA_JS = """() => {
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  for (const f of document.querySelectorAll('iframe')) if (/captcha/i.test(f.src || '') && vis(f)) return 'captcha';
  for (const i of document.querySelectorAll('img')) if (/보안\\s*문자|captcha/i.test((i.alt || '') + ' ' + (i.src || '')) && vis(i)) return i.alt || 'captcha';
  const m = (document.body ? document.body.innerText : '').match(/자동\\s*입력\\s*방지|보안\\s*문자|로봇이\\s*아닙니다|captcha/i);
  return m ? m[0] : '';
}"""
# 체크박스: 글자가 '(필수)·네·확인했습니다·동의합니다'면 켠다. '(선택)·마케팅·광고·수신·이벤트'와 '전체 동의'는 건드리지 않는다.
CHECK_JS = """() => {
  const vis = e => e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const OPT = /[([]\\s*선택\\s*[)\\]]|마케팅|광고|수신|이벤트|혜택|소식|전체\\s*동의|모두\\s*동의/;
  const OK = /[([]\\s*필수\\s*[)\\]]|필수|^\\s*네(\\s|,|\\.|$)|확인했|확인하였|확인합니다|동의합니다|동의함/;
  let n = 0;
  for (const e of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
    const own = e.tagName === 'INPUT';
    if (own ? (e.checked || e.disabled) : e.getAttribute('aria-checked') === 'true') continue;
    const lab = own && e.labels && e.labels.length ? e.labels[0] : e.closest('label');
    let t = ((lab && lab.innerText) || (own ? '' : (e.innerText || e.getAttribute('aria-label') || ''))
             || (e.nextElementSibling ? e.nextElementSibling.innerText : '') || '').trim();
    if (!t || OPT.test(t) || !OK.test(t)) continue;
    const target = vis(e) ? e : (vis(lab) ? lab : null);
    if (!target) continue;
    target.click();
    n++;
  }
  return n;
}"""
# 인원(수량) 칸이 0이라 [다음]이 꺼져 있으면 [+]를 한 번 누른다 (1인 1매). [다음]이 켜져 있으면 아무것도 안 함.
QTY_JS = """() => {
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const next = [...document.querySelectorAll('button')].find(b => vis(b) && /^\\s*다음\\s*(단계)?\\s*$/.test(b.innerText || ''));
  if (!next || !(next.disabled || /disabled/i.test(next.className || '') || next.getAttribute('aria-disabled') === 'true')) return 'ok';
  const plus = [...document.querySelectorAll('button, [role=button], a')].filter(b => vis(b) && !b.disabled
    && (/^\\s*[+＋]\\s*$/.test(b.innerText || '') || /증가|추가|더하기|늘리기|plus|increase/i.test(
        (b.getAttribute('aria-label') || '') + ' ' + (b.title || '') + ' ' + (b.className || ''))));
  for (const b of plus) {
    for (let p = b.parentElement, i = 0; p && i < 4; p = p.parentElement, i++) {
      const t = p.innerText || '';
      if (/(^|\\D)0(\\D|$)/.test(t) && (/인원|수량|매수|명|매/.test(t) || i < 2)) { b.click(); return 'plus'; }
    }
  }
  return 'off';
}"""
NET_WAIT_MAX = 60         # 누른 뒤 사이트 요청이 아직 응답 중이면 이만큼(초)까지는 기다린다 ([다음]·마지막 버튼)
ERR_TRIES = 3             # [다음] 뒤 오류 안내가 뜨면 [확인] 뒤 다시 누르는 횟수 (넘으면 날짜 화면부터 다시)
ERR_TRIES_FINAL = 6       # [동의하고 예약하기] 뒤 오류 안내 → 다시 누르는 횟수 (넘으면 날짜 화면부터 다시)



def fire_won(page):
    """바로 보낸 요청이 이미 예약됐는가 (끝났고 예약 번호가 있음)."""
    t = getattr(page, "_fire", None)
    try:
        return bool(t is not None and t.done() and not t.cancelled() and (t.result() or {}).get("bookingId"))
    except Exception:
        return False

class SiteError(Exception):
    """사이트가 '일시적인 오류' 안내를 계속 띄움 (마감과 다름: 그 시간은 아직 남아 있을 수 있다)."""
# 입구 화면은 리액트 화면이라 [예약하기] 단추가 HTML 다음에 데이터를 받아 그려질 수 있다. 붐벼서 그게 0.5초 넘게 걸리면
# 예전엔 단추가 그려지기 전에 다음 새로고침을 해 버려 초록을 영영 못 볼 수 있었다 → 단추가 그려질 때까지(최대 이만큼) 새로고침을 미룬다.
GATE_RENDER_MAX = 6.0
GATE_ERR_GAP = 0.3        # 순번 발급이 '일시적인 오류'면 누른 때부터 이만큼 지나 다시 누른다 (창마다 1초에 3번쯤, 사람이 닫고 다시 누르는 정도)
# 12/14 실제 오픈: 진짜 네이버 입구가 화면 안 누름(e.click())을 무시했다 → 입구만 진짜 마우스 클릭(press_gate).
# 예약 화면(날짜·시간·[다음]·'네'·마지막 버튼)은 화면 안 누름: 12/4~12/14 15:09 실제 네이버에서 계속 먹었고, 진짜 클릭은
# 창이 최소화·가려져 있으면 0.7초를 기다리다 실패한다 (12/14 19:26: 날짜·시간 2.0초, [다음] 0.73초 → 12/19 오전 10:30 놓침.
# 12/4에 고쳤던 것을 오후 입구 고침(#75)에서 날짜·시간까지 바꾸며 되살렸다).
TRUSTED_CLICK = False
# 입구 화면인지 (순번을 받기 전): [예약하기] 단추가 보이거나 '대기순번을 발급' 글자가 있으면 true
GATE_SEEN_JS = """(pat) => {
  const t = document.body ? document.body.innerText : '';
  if (/나의\\s*대기\\s*순서/.test(t)) return false;
  if (new RegExp(pat).test(t)) return true;
  return [...document.querySelectorAll('button[data-nlog-area="bok_waiting.booking"], button.btn_booking, button, a')]
    .some(e => e.getClientRects().length > 0 && /^\\s*예약하기\\s*$/.test(e.innerText || ''));
}"""
DIRECT_SOFT = True         # 12/14 팝콘 방식: 취소표 확인 때 일정 요청을 화면 안에서 바로 다시 부름 (달 넘기기 대신)
SCHED_FETCH_JS = """async ([url, body, h]) => {
  const r = await fetch(url, {method: 'POST', body, headers: h, credentials: 'include', cache: 'no-store'});
  if (!r.ok) return null;
  try { return await r.json(); } catch (e) { return null; }
}"""
IN_PLACE_MAX = 0.9         # 화면 안에서 바로 찾기에 쓰는 최대 시간(초). 넘으면 바로 전체 새로고침 (12/14 19:36: 4.1초 씀)
APOLLO_SOFT = True         # 12/14 '2번': 화면이 쓰는 일정 질의(Apollo)를 그 자리에서 다시 부름 → 달력·시간 목록이 새로고침 없이 바뀜
APOLLO_REFETCH_JS = """async (only) => {
  const ok = c => !!c && typeof c === 'object' && !!c.cache && (typeof c.getObservableQueries === 'function' || !!c.queryManager);
  const find = () => {
    if (ok(window.__nbkApollo)) return window.__nbkApollo;
    if (ok(window.__APOLLO_CLIENT__)) return window.__APOLLO_CLIENT__;
    const roots = [document.getElementById('root'), document.getElementById('__next'), ...document.querySelectorAll('body > div')];
    for (const el of roots) {
      if (!el) continue;
      const k = Object.keys(el).find(k => k.startsWith('__reactContainer$') || k.startsWith('__reactFiber$'));
      if (!k) continue;
      const st = [el[k]]; let n = 0;
      while (st.length && n++ < 20000) {
        const f = st.pop(); if (!f) continue;
        const p = f.memoizedProps, v = p && (p.client || (p.value && p.value.client));
        if (ok(v)) return v;
        if (f.sibling) st.push(f.sibling);
        if (f.child) st.push(f.child);
      }
    }
    return null;
  };
  const c = find();
  if (!c) return {why: 'noclient'};
  window.__nbkApollo = c;
  let qs = [];
  try { qs = [...(c.getObservableQueries ? c.getObservableQueries('active') : c.queryManager.getObservableQueries('active')).values()]; }
  catch (e) { return {why: 'noqueries'}; }
  const nm = q => q.queryName || (((q.options || {}).query || {}).definitions || []).map(d => d.name && d.name.value).find(Boolean) || '';
  // only: 다시 부를 질의 이름(정규식). 평소 확인은 'schedule'(날짜별 남은 수)만 → 요청 1개. 없으면 이름에 schedule이 든 것 모두.
  let sq = only ? qs.filter(q => new RegExp(only).test(nm(q))) : [];
  if (!sq.length) sq = qs.filter(q => /schedule/i.test(nm(q)));
  if (!sq.length) return {why: 'noschedule', names: qs.map(nm).slice(0, 20)};
  const rs = await Promise.all(sq.map(q => q.refetch().catch(() => null)));
  for (const r of rs) if (r && r.data && r.data.schedule) return {n: sq.length, data: {data: r.data}};
  if (only && rs.some(Boolean)) return {n: sq.length, ok: true};
  return {why: 'nodata', n: sq.length};
}"""
GATE_RETRY_SEC = 0.5      # (12/14 실제 오픈 뒤 2.5→0.5: 누름이 안 먹었으면 바로 다시)  입구 [예약하기]를 누른 뒤 아직 입구 화면이면 이만큼 지나서 다시 누른다 (그 사이 다시 누르면 순번을 또 받을 수 있음)
# 46차(12/14 15:00 실제 기록을 다시 봄): 단추가 오픈 1~2초 전에 이미 초록이었고, 그때 누른 세 번(-1.44·-0.70·-0.43초)은 모두 0.4~0.7초 뒤
# 입구 화면으로 되돌아왔다. 반면 오픈 1초 전에 연 그 화면의 단추를 오픈 뒤 사람이 누르자 새로고침 없이 순번을 받았다.
# → 초록이 미리 켜졌으면 손가락만 얹어 두고 정시(서버 시각)에 누른다. 창마다 조금씩 늦게 눌러 시계가 조금 틀려도 하나는 맞게 한다.
# 셋째를 0.4초로 둔 까닭: 서버가 정시보다 조금 늦게 받기 시작하면 셋 다 함께 되돌아와 0.5~1초를 잃는다 (경쟁 판 4601. 모의 계산으로 고름)
GATE_HOLD_OFFS = (0.03, 0.12, 0.40)  # 정시 + 이만큼(초): 첫째·둘째·셋째 창 (시계 오차가 크면 더 벌린다, gate_slot)
GATE_PROBE_MIN = 1.5      # 오픈까지 이보다 많이 남았으면 창 하나만 한 번 미리 눌러 본다 (혹시 미리 받아 주면 그게 가장 빠름, 되돌아와도 정시 전에 다시 준비됨)
GATE_BLANK_SEC = 1.5      # 입구 화면이 하얗게 빈 채 기다리는 요청도 없으면 이만큼 뒤 다시 연다 (12/14 엣지: 100초 넘게 빈 화면에 멈춤)
GATE_RETRY_NONE = 0.2     # 눌렀는데 사이트가 요청을 하나도 안 보냈으면(안 눌린 것) 이만큼 뒤 바로 다시 누른다 (47차, 처음 한 번. 그 뒤는 GATE_RETRY_SEC)
GATE_BUSY_SHARE = 0.7     # 누른 뒤 보낸 요청에 답이 없을 때: 더 먼저 누른 창이 아직 기다리고 있으면 이 창은 이만큼마다 다시 누른다 (세 번 뒤부터는 2배씩)
GATE_BUSY_MAX = 2.0       # 〃 가장 먼저 누른 창(또는 혼자인 창)은 그 요청을 끊지 않고 이만큼 기다린다 (되풀이할 때마다 2배. 12/14: 15초를 기다려 사람이 먼저 눌렀다)
GATE_NAV_GAP = 0.15       # 누른 뒤 보낸 요청의 답이 방금 왔으면 순번 화면으로 넘어가기 시작할 틈 (이때 또 누르면 순번을 두 번 받는다)
ENTRANCE_DIRECT = True    # 정시에 단추가 아직 회색이면 창 하나는 새로고침 대신 그 화면 안에서 순번 화면(…/entrance)으로 바로 넘어가 본다 (47차. 진짜 네이버 미확인: 막히면 입구로 되돌아오고, 안 먹으면 바로 새로고침)
ENTRANCE_TRIES = 2        # 〃 오픈 한 번에 이만큼까지만
ENTRANCE_CHECK_SEC = 3.0  # 〃 순번 화면 주소인데 이만큼 지나도 대기열 글자가 없으면 입구로 돌아간다
# 47차: 입구 단추는 화면을 연 때의 '이 PC 시계'로 초록·회색을 정하는 것 같다(강한 짐작). 12/14 집 PC 시계가 8.1초 빨랐는데, 오픈 12초 전에 연 화면은
# 회색, 2초 전에 연 화면은 초록이었다. 시계가 맞는 PC면 정시 뒤 새로고침하고 그려지기까지 0.2~0.7초(실제 기록 20여 번)를 잃는다.
# → 오픈 직전 입구 화면 안의 시계만 12/14와 똑같이 8초 빠르게 해서 초록을 미리 켜 두고, 누르기는 그대로 서버시간 정시에 한다.
# 순번을 줄지는 서버가 정한다(일찍 누르면 되돌려 보냄). 그 시계로 화면이 안 그려지면 끄고 다시 연다 (clock_reload).
GATE_CLOCK_AHEAD = 8.0    # 0이면 안 함
GATE_CLOCK_LOAD = 4.0     # 오픈 이만큼(초) 전에 그 창들의 입구를 한 번 새로 연다 (새로 열어야 단추 색을 다시 정함)
CLOCK_JS = """(() => { try {
  if (!location.hostname.startsWith('waiting.booking.') || window.__nbkClock) return;
  const R = Date, S = %d, U = %d, n0 = R.now();
  if (n0 < U - 30000 || n0 > U + 60000) return;
  try { if (sessionStorage.getItem('nbkClockOff') === String(U)) return; } catch (e) {}
  window.__nbkClock = S;
  window.Date = new Proxy(R, {
    construct: (t, a, n) => Reflect.construct(t, a.length ? a : [t.now() + S], n),
    apply: () => new R(R.now() + S).toString(),
    get: (t, k) => k === 'now' ? () => t.now() + S : Reflect.get(t, k)
  });
} catch (e) {} })()"""
# 입구·순번 화면은 한 장짜리 앱(12/14 저장한 화면: /assets/index-….js 하나)이라, 주소만 바꾸고 알려 주면 새로 열지 않고 그 화면으로 넘어갈 수 있다
ROUTE_JS = "(u) => { history.pushState(history.state, '', u); window.dispatchEvent(new PopStateEvent('popstate', {state: history.state})); }"
ROUTE_WAIT = 0.08         # 〃 이만큼 안에 아무 요청도 안 나가면 안 먹은 것 → 입구를 새로 연다
LOG_HOST_RE = re.compile(r"^(sentry|nlog|lcs|ntm|wcs|siape|tivan|log)\d*[.-]")     # 통계·오류 기록용 주소 (순번 요청이 아님)
GATE_EARLY_RESET = 1.0    # 오픈 전에 미리 누른 창이 이만큼 그대로면 안 누른 창으로 되돌려 정시에 누른다
GATE_BLANK_QUIET = 0.6    # 마지막 요청이 끝난 뒤 이만큼 계속 비어 있어야 흰 화면으로 본다
OFFSET_OK = 0.06          # 서버시간 오차가 이보다 크면 오픈 1분 전에 더 잰다
OPEN_WAIT_SEC = 60        # 대기열도 예약창도 안 보일 때 기다리는 시간
OPEN_RELOADS = 15         # 아직 '예약오픈'일 때 새로고침하는 횟수
PLAIN_GRACE = 5           # 로그인용 창을 연 뒤 닫힘을 살피기 시작할 때까지(초)
QUEUE_POLL_SEC = 0.1      # 예약창이 열렸는지·대기열 화면 글자를 보는 간격 (화면만 봄, 요청 없음. 예전 0.3초)
FINAL_RE = re.compile(r"동의하고\s*예약(\s*신청)?하기")   # 마지막 버튼 (병원 등은 '예약 신청하기')
# '선택한 일정의 예약이 마감되었습니다. 다른 날짜와 시간을 선택해 주세요.' (그 사이 다른 사람이 가져감)
CLOSED_RE = re.compile(r"예약이\s*마감되었|마감되었습니다|다른\s*날짜와\s*시간을\s*선택")
# 12/14 20:22 실제: 대기열로 들어오면 입장권이 20분('19분 3초 내에 예약을 완료해주세요'). 만료·무효면 마지막 버튼 뒤 이 안내 +
# [예약 대기열 순번 다시받기] (<div class="confirm_alert_con" role="dialog"> … <a class="btn_bottom">). 예전엔 몰라서 10초 뒤 '확인 필요'로 모두 멈췄다
# (연구용) 입장권 값이 화면의 어디(주소·쿠키·저장소)에 들어 있는지 '이름'만 돌려준다 (값은 돌려주지 않음)
TICKET_WHERE_JS = """(t) => { const w = []; try { if (location.href.includes(t)) w.push('주소'); } catch (e) {}
  try { for (const c of document.cookie.split(';')) { const i = c.indexOf('='); if (i > 0 && decodeURIComponent(c.slice(i + 1)).includes(t)) w.push('쿠키:' + c.slice(0, i).trim()); } } catch (e) {}
  for (const [nm, st] of [['local', window.localStorage], ['session', window.sessionStorage]]) {
    try { for (let i = 0; i < st.length; i++) { const k = st.key(i); if ((st.getItem(k) || '').includes(t)) w.push(nm + ':' + k); } } catch (e) {} }
  try { if (JSON.stringify(window.__APOLLO_STATE__ || {}).includes(t)) w.push('APOLLO_STATE'); } catch (e) {}
  return w.join(',') || '못 찾음'; }"""
# 12/14 20:39 가원 님: 대기열로 들어오면 위에 'N분 N초 내에 예약을 완료해주세요'(20분). 끝난 입장권으로 누르면 실패해서 기회 한 번을 날린다
# → 남은 시간을 읽어 두고, 끝나는 즉시(TICKET_RENEW_AFTER초 뒤) 새로 열어 순번을 다시 받는다 (그 사이엔 찾지 않음)
TICKET_LEFT_JS = r"""() => { const t = (document.body && document.body.textContent) || '';
  let m = t.match(/(?:(\d+)\s*분\s*)?(\d+)\s*초\s*내에\s*예약을\s*완료/);
  if (m) return (+(m[1] || 0)) * 60 + (+m[2]);
  m = t.match(/(\d+)\s*분\s*내에\s*예약을\s*완료/);
  return m ? (+m[1]) * 60 : null; }"""
TICKET_RENEW_AFTER = 1.2    # 남은 시간이 0이 된 뒤 이만큼 지나 새로 연다. 화면은 초 단위로 내림해 보여 주므로 실제 끝은 최대 1초 늦다
#   (가짜 서버: 0.3초 뒤에 열었더니 아직 안 끝난 입장권이라 그대로 → 곧 끝난 입장권으로 눌러 실패)
CLOSED_REOPEN_SEC = 0       # 닫힌('운영하지 않는') 동안 다시 열기의 가장 짧은 간격. 0 = 설정 간격 그대로 (12/16 23:17 깅이: 닫힌 동안은 직접 쉬겠다, 0.5초 유지)
LIMIT_WAIT = 60             # '과다한 요청'으로 막히면 이만큼 아무 요청도 안 보내고 쉰 뒤 한 번 다시 연다. 또 막혀 있으면 두 배씩
LIMIT_WAIT_MAX = 600        # (최대 10분). 12/16 실제: 막힌 채 8초마다 다시 열기를 20분 넘게 되풀이했다
TICKET_FIRE = True          # 대기열 중에도 입장권 쿠키를 요청에 실어 바로 보낸다 (44차. 거절되면 그 실행에선 화면 누르기로 돌아감)
TICKET_FIRE_BLOCK = 25 * 60  # 입장권 시계를 마지막으로 본 뒤 이만큼은 바로 보내기를 쉰다 (입장권 20분 + 다시 받는 틈)
TICKET_READ_EVERY = 20      # 남은 시간을 다시 읽는 간격(초). 모를 때는 3초마다
# 예약 페이지 닫힘·열림 기록과 통계 (12/14 가원 님: "오픈시간과 닫히는시간도 계속 정보 수집해서 통계내줘")
# 처음 기록 = 12/14까지 두 PC 실행기록에서 본 것 (네이버_예약페이지_패턴.md). 그 뒤로는 풍뎅이가 닫힘·열림을 볼 때마다
# 실행기록/<PC>/네이버_열림닫힘.jsonl 에 한 줄씩 더하고(실행기가 GitHub에 올림), 켤 때 모든 PC 기록을 합쳐 통계를 다시 낸다.
PAGE_SEED = [   # (닫힌 시각, 다시 열린 시각) — None = 못 봄(풍뎅이가 꺼져 있었음)
    ("2026-11-30 21:35", "2026-11-30 22:24"), ("2026-12-01 00:23", "2026-12-01 02:21"), (None, "2026-12-01 19:31"),
    ("2026-12-01 20:25", "2026-12-01 22:24"), ("2026-12-02 00:26", None), ("2026-12-02 08:26", None),
    ("2026-12-02 12:29", "2026-12-02 14:25"), ("2026-12-02 16:29", None), ("2026-12-02 20:34", "2026-12-02 22:32"),
    ("2026-12-03 00:33", "2026-12-03 02:26"), (None, "2026-12-04 05:05"), ("2026-12-04 08:23", "2026-12-04 10:27"),
    ("2026-12-04 12:35", "2026-12-04 14:04"), ("2026-12-04 16:38", "2026-12-04 18:38"), ("2026-12-04 20:41", "2026-12-04 22:48"),
    ("2026-12-05 00:47", "2026-12-05 02:50"), ("2026-12-05 05:06", None), ("2026-12-14 16:36", "2026-12-14 18:38"),
    ("2026-12-14 20:45", None),
    ("2026-12-15 04:54", None),     # 12/15 가원 님이 알려 준 닫힘 시각 (풍뎅이는 05:54에 켜서 그때 봄)
]
PAGE_WRONG = {"2026-12-15 06:13:28"}    # 잘못 남은 '열림' 기록 (새로고침 실패를 열림으로 착각) → 통계에서 뺀다
PAGE_FILE = "네이버_열림닫힘.jsonl"
PAGE_ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
PC_NAME = re.sub(r"[^\w.-]", "_", platform.node() or "pc")     # 실행기가 쓰는 실행기록/<PC> 폴더 이름과 같게
PAGE_DEF = (23, 47, 33, 4, 50, 26, 89, 127, 119, 119, 154, 124)   # 기록이 모자랄 때: 닫힘 +분·열림 +분·닫혀 있던 분·열려 있던 분 (처음~끝, 보통)
_PAGE = {"closes": None, "opens": None}  # [(시각, 정확한지)] — 처음 부를 때 읽는다
_PAGE_LOCK = threading.Lock()


def _page_ts(text):
    return datetime.datetime.strptime(text[:16], "%Y-%m-%d %H:%M").timestamp() + (float(text[17:]) if len(text) > 17 else 0)


def _page_load():
    """처음 기록 + 모든 PC의 실행기록/<PC>/네이버_열림닫힘.jsonl 을 읽는다 (한 번만)."""
    if _PAGE["closes"] is not None:
        return
    closes, opens = [], []
    for c, o in PAGE_SEED:
        if c:
            closes.append((_page_ts(c), True))
        if o:
            opens.append((_page_ts(o), True))
    for f in (PAGE_ROOT / "실행기록").glob(f"*/{PAGE_FILE}"):
        try:
            for ln in f.read_text(encoding="utf-8").splitlines():
                try:
                    d = json.loads(ln)
                    if d.get("closed"):
                        closes.append((_page_ts(d["closed"]), bool(d.get("exact"))))
                    if d.get("opened") in PAGE_WRONG:
                        continue
                    if d.get("opened"):
                        opens.append((_page_ts(d["opened"]), bool(d.get("exact", True))))
                except Exception:
                    continue
        except OSError:
            continue
    _PAGE["closes"], _PAGE["opens"] = closes, opens


def page_note(kind, ts, exact):
    """닫힘('closed')·열림('opened')을 기록에 더하고 파일에 한 줄 남긴다 (실행기가 GitHub에 올림). 실패해도 멈추지 않는다."""
    with _PAGE_LOCK:
        _page_load()
        (_PAGE["closes"] if kind == "closed" else _PAGE["opens"]).append((ts, exact))
    line = json.dumps({kind: f"{datetime.datetime.fromtimestamp(ts):%Y-%m-%d %H:%M:%S}", "exact": exact, "pc": PC_NAME},
                      ensure_ascii=False)
    try:
        f = PAGE_ROOT / "실행기록" / PC_NAME / PAGE_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def page_events(now=None):
    """기록을 닫힘 한 번씩으로 묶는다: [(닫힌 시각|None, 닫힘이 정확한지, 열린 시각|None, 열림이 정확한지)].
    여러 창·두 PC가 같은 닫힘을 따로 남겨도 하나로 (가장 이른 것). 사이에 열림이 없고 3시간 안이면 같은 닫힘."""
    with _PAGE_LOCK:
        _page_load()
        lim = (now or time.time()) + 60          # PC 시계가 틀려 '앞으로'인 기록은 빼고 (가상 시험 PC 등)
        cl = sorted(x for x in _PAGE["closes"] if x[0] <= lim)
        op = sorted(x for x in _PAGE["opens"] if x[0] <= lim)
    opens = []
    for t, ex in op:
        if opens and t - opens[-1][0] < 600:
            continue
        opens.append((t, ex))
    ev, prev = [], float("-inf")
    for o, oex in opens + [(None, False)]:
        cands = [(t, ex) for t, ex in cl if prev < t and (o is None or t < o)]
        groups = []
        for t, ex in cands:
            if groups and t - groups[-1][-1][0] < 3 * 3600:
                groups[-1].append((t, ex))
            else:
                groups.append([(t, ex)])
        for g in groups[:-1]:
            ev.append((g[0][0], g[0][1], None, False))
        if groups:
            ev.append((groups[-1][0][0], groups[-1][0][1], o, oex))
        elif o is not None:
            ev.append((None, False, o, oex))
        prev = o if o is not None else prev
    return ev


def page_last_close(now, keep=72 * 3600):
    """(정확히 본 마지막 닫힘, 그 뒤 닫힌 걸 처음 본 때). 열림 기록이 그 뒤에 없을 때만. 방금 켜서 본 닫힘(정확하지 않음)은
    새로 닫힌 증거가 아니라서 그 앞의 정확한 닫힘을 찾아 올라간다. keep(사흘)보다 오래됐으면 모른다고 본다."""
    known = seen = None
    for c, cex, o, _ in reversed(page_events(now)):
        if o is not None or c is None:
            break
        if cex:
            known = c if now - c < keep and c < now - 60 else None
            break
        seen = c
    return known, seen


def _page_open_min(ts):
    """2·6·10·14·18·22시에서 몇 분 뒤인지."""
    d = datetime.datetime.fromtimestamp(ts)
    return ((d.hour - 2) % 4) * 60 + d.minute + d.second / 60


def page_stats(now=None):
    """통계: 닫히는 때(0·4·8·12·16·20시에서 몇 분 뒤), 열리는 때(2·6·10·14·18·22시에서 몇 분 뒤),
    닫힌 뒤 열릴 때까지 걸린 분, 지금 닫혀 있으면 닫힌 시각."""
    now = now or time.time()
    ev = page_events(now)
    mins, omins, durs = [], [], []
    for c, cex, o, oex in ev:
        if c is not None and cex:
            d = datetime.datetime.fromtimestamp(c)
            m = (d.hour % 4) * 60 + d.minute + d.second / 60
            if m < 60:                      # 그 밖(예: 11/30 밤 21:35, 12/5 05:06)은 예외로 뺀다
                mins.append(m)
        if o is not None and oex and _page_open_min(o) < 90:     # 그 밖(예: 12/1 19:31, 12/4 05:05)은 예외로 뺀다
            omins.append(_page_open_min(o))
        if c is not None and cex and o is not None and oex and 60 <= (o - c) / 60 <= 300:
            durs.append((o - c) / 60)       # 1시간 안(11/30 밤 49분)·5시간 넘게(12/1 낮 12시간)는 예외로 뺀다
    ups = []                                # 열리고 다음에 닫힐 때까지 걸린 분 (둘 다 정확히 본 것만)
    for (_, _, o, oex), (c, cex, _, _) in zip(ev, ev[1:]):
        if o is not None and oex and c is not None and cex and 60 <= (c - o) / 60 <= 300 and _page_open_min(o) < 90:
            ups.append((c - o) / 60)        # 제때 열린 것만 (12/4 05:05처럼 엉뚱한 때 열린 건 뺀다)
    lo, hi, med, olo, ohi, omed, dlo, dhi, dmed, ulo, uhi, umed = PAGE_DEF
    if len(ups) >= 3:
        ulo, uhi, umed = min(ups), max(ups), statistics.median(ups)
    if len(mins) >= 3:
        lo, hi, med = min(mins), max(mins), statistics.median(mins)
    if len(omins) >= 3:
        olo, ohi, omed = min(omins), max(omins), statistics.median(omins)
    if len(durs) >= 3:
        dlo, dhi, dmed = min(durs), max(durs), statistics.median(durs)
    last = ev[-1] if ev else None
    # 지금 닫혀 있음 = 마지막 닫힘 뒤 열림을 아직 못 봤고, 가장 길게 걸린 때 + 1시간이 안 지남 (그 뒤엔 꺼진 사이 열렸다고 본다)
    closed = (last[0] if last and last[2] is None and last[0] is not None and now - last[0] < (dhi + 60) * 60 else None)
    return {"lo": lo, "hi": hi, "med": med, "n": len(mins), "olo": olo, "ohi": ohi, "omed": omed, "on": len(omins),
            "dlo": dlo, "dhi": dhi, "dmed": dmed, "dn": len(durs), "ulo": ulo, "uhi": uhi, "umed": umed, "un": len(ups),
            "closed": closed, "opened": last[2] if last and not closed else None}


def page_next_open(c0, st):
    """c0에 닫혔으면 언제쯤 열릴지 (처음, 끝): 닫힌 뒤 첫 2·6·10·14·18·22시 + 열림 분, 걸린 시간 기록과 겹치는 데만."""
    d = datetime.datetime.fromtimestamp(c0)
    b = d.replace(minute=0, second=0, microsecond=0) - datetime.timedelta(hours=(d.hour - 2) % 4)
    b = b.timestamp()
    while b + st["ohi"] * 60 <= c0:
        b += 4 * 3600
    lo, hi = b + st["olo"] * 60, b + st["ohi"] * 60
    dlo, dhi = c0 + st["dlo"] * 60, c0 + st["dhi"] * 60
    if max(lo, dlo) < min(hi, dhi):
        lo, hi = max(lo, dlo), min(hi, dhi)
    return lo, hi


def page_next_close(o, st):
    """o에 열렸으면 언제쯤 닫힐지 (처음, 끝): 열린 뒤 첫 0·4·8·12·16·20시 + 닫힘 분, 열려 있던 시간 기록과 겹치는 데만."""
    d = datetime.datetime.fromtimestamp(o)
    b = (d.replace(minute=0, second=0, microsecond=0) - datetime.timedelta(hours=d.hour % 4)).timestamp()
    while b + st["hi"] * 60 <= o:
        b += 4 * 3600
    lo, hi = b + st["lo"] * 60, b + st["hi"] * 60
    ulo, uhi = o + st["ulo"] * 60, o + st["uhi"] * 60
    if max(lo, ulo) < min(hi, uhi):
        lo, hi = max(lo, ulo), min(hi, uhi)
    return lo, hi


SLOTS_PER_DAY = 22   # 하루 타임 수 (10:30~21:00, 30분마다. 실제 시간 목록 22칸)
SALE_DAYS = 8        # 예약 받는 날 수 (12/18~12/25)
SLOT_CAP = 45        # 한 타임 정원 (12/14 22:43 실제 시간 목록: 22타임 모두 unitStock 45)


def page_pattern(now=None):
    """서버시간 옆에 보일 (제목, 내용). 열림 기준으로 (12/14 가원 님: "닫힘을 열림기준으로 n시간 뒤라고"). 기록이 늘 때마다 바뀐다."""
    now = now or time.time()
    st = page_stats(now)
    f = lambda m: int(round(m))
    hm = lambda ts: datetime.datetime.fromtimestamp(ts).strftime("%H:%M")
    dur = lambda m: f"{int(m // 60)}시간" + (f" {f(m % 60)}분" if f(m % 60) else "")
    lines = [f"열림  2·6·10·14·18·22시 +{f(st['olo'])}~{f(st['ohi'])}분 (보통 +{f(st['omed'])}분)",
             f"닫힘  열리고 약 {st['umed'] / 60:.0f}시간 뒤 ({dur(st['ulo'])}~{dur(st['uhi'])})"]
    live = _PAGE.get("live")              # 지금 이 실행이 닫힌 걸 보고 있는 중 (오래 닫혀 있어도 '닫힘'으로 보이게)
    if st["closed"] or live:
        # 12/15 23:41 가원 님: 켠 때(23:41)가 아니라 진짜 닫힌 때(04:54)를 써야 한다 → 정확히 본 마지막 닫힘을 쓴다
        c0 = page_last_close(now)[0] or st["closed"] or live
        lo, hi = page_next_open(c0, st)
        dc = datetime.datetime.fromtimestamp(c0)
        day = "" if dc.date() == datetime.date.fromtimestamp(now) else f"{dc.month}/{dc.day} "
        lines.append(f"지금  {day}{hm(c0)}부터 닫힘 → " + (f"{hm(lo)}~{hm(hi)}쯤 열릴 듯" if hi > now else "언제 열릴지 몰라요 (평소보다 김)"))
        fr = _PAGE.get("free")
        if fr and now - fr[0] < 300:          # 닫힌 동안 조회한 빈 시간 (원하는 날짜만). 5분 넘게 못 받았으면 안 보인다
            lines.append(f"빈자리  " + (", ".join(fr[1][:4]) + (f" 외 {len(fr[1]) - 4}개" if len(fr[1]) > 4 else "") if fr[1] else "없음")
                         + f" · {hm(fr[0])} 조회 ({CLOSED_PROBE_SEC // 60}분마다)")
    elif st["opened"] and now - st["opened"] < st["uhi"] * 60:
        lo, hi = page_next_close(st["opened"], st)
        lines.append(f"지금  {hm(st['opened'])}에 열림 → {hm(lo)}~{hm(hi)}쯤 닫힐 듯")
    else:
        d = datetime.datetime.fromtimestamp(now)
        b = d.replace(hour=d.hour - d.hour % 4, minute=0, second=0, microsecond=0).timestamp()
        while b + st["hi"] * 60 < now:
            b += 4 * 3600
        lines.append(f"다음  {hm(b + st['lo'] * 60)}~{hm(b + st['hi'] * 60)}쯤 닫힐 듯")
    lines.append(f"정원  한 타임 {SLOT_CAP}명 · 하루 {SLOT_CAP * SLOTS_PER_DAY:,}명({SLOTS_PER_DAY}타임) · {SALE_DAYS}일 총 {SLOT_CAP * SLOTS_PER_DAY * SALE_DAYS:,}명")
    return f"📅 예약 페이지 패턴 (열림 {st['on']}번·닫힘 {st['n']}번 기록)", "\n".join(lines)


# 35차 (12/14 밤) 요청 바로 보내기 = 팝콘식 '장전': 마지막 버튼이 보내는 요청(submitBooking)은 시간마다 7개 값만 다르다
# (22:43 성공·22:45 마감 기록 비교: slotId, priceTypeJson[0].slotId, startMinute/endMinute, startDate/endDate, startDateTime/endDateTime).
# → 지난번 실제 요청을 틀로 두고, 일정 데이터에 빈자리가 보이면 그 날짜의 시간 목록(hourlySchedule)을 창 안에서 받아
#   번호만 바꿔 바로 보낸다. 화면 누르기(1.2~1.7초)는 그대로 같이 가고, 마지막 버튼 직전에 이 결과를 본다:
#   됐으면 끝, '마감(RT47)'이면 누르지 않고 다음으로, 그 밖(틀이 안 먹음 등)이면 예전처럼 화면에서 누른다.
DIRECT_FIRE = True
FIRE_FILE = "바로보내기_틀.json"     # BASE 아래 (이 PC에만 둔다: 이름·연락처·보안 값이 들어 있어 올리지 않음)
FIRE_FAIL_MAX = 2                   # '마감' 말고 다른 오류가 이만큼 연달아 나면 이번 실행에선 끈다
FIRE_WAIT = 7.5                     # 바로 보낸 요청이 끝나기를 기다리는 최대 시간 (시간 목록 1.5초 + 요청 1.5초×3). 보통 0.6초 안
OPEN_FIRE_GAP = 1.0                 # 오픈런: 바로 보내기를 다시 해 보는 최소 간격(초)
FIRE_RETRY_MS = 700                 # 시간 목록에 빈 시간이 아직 안 보일 때 다시 받아 보는 시간 (12/14 23:45: 0.3초쯤 늦게 반영됨)
FIRE_TRIES = 3                      # 한 신호에 '마감'이면 다음 빈 시간으로 이어 보내는 횟수 (12/14 22:54: 23일·24일이 같이 열렸는데
                                    # 23일 '마감'에 2.7초를 쓰고 24일로 가서 둘 다 놓침 → 창 안에서 바로 다음 것으로)
FIRE_JS = r"""async (a) => {
  const T0 = performance.now(), out = {steps: [], tried: [], wall0: Date.now()};
  const post = async (rq, body, ms) => { const c = new AbortController(), tm = setTimeout(() => c.abort(), ms);
    try { const r = await fetch(rq.url, {method: 'POST', headers: rq.headers, body: JSON.stringify(body), credentials: 'include', signal: c.signal});
      let j = null; try { j = await r.json(); } catch (e) {}
      const hd = ['age', 'x-cache', 'cache-control', 'via', 'cf-cache-status'].map(k => r.headers.get(k) ? k + '=' + r.headers.get(k) : '').filter(Boolean).join(' ');
      return {status: r.status, j: j || {}, hd}; } finally { clearTimeout(tm); } };
  const hhmm = h => String(h.unitStartTime || '').slice(11, 16);
  // 38차 한꺼번에 보내기: 시간 번호를 미리 받아 둔 시간들(a.salvo)에 시간 목록을 기다리지 않고 동시에 보낸다.
  // 12/15 00:26 실제: 달력엔 '남은 1'인데 시간 목록은 0.74초 동안 '없음' → 어느 시간인지 몰라 못 보냄. 빈 시간 하나만 예약되고 나머지는 '마감'.
  if (a.salvo && a.salvo.length) {
    out.salvo = a.salvo.length; out.sent_ms = 0;
    const rs = await Promise.all(a.salvo.map(async s => {
      const body = JSON.parse(JSON.stringify(a.submit.body)), inp = body.variables.input;
      if (a.ticket) inp.entranceTicket = a.ticket; else delete inp.entranceTicket;   // 대기열 입장권: 지금 것만 싣는다 (틀에 남은 옛 것은 뺌)
      const tp = (inp.priceTypeJson && inp.priceTypeJson[0]) || {}, hp = s.price || {}, np = {};
      for (const k of Object.keys(tp)) np[k] = (k in hp) ? hp[k] : tp[k];
      np.bookingCount = 1; np.slotId = s.slotId;
      inp.priceTypeJson = [np]; inp.slotId = s.slotId;
      const mm = parseInt(s.time.slice(0, 2), 10) * 60 + parseInt(s.time.slice(3, 5), 10);
      inp.startMinute = mm; inp.endMinute = mm; inp.startDate = s.date; inp.endDate = s.date;
      inp.startDateTime = s.iso; inp.endDateTime = s.iso;
      const ts = performance.now();
      try { const sr = await post(a.submit, body, 2500);
        const errs = (sr.j.errors || []).map(e => String((e.extensions && e.extensions.code) || e.message || '?').slice(0, 60));
        const id = ((sr.j.data || {}).submitBooking || {}).bookingId || null;
        return {date: s.date, time: s.time, ms: Math.round(performance.now() - ts), bookingId: id, code: id ? 'OK' : (errs[0] || String(sr.status))}; }
      catch (e) { return {date: s.date, time: s.time, ms: Math.round(performance.now() - ts), bookingId: null, code: 'ERR ' + String(e).slice(0, 40)}; } }));
    const ok = rs.filter(x => x.bookingId), first = ok[0] || rs[0];
    out.tried = rs; out.booked = ok; out.bookingId = ok.length ? ok[0].bookingId : null;
    out.slot = {date: first.date, time: first.time}; out.status = 200;
    out.errors = Array.from(new Set(rs.filter(x => !x.bookingId).map(x => x.code)));
    out.ms = Math.max.apply(null, rs.map(x => x.ms)); out.hourly_ms = 0;
    return out;
  }
  // 날짜별 시간 목록을 한꺼번에 받는다 (날짜가 여럿이어도 한 번 걸리는 시간).
  // 12/14 23:45 실제(12/20 21:00): 달력엔 빈자리가 떴는데 시간 목록은 그 순간 '빈 시간 없음', 0.37초 뒤 화면엔 보였다
  // → 원하는 빈 시간이 안 보이면 포기하지 않고 a.retry_ms 동안 바로바로 다시 받는다.
  let cands = [], round = 0, i0 = 0; const trace = []; out.trace = trace;
  while (true) {
    round++; const steps = [];
    const lists = await Promise.all(a.days.map(async day => {
      const hb = JSON.parse(JSON.stringify(a.hourly.body)), sp = hb.variables.scheduleParams;
      sp.startDateTime = day.date + 'T00:00:00+09:00'; sp.endDateTime = day.date + 'T00:00:00+09:00';
      // 12/15 00:26 실제(12/18): 7번(744ms) 다시 받아도 '빈 시간 없음', 응답이 53ms로 평소(115~165ms)보다 빨랐다 → 묵은 응답(캐시)일 수 있어
      // 다시 받을 때는 주소에 매번 다른 값을 붙여 새 응답을 받게 해 보고, 응답 머리글(캐시 표시)과 걸린 시간을 남긴다.
      const rq = round > 1 ? Object.assign({}, a.hourly, {url: a.hourly.url + (a.hourly.url.includes('?') ? '&' : '?') + '_=' + Date.now() + i0++}) : a.hourly;
      try { const t1 = performance.now(), hr = await post(rq, hb, 1500);
        if (trace.length < 12) trace.push(Math.round(performance.now() - t1) + 'ms' + (hr.hd ? '[' + hr.hd + ']' : ''));
        const bs = ((hr.j.data || {}).schedule || {}).bizItemSchedule; return (bs && bs.hourly) || []; }
      catch (e) { steps.push(day.date + ' 시간 목록 실패 ' + e); return null; } }));
    if (out.hourly_ms == null) out.hourly_ms = Math.round(performance.now() - T0);
    cands = [];
    a.days.forEach((day, i) => {
      const hs = lists[i]; if (!hs) return;
      const free = hs.filter(h => h.isSaleDay !== false && h.isUnitSaleDay !== false && (h.unitStock || 0) > (h.unitBookingCount || 0) && h.slotId);
      let c = [];
      if (day.times.includes('*')) c = free; else for (const t of day.times) { const h = free.find(x => hhmm(x) === t); if (h) c.push(h); }
      c = c.filter(h => !day.skip.includes(hhmm(h)));
      if (!c.length) steps.push(day.date + ' 원하는 빈 시간 없음 (빈 시간: ' + (free.map(hhmm).join(',') || '없음') + ', 받은 칸 ' + hs.length + ')');
      for (const h of c) cands.push({day, h});
    });
    out.steps = steps; out.rounds = round; out.found_ms = Math.round(performance.now() - T0);
    if (cands.length || performance.now() - T0 > (a.retry_ms || 0)) break;
    await new Promise(r => setTimeout(r, 30));
  }
  for (const {day, h} of cands.slice(0, a.tries || 1)) {
    const body = JSON.parse(JSON.stringify(a.submit.body)), inp = body.variables.input;
      if (a.ticket) inp.entranceTicket = a.ticket; else delete inp.entranceTicket;   // 대기열 입장권: 지금 것만 싣는다 (틀에 남은 옛 것은 뺌)
    const tp = (inp.priceTypeJson && inp.priceTypeJson[0]) || {}, hp = (h.prices && h.prices[0]) || {}, np = {};
    for (const k of Object.keys(tp)) np[k] = (k in hp) ? hp[k] : tp[k];
    np.bookingCount = 1; np.slotId = h.slotId;
    inp.priceTypeJson = [np]; inp.slotId = h.slotId;
    const mm = parseInt(hhmm(h).slice(0, 2), 10) * 60 + parseInt(hhmm(h).slice(3, 5), 10);
    inp.startMinute = mm; inp.endMinute = mm; inp.startDate = day.date; inp.endDate = day.date;
    const iso = String(h.unitStartDateTime || '').replace(/(\.\d+)?Z$/, '.000Z');
    inp.startDateTime = iso; inp.endDateTime = iso;
    out.slot = {date: day.date, time: hhmm(h)};
    if (out.sent_ms == null) out.sent_ms = Math.round(performance.now() - T0);
    let sr; const ts = performance.now();
    try { sr = await post(a.submit, body, 1500); } catch (e) { out.err = String(e); out.ms = Math.round(performance.now() - ts); return out; }
    out.ms = Math.round(performance.now() - ts); out.status = sr.status;
    out.errors = (sr.j.errors || []).map(e => String((e.extensions && e.extensions.code) || e.message || '?').slice(0, 60));
    out.bookingId = ((sr.j.data || {}).submitBooking || {}).bookingId || null;
    out.tried.push({date: day.date, time: hhmm(h), ms: out.ms, code: out.bookingId ? 'OK' : (out.errors[0] || String(sr.status))});
    if (out.bookingId || !out.errors.includes('RT47')) return out;   // 됐거나, '마감'이 아닌 오류면 더 보내지 않는다 (화면 누르기가 이어서)
  }
  out.total_ms = Math.round(performance.now() - T0);
  return out;
}"""
# 12/15 02:38 실제: 22개를 동시에 보내자 네이버가 21개를 'Duplicated', 1개를 RT47로 거절 (한 계정의 동시 예약 요청은 하나만 받음)
# → 한꺼번에 보내기는 네이버에서 안 된다. 끈다 (코드는 남겨 두되 화면 체크박스도 없앰).
FIRE_SALVO = False  # 예전 값 True:                   # 한꺼번에 보내기 (12/15 00:35 가원 님 결정: 계정이 막힐 수 있다는 것을 알고 선택)
FIRE_SALVO_MAX = 30                 # 한 신호에 동시에 보내는 요청 수 한도
SLOT_WARM_SEC = 60                  # 시간 번호(slotId)와 그때 빈 시간을 이만큼마다 다시 받아 둔다
WARM_JS = r"""async (a) => {
  const res = {};
  await Promise.all(a.dates.map(async (d, i) => {
    const hb = JSON.parse(JSON.stringify(a.hourly.body)), sp = hb.variables.scheduleParams;
    sp.startDateTime = d + 'T00:00:00+09:00'; sp.endDateTime = d + 'T00:00:00+09:00';
    const c = new AbortController(), tm = setTimeout(() => c.abort(), 4000);
    try { const r = await fetch(a.hourly.url + (a.hourly.url.includes('?') ? '&' : '?') + '_=' + Date.now() + i, {method: 'POST', headers: a.hourly.headers, body: JSON.stringify(hb), credentials: 'include', signal: c.signal});
      why[d] = String(r.status);
      const j = await r.json(), bs = ((j.data || {}).schedule || {}).bizItemSchedule, hs = (bs && bs.hourly) || [];
      why[d] = r.status + ' ' + ((j.errors || []).map(e => String((e.extensions && e.extensions.code) || e.message || '?').slice(0, 40))[0] || ('칸 ' + hs.length));
      res[d] = hs.filter(h => h.slotId && h.unitStartTime).map(h => ({t: String(h.unitStartTime).slice(11, 16), slotId: h.slotId,
        iso: String(h.unitStartDateTime || '').replace(/(\.\d+)?Z$/, '.000Z'), price: (h.prices && h.prices[0]) || {},
        free: (h.isSaleDay !== false && h.isUnitSaleDay !== false) ? Math.max(0, (h.unitStock || 0) - (h.unitBookingCount || 0)) : 0}));
    } catch (e) { why[d] = (why[d] ? why[d] + ' ' : '') + String(e).slice(0, 50); } finally { clearTimeout(tm); } }));
  return res;
}"""
# 12/15 23:48 가원 님: "예약페이지 막혀있는데 데이터로 취소표 풀린 거는 확인 가능해?" → 닫혀 있을 때 시간 목록을 한 번만 물어
# 답이 오는지·빈 시간이 있는지 기록에 남긴다 (조회뿐, 예약 요청은 안 보냄). 답 원문은 앞부분만 (개인 값 없는 응답).
# 42차(12/16): 지켜보기를 창 안에서 끝까지 한다. 시간 목록을 받고, 원하는 빈 시간이 있으면 프로그램으로 돌아오지 않고 그 자리에서
# 예약 요청을 보낸다 (12/16 06:57 실제: 조회 시작 뒤 0.28초에 보냄 = 조회 약 0.12초 + 프로그램을 거치는 시간). 마감이면 다음 빈 시간으로.
WATCH_JS = r"""async (a) => {
  const T0 = performance.now(), res = {}, raw = {}, why = {}, out = {res, why, wall0: Date.now()};
  await Promise.all(a.days.map(async (day, i) => {
    const d = day.date, hb = JSON.parse(JSON.stringify(a.hourly.body)), sp = hb.variables.scheduleParams;
    sp.startDateTime = d + 'T00:00:00+09:00'; sp.endDateTime = d + 'T00:00:00+09:00';
    const c = new AbortController(), tm = setTimeout(() => c.abort(), 2500);
    try { const r = await fetch(a.hourly.url + (a.hourly.url.includes('?') ? '&' : '?') + '_=' + Date.now() + i, {method: 'POST', headers: a.hourly.headers, body: JSON.stringify(hb), credentials: 'include', signal: c.signal});
      why[d] = String(r.status);
      const j = await r.json(), bs = ((j.data || {}).schedule || {}).bizItemSchedule, hs = (bs && bs.hourly) || [];
      why[d] = r.status + ' ' + ((j.errors || []).map(e => String((e.extensions && e.extensions.code) || e.message || '?').slice(0, 40))[0] || ('칸 ' + hs.length));
      res[d] = hs.filter(h => h.slotId && h.unitStartTime).map(h => ({t: String(h.unitStartTime).slice(11, 16), slotId: h.slotId,
        iso: String(h.unitStartDateTime || '').replace(/(\.\d+)?Z$/, '.000Z'), price: (h.prices && h.prices[0]) || {},
        free: (h.isSaleDay !== false && h.isUnitSaleDay !== false) ? Math.max(0, (h.unitStock || 0) - (h.unitBookingCount || 0)) : 0}));
    } catch (e) { why[d] = (why[d] ? why[d] + ' ' : '') + String(e).slice(0, 50); } finally { clearTimeout(tm); } }));
  out.q_ms = Math.round(performance.now() - T0);
  if (!a.submit) return out;
  const cands = [];
  for (const day of a.days) {                      // 날짜는 설정한 순서, 시간은 설정한 순서 (빈 것 중 가장 빠른 것부터)
    const rows = res[day.date] || [], by = {}; rows.forEach(x => { by[x.t] = x; });
    const ts = (day.times.length && !day.times.includes('*')) ? day.times : rows.map(x => x.t).sort();
    for (const t of ts) { const x = by[t]; if (!x || !x.free) continue;
      const lim = day.skip[t]; if (lim != null && x.free <= lim) continue;
      cands.push({date: day.date, x}); } }
  if (!cands.length) return out;
  const f = {tried: [], steps: [], hourly_ms: out.q_ms}; out.fire = f;
  for (const {date, x} of cands.slice(0, a.tries || 1)) {
    const body = JSON.parse(JSON.stringify(a.submit.body)), inp = body.variables.input;
      if (a.ticket) inp.entranceTicket = a.ticket; else delete inp.entranceTicket;   // 대기열 입장권: 지금 것만 싣는다 (틀에 남은 옛 것은 뺌)
    const tp = (inp.priceTypeJson && inp.priceTypeJson[0]) || {}, hp = x.price || {}, np = {};
    for (const k of Object.keys(tp)) np[k] = (k in hp) ? hp[k] : tp[k];
    np.bookingCount = 1; np.slotId = x.slotId;
    inp.priceTypeJson = [np]; inp.slotId = x.slotId;
    const mm = parseInt(x.t.slice(0, 2), 10) * 60 + parseInt(x.t.slice(3, 5), 10);
    inp.startMinute = mm; inp.endMinute = mm; inp.startDate = date; inp.endDate = date;
    inp.startDateTime = x.iso; inp.endDateTime = x.iso;
    f.slot = {date, time: x.t};
    if (f.sent_ms == null) f.sent_ms = Math.round(performance.now() - T0);
    const ts = performance.now(), c = new AbortController(), tm = setTimeout(() => c.abort(), 2500);
    let j = {}, st = 0;
    try { const r = await fetch(a.submit.url, {method: 'POST', headers: a.submit.headers, body: JSON.stringify(body), credentials: 'include', signal: c.signal});
      st = r.status; try { j = (await r.json()) || {}; } catch (e) {} }
    catch (e) { f.err = String(e).slice(0, 80); f.ms = Math.round(performance.now() - ts); return out; } finally { clearTimeout(tm); }
    f.ms = Math.round(performance.now() - ts); f.status = st;
    f.errors = (j.errors || []).map(e => String((e.extensions && e.extensions.code) || e.message || '?').slice(0, 60));
    f.bookingId = ((j.data || {}).submitBooking || {}).bookingId || null;
    f.tried.push({date, time: x.t, free: x.free, ms: f.ms, code: f.bookingId ? 'OK' : (f.errors[0] || String(st))});
    if (f.bookingId || !f.errors.includes('RT47')) return out;
  }
  return out;
}"""
PROBE_JS = r"""async (a) => {
  const out = [];
  await Promise.all(a.dates.map(async (d) => {
    const hb = JSON.parse(JSON.stringify(a.hourly.body)), sp = hb.variables.scheduleParams, t0 = performance.now();
    sp.startDateTime = d + 'T00:00:00+09:00'; sp.endDateTime = d + 'T00:00:00+09:00';
    const c = new AbortController(), tm = setTimeout(() => c.abort(), a.ms || 4000), o = {d};
    try { const r = await fetch(a.hourly.url + (a.hourly.url.includes('?') ? '&' : '?') + '_=' + Date.now(), {method: 'POST', headers: a.hourly.headers, body: JSON.stringify(hb), credentials: 'include', signal: c.signal});
      o.status = r.status; const tx = await r.text(); o.ms = Math.round(performance.now() - t0); o.head = tx.slice(0, 160);
      let j = {}; try { j = JSON.parse(tx); } catch (e) {}
      o.codes = (j.errors || []).map(e => (e.extensions || {}).code || e.message || '?').slice(0, 3);
      const bs = ((j.data || {}).schedule || {}).bizItemSchedule, hs = (bs && bs.hourly) || [];
      o.n = hs.length;
      o.free = hs.filter(h => h.isSaleDay !== false && h.isUnitSaleDay !== false && (h.unitStock || 0) > (h.unitBookingCount || 0))
        .map(h => String(h.unitStartTime || '').slice(11, 16) + ' ' + ((h.unitStock || 0) - (h.unitBookingCount || 0)));
    } catch (e) { o.err = String(e).slice(0, 80); } finally { clearTimeout(tm); }
    out.push(o);
  }));
  return out.sort((x, y) => x.d < y.d ? -1 : 1);
}"""
# 12/16 00:36 가원 님: 닫힌 동안 본 빈자리는 확인용으로만, 잡는 건 평소 바로 보내기 방식 그대로 → 끔 (실제 미확인 기능이기도 함)
REOPEN_FIRE = False                   # 다시 열리는 순간, 닫힌 동안 본 빈 시간에 바로 보내기 (틀이 있을 때만)
# 41차 (12/16 01:02 가원 님 "b도 시도해보자, 체크박스로") 시간 목록 직접 지켜보기: 확인 차례마다 원하는 날짜의 시간 목록을
# 뒤에서 받아, 원하는 빈 시간이 보이면 '날짜에 빈자리 생김' 신호와 시간 목록 다시 받기를 기다리지 않고 그 시간에 바로 보낸다.
# 요청이 확인 한 번에 날짜 수만큼 는다(조회뿐). 실제 네이버에서 계속 자주 보내도 되는지 미확인 → 기본 끔, 네이버 탭 체크박스로 켠다.
HOURLY_WATCH = False
WATCH_ERR_MAX = 20                    # 조회가 이만큼 연달아 안 되면 이번 실행에선 지켜보기를 끈다
REOPEN_FIRE_WAIT = 2.5                # 그 결과를 기다리는 최대 시간 (보통 0.7초). 넘으면 예전 길(입구)로
CLOSED_PROBE_SEC = 60                 # 닫힌 동안 빈자리 조회 간격 (12/16 가원 님: 주기적으로 보고 새로 보이면 알림)
CLOSED_PROBE_MS = 900                 # 조회 한 번이 다시 열어 보기를 붙잡는 최대 시간 (보통 0.14초) → 다시 열림을 늦추지 않게 짧게
# 12/16 가원 님: 틀이 없는 PC(회사 PC·친구)도 조회는 되게 → 시간 목록 요청은 개인 값이 없어서(업체·상품 번호와 질의문뿐) 코드에 넣어 둔다
HOURLY_HEADERS = {"x-booking-client-device": "pc", "accept": "*/*", "content-type": "application/json", "x-booking-client-environment": "pc_web", "x-booking-is-pc-map": "false", "x-booking-web-version": "261211-1557", "x-booking-is-naver-map-inapp-browser": "false", "x-booking-client-os": "windows"}
HOURLY_QUERY = "query hourlySchedule($scheduleParams: ScheduleParams) {\n  schedule(input: $scheduleParams) {\n    bizItemSchedule {\n      hourly {\n        id\n        name\n        slotId\n        scheduleId\n        detailScheduleId\n        unitStartDateTime\n        unitStartTime\n        unitBookingCount\n        unitStock\n        bookingCount\n        occupiedBookingCount\n        stock\n        isBusinessDay\n        isSaleDay\n        isUnitSaleDay\n        isUnitBusinessDay\n        isHoliday\n        duration\n        desc\n        minBookingCount\n        maxBookingCount\n        saleStartDateTime\n        saleEndDateTime\n        seatGroups {\n          color\n          maxPrice\n          name\n          remainStock\n          __typename\n        }\n        prices {\n          groupName\n          isDefault\n          price\n          priceId\n          scheduleId\n          priceTypeCode\n          name\n          normalPrice\n          desc\n          order\n          groupOrder\n          slotId\n          agencyKey\n          bookingCount\n          isImp\n          golfSlotType\n          saleStartDateTime\n          saleEndDateTime\n          __typename\n        }\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n}"
ITEM_URL_RE = re.compile(r"/booking/(\d+)/bizes/(\d+)/items/(\d+)")


def hourly_default(url):
    """예약 주소에서 업체·상품 번호를 읽어 시간 목록(hourlySchedule) 요청을 만든다. 주소가 다르면 None."""
    m = ITEM_URL_RE.search(url or "")
    if not m:
        return None
    return {"url": "/graphql?opName=hourlySchedule", "headers": dict(HOURLY_HEADERS),
            "body": {"operationName": "hourlySchedule", "query": HOURLY_QUERY,
                     "variables": {"scheduleParams": {"businessId": m.group(2), "bizItemId": m.group(3), "businessTypeId": int(m.group(1)),
                                                      "startDateTime": "", "endDateTime": ""}}}}


CLOSED_TELL_SEC = 20                  # 이만큼 넘게 막혀 있어야 '닫혔어요' 알림 (잠깐 깜빡인 것은 알리지 않음)
TICKET_RE = re.compile(r"대기열\s*입장\s*정보가\s*유효하지|순번을\s*다시\s*받아\s*주세요")
REQUEUE_RE = re.compile(r"순번\s*다시\s*받기")
# (연구용) '요청 바로 보내기'를 만들려고 남기는 값: 시간·날짜·번호만 (이름·연락처·토큰 같은 개인 값은 남기지 않는다)
DIRECT_SAFE_RE = re.compile(r"^(slotId|startMinute|endMinute|hourBit|slotName|startDate|endDate|startDateTime|endDateTime|"
                            r"bookingCount|bizItemId|businessId|price|bizItemPrice|bookingTimeUnitCode|scheduleId|priceId|"
                            r"priceTypeCode|groupName|isDefault|saleStartDateTime|saleEndDateTime|optionCategories|bookingOptionJson|"
                            r"isPeriodFixed|isSeatUsed|language|globalTimezone|termsVersion)$")
# 필수 질문을 안 채우고 눌렀을 때의 안내 (팝업·알림창 안의 글자로만 본다)
REQUIRED_RE = re.compile(r"(필수|모든)\s*(항목|정보|질문|값|약관)[^\n]{0,15}(선택|입력|확인|체크|작성|동의)해?\s*주세요"
                         r"|(선택|입력)하지\s*않은\s*(필수\s*)?(항목|정보|질문)")
FINAL_RETRIES = 2         # 마감 안내가 뜨면 [확인] 후 [동의하고 예약하기]를 다시 눌러 보는 횟수 (취소표 잡기)
#   오픈런에선 0: 실제 기록(12/4 10:27·10:41 등)에서 다시 눌러 된 적이 없고, 수만 명 경쟁 시험에서 같은 시간을 2번 더
#   누르느라 1.2초를 쓰는 사이 다른 원하는 시간들이 다 나갔다 → 바로 다른 원하는 시간으로 간다.
CLOSED_SKIP_SEC = 30      # 끝내 마감이면 그 시간은 이만큼 건너뛰고 다시 감시
# 일정 데이터엔 빈자리인데 화면엔 없을 때: 예전엔 전체 새로고침 전에 0.3초 화면을 다시 봤지만(PR #27·#29)
# 12/4~12/5 기록에서 한 번도 나타나지 않았다. 가벼운 새로고침(달 넘기기)은 날짜별 데이터(달력)만 새로 받고
# 시간 목록은 마지막 전체 새로고침 때 것 그대로라, 기다려도 화면엔 안 생긴다 → 기다리지 않고 바로 전체 새로고침.
DAY_WAIT_SEC = 2.0        # 취소표 잡기: 새로고침 뒤 달력에 그 날짜가 그려지기를 기다리는 최대 시간 (예전 3초+확인 시간 ≈ 4.5초)
TIMES_WAIT_SEC = 2.0      # 취소표 잡기: 날짜를 고른 뒤 시간 목록을 기다리는 최대 시간
SOFT_TIMES_WAIT = 0.5     # 〃 가벼운 새로고침 뒤 (시간 목록은 마지막 전체 새로고침 때 것이라, 매진이던 날짜가 막 열리면 목록이
                          #   아예 안 나올 수 있음 → 2초를 다 기다리지 않고 바로 전체 새로고침으로. 가짜 서버: 취소표 발견 2.2초 늦던 것)


class SlotClosed(Exception):
    """고른 시간이 그 사이 마감됨 (마감 안내창)."""


class PageCrashed(Exception):
    """진행하던 탭이 오류로 꺼짐 (크래시). 그 시간은 건너뛰지 않고, 새 탭을 열어 바로 다시 찾는다."""


class GateBounce(Exception):
    """[다음]·예약 버튼 뒤 대기순번 입구(또는 로그인 화면)로 넘어감. 그 시간은 매진이 아니다 → 건너뛰지 않고 바로 입구를 누른다.
    12/13 3차 훈련: 오픈 순간 대기열이 켜지기 직전에 받은 예약 화면에서 [다음]을 누르면 입구로 넘어가는데, 예전엔 그 화면에서
    15초 동안 '예약 화면'을 기다리며 [예약하기]를 안 눌렀고(순번 2천 → 3만), 그 시간을 60초 건너뛰어 먼저 입장한 창도 못 잡았다."""


def bounce_kind(url):
    """대기 주소면 '입구', 네이버 로그인 화면이면 '로그인', 아니면 None."""
    if waiting_kind(url):
        return "입구"
    from urllib.parse import urlsplit
    try:
        h = urlsplit(url).hostname or ""
    except Exception:
        return None
    return "로그인" if h.startswith("nid.naver.com") else None


def crash_check(page):
    """탭이 꺼졌으면 PageCrashed. 꺼진 탭은 page.url 등은 그대로 답해, 화면을 보는 고리가 시간초과까지 헛돌았다
    (12/12 훈련: 예약 화면을 15초 기다리다 실패, 결과 확인은 응답 대기로 최대 60초)."""
    if getattr(page, "_crashed", 0):
        raise PageCrashed("탭이 오류로 꺼졌어요")


DONE_RE = re.compile(r"예약(이|을)?\s*(신청|확정|완료)\s*(되었|됐|했|완료)|신청\s*완료|예약\s*완료")
# 22차: 날짜·시간 고르는 화면(예약 화면 …/request 의 바로 앞) 주소. 마지막 버튼 결과를 볼 때 이 주소를 '예약 화면을 떠남 = 완료'로 보지 않는다
# (가짜 서버 seed 5134: [다음] 뒤 page.url이 아직 앞 화면 주소인 채로 [동의하고 예약하기] 뒤 '일시적인 오류' 알림창 → 예약 0건인데
#  '🎉 예약 신청 완료'로 알고 모든 창이 멈춤). 완료 화면은 다른 주소이거나 '예약 확정·완료' 글자로 알아본다.
ITEM_PAGE_RE = re.compile(r"/items/\d+/?(?:[?#]|$)")
CATCH_MIN_SEC = 0.1       # 취소표 잡기: 한 창을 새로고침하는 최소 간격 (12/4 1→0.5초, 12/16 가원 님 "0.1초로도 줄이게, 아주 잠깐만" → 0.1초. 너무 잦으면 네이버가 막을 수 있음)
CATCH_LOG_SEC = 300       # 취소표 잡기: '아직 없어요' 기록 간격
# 가벼운 새로고침: 페이지 전체를 다시 불러오지 않고 달력의 [다음 달]→[이전 달]을 눌러 일정 데이터(graphql schedule)만
# 새로 받아 다시 그리게 한다 (2026-12-01 확인: 달을 넘기면 schedule 요청이 바로 나가고, 날짜 클릭은 요청이 없음).
# 안 되면(단추 없음·응답 없음·오류) 그 차례는 바로 전체 새로고침으로. 전체 새로고침도 주기적으로 한 번씩 한다.
SOFT_TIMEOUT_MS = 2500    # 달을 넘긴 뒤 일정 응답을 기다리는 최대 시간
SOFT_FULL_EVERY = 300     # 이만큼(초)마다 한 번은 전체 새로고침 (로그인·화면 상태를 새로 맞춤)
SOFT_FAIL_MAX = 3         # 가벼운 새로고침이 연속 이만큼 실패하면 FULL_BACKOFF 동안 전체 새로고침만
SOFT_FAIL_BACKOFF = 600
RESYNC_BEFORE = 60       # 첫 새로고침 몇 초 전에 서버시간을 다시 맞출지
QUEUE_LOG_SEC = 60        # 대기 순서를 기록하는 간격
# 오픈런(2026-12-10 강화): 정해 둔 마지막 새로고침 시각 = 오픈 시각. 그때부터 열린 창 모두가 취소표 잡기와 같은 길
# (빈자리 찾기 → 시간 클릭 → 다음 → '네' → 예약)로, 창마다 1초 간격이되 창끼리 엇갈려(창 3개면 합쳐서 0.33초마다)
# 전체 새로고침하며 원하는 날짜·시간을 찾는다. 예전엔 정시 새로고침 한 번 뒤 화면을 기다리기만 해서
# 오픈이 몇 초 늦거나(가짜 서버: 6.5초 늦은 오픈 → 9초 만에 포기) 첫 시간을 뺏기면(남은 시간이 있어도) 그대로 멈췄다.
OPEN_RELOAD_SEC = 1.0     # 오픈런: 한 창을 전체 새로고침하는 간격 (예전 오픈런의 1초와 같음 → 네이버에 주는 부담은 그대로)
# 오픈런 창마다 첫 새로고침 시각 (정시 기준 초). 2026-12-11: 첫 창은 정시보다 early초 먼저, 나머지는 정시 직후(+0.01·+0.10).
# 가원 님 의견('사람이 몰려 사이트가 느려지니 58초쯤 미리 새로고침') + 모의 실험(서버가 요청이 닿은 때/응답을 만들 때 열림을 정함 ×
# 서버 처리 0.03~3초 × 입구가 정시에 딱/조금 늦게 열림): 응답을 만들 때 정하고 0.3~1초 느리면 일찍 보낸 창이 빠르고
# (입구 누르기 중간값 0.35 → 0.30초, 0.6초 느림: 0.58 → 0.50초), 닿은 때 정하면 일찍 보낸 창은 회색이지만 0.5초 뒤(정시 +0.22)
# 다시 보내 예전 셋째 창(+0.22)과 같다. early는 오픈 전 새로고침 응답 시간 × 0.8 (붐빌수록 더 일찍), EARLY_MIN~EARLY_MAX.
# 예전(입구 화면일 때 +0.01·+0.08·+0.22, 달력 화면일 때 -0.15·+0.02·+0.18)은 오픈 전 응답이 빠를 때만 맞았다.
EARLY_MIN, EARLY_MAX = 0.28, 1.0


def open_offsets(n, early):
    """창 n개의 오픈런 첫 새로고침 시각 (정시 기준 초)."""
    if n <= 1:
        return [0.01]
    rest = [0.01] if n == 2 else [0.01, 0.10] if n == 3 else [round(0.01 + i * 0.21 / (n - 2), 3) for i in range(n - 1)]
    return [-round(early, 3)] + rest


OPEN_RUN_SEC = 120        # 오픈 뒤 이만큼(초) 못 잡으면 창 하나(크롬→엣지→웨일)로 평소 취소표 잡기를 이어간다
OPEN_FAST_SEC = 5.0       # 오픈 직후 이만큼(초)은 창마다 OPEN_FAST_RELOAD 간격으로 더 자주 새로고침한다 (아직 회색·안 열림일 때 빨리 다시 보려고)
OPEN_FAST_RELOAD = 0.5    # 〃 간격 (사용자가 허락한 최소 간격 CATCH_MIN_SEC와 같음). 수만 명 대기열에선 0.3초 늦으면 순번이 수천 번 밀린다
OPEN_DAY_WAIT = 6.0       # 오픈 직후엔 서버가 붐벼 달력이 늦게 그려질 수 있어 더 기다린다 (평소 DAY_WAIT_SEC 2초)
OPEN_TIMES_WAIT = 4.0     # 〃 시간 목록 (평소 TIMES_WAIT_SEC 2초)
SUBMIT_WAIT_SEC = 15      # 다른 창이 마지막 버튼을 누르고 결과를 보는 동안: 이만큼 지나면 '응답이 아주 느림'으로 기록 (그만두지 않음)
SUBMIT_WAIT_MAX = NET_WAIT_MAX + 15   # 〃 이만큼 넘게 걸리면 그 시간은 놓고 다시 찾는다 (15차: 예전엔 15초에 아예 그만둠)
# 16차: 창 하나가 '먹통'(화면이 굳어 묻는 일에 영영 답이 없음 · 브라우저 연결이 멈춤)이면 그 창이 맡은 일 때문에 다른 창까지 묶이지 않게.
# 창마다 진척(화면 확인·단계·결과 기다리기)이 있을 때마다 시각을 남기고(page._beat), 이만큼 넘게 진척이 없으면 굳은 것으로 본다.
CHASE_STALE_SEC = 6.0     # 오픈런: 다른 창이 노리던 시간이라도 그 창이 이만큼 굳어 있으면 이 창이 이어서 노린다 (예전: 영영 건너뜀)
SUBMIT_STALE_SEC = 10.0   # 마지막 버튼을 누른(누를 차례인) 창이 이만큼 굳어 있으면 다른 창이 대신 누른다
                          #   (굳은 창의 예약이 실제로 됐다면 1인 1매라 '이미 예약' 안내가 뜬다 → 알림으로 알려 줌)
HEIR_STALE_SEC = 30.0     # 21차: 오픈런 뒤 취소표 잡기를 이어 보던 창이 이만큼(+새로고침 간격) 굳어 있으면 멈춰 있던 다른 창이 이어받는다
FINAL_YIELD_SEC = 0.5     # 18차: 마지막 버튼 차례가 비었을 때 더 원하는 시간을 노리며 기다리던 창에 이만큼까지 양보
PRECONNECT_LEAD = 4.0     # 오픈 몇 초 전부터 대기순번 입구 주소(waiting.booking…)에 미리 연결해 둘지 (아래 PRECONNECT_JS)
# 오픈런에서 창들이 시간을 나눠 노릴지(False: 다른 창이 진행 중인 시간은 건너뜀) / 모두 우선순위가 가장 높은 열린 시간을
# 함께 노릴지(True). 마지막 버튼은 어느 쪽이든 한 창씩 (중복 예약 막기). 12/14 14차: 사용자 질문으로 두 방식을 훈련에서 비교.
OPEN_SAME_SLOT = False


SHAPE_KEEP = re.compile(r"date|time|item|biz|count|quantity|slot|schedule", re.I)
SHAPE_DROP = re.compile(r"name|phone|tel|mail|addr|birth|memo|request|answer|token|auth|key|card|coupon|id$", re.I)


def req_shape(url, body):
    """요청의 모양(연구용 기록): 주소의 질의 이름 + 값 이름들. 날짜·시간·상품 같은 값만 짧게 보이고, 개인 정보일 수 있는 값은 이름만."""
    op = ""
    m = re.search(r"opName=([\w-]+)", url or "")
    if m:
        op = m.group(1)
    path = re.sub(r"^https?://[^/]+", "", (url or "").split("?", 1)[0])[:60]
    out = []

    def walk(v, pre, depth):
        if len(out) > 300 or depth > 6:
            return
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{pre}.{k}" if pre else str(k), depth + 1)
        elif isinstance(v, list):
            out.append(f"{pre}[{len(v)}]")
            if v:
                walk(v[0], pre + "[0]", depth + 1)
        else:
            leaf = pre.rsplit(".", 1)[-1]
            if (isinstance(v, (int, float, bool)) or (isinstance(v, str) and len(v) <= 40)) \
                    and SHAPE_KEEP.search(leaf) and not SHAPE_DROP.search(leaf):
                out.append(f"{pre}={v}")
            else:
                out.append(pre)
    try:
        data = json.loads(body) if body else None
        if isinstance(data, dict) and "query" in data:     # GraphQL: 질의 글은 빼고 이름·변수만
            q = str(data.get("query") or "")
            mm = re.search(r"(query|mutation)\s+(\w+)", q)
            op = op or (mm.group(2) if mm else "")
            kind = mm.group(1) if mm else ""
            walk(data.get("variables") or {}, "", 0)
            return f"{kind} {op} @{path}: " + ", ".join(out)
        walk(data, "", 0)
    except Exception:
        out.append(f"(본문 {len(body or '')}자)")
    return f"{op} @{path}: " + ", ".join(out)


def gate_from(url):
    """예약 주소(…/bizes/<업체>/items/<상품>)로 대기순번 입구 주소를 만든다. 모양이 다르면 None."""
    m = re.search(r"booking\.naver\.com/booking/\d+/bizes/(\d+)/items/(\d+)", url or "")
    if not m:
        return None
    scheme = "http" if (url or "").startswith("http://") else "https"      # 가짜 서버는 http
    return (f"{scheme}://waiting.booking.naver.com/bizes/{m.group(1)}/items/{m.group(2)}/waiting"
            "?bookingReturnUrl=https%3A%2F%2Fbooking.naver.com")


def waiting_kind(url):
    """네이버 대기 주소면 'gate'(대기순번 발급 화면 …/waiting) / 'queue'(순번 받고 기다리는 화면 …/entrance) / 그 밖은 None.
    11/30 녹화: waiting.booking.naver.com/bizes/1595334/items/8255196/waiting → [예약하기] → …/entrance('잠시 대기중입니다')."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url)
    except Exception:
        return None
    if not u.hostname or not u.hostname.startswith("waiting.booking.naver.com"):
        return None
    path = u.path.rstrip("/")
    if path.endswith("/waiting"):
        return "gate"
    if path.endswith("/entrance"):
        return "queue"
    return "other"


def entrance_url(url):
    """입구 주소(…/waiting?…) → 순번 화면 주소(…/entrance?…). 입구가 아니면 None.
    12/14 실제 기록: [예약하기]를 누르면 주소가 …/waiting?값 → …/entrance?같은 값 으로 바뀌었다."""
    from urllib.parse import urlsplit, urlunsplit
    if waiting_kind(url or "") != "gate":
        return None
    u = urlsplit(url)
    return urlunsplit((u.scheme, u.netloc, u.path.rstrip("/")[:-len("waiting")] + "entrance", u.query, ""))


def site_request(url):
    """네이버 사이트 자체의 요청이면 True, 통계·오류 기록용이면 False."""
    h = (re.match(r"^https?://([^/:?]+)", url or "") or [None, ""])[1]
    return h.endswith("naver.com") and not LOG_HOST_RE.match(h)


def dur(sec):
    """120 → '2분', 90 → '1.5분', 30 → '30초'."""
    return f"{sec / 60:g}분" if sec >= 60 else f"{sec:g}초"


def parse_queue(text):
    """대기열 화면이면 (True, 순서 또는 None), 아니면 (False, None).
    대기순번 발급 화면(입구)은 대기열이 아니다: 그 화면에도 '동시 접속자가 많아 차례대로 입장합니다'가 있어서
    예전엔 입구를 대기열로 착각해 [예약하기]를 안 누르고 새로고침도 안 한 채 기다리기만 했다 (11/30 15:00 오픈 녹화 화면으로 확인)."""
    if GATE_RE.search(text) or not QUEUE_RE.search(text):
        return False, None
    m = QUEUE_NO_RE.search(text)
    return True, int(m.group(1).replace(",", "")) if m else None


def process_cmdline(pid):
    """프로세스 명령줄 (못 읽으면 "")."""
    k, nt = ctypes.windll.kernel32, ctypes.windll.ntdll
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wintypes.ULONG(0)
        args = (wintypes.HANDLE(h), 60)             # ProcessCommandLineInformation
        nt.NtQueryInformationProcess(*args, None, 0, ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_string_buffer(size.value)
        if nt.NtQueryInformationProcess(*args, buf, size, ctypes.byref(size)):
            return ""
        n = ctypes.cast(buf, ctypes.POINTER(wintypes.USHORT))[0]
        ptr = ctypes.cast(ctypes.byref(buf, 8), ctypes.POINTER(ctypes.c_void_p))[0]
        return ctypes.wstring_at(ptr, n // 2) if ptr else ""
    finally:
        k.CloseHandle(wintypes.HANDLE(h))


def profile_windows(profile):
    """그 프로필 폴더로 켠 브라우저의 보이는 창 [(창 번호, 제목)]. 브라우저 안에는 손대지 않는다."""
    u = ctypes.windll.user32
    key, cache, out = str(profile).lower(), {}, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if u.IsWindowVisible(wintypes.HWND(hwnd)):
            n = u.GetWindowTextLengthW(wintypes.HWND(hwnd))
            if n:
                pid = wintypes.DWORD()
                u.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
                if pid.value not in cache:
                    cache[pid.value] = process_cmdline(pid.value).lower()
                if key in cache[pid.value]:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(wintypes.HWND(hwnd), buf, n + 1)
                    out.append((hwnd, buf.value))
        return True
    u.EnumWindows(each, 0)
    return out


# 예약 추가 질문의 글자 입력칸을 찾아 표시(data-nbk-yes). 이름·연락처 같은 개인정보 칸과 이미 적힌 칸은 뺀다.
# 네이버 예약 추가 질문(단추형 목록: [선택해 주세요] → 목록에서 '네…')을 화면 안에서 한 번에 채운다.
# 2026-12-04 10:27·10:41 기록: 질문 2칸을 단추마다 일반 클릭 + 0.15초 쉬기로 채우느라 600~665ms.
# 대기열 입구의 [예약하기]: 입구인지 보고(주소나 글자), 초록(active)이면 바로 누른다. 회색이면 waitMs 동안 10ms마다 다시 본다.
# 돌려주는 값: 'clicked' / 'grey'(회색) / 'none'(단추 없음) / 'no'(입구 아님) / 'ready'(markOnly: 누르지 않고 표시만 함)
GATE_JS = """async ([onGate, gatePat, waitMs, markOnly, errPat]) => {
    const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const txt = () => document.body ? document.body.innerText : '';
    const gx = new RegExp(gatePat), ex = new RegExp(errPat);
    // '일시적인 오류' 같은 안내 층이 떠 있으면 [확인]/[닫기]로 먼저 닫는다 (진짜 클릭이 그 층에 막히지 않게)
    // (안내 글자를 품은 가장 작은 상자의 단추를 고른다. body는 안 봄: 공지창 같은 다른 층의 단추를 누르지 않게, 12/13 13차)
    const closeErr = () => {
        let pick = null, best = 1e9;
        for (const e of document.querySelectorAll('a, button, [role=button]')) {
            if (!vis(e) || !/^\\s*(확인|닫기)\\s*$/.test(e.innerText || '')) continue;
            for (let p = e.parentElement, i = 0; p && p !== document.body && p !== document.documentElement && i < 6; p = p.parentElement, i++) {
                const t = p.innerText || '';
                if (ex.test(t)) { if (t.length < best) { best = t.length; pick = e; } break; }
            }
        }
        if (pick) { pick.click(); return true; }
        return false;
    };
    const find = () => {
        let b = [...document.querySelectorAll('button[data-nlog-area="bok_waiting.booking"], button.btn_booking')].find(vis);
        if (!b) b = [...document.querySelectorAll('button, a, [role=button]')].find(e => vis(e) && /^\\s*예약하기\\s*$/.test(e.innerText || ''));
        return b;
    };
    const ready = b => !!b && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
        && !(/btn_booking/.test(b.className || '') && !/(^|\\s)active(\\s|$)/.test(b.className || ''));
    const wall = () => Math.round(performance.timeOrigin + performance.now());     // (화면 안 시계 Date는 47차에 앞당길 수 있다)
    const end = Date.now() + waitMs;
    let seen = 0;
    // 화면이 바뀌는 순간(단추가 그려지거나 초록이 됨) 바로 다시 본다 (예전: 10ms마다 → 평균 5ms 늦음). 바뀜이 없어도 10ms마다.
    let wake = null;
    const mo = new MutationObserver(() => { if (wake) { const w = wake; wake = null; w(); } });
    try { mo.observe(document, {subtree: true, childList: true, attributes: true}); } catch (e) {}
    try {
        for (;;) {
            if (onGate || gx.test(txt())) {
                const b = find();
                if (b && !seen) seen = wall();
                if (ready(b)) {
                    closeErr();
                    if (markOnly) {
                        document.querySelectorAll('[data-nbk-gate]').forEach(e => e.removeAttribute('data-nbk-gate'));
                        b.setAttribute('data-nbk-gate', '1');
                        // 12/14 20:51: 단추 가운데 좌표와 시각도 돌려준다 → 파이썬이 그 자리를 바로 진짜 마우스로 누름(찾기 단계 생략),
                        // 그리고 '입구 화면을 연 때 → 단추가 보인 때 → 초록 확인 → 누름' 기록용
                        const r = b.getBoundingClientRect();
                        return 'ready|' + (r.x + r.width / 2) + '|' + (r.y + r.height / 2) + '|' + wall() + '|'
                            + Math.round(performance.timeOrigin) + '|' + (seen || wall());
                    }
                    b.click();
                    return 'clicked';
                }
                if (!b && (location.protocol === 'chrome-error:' || /neterror/.test(document.body ? document.body.className : '')))
                    return 'errpage';       // 연결이 끊겨 브라우저 오류 화면 → 그려질 걸 기다리지 않는다
                if (Date.now() >= end) return b ? 'grey' : (ex.test(txt()) ? 'errpage' : 'none');
            } else if (Date.now() >= end) return 'no';
            await new Promise(r => { wake = r; setTimeout(() => { if (wake === r) { wake = null; r(); } }, Math.max(0, Math.min(10, end - Date.now()))); });
        }
    } finally { mo.disconnect(); }
}"""

# 오픈 전 예약 화면에 <link rel=preconnect>를 넣어 대기순번 입구 주소와 미리 연결해 둔다 (요청은 보내지 않음, 연결만).
# 12/13 7차 훈련: 오픈 전엔 평범한 예약 화면이고 정시 새로고침에서야 입구로 넘어가면, 그 첫 입구 요청이 새 연결(DNS·TCP·TLS)을
# 맺느라 늦는다 (가짜 서버에서 연결 비용을 흉내 내 확인). 입구가 이미 떠 있으면 연결이 살아 있어 넣지 않는다. 화면마다 한 번.
PRECONNECT_JS = """() => {
    if (!/(^|\\.)booking\\.naver\\.com$/.test(location.hostname) || /^waiting\\./.test(location.hostname)) return 'skip';
    if (document.querySelector('link[data-nbk-pc]')) return 'had';
    const l = document.createElement('link');
    l.rel = 'preconnect';
    l.href = location.protocol + '//waiting.booking.naver.com';
    l.setAttribute('data-nbk-pc', '1');
    (document.head || document.documentElement).appendChild(l);
    return 'added';
}"""

FAST_YES_JS = """async () => {
    const yes = /^\\s*네(\\s|,|\\.|$)/;
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const vis = e => !!e.offsetParent;
    // 화면이 잠잠해질 때까지(gap ms 동안 바뀜 없음, 최대 max ms) 기다린다: 질문 칸이 다 그려질 틈.
    // 예전엔 파이썬에서 0.05초 + 0.03초를 그냥 쉬었다 (질문이 없어도 매번 0.08초 넘게).
    const quiet = async (gap, max) => {
        let last = Date.now();
        const mo = new MutationObserver(() => { last = Date.now(); });
        mo.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
        const end = Date.now() + max;
        while (Date.now() - last < gap && Date.now() < end) await sleep(5);
        mo.disconnect();
    };
    // cond()가 참이 될 때까지(최대 max ms) 기다린다. 화면이 바뀌는 순간 바로 다시 본다 (바뀜이 없어도 10ms마다).
    // 12/13 훈련: 예전엔 10ms마다만 봐서 목록이 열린 뒤 평균 5ms씩 늦게 알아챘다.
    const until = (cond, max) => new Promise(res => {
        const v0 = cond();
        if (v0) return res(v0);
        const end = Date.now() + max;
        let t = null, over = false;
        const mo = new MutationObserver(() => { if (over) return; const v = cond(); if (v) done(v); });
        const done = v => { over = true; mo.disconnect(); clearTimeout(t); res(v); };
        const tick = () => { if (over) return; const v = cond(); if (v || Date.now() >= end) done(v); else t = setTimeout(tick, 10); };
        mo.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
        t = setTimeout(tick, 10);
    });
    const ask = () => [...document.querySelectorAll('button')].find(e => vis(e) && !e.closest('ul')
        && (e.innerText || '').includes('선택해'));
    // 질문 칸이 벌써 그려져 있으면 바로 시작한다. 없을 때만 화면이 잠잠해질 때까지 기다린다
    // (12/13 훈련: 예전엔 질문이 이미 있어도 매번 20ms 넘게 먼저 기다렸다).
    // (12/14 저녁) 어디에 시간이 드는지 실제 기록으로 보려고 구간별 시간을 남긴다: 첫 기다림 / 고르기 / 새 질문 기다림
    const T = window.__nbkYesT = {pre: 0, pick: 0, wait: 0, rounds: 0};
    let t0 = Date.now();
    if (!ask()) await quiet(20, 60);
    T.pre = Date.now() - t0;
    let n = 0;
    for (let round = 0; round < 4; round++) {
        let got = 0;
        t0 = Date.now();
        for (let k = 0; k < 8; k++) {
            const b = ask();
            if (!b) break;
            b.click();
            const opt = await until(() => [...document.querySelectorAll('ul button, [role=option]')]
                .find(e => vis(e) && yes.test(e.innerText || '')), 500);     // 목록이 열릴 때까지 (최대 0.5초)
            if (!opt) { b.click(); round = 9; break; }      // '네'가 없는 질문 → 목록 닫고 그만
            opt.click();
            got++;
            await until(() => !((b.innerText || '').includes('선택해') && b.isConnected), 300);
        }
        n += got;
        T.pick += Date.now() - t0;
        if (!got) break;
        T.rounds++;
        t0 = Date.now();
        await quiet(35, 150);       // '네'를 고르면 새 질문이 나올 수 있다 → 그려질 틈(바뀜 없이 35ms, 예전 50)을 주고 한 번 더
        T.wait += Date.now() - t0;
    }
    return n;
}"""

YES_FIELDS_JS = """() => {
  document.querySelectorAll('[data-nbk-yes],[data-nbk-radio]').forEach(e => { e.removeAttribute('data-nbk-yes'); e.removeAttribute('data-nbk-radio'); });
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const PRIV = /요청|메모|전달|이름|성함|성명|예약자|방문자|신청자|연락처|전화|휴대|핸드폰|이메일|메일|생년|생일|주소|우편|계좌|카드|주민|여권|비밀번호|인증|검색|쿠폰|포인트|수량|인원|날짜|name|phone|mobile|tel|mail|addr|birth|search|query|card|coupon|url/i;
  const label = e => {          // 입력칸의 질문: label → 가까운 앞 글자
    if (e.labels && e.labels.length) return e.labels[0].innerText.trim();
    for (let box = e, i = 0; i < 5 && box; i++, box = box.parentElement) {
      for (let p = box.previousElementSibling; p; p = p.previousElementSibling) {
        const s = (p.innerText || '').trim();
        if (s) return s.split('\\n').pop().trim();
      }
    }
    return '';
  };
  let n = 0;
  document.querySelectorAll('textarea, input').forEach(e => {
    const type = (e.getAttribute('type') || 'text').toLowerCase();
    if (e.tagName === 'INPUT' && type !== 'text') return;
    if (!vis(e) || e.disabled || e.readOnly || e.value.trim()) return;
    if (e.closest('header, [role=search], [role=combobox]') || e.getAttribute('role') === 'combobox') return;
    const attr = [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.getAttribute('autocomplete')].join(' ');
    const q = label(e);
    const question = q.length > 14 || /[?？]|까|나요|세요|주세요|니다/.test(q);
    if (PRIV.test(attr.replace(/입력해\\s*주세요/g, '')) && !question) return;
    if (PRIV.test([e.name, e.getAttribute('autocomplete')].join(' '))) return;
    if (!question && PRIV.test(q)) return;
    e.setAttribute('data-nbk-yes', String(n++));
  });
  let r = 0;
  const done = new Set();
  document.querySelectorAll('input[type=radio], [role=radio]').forEach(e => {
    const own = e.tagName === 'INPUT';
    const txt = (own ? ((e.labels && e.labels.length ? e.labels[0].innerText : '') || (e.nextElementSibling ? e.nextElementSibling.innerText : '')) : e.innerText) || '';
    if (txt.trim() !== '네') return;
    if (own ? e.checked : e.getAttribute('aria-checked') === 'true') return;
    const key = own && e.name ? e.name : 'x' + r;
    if (done.has(key)) return;
    done.add(key);
    const hit = own && e.labels && e.labels.length ? e.labels[0] : e;
    hit.setAttribute('data-nbk-radio', String(r++));
  });
  return [n, r];
}"""

# 빠른 길로 '네'를 채운 뒤, 느린 길(선택 상자·드롭다운·라디오·글자칸)로 더 할 일이 남았는지 한 번에 본다.
# 남은 게 없으면 Playwright로 하나씩 묻는 6~8번 왕복(약 60ms)을 건너뛴다.
ANSWER_LEFT_JS = """() => {
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  for (const s of document.querySelectorAll('select')) {
    if (!vis(s)) continue;
    const cur = ((s.selectedOptions[0] || {}).innerText || '').trim();
    if (cur !== '네' && [...s.options].some(o => (o.innerText || '').trim() === '네')) return true;
  }
  for (const b of document.querySelectorAll("button[aria-haspopup='listbox'], [role=combobox]"))
    if (vis(b) && (b.innerText || '').trim() !== '네') return true;
  for (const b of document.querySelectorAll('button'))
    if (vis(b) && !b.closest('ul') && (b.innerText || '').includes('선택해')) return true;
  const [texts, radios] = (__YES_FIELDS__)();
  return texts + radios > 0;
}""".replace("__YES_FIELDS__", YES_FIELDS_JS)

# 마감 안내 팝업의 [확인]: 네이버는 <a href="#" class="btn_bottom"><span>확인</span></a> (단추 역할이 아님).
# 안내 글자(인자)가 든 상자 안의 [확인]을 먼저, 없으면 보이는 아무 [확인]을 화면 안에서 누른다.
CLOSE_OK_JS = """(pat) => {
  const rx = new RegExp(pat);
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const cands = [...document.querySelectorAll('a, button, [role=button]')]
    .filter(e => vis(e) && (e.innerText || '').trim() === '확인');
  // 안내 글자를 품은 가장 작은 상자의 [확인]을 고른다 (body·html은 안 봄).
  // 12/13 13차 훈련: 공지창이 열린 채 마감 안내가 뜨면, 공지창 [확인]의 조상(body)에도 마감 글자가 있어 공지창을 닫았다
  // → 마감 안내가 남아 같은 화면에서 고른 다음 시간도 바로 '마감'으로 착각해 30초 건너뛰었다.
  let near = null, best = 1e9;
  for (const e of cands) {
    for (let p = e.parentElement, i = 0; p && p !== document.body && p !== document.documentElement && i < 6; p = p.parentElement, i++) {
      const t = p.innerText || '';
      if (rx.test(t)) { if (t.length < best) { best = t.length; near = e; } break; }
    }
  }
  const t = near || cands[0];
  if (!t) return false;
  t.click();
  return true;
}"""

# 오류 안내 글자(pat)를 찾는다. mark=true면 지금 있는 것을 표시만(누르기 전부터 있던 글자는 빼려고).
# 아니면 새로 뜬 것 중 첫 글자를 돌려주고, close=true면 그 가까이의 [확인]/[닫기]를 눌러 닫는다. 없으면 ''.
# 글자 조각(text node)만 훑어 빠르다 (요소마다 innerText를 읽으면 느림).
ERR_JS = """([pat, mark, close]) => {
  const rx = new RegExp(pat);
  const vis = e => e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  if (!document.body) return mark ? 0 : '';
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const hits = [];
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    const v = n.nodeValue;
    if (v && v.length < 400 && rx.test(v) && vis(n.parentElement)) hits.push(n.parentElement);
  }
  if (mark) { hits.forEach(e => e.setAttribute('data-nbk-err-old', '1')); return hits.length; }
  const fresh = hits.filter(e => !e.closest('[data-nbk-err-old]'));
  if (!fresh.length) return '';
  const msg = (fresh[0].innerText || fresh[0].textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 80) || '오류';
  if (close) {
    for (const h of fresh) {
      for (let p = h, i = 0; p && i < 7; p = p.parentElement, i++) {
        const ok = [...p.querySelectorAll('a, button, [role=button]')].find(e => vis(e)
          && /^\\s*(확인|닫기|OK|ok)\\s*$/.test(e.innerText || e.getAttribute('aria-label') || ''));
        if (ok) { ok.click(); return msg; }
      }
    }
    fresh.forEach(e => e.setAttribute('data-nbk-err-old', '1'));     // 닫을 단추가 없는 안내 → 같은 글자를 또 세지 않게
  }
  return msg;
}"""

# [동의하고 예약하기]를 눌렀는데 '필수 항목을 선택해 주세요' 같은 안내 상자(팝업·알림 층)가 떴으면 [확인]을 누르고 true.
# 질문 칸 자체의 '선택해 주세요' 글자와 헷갈리지 않게 팝업처럼 생긴 상자 안의 글자만 본다.
REQUIRED_JS = """([pat, mark]) => {
  const rx = new RegExp(pat);
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const boxes = [...document.querySelectorAll('[role=dialog], [role=alertdialog], [role=alert], [class*=popup], [class*=layer], [class*=modal], [class*=dialog], [class*=toast], [class*=alert]')]
    .filter(e => vis(e) && rx.test(e.innerText || '') && (e.innerText || '').length < 400);
  if (mark) { boxes.forEach(e => e.setAttribute('data-nbk-req-old', '1')); return boxes.length; }
  const fresh = boxes.filter(e => !e.closest('[data-nbk-req-old]'));      // 누르기 전부터 있던 글자는 빼고 새로 뜬 것만
  if (!fresh.length) return false;
  for (const box of fresh) {
    const ok = [...box.querySelectorAll('a, button, [role=button]')].find(e => vis(e) && /^\\s*확인\\s*$/.test(e.innerText || ''));
    if (ok) { ok.click(); return true; }
  }
  return true;
}"""

# 글자(pat)가 맞는 보이는 단추를 찾아 attr 표시를 한다 (Playwright 보조 스크립트 없이 화면 안에서 바로).
# 단추 모양이 없으면 그 글자를 가진 가장 안쪽 요소. 찾으면 true.
MARK_BTN_JS = """([pat, attr]) => {
  const rx = new RegExp(pat);
  const vis = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  document.querySelectorAll('[' + attr + ']').forEach(e => e.removeAttribute(attr));
  const txt = e => ((e.tagName === 'INPUT' ? e.value : e.innerText) || '').trim();
  let b = [...document.querySelectorAll('button, [role=button], input[type=submit], input[type=button]')]
    .find(e => vis(e) && (rx.test(txt(e)) || rx.test(e.getAttribute('aria-label') || '')));
  if (!b) {
    const all = [...document.body.querySelectorAll('*')].filter(e => vis(e) && rx.test(e.innerText || ''));
    b = all.find(e => ![...e.children].some(c => rx.test(c.innerText || '')));
  }
  if (!b) return false;
  b.setAttribute(attr, '1');
  return true;
}"""
# [다음]을 찾아 표시하고(MARK_BTN_JS), 꺼져 있을 때만 인원 칸을 본다 (평소엔 예전과 같은 일만 함: 12/12 비교에서 [다음]이 1.6ms 늦어 고침)
QTY_MARK_JS = """(a) => {
  const m = (""" + MARK_BTN_JS + """)(a);
  const b = m && document.querySelector('[' + a[1] + ']');
  if (b && !(b.disabled || /disabled/i.test(b.className || '') || b.getAttribute('aria-disabled') === 'true')) return ['ok', m];
  const q = (""" + QTY_JS + """)();
  return [q, q === 'plus' ? false : m];
}"""

# css로 찾은 첫 요소를 화면 안에서 누른다. 꺼져 있으면(disabled 등) ms 동안 15ms마다 보다가 켜지면 누른다. 없으면 false.
CLICK_SEL_JS = """async ([sel, ms]) => {
  const e = document.querySelector(sel);
  if (!e) return false;
  const end = Date.now() + ms;
  const off = () => e.disabled || e.getAttribute('aria-disabled') === 'true' || /disabled/i.test(e.getAttribute('class') || '');
  while (off() && Date.now() < end) await new Promise(r => setTimeout(r, 15));
  e.click();
  return true;
}"""

# 달력에 고를 수 있는(켜진) 날짜가 하나라도 보이면 true
ANY_DAY_ON_JS = """() => [...document.querySelectorAll('button[data-click-code="calendar.date"]')]
    .some(b => b.offsetParent && !b.disabled && b.getAttribute('aria-disabled') !== 'true' && !/unselectable|disabled/i.test(b.className || ''))"""

# 화면이 gap ms 동안 바뀌지 않을 때까지(최대 max ms) 기다린다. 그 뒤 true.
QUIET_JS = """async ([gap, max, needChange]) => {
  // needChange면 먼저 한 번이라도 바뀌기를 기다린다 (데이터가 막 왔는데 아직 다시 그리기 전일 때)
  let last = needChange ? 0 : Date.now();
  const mo = new MutationObserver(() => { last = Date.now(); });
  mo.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
  const end = Date.now() + max;
  while ((last === 0 || Date.now() - last < gap) && Date.now() < end) await new Promise(r => setTimeout(r, 5));
  mo.disconnect();
  return true;
}"""

# 오픈런 달력 기다리기: 'cal'(달력 있음) / 'closed'(달력 없이 안내·오류 글자만) / false
WAIT_CAL_JS = """() => {
    if (document.querySelectorAll('button[data-click-code="calendar.date"]').length >= 28) return 'cal';
    // 12/13 훈련: 브라우저 연결 오류 화면(chrome-error)이나 대기순번 입구로 넘어간 화면에서 달력을 6초 기다렸다
    // (오류 화면을 브라우저가 스스로 다시 불러 입구가 초록으로 떠도 6초 동안 안 누름 → 순번 3천 → 5만)
    if (location.protocol === 'chrome-error:' || (document.body && /neterror/.test(document.body.className || ''))) return 'closed';
    if (/^waiting\\./.test(location.hostname)) return 'gate';
    const t = document.body ? document.body.innerText : '';
    // 12/14 15:56 취소표 기록: 주소가 늦게 바뀌어 입구 화면인데 달력을 기다리느라 10초 뒤에 눌렀다 → 입구 단추가 보이면 바로 'gate'
    if (/대기\\s*순번|대기순번|예약하기를\\s*눌러/.test(t) && [...document.querySelectorAll('button, a')]
        .some(e => e.getClientRects().length > 0 && /^\\s*예약하기\\s*$/.test(e.innerText || ''))) return 'gate';
    // 19차: '운영하지 않는 예매 페이지'(booking.naver.com/error/…, 네이버가 잠깐 막은 화면)도 달력이 없다 → 바로 다음 차례에 다시 연다.
    // 주소(page.url)가 늦게 바뀌면 파이썬 쪽 막힘 확인을 지나쳐 여기서 달력을 6초 기다렸다 (가짜 서버 seed 3828: 입구 누름 5.2초 늦음)
    if ((/(^|\\.)booking\\.naver\\.com$/.test(location.hostname) && /^\\/error/.test(location.pathname))
        || /운영하지\\s*않는\\s*예매/.test(t)) return 'closed';
    if (/예약\\s*오픈|오픈\\s*예정|오픈\\s*전입니다|예약\\s*(준비|대기)\\s*중|예약\\s*가능한\\s*(날짜|일정)이\\s*없/.test(t)) return 'closed';
    // 붐벼서 뜬 오류 화면도 기다리지 않고 다음 차례에 새로고침한다
    if (/잠시\\s*후\\s*다시|일시적인?\\s*(오류|장애)|오류가\\s*발생|접속이\\s*원활하지/.test(t)) return 'closed';
    return false;
}"""

# 시간 단추(TIME_BUTTONS_JS가 data-nbk-time 표시를 붙인 것)에 보이는 남은 수 {'오후 4:00': 3}. '잔여 3'·'3매'·'3자리'·'3석' 모양만
# 읽는다 (없으면 빈 값 → 예전처럼 맨 앞 시간).
TIME_LEFT_JS = """(labels) => {
    const out = {};
    for (const e of document.querySelectorAll('[data-nbk-time]')) {
        const t = e.getAttribute('data-nbk-time');
        if (!labels.includes(t)) continue;
        const s = (e.innerText || '').replace(t, ' ');
        const m = s.match(/잔여\\s*(\\d+)/) || s.match(/(\\d+)\\s*(?:매|자리|석)/);
        if (m) out[t] = parseInt(m[1], 10);
    }
    return out;
}"""

# 화면의 회차(시간) 단추와 누를 수 있는지. [[시간, 열림], ...]
# 빠른 길: 네이버 예약 시간 목록(ul[data-click-code="calendar.time"] > li > button, 꺼진 것은 class에 unselectable).
# 단추 안의 잔여 수 같은 글자는 빼고 단추 자신의 글자만 본다. 모양이 다르면 예전처럼 화면 전체를 훑는다.
TIME_BUTTONS_JS = """(re) => {
    const rx = new RegExp(re);
    document.querySelectorAll('[data-nbk-time]').forEach(e => e.removeAttribute('data-nbk-time'));
    const fast = document.querySelectorAll('[data-click-code="calendar.time"] button');
    if (fast.length) {
        const out = [];
        let okAll = true;
        for (const e of fast) {
            if (!e.offsetParent) continue;
            const own = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
            const t = (rx.test(own) ? own : (e.innerText || '').trim()).replace(/\\s+/g, ' ');
            if (!rx.test(t)) { okAll = false; break; }
            const off = e.disabled || e.getAttribute('aria-disabled') === 'true'
                || /unselectable|disabled|soldout|sold_out/i.test(e.className || '')
                || /마감|매진|불가|품절|종료/.test(e.innerText || '');
            e.setAttribute('data-nbk-time', t);
            out.push([t, !off]);
        }
        if (okAll && out.length) return out;
    }
    const bare = /^\\s*\\d{1,2}:\\d{2}\\s*$/;   // '오전'/'오후'가 위 제목에만 있고 단추엔 '11:00'만 있는 화면
    const out = [];
    // 문서 순서대로 훑으며 마지막으로 본 '오전'/'오후' 제목을 기억
    let ampm = '';
    const marks = new Map();
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    for (let e = walk.currentNode; e; e = walk.nextNode()) {
        if (e.children.length === 0) {
            const s = e.textContent.trim();
            if (s === '오전' || s === '오후') ampm = s;
        }
        marks.set(e, ampm);
    }
    document.querySelectorAll('button, a, [role=button], li').forEach(e => {
        let t = (e.innerText || '').trim();
        if (bare.test(t) && marks.get(e)) t = marks.get(e) + ' ' + t;
        if (!rx.test(t) || !e.offsetParent) return;
        if (e.querySelector('button, a') && e.tagName === 'LI') return;
        const cls = (e.className && e.className.toString()) || '';
        // 꺼진 시간: disabled 속성·표시, 꺼진 모양의 class, 누를 수 없는 모양, '마감·매진' 글자
        const own = [e.innerText, e.getAttribute('title'), e.getAttribute('aria-label')].join(' ');
        const box = e.closest('li') || e.parentElement;     // 시간 하나만 든 칸이면 그 칸 글자도 본다
        const boxTxt = box && [...box.querySelectorAll('*')].filter(x => x.children.length === 0
            && /\\d{1,2}:\\d{2}/.test(x.textContent)).length <= 1 ? (box.innerText || '') : '';
        const st = getComputedStyle(e);
        const off = e.disabled || e.getAttribute('aria-disabled') === 'true'
            || (e.closest('[aria-disabled="true"], [disabled]') !== null)
            || /disabled|soldout|sold_out|closed|unselect|unavail|impossible|inactive|dimmed|is_end|_end\\b|\\bend\\b/i.test(cls)
            || st.pointerEvents === 'none' || st.cursor === 'not-allowed' || parseFloat(st.opacity) < 0.6
            || /마감|매진|불가|품절|종료/.test(own + ' ' + boxTxt);
        e.setAttribute('data-nbk-time', t.replace(/\\s+/g, ' '));
        out.push([t.replace(/\\s+/g, ' '), !off]);
    });
    return out;
}"""

# 달력에서 day(숫자)를 찾아 data-nbk-day 로 표시한다. 돌려주는 값:
#   'sel' = 표시했고 이미 골라져 있음(다시 누를 필요 없음), true = 표시함, 'off' = 그 날짜는 고를 수 없음(reportOff일 때만),
#   false = 아직 달력이 안 그려짐.
# 빠른 길(네이버 예약 달력 button[data-click-code="calendar.date"]):
#   - 앞뒤 달 날짜(12월 달력 첫 줄의 11/29·11/30, 끝 줄의 1/1·1/2)를 건너뛰고 이번 달 날짜만 본다.
#     (예전엔 29·30일을 찾으면 앞 줄의 지난달 29·30일을 눌렀다)
#   - 매진·지난 날짜는 disabled 속성이 아니라 class 'unselectable'·aria-disabled 로 표시된다.
#     예전엔 이를 못 알아봐 매진 날짜를 누르고 시간 목록을 3초 기다렸다(전체 새로고침 뒤 4.5~5.4초 멈춤, 12/4 기록 7번).
#     게다가 앞 날짜의 시간 목록이 남아 있으면 그 시간을 이 날짜 것으로 잘못 고를 수 있었다.
DAY_JS = """([day, reportOff]) => {
    document.querySelectorAll('[data-nbk-day]').forEach(e => e.removeAttribute('data-nbk-day'));
    const D = String(day);
    const cal = [...document.querySelectorAll('button[data-click-code="calendar.date"]')].filter(b => b.offsetParent);
    if (cal.length >= 28) {
        let part = 0, hit = null;
        for (const b of cal) {
            const leaf = [...b.querySelectorAll('*')].find(x => !x.firstElementChild && /^\\d{1,2}$/.test(x.textContent.trim()));
            const n = leaf ? leaf.textContent.trim() : '';
            if (n === '1') part++;
            if (part === 1 && n === D) { hit = b; break; }
        }
        if (hit) {
            const off = hit.disabled || hit.getAttribute('aria-disabled') === 'true'
                || /unselectable|disabled/i.test(hit.className || '');
            if (off && reportOff) return 'off';
            hit.setAttribute('data-nbk-day', '1');
            return hit.getAttribute('aria-pressed') === 'true' || /selected/i.test(hit.className || '') ? 'sel' : true;
        }
        if (part >= 1) return reportOff ? 'off' : false;     // 이번 달에 그 날짜가 없음 (예: 31일)
    }
    // 그 밖의 달력: 한 번만 화면을 훑어 '숫자 1~2자리 잎 요소'를 모아 두고 그 안에서만 계산한다
    const numLeaves = [];
    for (const e of document.body.getElementsByTagName('*')) {
        if (e.firstElementChild) continue;
        const t = e.textContent;
        if (t.length > 6) continue;
        const s = t.trim();
        if (!/^\\d{1,2}$/.test(s) || !e.offsetParent) continue;
        numLeaves.push([e, s]);
    }
    const distinct = box => { const st = new Set(); for (const [e, s] of numLeaves) if (box.contains(e)) st.add(s); return st.size; };
    const leaves = numLeaves.filter(([e, s]) => s === D).map(([e]) => e);
    let off = false;
    for (const leaf of leaves) {
        const btn = leaf.closest('button');
        const disabled = btn && btn.disabled;   // 아직 안 열렸거나 지난 날짜·매진
        let box = leaf;
        for (let i = 0; i < 8 && box; i++) {
            box = box.parentElement;
            if (!box) break;
            if (distinct(box) >= 28) {
                if (disabled) { off = true; break; }
                const hit = leaf.closest('button, a, td, [role=button], [role=gridcell]') || leaf.parentElement;
                hit.setAttribute('data-nbk-day', '1');
                return true;
            }
        }
    }
    if (off && reportOff) return 'off';
    // 달력(1~28 숫자)은 다 그려졌는데 그 날짜를 누를 수 없으면 '꺼짐'으로 본다.
    // (예전엔 3초 동안 60번 다시 봐서 한 번 확인이 7초까지 늘었다: 2026-12-01 02:21~ 기록)
    if (reportOff) {
        const seen = new Set(numLeaves.map(x => x[1]));
        let all = true;
        for (let k = 1; k <= 28; k++) if (!seen.has(String(k))) { all = false; break; }
        if (all) return 'off';
    }
    return false;
}"""

# 달력 제목의 달(숫자)을 읽고, 이전/다음 달 단추에 data-nbk-nav 표시를 한다. 달력이 없으면 null.
MONTH_NAV_JS = """() => {
    // 빠른 길(네이버 예약 달력): 이전/다음 달 버튼 근처(조상 4단계 안)의 'YYYY.MM' 한 줄. 화면 전체를 훑지 않는다
    const fp = document.querySelector('[data-click-code="calendar.prevmonth"]');
    const fn = document.querySelector('[data-click-code="calendar.nextmonth"]');
    if (fp || fn) {
        let box = (fn || fp).parentElement;
        for (let i = 0; i < 4 && box; i++, box = box.parentElement) {
            const m = (box.innerText || '').match(/^\\s*\\d{4}\\.\\s?(\\d{1,2})\\.?\\s*$/m);
            if (m) {
                document.querySelectorAll('[data-nbk-nav]').forEach(e => e.removeAttribute('data-nbk-nav'));
                if (fp) fp.setAttribute('data-nbk-nav', 'prev');
                if (fn) fn.setAttribute('data-nbk-nav', 'next');
                return parseInt(m[1]);
            }
        }
    }
    // 제목 글자: 잎 요소이거나, 이전/다음 버튼 사이에 글자만 있는 요소(예: <div><button/>2026.11<button/></div>)
    const own = e => [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    const RX = /^\\d{4}\\.\\s?\\d{1,2}\\.?$/;
    const h = [...document.querySelectorAll('body *')].find(e => e.offsetParent
        && RX.test(e.children.length === 0 ? e.textContent.trim() : own(e)));
    if (!h) return null;
    const title = h.children.length === 0 ? h.textContent.trim() : own(h);
    document.querySelectorAll('[data-nbk-nav]').forEach(e => e.removeAttribute('data-nbk-nav'));
    // 네이버 예약 달력의 이전/다음 달 버튼
    const p = document.querySelector('[data-click-code="calendar.prevmonth"]');
    const n = document.querySelector('[data-click-code="calendar.nextmonth"]');
    if (p || n) {
        if (p) p.setAttribute('data-nbk-nav', 'prev');
        if (n) n.setAttribute('data-nbk-nav', 'next');
        return parseInt(title.split('.')[1]);
    }
    // 그 밖: 제목 근처(조상 3단계 안)의 버튼/링크: 앞 = 이전, 뒤 = 다음
    let box = h.children.length ? h : h.parentElement;
    for (let i = 0; i < 3 && box; i++, box = box.parentElement) {
        const bs = [...box.querySelectorAll('button, a, [role=button]')].filter(b => b.offsetParent);
        if (bs.length >= 2) {
            const before = bs.filter(b => b.compareDocumentPosition(h) & Node.DOCUMENT_POSITION_FOLLOWING);
            const after = bs.filter(b => h.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
            if (before.length) before[before.length - 1].setAttribute('data-nbk-nav', 'prev');
            if (after.length) after[0].setAttribute('data-nbk-nav', 'next');
            break;
        }
    }
    return parseInt(title.split('.')[1]);
}"""


# 일정 데이터를 새로 받는 '가벼운 새로고침': [다음 달]을 누르고, 화면이 바뀌면 곧바로 [이전 달]을 눌러 원래 달로 돌아온다.
# 예전엔 첫 달의 응답(필요 없는 달)이 올 때까지 기다린 뒤 돌아와서 0.32~0.38초 걸렸다. 요청 수는 같다(2번).
# 돌려주는 값: 원래 달 'YYYY-MM' / null(누를 수 없음) / 'moved:YYYY-MM'(원래 달로 못 돌아옴)
SOFT_BOTH_JS = """async ([first, second]) => {
    const q = w => document.querySelector(`[data-click-code="calendar.${w}month"]`);
    const ok = e => !!e && !e.disabled && e.getAttribute('aria-disabled') !== 'true' && !!e.offsetParent;
    const title = () => {
        const n = q('next') || q('prev');
        for (let box = n && n.parentElement, i = 0; box && i < 4; box = box.parentElement, i++) {
            const m = (box.innerText || '').match(/^\\s*(\\d{4})\\.\\s?(\\d{1,2})\\.?\\s*$/m);
            if (m) return m[1] + '-' + m[2].padStart(2, '0');
        }
        return null;
    };
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const t0 = title();
    if (!t0 || !ok(q(first))) return null;
    q(first).click();
    for (let i = 0; i < 100 && !(title() !== t0 && ok(q(second))); i++) await sleep(4);
    if (title() === t0 || !ok(q(second))) return title() === t0 ? null : 'moved:' + t0;
    q(second).click();
    for (let i = 0; i < 100 && title() !== t0; i++) await sleep(4);
    return title() === t0 ? t0 : 'moved:' + t0;
}"""


# 네이버 예약 달력 제목의 달 'YYYY-MM' (이전/다음 달 단추 옆 '2026.12'). 없으면 null.
CAL_MONTH_JS = """() => {
    const n = document.querySelector('[data-click-code="calendar.nextmonth"]')
        || document.querySelector('[data-click-code="calendar.prevmonth"]');
    for (let box = n && n.parentElement, i = 0; box && i < 4; box = box.parentElement, i++) {
        const m = (box.innerText || '').match(/^\\s*(\\d{4})\\.\\s?(\\d{1,2})\\.?\\s*$/m);
        if (m) return m[1] + '-' + m[2].padStart(2, '0');
    }
    return null;
}"""


def sched_month(sched):
    """일정 응답이 어느 달 것인지 ('2026-12'). 응답엔 앞뒤 달 며칠도 섞여 있어 가장 많은 달로 본다. 모르면 None."""
    try:
        daily = sched["data"]["schedule"]["bizItemSchedule"]["daily"]
        keys = list((daily.get("date") or {}).keys()) or [r.get("dateKey") or r.get("date") or "" for r in daily.get("summary") or []]
    except Exception:
        return None
    cnt = {}
    for k in keys:
        if isinstance(k, str) and len(k) >= 7:
            cnt[k[:7]] = cnt.get(k[:7], 0) + 1
    return max(cnt, key=cnt.get) if cnt else None


def sched_rows_months(sched):
    """일정 응답에 든 날짜별 줄들의 달 목록 {'2026-12', …}."""
    try:
        daily = sched["data"]["schedule"]["bizItemSchedule"]["daily"]
        keys = list((daily.get("date") or {}).keys()) + [r.get("dateKey") or r.get("date") or "" for r in daily.get("summary") or []]
    except Exception:
        return set()
    return {k[:7] for k in keys if isinstance(k, str) and len(k) >= 7}


def merge_sched(base, extra):
    """돌아온 달 일정 응답(base)에 넘겨 본 달 응답(extra)의 그 달 날짜별 줄을 더한다.
    원하는 날짜가 두 달(예: 12월·1월)에 걸칠 때 가벼운 새로고침 한 번(요청 2개, 예전과 같음)으로 두 달을 다 보려고.
    예전엔 넘겨 본 달 응답을 버려서, 화면에 안 보이는 달의 취소표는 5분마다 하는 전체 새로고침 때까지 못 봤다 (가짜 서버 반복 시험에서 찾음)."""
    em = sched_month(extra)
    if not em:
        return base
    try:
        out = copy.deepcopy(base)
        d = out["data"]["schedule"]["bizItemSchedule"]["daily"]
        e = extra["data"]["schedule"]["bizItemSchedule"]["daily"]
        dd = dict(d.get("date") or {})
        for k, v in (e.get("date") or {}).items():
            if isinstance(k, str) and k[:7] == em:
                dd[k] = v
        d["date"] = dd
        if e.get("summary"):
            d["summary"] = [r for r in d.get("summary") or [] if str(r.get("dateKey") or r.get("date") or "")[:7] != em] \
                + [r for r in e["summary"] if str(r.get("dateKey") or r.get("date") or "")[:7] == em]
        return out
    except Exception:
        return base


def keep_awake(on):
    """기다리는 동안 PC가 절전으로 안 들어가게 (화면은 꺼져도 됨).
    12/12: 그동안 윈도우 타이머도 1ms로 (기본 15.6ms라 풍뎅이의 짧은 쉼 asyncio.sleep(0.005)가 실제론 15ms쯤 →
    화면이 넘어가는 중 다시 볼 때마다 최대 15ms 늦게 알아챔). 켤 때·끌 때 짝을 맞춘다 (모두 try/finally)."""
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    except Exception:
        pass
    try:
        (ctypes.windll.winmm.timeBeginPeriod if on else ctypes.windll.winmm.timeEndPeriod)(1)
    except Exception:
        pass


class LogWriter:
    """기록 파일(새로고침기록.txt) 쓰기만 하는 스레드 (15차).
    예전엔 기록 한 줄마다 작업 고리(창 3개를 함께 움직이는 곳) 안에서 파일을 열고·쓰고·닫았다. 그동안은 모든 창이 멈춘다 →
    백신 검사·디스크가 바쁘면(윈도우에서 한 번에 수 ms, 가끔 수십 ms) 오픈 순간 입구 [예약하기]·마지막 버튼도 그만큼 늦을 수
    있었다 (오픈 첫 1초에만 기록이 10줄 넘게 남는다). 이제 줄을 순서대로 줄 세워 두고 이 스레드가 모아서 쓴다.
    끌 때·시험기에서 flush()로 남은 줄을 마저 쓴다."""

    def __init__(self):
        self.q = queue.SimpleQueue()
        self.lock = threading.Lock()
        self.n_put, self.n_done = 0, 0
        self.t = None

    def put(self, path, line):
        with self.lock:
            self.n_put += 1
            self.q.put((path, line))
            if self.t is None or not self.t.is_alive():
                self.t = threading.Thread(target=self._run, name="풍뎅이-기록쓰기", daemon=True)
                self.t.start()

    def _run(self):
        while True:
            batch = [self.q.get()]
            while len(batch) < 1000:
                try:
                    batch.append(self.q.get_nowait())
                except queue.Empty:
                    break
            i = 0
            while i < len(batch):       # 같은 파일로 가는 줄을 순서대로 묶어 한 번에
                j = i
                while j < len(batch) and batch[j][0] == batch[i][0]:
                    j += 1
                try:
                    with open(batch[i][0], "a", encoding="utf-8") as f:
                        f.write("".join(line for _, line in batch[i:j]))
                except Exception:
                    pass
                i = j
            self.n_done += len(batch)

    def flush(self, timeout=2.0):
        """줄 서 있는 기록을 다 쓸 때까지 기다린다 (최대 timeout초)."""
        end = time.time() + timeout
        while self.n_done < self.n_put and time.time() < end and self.t is not None and self.t.is_alive():
            time.sleep(0.01)


LOGW = LogWriter()


# ---------------- 오픈 실전 기록 ----------------
TRACE_ON = True            # 오픈 실전 기록을 남길지
# 요청·응답마다 남기는 기록(보낸 때·상태·걸린 ms·서버 Date·대기 화면 내용). 12/11 측정: 3창이 0.5초마다 새로고침(화면마다
# 그림·스크립트 60개)할 때 풍뎅이가 화면에 묻고 답 받는 시간이 중간값은 같지만 느린 1%가 0.5~1.7ms 늘어남
# → 가원 님 '기록 때문에 조금이라도 느려지면 빼도 좋아' → 끔. 주소 바뀜·실패·화면 오류(드묾)와 풍뎅이가 이미 하는 일의 기록만 남긴다.
TRACE_NET = False
TRACE_MAX = 20 * 60        # 오픈 뒤 최대 이만큼 기록 (대기열이 길면 입장까지 몇 분 걸림)
TRACE_FILE_MAX = 1_500_000  # 파일 하나 최대 크기 (넘으면 다음 파일로. 실행기가 2MB 넘는 파일은 안 올림)
TRACE_CHUNK_SEC = 120       # 이만큼마다 파일을 끊어 화면기록으로 옮긴다 (실행기는 한 번 올린 파일을 다시 안 올려서, 다 쓴 파일만 넣는다)
TRACE_BODY_MAX = 3000      # 대기 화면(waiting.booking…) 데이터 응답 내용을 남기는 최대 글자
TRACE_DOC_MAX = 20000      # 대기 화면 HTML을 남기는 최대 글자 (창마다 종류별 한 번)
TRACE_QUIET_TYPES = {"image", "stylesheet", "font", "media", "manifest", "texttrack", "script", "ping"}   # 실패·1초 넘게 걸린 것만
_MASK_RE = [(re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "(메일)"),
            (re.compile(r"01[016789][-. ]?\d{3,4}[-. ]?\d{4}"), "(전화번호)"),
            (re.compile(r"[A-Za-z0-9_\-]{40,}"), "(긴값)")]


def trace_mask(text):
    for rx, rep in _MASK_RE:
        text = rx.sub(rep, text)
    return text


def trace_url(u):
    """기록용 짧은 주소: https:// 빼고, 긴 값은 줄이고, graphql은 opName만."""
    from urllib.parse import urlsplit, parse_qsl
    try:
        sp = urlsplit(u)
    except Exception:
        return u[:160]
    if "graphql" in sp.path and "opName=" in sp.query:
        return f"{sp.netloc}{sp.path}?opName={sp.query.split('opName=', 1)[1].split('&', 1)[0]}"
    q = "&".join(f"{k}={v if len(v) <= 40 else v[:12] + '…'}" for k, v in parse_qsl(sp.query, keep_blank_values=True))
    return trace_mask(f"{sp.netloc}{sp.path}" + (f"?{q}" if q else ""))[:220]


class OpenTrace:
    """오픈 실전 기록 (2026-12-11 가원 님: '실전도 다 원인을 파악하고 피드백할 수 있는 기록으로 다 남겨줘').
    오픈 1분쯤 전부터 창마다 네트워크 요청·응답(보낸 때·응답 첫 바이트·끝·상태·서버 Date·이동 주소)·실패·주소 바뀜·
    화면 오류, 풍뎅이 기록(새로고침·입구 단추 회색/초록·누름·순번·입장·단계별 시간)을 한 파일에 시간 순서로 남긴다.
    시간은 '정시 기준 초(서버 시각)'와 PC 시각 둘 다. 대기 화면(waiting.booking…)은 응답 내용(순번 등)과 HTML도 조금 남긴다.
    BASE/화면기록 에 쓰므로 실행기가 2분마다 올린다 (메일·전화번호·긴 값은 가림). 끝나면 창마다 요약을 붙인다."""

    def __init__(self, w, open_ts):
        self.w, self.open_ts = w, open_ts
        self.buf, self.on = [], True
        self.until = open_ts + TRACE_MAX
        self.req = {}           # request → (창, 보낸 때)
        self.pages = []
        self.st = {}            # 창 → 요약 재료
        self.docs_kept = set()
        self.out = BASE / "화면기록"
        self.tmp = BASE / "오픈기록_작성중"
        self.out.mkdir(parents=True, exist_ok=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.name = f"네이버_{datetime.datetime.fromtimestamp(open_ts - w.offset):%Y%m%d_%H%M%S}_오픈기록"
        self.part, self.size, self.chunk_at = 1, 0, time.time()
        self.add("기록", f"오픈 실전 기록 시작 · 오픈 {datetime.datetime.fromtimestamp(open_ts):%Y-%m-%d %H:%M:%S}(서버) · "
                       f"서버시간 차이 {w.offset:+.3f}초 · 시간 = 정시 기준 초(서버 시각) | PC 시각")
        self.flusher = asyncio.ensure_future(self._loop())

    def rel(self, t):
        return t + self.w.offset - self.open_ts

    def path(self):
        return self.tmp / f"{self.name}{self.part}.txt"

    def _close_chunk(self):
        """다 쓴 파일을 화면기록으로 옮긴다 (실행기가 올림)."""
        src = self.path()
        if src.exists():
            try:
                os.replace(src, self.out / src.name)
            except OSError:
                pass
        self.part, self.size, self.chunk_at = self.part + 1, 0, time.time()

    def add(self, name, msg, t=None):
        if not self.on:
            return
        t = t or time.time()
        self.buf.append(f"{self.rel(t):+9.3f} | {datetime.datetime.fromtimestamp(t):%H:%M:%S.%f}"[:-3] + f" | {name} | {msg}")

    def note(self, name, msg):
        self.add(name, msg)

    def mark(self, name, key, t=None):
        """창마다 처음 일어난 때 (요약용): 입구, 초록, 누름, 대기열, 입장, 예약 등."""
        st = self.st.setdefault(name, {})
        st.setdefault("first", {}).setdefault(key, t or time.time())

    def attach(self, name, page):
        if not self.on or any(p is page for _, p, _h in self.pages):
            return
        st = self.st.setdefault(name, {"doc": [], "wait": [], "fail": 0, "slow": 0, "first": {}})
        st.setdefault("doc", []), st.setdefault("wait", []), st.setdefault("fail", 0), st.setdefault("slow", 0)
        main = page.main_frame

        def on_req(r):
            if not self.on:
                return
            rt = r.resource_type
            self.req[r] = (name, time.time())
            if rt not in TRACE_QUIET_TYPES:
                via = " (이동)" if r.redirected_from else ""
                self.add(name, f"→ {rt} {r.method} {trace_url(r.url)}{via}")

        def on_resp(resp):
            if not self.on:
                return
            r = resp.request
            nm, t0 = self.req.pop(r, (name, None))
            rt = r.resource_type
            dt = time.time() - t0 if t0 else None
            try:
                tm = r.timing
                if tm and tm.get("responseStart", -1) >= 0:
                    dt = tm["responseStart"] / 1000.0
            except Exception:
                pass
            if rt in TRACE_QUIET_TYPES and resp.status < 400 and (dt or 0) < 1.0:
                return
            h = resp.headers
            extra = ""
            if h.get("date"):
                extra += f" [서버 {h['date'][17:25]}]"
            if h.get("location"):
                extra += f" [→ {trace_url(h['location'])}]"
            ms = f"{dt * 1000:.0f}ms" if dt is not None else "?ms"
            self.add(nm, f"← {resp.status} {ms} {rt} {trace_url(r.url)}{extra}")
            host = r.url.split("/")[2] if r.url.count("/") >= 2 else ""
            if rt == "document" and dt is not None:
                st["doc"].append((time.time(), dt))
            if host.startswith("waiting.") and dt is not None:
                st["wait"].append((time.time(), dt))
            if dt is not None and dt >= 1.0:
                st["slow"] += 1
            # 대기 화면 쪽 데이터 응답(순번·상태)과 HTML은 내용도 조금 남긴다 (실제 대기 방식을 다음에 맞추려고)
            if host.startswith("waiting.") and resp.status < 300 and rt in ("fetch", "xhr", "document"):
                key = (nm, rt, r.url.split("?")[0])
                if rt != "document" or key not in self.docs_kept:
                    self.docs_kept.add(key)
                    asyncio.ensure_future(self._body(nm, resp, TRACE_DOC_MAX if rt == "document" else TRACE_BODY_MAX))

        def on_fail(r):
            if not self.on or (r.resource_type in TRACE_QUIET_TYPES and "ABORTED" in (r.failure or "")):
                return      # 화면을 떠나며 끊긴 그림·스크립트는 흔한 일이라 안 남김
            nm, t0 = self.req.pop(r, (name, None))
            st["fail"] += 1
            self.add(nm, f"✖ 실패 {r.resource_type} {trace_url(r.url)} ({r.failure})"
                     + (f" {(time.time() - t0) * 1000:.0f}ms" if t0 else ""))

        def on_nav(fr):
            if self.on and fr is main:
                page._gate_res_logged = None    # 화면이 바뀌면 입구 단추 상태를 다시 기록
                k = waiting_kind(fr.url)
                self.add(name, f"주소 바뀜 → {trace_url(fr.url)}")
                if self.rel(time.time()) < -3:
                    return
                first = self.st.get(name, {}).get("first", {})
                if k == "gate":
                    self.mark(name, "입구 화면")
                elif k == "queue":
                    self.mark(name, "대기열 화면")
                elif "nid.naver.com" in fr.url:
                    self.mark(name, "로그인 화면")
                elif "/items/" in fr.url and ("입구 화면" in first or "대기열 화면" in first):
                    self.mark(name, "대기 뒤 예약 화면")

        def on_err(e):
            if self.on:
                self.add(name, f"화면 오류: {trace_mask(str(e)[:300])}")
        # 듣는 것을 줄여 둔다 (12/11 가원 님: 기록 때문에 조금이라도 느려지면 안 됨): 요청 끝·콘솔 줄은 안 받음
        hs = [("requestfailed", on_fail), ("framenavigated", on_nav), ("pageerror", on_err)]
        if TRACE_NET:
            hs += [("request", on_req), ("response", on_resp)]
        for ev, fn in hs:
            page.on(ev, fn)
        self.pages.append((name, page, hs))
        self.add(name, f"기록 시작 · 지금 주소 {trace_url(page.url)}")

    async def _body(self, name, resp, cap):
        try:
            txt = await asyncio.wait_for(resp.text(), 3)
        except Exception:
            return
        txt = trace_mask(re.sub(r"\s+", " ", txt))
        self.add(name, f"   내용({len(txt)}자): {txt[:cap]}")

    def summary(self):
        out = []
        for name, st in self.st.items():
            first = st.get("first", {})
            seq = sorted(first.items(), key=lambda kv: kv[1])
            out.append(f"{name}: 처음 본 때 — " + (", ".join(f"{k} {self.rel(t):+.2f}초" for k, t in seq) or "없음"))
            for label, key in (("페이지(문서)", "doc"), ("대기 화면", "wait")):
                xs = st.get(key) or []
                for a, b, tag in ((-90, 0, "오픈 전"), (0, 10, "오픈~10초"), (10, TRACE_MAX, "10초 뒤")):
                    v = sorted(d for t, d in xs if a <= self.rel(t) < b)
                    if v:
                        out.append(f"{name}: {label} 응답 {tag} {len(v)}번 · 중간 {v[len(v) // 2] * 1000:.0f}ms · "
                                   f"가장 느림 {v[-1] * 1000:.0f}ms")
            out.append(f"{name}: 실패한 요청 {st.get('fail', 0)}번 · 1초 넘게 걸린 응답 {st.get('slow', 0)}번")
        return out

    def stop(self, why=""):
        if not self.on:
            return
        self.add("기록", f"기록 끝 ({why})" if why else "기록 끝")
        for ln in self.summary():
            self.add("요약", ln)
        self._write()
        self._close_chunk()
        self.on = False
        for _, page, hs in self.pages:
            for ev, fn in hs:
                try:
                    page.remove_listener(ev, fn)
                except Exception:
                    pass
        self.flusher.cancel()
        self.req.clear()
        self.w.log(f"📼 오픈 실전 기록을 저장했어요 → 화면기록/{self.name}1~{self.part - 1}.txt (실행기가 올려요)")

    def _write(self):
        if not self.buf:
            return
        lines, self.buf = self.buf, []
        data = "\n".join(lines) + "\n"
        try:
            if self.size and (self.size + len(data.encode("utf-8")) > TRACE_FILE_MAX
                              or time.time() - self.chunk_at >= TRACE_CHUNK_SEC):
                self._close_chunk()
            with open(self.path(), "a", encoding="utf-8") as f:
                f.write(data)
            self.size += len(data.encode("utf-8"))
        except OSError:
            pass

    async def _loop(self):
        try:
            while self.on:
                await asyncio.sleep(2)
                if time.time() + self.w.offset > self.until:
                    self.stop("오픈 뒤 최대 기록 시간")
                    return
                await asyncio.get_running_loop().run_in_executor(None, self._write)     # 파일 쓰기는 따로 (작업 고리를 안 막게)
        except asyncio.CancelledError:
            pass



# ---------------- 브라우저 작업 스레드 ----------------
class Worker(threading.Thread):
    def __init__(self, ui):
        super().__init__(daemon=True)
        self.ui = ui
        self.loop = asyncio.new_event_loop()
        self.pages = []  # (이름, page)
        self.pw, self.pw_lock = None, None
        self.offset = 0.0
        self.offset_err = 0.05  # 서버시간 차이의 오차(초)
        self.off_hist = []      # 잰 값들 (best_offset)
        self.running = threading.Event()
        self.plain_at = 0.0
        self.plain = []   # 로그인용으로 연 평범한 창 (이름, 프로세스)
        self.queued = {}  # 창 이름 → 대기 순서 (대기열에 있는 창만)
        self.gate_at = {}  # 창 이름 → 대기순번 [예약하기]를 마지막으로 누른 시각
        self.entered_at = {}  # 창 이름 → 대기열을 지나 들어온 시각 (입장권 20분, 12/14 20:22)
        self.ticket_end = {}  # 창 이름 → 입장권이 끝나는 시각 (화면 위 'N분 N초 내에 예약을 완료' 로 계산)
        # 예약 페이지 닫힘·열림 알림 (12/14 사용자 요청): 여러 창이 함께 봐도 닫힐 때 한 번, 열릴 때 한 번만 보낸다
        self.page_closed_at = None   # 닫힘 알림을 보낸 때 (보낸 뒤 열리면 열림 알림)
        self.page_open_at = 0.0      # 마지막 열림 알림 때 (이보다 먼저 막힌 창은 닫힘 알림을 다시 안 보냄)
        self.page_ok_at = None       # 예약 화면이 열려 있는 걸 마지막으로 본 때 (닫힌 시각이 정확한지)
        self.page_seen = False       # 이번 실행에서 열린 예약 화면을 봤는지
        self.page_ok_from = 0.0      # 열린 화면을 계속 본 구간의 시작
        self.ticket_read = {}  # 창 이름 → 다음에 남은 시간을 읽을 시각
        self.ticket_renew = {}  # 창 이름 → 입장권이 끝나 새로 연 시각 (연달아 열지 않게)
        self.gate_open_ts = None  # 오픈 시각(서버). 예약 대기 중에만 있음: 초록이 미리 켜지면 이때 맞춰 누른다 (46차)
        self.gate_holds = {}   # 창 이름 → (정시 뒤 몇 초, 누르기 작업)
        self.gate_probe = None # 오픈 전에 미리 눌러 본 창 이름 (한 번만)
        self.gate_busy_n = {}  # 창 이름 → 답이 없어 다시 누른 횟수 (47차)
        self.entrance_n, self.entrance_off, self.entrance_win = {}, False, None     # 순번 화면으로 바로 가기: 창마다 해 본 횟수, 그만두기, 정시에 할 창
        self.gate_green = None # 오픈 전에 초록을 처음 본 입구 화면이 열린 때 (이 뒤에 연 화면도 초록일 것)
        self.gate_tries = {}   # 창 이름 → [예약하기]를 누른 횟수 (홀수 번째 다시 누르기는 진짜 클릭으로)
        self.pre_load = {}     # 창 이름 → (보낸 때, 오픈 전 새로고침 작업, 보낸 서버 시각 글자): 응답이 아직 안 왔으면 버리지 않는다
        self.pre_took = []     # 오픈 전 새로고침 응답에 걸린 초 (붐빈 정도 → 오픈런 첫 창을 그만큼 일찍)
        self.trace = None      # 오픈 실전 기록 (OpenTrace)
        self.hot = False       # 오픈 직전~오픈런 동안 True: 스크린샷처럼 화면을 무겁게 하는 일은 안 한다
        self.submit_lock = asyncio.Lock()
        self.submitted = None  # 마지막 버튼을 누른 창 이름 (한 번만 예약)
        self.caught = None     # 취소표 잡기: 빈자리를 잡은 창 이름
        self.booked_by = None  # 예약을 마친 창 이름 (다른 창이 마지막 버튼을 또 누르지 않게)
        self.crash_submitted = None   # 예약 버튼을 누른 뒤 탭이 꺼진 (창, 시간) — 완료 알림에 덧붙임
        self.chasing = {}      # 오픈런: 창마다 지금 진행 중인 '날짜 시간' → 창 이름 (다른 창은 다른 시간을 노린다)
        self.t_found_by = {}   # 창 이름 → 빈자리를 찾은 때의 단계별 시간 재료 (창 여러 개가 동시에 찾아도 안 섞이게)
        self.screen_seen_by = {}    # 창 이름 → 마지막 확인에서 화면에 보인 날짜별 열린 시간 (기록용)
        self.open_heir = None  # 오픈런이 끝나면 취소표 잡기를 이어갈 창 이름
        self.heir_on = None    # 오픈런 뒤 지금 취소표 잡기를 이어 보는 창 (19차)
        self.heir_out = set()  # 굳어서 취소표 잡기를 다른 창에 넘긴 창 (풀려도 다시 하지 않음, 21차)
        self.open_ts = 0.0     # 오픈 시각 (서버 시각 epoch초)
        self.open_told = False  # 오픈런 '열렸어요' 알림을 보냈는지
        self.open_end = None    # 오픈런·취소표가 어떻게 끝났는지 ('booked'/'ready'/'pressed', 멈추기면 None)
        self.home = {}         # 창 이름 → 처음 연 예약 주소 (막힌 화면에서 다시 열 때)
        self.apollo_times = None        # 화면 안 일정 다시 부르기로 시간 목록도 바뀌는지 (모름 None)
        self.soft_slow_only = False     # 가벼운 새로고침 빠른 길이 안 먹는 화면이면 True (예전 길만)
        self.soft_fast_fail = 0

    def log(self, msg):
        now = datetime.datetime.now()
        self.ui.q.put(("log", f"[{now:%H:%M:%S}] {msg}"))
        if self.trace is not None and self.trace.on:
            self.trace.add("풍뎅이", msg)
        # 파일 쓰기는 따로 (15차: 예전엔 한 줄마다 여기서 파일을 열고 닫아, 그동안 창 3개가 모두 멈췄다)
        LOGW.put(LOG_FILE, f"[{now:%Y-%m-%d %H:%M:%S.%f}"[:-3] + f"] {msg}\n")

    def run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    async def snapshot(self, name, page, why, quick=False):
        """예상 밖 화면을 스크린샷(jpg, 화질 50)과 HTML로 '화면기록' 폴더에 남긴다. 실패해도 흐름은 멈추지 않는다.
        같은 이유는 1분에 한 번, 하루 40장(이유 하나당 8장)까지만.
        quick=True: 예매 흐름 한가운데(마감 안내 등)라 기다리지 않는다 → 화면 HTML 요청만 지금 보내 두고(화면 안에서는 보낸
        순서대로 처리되므로 바로 뒤의 [확인]·클릭보다 먼저 읽혀 '그 순간 모습'이 남는다) 받기·파일 쓰기·스크린샷은 따로 한다.
        (2026-12-04 기록: 마감 안내 화면 저장에 0.4~1.8초가 걸려 다시 누르기·감시 복귀가 그만큼 늦었다. 그 뒤로도 HTML을 다
        받고 파일까지 쓴 뒤에야 다음으로 갔고, 그동안 다른 창은 마지막 버튼을 못 눌렀다 → 15차: 요청만 보내고 바로 다음으로)"""
        try:
            if page is None or page.is_closed():
                return
            if self.hot:
                quick = "html"      # 오픈 직전~오픈런: 스크린샷은 화면을 잠깐 무겁게 해서 안 찍고 HTML만 (12/11)
            now = time.time()
            gaps = self.__dict__.setdefault("_snap_at", {})
            if now - gaps.get(why, 0) < SNAP_GAP_SEC:
                return
            today = datetime.date.today().isoformat()
            cnt = self.__dict__.setdefault("_snap_cnt", {})
            # 하루 전체 SNAP_DAY_MAX장, 이유 하나당 SNAP_PER_WHY장 (자주 나는 '막힘'이 '마감' 자리를 다 쓰지 않게)
            if cnt.get(today, 0) >= SNAP_DAY_MAX or cnt.get((today, why), 0) >= SNAP_PER_WHY:
                return
            gaps[why] = now
            cnt[today] = cnt.get(today, 0) + 1
            cnt[(today, why)] = cnt.get((today, why), 0) + 1
            snap_dir = BASE / "화면기록"
            tag = re.sub(r"[^0-9A-Za-z가-힣]", "", why)[:20]
            stem = snap_dir / f"네이버_{datetime.datetime.now():%Y%m%d_%H%M%S}_{name}_{tag}"
            url, loop = page.url, asyncio.get_running_loop()
            cap = asyncio.ensure_future(page.evaluate(SNAP_JS, SNAP_HTML_MAX))
            await asyncio.sleep(0)      # ↑ HTML 요청이 지금 나가게 한 번 양보 (이 뒤에 보내는 클릭보다 먼저 처리됨)

            def write(text):
                try:
                    snap_dir.mkdir(parents=True, exist_ok=True)
                    Path(str(stem) + ".html").write_text(text, encoding="utf-8")
                    return True
                except OSError:
                    return False

            def prune():
                try:
                    files = sorted(snap_dir.glob("*"), key=lambda p: p.stat().st_mtime)
                except OSError:
                    return
                for old in files[:-SNAP_KEEP]:
                    try:
                        old.unlink()
                    except OSError:
                        pass

            async def save():
                ok = False
                try:
                    html = await asyncio.wait_for(cap, 2 if quick else 5)
                    head = f"<!-- 이유: {why} | 주소: {url} | {datetime.datetime.now():%Y-%m-%d %H:%M:%S} -->\n"
                    ok = await loop.run_in_executor(None, write, head + (html or ""))
                except Exception:
                    pass
                if quick != "html":
                    try:
                        await page.screenshot(path=str(stem) + ".jpg", type="jpeg", quality=50, timeout=5000)
                        ok = True
                    except Exception:
                        pass
                self.log(f"{name}: 📸 화면 저장 ({why}) → 화면기록/{stem.name}" if ok else f"{name}: 📸 화면 저장 못 함 ({why})")
                loop.run_in_executor(None, prune)     # 오래된 파일 정리도 따로
            if quick:
                task = asyncio.ensure_future(save())
                bg = self.__dict__.setdefault("_snap_tasks", set())
                bg.add(task)
                task.add_done_callback(bg.discard)
            else:
                await save()
        except Exception:
            pass

    def submit(self, coro):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def done(f):
            e = f.exception()
            if e:
                self.log(f"오류: {e.__class__.__name__}: {str(e)[:150]}")
                self.ui.q.put(("idle", None))
        fut.add_done_callback(done)

    def catch_browser(self):
        """취소표 잡기에 쓸 브라우저 이름 (열린 예약창 → 깔린 것, 크롬 → 엣지 → 웨일 순)."""
        opened, inst = self.open_names(), self.installed()
        return next((n for n in self.CATCH_ORDER if n in opened), None) or \
            next((n for n in self.CATCH_ORDER if n in inst), None)

    def open_plain(self, only=None):
        """자동화를 붙이지 않은 평범한 창을 같은 프로필로 연다. 로그인은 사람이 직접.
        only=['크롬'] 처럼 주면 그 브라우저만 연다."""
        import subprocess
        PROFILES.mkdir(parents=True, exist_ok=True)
        self.plain_at = time.time()
        self.plain = []
        names = []
        for name, _, exes in BROWSERS:
            exe = next((p for p in exes if os.path.exists(p)), None)
            if exe and name not in self.open_names() and (only is None or name in only):
                self.plain.append((name, subprocess.Popen([exe, f"--user-data-dir={PROFILES / name}", "--no-first-run",
                                                           "--no-default-browser-check",
                                                           LOGIN_URL])))
                names.append(name)
        if names and only:
            self.log(f"취소표용 로그인 창을 열었어요 ({', '.join(names)}). [로그인 상태 유지]를 켜고 로그인한 뒤 "
                     "그 창을 닫고 [취소표 잡기 시작]을 누르세요.")
        elif names:
            self.log(f"로그인용 창을 열었어요 ({', '.join(names)}). [로그인 상태 유지]를 켜고 로그인한 뒤 창을 모두 닫고 [1. 브라우저 3개 열기]를 누르세요. "
                     "한 창에서만 로그인해도 돼요 (나머지 창은 [1. 브라우저 3개 열기] 때 자동으로 로그인을 복사해요).")

    def plain_open(self):
        """아직 열려 있는 로그인용 창 이름들."""
        # 웨일은 처음 프로세스가 바로 끝나므로, 브라우저가 켜져 있는 동안만 있는 lockfile 로도 확인.
        # 그 파일이 생기기 전일 수 있으니 처음 5초는 열려 있는 것으로 본다.
        if time.time() - self.plain_at < PLAIN_GRACE:
            return [n for n, _ in self.plain]
        self.plain = [(n, p) for n, p in self.plain if p.poll() is None or (PROFILES / n / "lockfile").exists()]
        return [n for n, _ in self.plain]

    @staticmethod
    async def logged_in(page):
        """네이버 로그인 쿠키가 있으면 True (못 읽으면 None).
        3초 안에 못 읽으면 None: 오픈 1분 전 확인(warn_login)에서 브라우저가 답을 안 하면 예약 대기 전체가 멈출 수 있었다 (14차)."""
        try:
            return any(c["name"] == "NID_AUT" and c["value"]
                       for c in await asyncio.wait_for(page.context.cookies("https://naver.com"), 3))
        except Exception:
            return None

    async def ensure_login(self, name, page, url):
        """로그인이 안 돼 있으면 그 창에 네이버 로그인 화면을 띄우고, 로그인할 때까지 기다린다.
        로그인되면 예약 화면을 다시 열고 True. 멈추거나 창이 닫히면 False."""
        if await self.logged_in(page) is not False:
            return True
        from urllib.parse import quote
        self.log(f"{name}: 로그인이 안 돼 있어요 → 이 창에 로그인 화면을 띄웠어요. 로그인하면 바로 취소표 잡기를 시작해요.")
        self.ui.q.put(("need_login", name))
        try:
            await page.goto("https://nid.naver.com/nidlogin.login?url=" + quote(url, safe=""),
                            wait_until="domcontentloaded", timeout=15000)
            await page.bring_to_front()
        except Exception:
            pass
        while self.running.is_set() and not page.is_closed():
            if await self.logged_in(page):
                self.log(f"{name}: 로그인 확인했어요.")
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                except Exception:
                    pass
                return True
            await asyncio.sleep(1)
        return False

    async def check_login(self, name, page):
        """로그인돼 있는지만 확인해서 알려 준다. (아이디·비밀번호를 자동으로 넣지 않는다)"""
        try:
            ok = any(c["name"] == "NID_AUT" and c["value"] for c in await page.context.cookies("https://naver.com"))
        except Exception:
            return
        if ok:
            self.log(f"{name}: 로그인돼 있어요.")
        else:
            # (17차: 예전 안내 '창을 닫고 [로그인용 창 열기]'는 14차부터 맞지 않음 — 다른 창 로그인 복사·로그인 화면을 알아서 띄움)
            self.log(f"{name}: 아직 로그인 전이에요 → 로그인된 다른 창이 있으면 복사하고, 없으면 로그인 화면을 띄워 알려 드려요.")

    async def open_named(self, name, url):
        """예약용(자동화) 브라우저 하나를 연다."""
        i = next(k for k, b in enumerate(BROWSERS) if b[0] == name)
        _, channel, exes = BROWSERS[i]
        exe = next((p for p in exes if os.path.exists(p)), None)
        PROFILES.mkdir(parents=True, exist_ok=True)
        w = ctypes.windll.user32.GetSystemMetrics(0) // 3
        win = [f"--window-position={i * w},0", f"--window-size={w},{ctypes.windll.user32.GetSystemMetrics(1) - 40}"]
        try:
            if self.pw_lock is None:
                self.pw_lock = asyncio.Lock()
            async with self.pw_lock:
                if self.pw is None:
                    self.pw = await async_playwright().start()
            if channel:
                ctx = await self.pw.chromium.launch_persistent_context(
                    str(PROFILES / name), headless=False, locale="ko-KR", no_viewport=True,
                    chromium_sandbox=True,   # '--no-sandbox' 경고 제거
                    args=win, channel=channel)
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto(url, wait_until="commit")
            else:
                page = await self.open_by_port(exe, PROFILES / name, win, url)
            self.pages = [(n, p) for n, p in self.pages if n != name and not p.is_closed()] + [(name, page)]
            self.home[name] = url
            self.log(f"{name} 예약창을 열었어요.")
            await self.check_login(name, page)
        except Exception as e:
            self.log(f"{name}: 예약창 열기 실패 ({e.__class__.__name__}: {str(e)[:100]})")
        self.ui.q.put(("opened", name))

    @staticmethod
    def installed():
        """이 PC에 깔린 브라우저 이름들."""
        return [n for n, _, exes in BROWSERS if any(os.path.exists(p) for p in exes)]

    def open_names(self):
        """지금 열려 있는 예약창 이름들."""
        return [n for n, p in self.pages if not p.is_closed()]

    async def open_by_port(self, exe, profile, win, url, port=9333):
        """웨일은 Playwright가 직접 띄우면 바로 꺼져서, 직접 실행한 뒤 디버깅 포트로 연결한다."""
        import subprocess
        import urllib.request
        subprocess.Popen([exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                          "--no-first-run", "--no-default-browser-check",
                          "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                          "--disable-backgrounding-occluded-windows", *win, url])  # 가려져 있어도 대기열이 진행되게
        for _ in range(40):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
                break
            except Exception:
                await asyncio.sleep(0.5)
        browser = await self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        for _ in range(20):
            pages = [p for c in browser.contexts for p in c.pages if p.url.startswith("http")]
            if pages:
                return pages[0]
            await asyncio.sleep(0.5)
        page = await browser.contexts[0].new_page()
        await page.goto(url, wait_until="commit")
        return page

    async def reload_all(self, label, only=None):
        """오픈 전 새로고침(정해 둔 시각마다 모든 창). 응답을 기다리지 않는다 (2026-12-11):
        예전엔 모든 창의 응답이 올 때까지 기다려서, 사이트가 붐벼 응답이 2초 걸리면 다음 시각과 오픈런이 통째로 밀렸다
        (모의 실험: 서버가 요청이 닿은 때 열림을 정하면 입구 누르기 중간값 3.3초 → 1.8초).
        아직 응답이 안 온 창은 이번엔 건너뛴다 → 그 요청을 버리지 않는다 (서버가 정시 뒤에 처리하면 바로 열린 화면을 받는다)."""
        fired = datetime.datetime.fromtimestamp(time.time() + self.offset)
        sent = f"{fired:%H:%M:%S.%f}"[:-3]
        res, jobs = [], []

        async def one(name, page, t0):
            try:
                await page.reload(wait_until="commit", timeout=10000)
                took = time.time() - t0
                self.pre_took.append(took)
                return f"{name} {took * 1000:.0f}ms"
            except Exception as e:
                return f"{name} 실패({e.__class__.__name__}, {time.time() - t0:.1f}초)"
        for name, page in self.pages:
            if page.is_closed() or (only and name != only):
                continue
            if name in self.queued or name in self.gate_at:     # 새로고침하면 순서를 잃을 수 있다
                res.append(f"{name} 대기열이라 건너뜀")
                continue
            if name in self.gate_holds and not self.gate_holds[name][1].done():
                res.append(f"{name} 초록 단추를 준비해 둬서 건너뜀")
                continue
            if "nid.naver.com" in page.url:     # 로그인 화면: 사람이 입력 중일 수 있어 새로고침하지 않는다 (14차)
                res.append(f"{name} 로그인 화면이라 건너뜀")
                continue
            prev = self.pre_load.get(name)
            if prev and not prev[1].done():
                res.append(f"{name} 앞 새로고침({prev[2]})이 아직 오는 중이라 건너뜀(버리지 않음)")
                continue
            t0 = time.time()
            task = asyncio.ensure_future(one(name, page, t0))
            self.pre_load[name] = (t0, task, sent)
            jobs.append(task)
            if self.trace:
                self.trace.note(name, f"오픈 전 새로고침 {label} 보냄")

        async def report():
            got = await asyncio.gather(*jobs, return_exceptions=True)
            self.log(f"새로고침 {label} (서버 {sent}) → " + ", ".join(res + [str(g) for g in got]))
        asyncio.ensure_future(report())

    # ---------- 대기열 ----------
    async def queue_state(self, page):
        """(True, 순서) = 대기열, (False, None) = 아님, (None, None) = 아직 모름(불러오는 중 등)."""
        js = "() => document.body ? document.body.innerText : ''"
        seen = False
        if waiting_kind(page.url) == "queue":       # 순번을 받고 기다리는 화면 (글자가 아직 안 그려졌어도 대기열)
            try:
                hit, no = parse_queue(await asyncio.wait_for(page.evaluate(js), 0.5))
            except Exception:
                no = None
            return True, no
        for f in page.frames:
            try:
                text = await asyncio.wait_for(f.evaluate(js), 0.5)
            except Exception:
                continue
            hit, no = parse_queue(text)
            if hit:
                return True, no
            if f == page.main_frame and text.strip():
                seen = True
        return (False, None) if seen else (None, None)

    async def press_gate(self, name, page, wait=0.0):
        """대기열 입구('예약하기를 눌러 대기순번을 발급받으세요')면 [예약하기]를 누른다. 눌렀으면 True.
        wait초 동안은 화면 안에서 10ms마다 보다가 단추가 초록이 되는 순간 바로 누른다 (새로고침 없이 바뀌는 경우)."""
        self.track_net(page)
        await self.gate_bounced(name, page)
        h = self.gate_holds.get(name)
        if h and not h[1].done():
            page._gate_res = "held"
            return False        # 정시에 누르려고 준비 중 → 그 작업이 누른다
        last = self.gate_at.get(name, 0)
        if (last and self.gate_open_ts and last + self.offset < self.gate_open_ts and time.time() - last >= GATE_EARLY_RESET
                and waiting_kind(page.url) == "gate"):
            self.gate_forget(name)
            self.log(f"{name}: 오픈 전에 미리 눌렀는데 아무 일도 없어요 → 안 누른 것으로 보고 정시에 다시 눌러요.")
            last = 0
        # 누른 뒤에 보낸 요청 중 아직 응답이 없는 것 (오래된 것·누르기 전 것은 빼고)
        # 12/14 실제 오픈: 예전엔 누른 뒤의 '모든' 요청(화면이 그리는 다른 요청 포함)을 순번 요청으로 봐서, 누름이 안 먹었는데도
        # 15초 동안 다시 안 눌렀다. 이제 누른 직후 0.5초 안에 보낸 요청만 본다 (그게 순번 발급 요청).
        # 47차: 그래도 답이 영영 안 오는 요청이 하나 끼면 15초를 멈춰 있었다. 이제 통계·기록용 요청은 빼고, 오래 기다리지 않는다:
        # 먼저 누른 창 하나는 요청을 끊지 않고 기다리고, 나머지 창이 번갈아 다시 누른다 (gate_busy_max).
        # (다시 눌러도 순번을 잃지 않을 것으로 봄, 짐작: 12/14에 100초 늦게 누른 엣지도 다른 창과 같은 순서로 보였다)
        sent, flying, ended = self.press_sent(page, last) if name in self.gate_at else (False, False, 0.0)
        busy = flying and time.time() - last < self.gate_busy_max(name)
        err = ""
        if name in self.gate_at and time.time() - last < 15 and waiting_kind(page.url) == "gate" and not busy:
            # 눌렀는데 입구 화면 그대로 + 요청은 다 응답받음 + '일시적인 오류' 안내(알림창·화면) → 순번을 못 받은 것: 바로 다시 누른다
            at, msg = getattr(page, "_dlg_msg", (0.0, ""))
            if time.time() - last >= GATE_ERR_GAP and getattr(page, "_gate_err_at", 0) < last:
                err = msg if at >= last and ERR_RE.search(msg or "") else ""
                if not err:
                    try:
                        err = await page.evaluate(ERR_JS, [ERR_RE.pattern, False, False])
                    except Exception:
                        err = ""
            if not err and time.time() - last >= 0.3 and await self.captcha_seen(name, page):
                return True         # 보안문자: 다시 누르지 않고 사람이 풀 때까지 기다린다
            if err:
                page._gate_err_at = time.time()
                self.log(f"{name}: [예약하기]를 눌렀는데 '{err[:40]}' 안내가 떴어요 → 닫고 바로 다시 눌러요.")
                if self.trace:
                    self.trace.note(name, f"순번 발급 오류 안내: {err[:60]}")
                last = 0            # 아래 기다림을 건너뛴다
        gap = GATE_RETRY_SEC if sent or self.gate_tries.get(name, 0) > 1 else GATE_RETRY_NONE
        if time.time() - last < gap:        # 방금 눌렀으면 화면이 바뀔 틈을 준다 (두 번 눌러 순번을 다시 받지 않게)
            return name in self.gate_at
        if last and not flying and time.time() - ended < GATE_NAV_GAP:
            return True     # 누른 뒤 보낸 요청의 답이 방금 옴 → 순번 화면으로 넘어가는 중일 수 있다
        if last and busy:
            return True     # 누른 뒤 보낸 요청이 아직 응답이 없음(붐벼서 느림) → 다시 누르면 순번을 또 받을 수 있어 기다린다
        if last and flying and waiting_kind(page.url) == "gate":
            self.gate_busy_n[name] = self.gate_busy_n.get(name, 0) + 1
            self.log(f"{name}: 누른 지 {time.time() - last:.1f}초인데 답이 없어요 → 더 기다리지 않고 다시 눌러요.")
        # 입구 화면: waiting.booking.naver.com/bizes/…/waiting 의 [예약하기](button.btn_booking.active).
        # 이 화면에도 '동시 접속자가 많아 차례대로 입장합니다'가 있으니 대기열 글자로 거르면 안 된다 (예전 버그).
        kind = waiting_kind(page.url)
        if kind == "queue":
            return False
        tries = self.gate_tries.get(name, 0)
        holding = self.gate_waits(name)     # 오픈 전이라 지금 누르지 않고 정시에 맞춰 눌러야 하면 True
        # 어떤 방식으로 누를지: 처음은 화면 안 클릭. 눌렀는데 아무 일도 없었으면(사이트가 화면 안 클릭을 안 받을 때 대비) 방식을 바꾼다.
        # 순번 발급 '오류' 안내 뒤엔 직전과 같은 방식 (직전 누르기가 요청을 보냈다는 뜻). 12/13 훈련: 예전엔 횟수로만 번갈아
        # 오류 뒤 첫 다시 누르기가 진짜 클릭(창 상태 묻기+마우스, 약 0.1초 더)이 됐다. 같은 방식으로 오류가 3번 이어지면
        # (화면 안 클릭을 오류로 막는 사이트일 수도 있어) 그때는 방식을 바꾼다.
        last_real, same = getattr(page, "_gate_real", False), getattr(page, "_gate_same", 0)
        info, clicked_by = None, None
        if tries == 0 or holding:
            # 12/14 실제 오픈: 진짜 네이버 입구가 화면 안 누름(e.click())을 무시해 세 창 모두 순번을 못 받았다 → 처음부터 진짜 마우스 클릭
            real, same = True, 0
        elif err and same < 2:
            real, same = last_real, same + 1
        elif last_real and same < 1:
            real, same = True, same + 1     # 47차: 진짜 클릭이 안 먹었으면 한 번 더 진짜 클릭 (진짜 네이버가 화면 안 누름을 무시할 수 있어서)
        else:
            real, same = not last_real, 0
        try:
            if not real:
                # 화면 안에서 찾고·보고·누르기를 한 번에 (예전: 글자 읽기·단추 찾기·class 읽기·켜짐 확인·누르기로 5번 오감)
                res = await asyncio.wait_for(page.evaluate(GATE_JS, [kind == "gate", GATE_RE.pattern, int(wait * 1000),
                                                                     False, ERR_RE.pattern]), wait + 1.0)
            else:
                # 앞에서 화면 안 클릭을 했는데도 그대로였음 → 이번엔 진짜 마우스 클릭으로 (사이트가 화면 안 클릭을 안 받을 때 대비)
                res = await asyncio.wait_for(page.evaluate(GATE_JS, [kind == "gate", GATE_RE.pattern, int(wait * 1000),
                                                                     True, ERR_RE.pattern]), wait + 1.0)
                if isinstance(res, str) and res.startswith("ready|"):
                    try:
                        _, gx_, gy_, t_ok, t_org, t_seen = res.split("|")
                        info = (float(gx_), float(gy_), int(t_ok) / 1000, int(t_org) / 1000, int(t_seen) / 1000)
                    except Exception:
                        info = None
                    res = "ready"
                if res == "ready" and info and self.gate_open_ts and time.time() + self.offset < self.gate_open_ts:
                    self.gate_green = min(self.gate_green or info[3], info[3])
                if res == "ready" and info and (holding or self.gate_waits(name)):     # (기다리는 사이 정시가 가까워졌을 수 있어 다시 봄)
                    if self.gate_hold(name, page, info):
                        res = "held"
                elif res == "ready" and info:
                    if self.gate_open_ts and time.time() + self.offset < self.gate_open_ts and self.gate_probe is None:
                        self.gate_probe = name      # 누르기 전에 적는다 (47차: 두 창이 거의 같이 초록이 되면 둘 다 미리 눌렀다)
                    try:
                        # 단추 가운데를 바로 진짜 마우스로 누른다 (Playwright 단추 찾기·확인 단계 없이: 약 0.05초 → 0.01초).
                        # 창이 가려지거나 최소화돼도 된다 (화면 그리기 주기를 기다리지 않음)
                        await page.mouse.click(info[0], info[1])
                        clicked_by = "마우스"
                        res = "clicked"
                    except Exception:
                        clicked_by = None
                if res == "ready":
                    clicked_by = "단추"
                    try:
                        # 진짜 마우스 클릭 (창이 최소화돼도 화면 안 누름으로 바꾸지 않는다: 진짜 네이버 입구가 무시함, 12/14)
                        # force: 단추가 초록·보임은 위(GATE_JS)에서 이미 확인 → Playwright의 '움직임 멈춤' 확인(화면 그리기 주기를 씀)을
                        # 건너뛴다. 창이 가려지거나 최소화되면 그 주기가 멈춰 일반 클릭은 시간초과로 못 누른다 (12/14 19:26 예약 화면에서 확인).
                        try:
                            await page.locator("[data-nbk-gate]").first.click(timeout=1000, no_wait_after=True, force=True)
                        except Exception:
                            await page.locator("[data-nbk-gate]").first.click(timeout=1500, no_wait_after=True)
                    except Exception:
                        # 진짜 클릭이 안 됨(안내 층에 가림 등) → 다음엔 다시 화면 안 클릭으로 (예전엔 계속 진짜 클릭만 하다 막혔다)
                        self.gate_tries[name] = tries + 1
                        page._gate_real, page._gate_same = True, 9
                        raise
                    res = "clicked"
        except Exception as e:
            page._gate_res = "err"
            if kind == "gate" and e.__class__.__name__ != "TimeoutError" and "context was destroyed" not in str(e):
                if time.time() - getattr(page, "_gate_err_log", 0) > 3:     # 같은 실패가 이어지면 기록을 3초에 한 번만
                    page._gate_err_log = time.time()
                    self.log(f"{name}: 대기순번 [예약하기]를 못 눌렀어요 ({e.__class__.__name__}) → 다시 해 볼게요.")
                await asyncio.sleep(0.03)       # 바로 다시 실패하는 오류면 쉼 없이 되풀이하지 않게
            return False
        page._gate_res = res
        if self.trace and self.trace.on and kind == "gate" and res != getattr(page, "_gate_res_logged", None):
            page._gate_res_logged = res
            self.trace.note(name, f"입구 단추: {GATE_RES_KO.get(res, res)}")
            if res == "clicked":
                self.trace.mark(name, "입구 누름")
            elif res == "grey" and self.trace.rel(time.time()) > -5:
                self.trace.mark(name, "입구 회색")
        if res != "clicked":
            return False                # 입구가 아님 / 아직 회색(안 열림) → 원래대로 새로고침
        if self.gate_open_ts and time.time() + self.offset < self.gate_open_ts and self.gate_probe is None:
            self.gate_probe = name      # 오픈 전에 미리 눌러 본 창 (되돌아오면 나머지는 정시에)
        self.gate_pressed(name, page, tries, real, same, info, clicked_by)
        return True

    def gate_pressed(self, name, page, tries, real, same, info, clicked_by):
        """입구 [예약하기]를 누른 뒤의 기록 (press_gate와 정시 누르기가 함께 씀)."""
        first = name not in self.gate_at
        self.gate_at[name] = time.time()
        self.gate_tries[name] = tries + 1
        page._gate_real, page._gate_same = real, same
        page._gate_doc = info[3] if info else None      # 누른 화면이 열린 때 (되돌아온 새 화면인지 가리려고)
        # 12/14 20:52 가원 님: 입구 [예약하기]를 누를 때마다 걸린 시간을 남긴다 (다음에 피드백용). '🎫 입구 기록' 줄로 찾으면 됨
        tm = ""
        if real and info:
            t_click = time.time()
            tm = (f" · 입구 화면 연 뒤 {t_click - info[3]:.2f}초에 누름 (단추 보임 {info[4] - info[3]:.2f}초 → 초록 확인 "
                  f"{info[2] - info[3]:.2f}초 → 누름 +{(t_click - info[2]) * 1000:.0f}ms, {clicked_by})")
        page._gate_press_t = time.time()
        if self.gate_open_ts and getattr(page, "_gate_req_n", 0) < 3:
            page._gate_req_n = getattr(page, "_gate_req_n", 0) + 1
            asyncio.ensure_future(self.gate_requests(name, page, page._gate_press_t))
        if first:
            self.log(f"{name}: 🎫 대기순번 발급 화면 → [예약하기] 눌렀어요" + (" (진짜 클릭)" if real else " (화면 안 클릭)")
                     + ". 이 창은 새로고침하지 않고 차례를 기다려요." + (f" 🎫 입구 기록{tm}" if tm else ""))
        else:
            self.log(f"{name}: 🎫 아직 입구 화면이라 [예약하기]를 다시 눌렀어요" + (" (진짜 클릭)" if real else "") + "."
                     + (f" 🎫 입구 기록{tm}" if tm else ""))

        async def login_check():        # 기다리지 않고 따로 본다 (예전엔 누르고 0.5초를 그냥 쉬었다)
            await asyncio.sleep(0.6)
            if not page.is_closed() and "nid.naver.com" in page.url:
                self.log(f"{name}: [예약하기]를 눌렀더니 로그인 화면이 떠요. 로그인이 풀렸어요 → 다른 창의 로그인을 복사해 볼게요 "
                         f"(안 되면 이 창에서 직접 로그인하세요).")
        asyncio.ensure_future(login_check())

    def gate_slot(self, k):
        """정시에 누를 k번째 창이 정시 뒤 몇 초에 누를지. 서버시간 오차가 크면 창 사이를 더 벌린다.
        첫 창도 0.03초는 늦춘다: 시계가 0.01초만 빠르거나 서버가 0.01초만 늦게 열어도 '아직'으로 되돌아와 0.5~1초를 잃는다 (46차)."""
        e = min(0.4, max(0.0, self.offset_err))
        return (GATE_HOLD_OFFS[0], max(GATE_HOLD_OFFS[1], min(0.3, 0.6 * e)), max(GATE_HOLD_OFFS[2], min(0.6, 1.5 * e)))[min(k, 2)]

    def gate_waits(self, name):
        """지금 초록이어도 누르지 말고 정시에 맞춰 눌러야 하면 True (46차)."""
        ts = self.gate_open_ts
        if not ts:
            return False
        left = ts - (time.time() + self.offset)
        if left <= 0:
            return False
        if any(waiting_kind(p.url) == "queue" for _, p in self.pages if not p.is_closed()):
            return False        # 미리 누른 창이 벌써 순번을 받음 → 나머지도 바로
        return not (left >= GATE_PROBE_MIN and self.gate_probe is None)     # 시간이 넉넉하면 한 창만 한 번 미리 눌러 본다

    def gate_hold(self, name, page, info):
        """초록 단추에 마우스를 얹어 두고 정시(서버 시각)에 누르는 작업을 켠다. 켰으면 True."""
        used = {v[0] for n, v in self.gate_holds.items() if n != name and not v[1].done()}
        k = next((i for i in range(len(self.pages) + 1) if i not in used), 0)
        self.gate_holds[name] = (k, asyncio.ensure_future(self.gate_on_time(name, page, info, k)))
        return True

    async def gate_on_time(self, name, page, info, k):
        """gate_hold의 작업. 정시에 눌렀으면 True. 화면이 바뀌었거나 못 누르면 False → 예전 길(새로고침)로."""
        ts, off = self.gate_open_ts, self.gate_slot(k)
        self.log(f"{name}: 🎯 [예약하기]가 오픈 전에 벌써 초록이에요 → 새로고침하지 않고 정시에 바로 눌러요 (정시 +{off:.2f}초).")
        if self.trace:
            self.trace.mark(name, "초록 준비")
        try:
            await page.mouse.move(info[0], info[1])
            # 0.15초 전에 그 화면·그 단추가 그대로 초록인지 한 번 더 본다 (좌표도 다시)
            if not await self.wait_until(ts + off - 0.15):
                return False
            res = await asyncio.wait_for(page.evaluate(GATE_JS, [True, GATE_RE.pattern, 50, True, ERR_RE.pattern]), 1.0)
            if not (isinstance(res, str) and res.startswith("ready|")) or waiting_kind(page.url) != "gate":
                self.log(f"{name}: 정시에 누르려던 단추가 없어졌어요 ({GATE_RES_KO.get(res, res)}) → 평소처럼 새로고침해서 눌러요.")
                return False
            _, gx, gy, t_ok, t_org, t_seen = res.split("|")
            info = (float(gx), float(gy), int(t_ok) / 1000, int(t_org) / 1000, int(t_seen) / 1000)
            await page.mouse.move(info[0], info[1])
            if not await self.wait_until(ts + off):
                return False
            at = time.time() + self.offset
            await page.mouse.down()
            await page.mouse.up()
        except Exception as e:
            self.log(f"{name}: 정시에 못 눌렀어요 ({e.__class__.__name__}) → 평소처럼 해요.")
            return False
        self.log(f"{name}: 🎯 정시 누름 · 서버시간 {datetime.datetime.fromtimestamp(at):%H:%M:%S.%f}"[:-3]
                 + f" (정시 {at - ts:+.3f}초, 서버시간 오차 약 ±{self.offset_err:.3f}초)")
        if self.trace:
            self.trace.note(name, "입구 단추: 정시에 누름")
            self.trace.mark(name, "입구 누름")
        self.gate_pressed(name, page, self.gate_tries.get(name, 0), True, 0, info, "마우스")
        self.queued[name] = None
        self.ui.q.put(("queue", dict(self.queued)))
        return True

    async def green_coming(self, page):
        """방금 연 입구 화면이 아직 그려지는 중이고, 그보다 먼저 연 다른 창이 벌써 초록이면 True → 오픈 새로고침으로 버리지 않는다.
        (46차 경쟁 판: 정시에 새로 열면 그리기 0.7~1.9초를 처음부터 다시 기다렸다). 회색이 보이거나 오래 비어 있으면 False."""
        if not self.gate_green or waiting_kind(page.url) != "gate":
            return False
        try:
            org, age, drawn = await asyncio.wait_for(page.evaluate(
                "() => [performance.timeOrigin / 1000, performance.now() / 1000, "
                "!!document.querySelector('button.btn_booking, button[data-nlog-area=\"bok_waiting.booking\"]')]"), 0.15)
        except Exception:
            return False
        return not drawn and org >= self.gate_green and age < GATE_BLANK_SEC

    def gate_forget(self, name):
        """이 창을 '아직 [예약하기]를 안 누른 창'으로 되돌린다."""
        for d in (self.gate_at, self.gate_tries, self.queued, self.gate_busy_n):
            d.pop(name, None)
        self.ui.q.put(("queue", dict(self.queued)))

    @staticmethod
    def press_sent(page, last):
        """누른(last) 직후 0.5초 안에 사이트가 보낸 요청: (있음, 아직 답이 없는 것이 있음, 마지막 답이 온 때). 통계·기록용은 뺀다."""
        hit = [x for x in list(getattr(page, "_site_reqs", ())) if last - 0.05 <= x["t"] <= last + 0.5]
        nav = [x for x in list(getattr(page, "_site_reqs", ())) if x["nav"] and x["t"] > last + 0.5]     # 답을 받고 넘어가는 중
        ends = [x["end"] for x in hit if x["end"]]
        return bool(hit), any(not x["end"] for x in hit + nav), max(ends) if ends else 0.0

    def gate_busy_max(self, name):
        """누른 뒤 보낸 요청의 답을 몇 초까지 기다릴지. 더 먼저 누른 창이 기다리고 있으면 짧게 (그 창 요청은 살아 있으니 잃을 것이 없다)."""
        at = self.gate_at.get(name, 0)
        older = any(t < at and waiting_kind(p.url) == "gate" and not p.is_closed() and self.press_sent(p, t)[1]
                    for n, p in self.pages for t in [self.gate_at.get(n)] if n != name and t)
        k = self.gate_busy_n.get(name, 0)
        return GATE_BUSY_SHARE * 2 ** min(3, max(0, k - 2)) if older else GATE_BUSY_MAX * 2 ** min(3, k)

    def entrance_ok(self, name, page, most):
        """지금 이 창이 단추를 안 기다리고 순번 화면 주소로 바로 가 볼 만하면 True (이 창은 most번까지)."""
        ts = self.gate_open_ts
        if not (ENTRANCE_DIRECT and ts) or self.entrance_off or sum(self.entrance_n.values()) >= ENTRANCE_TRIES:
            return False
        rel = time.time() + self.offset - ts
        return (0 <= rel <= 3 and self.entrance_n.get(name, 0) < most and waiting_kind(page.url) == "gate" and name not in self.gate_at
                and not any(waiting_kind(p.url) == "queue" for _, p in self.pages if not p.is_closed()))

    def entrance_start(self, name, page, why):
        """entrance_go를 따로 돌린다. 도는 동안 이 창은 '정시에 누르려고 준비 중'과 똑같이 다뤄 다른 곳에서 누르거나 새로고침하지 않는다."""
        task = asyncio.ensure_future(self.entrance_go(name, page, why))
        self.gate_holds[name] = (9, task)
        return task

    async def entrance_go(self, name, page, why):
        """[예약하기]가 초록이 되길 기다리지 않고, 누르면 가게 되는 순번 화면으로 그 화면 안에서 바로 넘어간다. 순번 화면이면 True.
        진짜 기록: 입구를 새로 열면 초록 단추가 보이기까지 0.2~0.7초 (12/14~16, 20여 번). 그 시간을 없애려는 것 (47차, 진짜 네이버 미확인).
        안 받아 주면 입구로 되돌아오고, 안 먹으면 입구를 새로 연다(예전과 같은 길)."""
        gate, url = page.url, entrance_url(page.url)
        if not url:
            return False
        self.entrance_n[name] = self.entrance_n.get(name, 0) + 1
        t = time.time()
        if self.trace:
            self.trace.note(name, "순번 화면으로 바로 가기")
        ok = await self.entrance_route(page, url, t)
        kind, took = waiting_kind(page.url), time.time() - t
        head = f"{name}: 🎫 순번 화면으로 바로 가기 ({why}, 정시 {t + self.offset - self.gate_open_ts:+.3f}초에, {took * 1000:.0f}ms)"
        if ok and kind == "queue":
            self.gate_at[name], self.gate_tries[name] = t, 1
            self.queued[name] = None
            page._gate_real, page._gate_same, page._gate_doc, page._gate_press_t = True, 0, None, t
            self.ui.q.put(("queue", dict(self.queued)))
            self.log(head + " → 순번 화면이 열렸어요. 이 창은 새로고침하지 않고 차례를 기다려요.")
            asyncio.ensure_future(self.entrance_check(name, page, gate, t))
            return True
        if ok:
            self.log(head + " → " + ("입구로 되돌아왔어요. 초록이 보이는 대로 눌러요." if kind == "gate" else f"다른 화면이 열렸어요 ({page.url.split('?')[0][-60:]})."))
            return False
        self.entrance_off = True
        self.log(head + " → 안 먹어요. 평소처럼 입구를 새로 열어요.")
        try:
            await page.goto(gate, wait_until="commit", timeout=10000)
        except Exception as e:
            self.log(f"{name}: 입구를 새로 못 열었어요 ({e.__class__.__name__}) → 다음 차례에 다시 해요.")
        return False

    async def entrance_route(self, page, url, t):
        """새로 열지 않고 그 화면 안에서 순번 화면으로 넘어가 본다. 사이트가 반응했으면 True (결과는 1초까지 보고 돌아온다), 안 먹었으면 False."""
        self.track_net(page)
        try:
            await asyncio.wait_for(page.evaluate(ROUTE_JS, url), 0.5)
        except Exception:
            return False
        t1 = time.time()
        while not self.press_sent(page, t)[0]:
            if time.time() - t1 > ROUTE_WAIT or page.is_closed():
                return False
            await asyncio.sleep(0.004)
        while time.time() - t < 1.0 and waiting_kind(page.url) == "queue" and not page.is_closed():
            try:
                text = await asyncio.wait_for(page.evaluate("() => document.body ? document.body.innerText : ''"), 0.3)
                if parse_queue(text)[0]:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.01)
        return True

    async def clock_ahead(self, open_ts):
        """오픈 직전에 여는 입구 화면 안의 시계를 서버보다 GATE_CLOCK_AHEAD초 빠르게 (창이 여럿이면 하나는 그대로). 오픈 전 화면에만 듣는다."""
        shift = self.offset + GATE_CLOCK_AHEAD      # 이 PC 시계가 벌써 빠르면 그만큼 덜
        if not GATE_CLOCK_AHEAD or shift < 1.0:
            return
        names, until = [], round((open_ts - self.offset) * 1000)
        for n, p in self.pages:
            if p.is_closed():
                continue
            try:
                await asyncio.wait_for(p.add_init_script(CLOCK_JS % (round(shift * 1000), until)), 2)
                names.append(n)
            except Exception as e:
                self.log(f"{n}: 입구 화면 시계를 못 맞췄어요 ({e.__class__.__name__}) → 이 창은 평소대로 해요.")
        if names:
            self.log(f"⏰ 입구 화면 안의 시계만 {GATE_CLOCK_AHEAD:g}초 빠르게 해 둬요 ({'·'.join(names)}) → [예약하기]가 오픈 전에 미리 초록이 되면 "
                     f"정시에 바로 눌러요 (12/14에 시계가 8초 빠른 PC에서 그랬어요).")
            self.clock_task = asyncio.ensure_future(self.clock_reload(names, open_ts, until))

    async def clock_reload(self, names, open_ts, until):
        """오픈 GATE_CLOCK_LOAD초 전에 입구를 한 번 새로 연다 (시계를 앞당긴 화면으로). 단추가 안 그려지면 시계를 되돌려 다시 연다."""
        if open_ts - (time.time() + self.offset) < 1.0 or not await self.wait_until(open_ts - GATE_CLOCK_LOAD):
            return

        async def one(n, p):
            h = self.gate_holds.get(n)
            if p.is_closed() or waiting_kind(p.url) != "gate" or n in self.queued or n in self.gate_at or (h and not h[1].done()):
                return
            try:
                await p.reload(wait_until="commit", timeout=8000)
                seen, t_end = None, open_ts - 1.9
                while time.time() + self.offset < t_end and waiting_kind(p.url) == "gate" and n not in self.gate_at:
                    try:
                        seen = await asyncio.wait_for(p.evaluate(
                            "() => { const b = document.querySelector('button.btn_booking, button[data-nlog-area=\"bok_waiting.booking\"]');"
                            " return b ? (/(^|\\s)active(\\s|$)/.test(b.className) && !b.disabled ? 'green' : 'grey') : null; }"), 0.5)
                    except Exception:
                        seen = None
                    if seen:
                        self.log(f"{n}: (확인용) 시계를 앞당긴 입구 단추: " + ("초록 → 이 PC 시계로 정하는 게 맞는 것 같아요." if seen == "green"
                                 else "그대로 회색 → 시계로 정하는 게 아닌 것 같아요. 평소처럼 정시에 새로 열어요."))
                        return
                    await asyncio.sleep(0.05)
                if not seen and n not in self.gate_at and waiting_kind(p.url) == "gate" and time.time() + self.offset < open_ts - 1.0:
                    self.log(f"{n}: 시계를 앞당긴 입구가 안 그려져요 → 시계를 되돌리고 다시 열어요.")
                    await asyncio.wait_for(p.evaluate("(u) => sessionStorage.setItem('nbkClockOff', String(u))", until), 0.5)
                    await p.reload(wait_until="commit", timeout=8000)
            except Exception as e:
                self.log(f"{n}: 오픈 전에 입구를 새로 못 열었어요 ({e.__class__.__name__}).")
        await asyncio.gather(*(one(n, p) for n, p in self.pages if n in names))

    async def gate_requests(self, name, page, t):
        """(확인용) [예약하기]를 누르면 사이트가 보내는 요청의 모양만 남긴다 (방식·주소 길·상태·걸린 시간. 값은 안 남김). 다음에 더 빠른 길을 찾으려고."""
        await asyncio.sleep(1.5)
        out = []
        for x in list(getattr(page, "_site_reqs", ())):
            if t - 0.05 <= x["t"] <= t + 1.3:
                try:
                    st = (await asyncio.wait_for(x["r"].response(), 0.3)).status if x["end"] else "답 없음"
                except Exception:
                    st = "?"
                u = re.sub(r"[0-9]{4,}", "N", re.sub(r"^https?://([^/?#]+)([^?#]*).*$", r"\1\2", x["r"].url))[:110]
                op = re.search(r"[?&]opName=(\w+)", x["r"].url)
                out.append(f"+{x['t'] - t:.3f} {x['r'].method} {u}{'?opName=' + op.group(1) if op else ''} {st}"
                           + (f" {(x['end'] - x['t']) * 1000:.0f}ms" if x["end"] else "") + (" (화면 이동)" if x["nav"] else ""))
        self.log(f"{name}: (확인용) 입구를 누른 뒤 사이트가 보낸 요청 {len(out)}개" + (": " + " / ".join(out[:8]) if out else ""))

    async def entrance_check(self, name, page, gate, t):
        """바로 간 순번 화면이 진짜 대기열인지 글자로 확인한다. ENTRANCE_CHECK_SEC 안에 대기열 글자가 없으면 입구로 돌아가 단추를 누른다."""
        t_end, text = time.time() + ENTRANCE_CHECK_SEC, ""
        while self.running.is_set() and not page.is_closed() and waiting_kind(page.url) == "queue" and self.gate_at.get(name) == t:
            try:
                text = await asyncio.wait_for(page.evaluate("() => document.body ? document.body.innerText : ''"), 0.5)
            except Exception:
                text = ""
            if parse_queue(text)[0]:
                self.log(f"{name}: 🎫 대기열 화면이 맞아요 (바로 간 순번 화면, {time.time() - t:.2f}초 만에 확인).")
                return
            if time.time() > t_end and (text.strip() or time.time() > t_end + 3):
                self.entrance_off = True
                self.log(f"{name}: 순번 화면 주소인데 대기열 글자가 없어요 ('{' '.join(text.split())[:40]}') → 입구로 돌아가 [예약하기]를 눌러요.")
                self.gate_forget(name)
                try:
                    await page.goto(gate, wait_until="commit", timeout=10000)
                except Exception:
                    pass
                return
            await asyncio.sleep(0.05)

    async def gate_bounced(self, name, page):
        """누른 뒤 순번 화면이 아니라 입구 화면이 새로 열렸으면(되돌아옴) 이 창을 '아직 안 누른 창'으로 되돌린다. 되돌렸으면 True.
        12/14 실제: 되돌아온 뒤에도 '순번을 기다리는 창'으로 알고 아무것도 안 했다 (크롬은 초록 단추 앞에서, 엣지는 빈 화면에서)."""
        last = self.gate_at.get(name)
        if not last or getattr(page, "_nav_at", 0.0) <= last or waiting_kind(page.url) != "gate":
            return False
        try:
            doc, age = await asyncio.wait_for(page.evaluate("() => [performance.timeOrigin / 1000, performance.now() / 1000]"), 0.5)
        except Exception:
            return False        # 화면이 바뀌는 중 → 다음 차례에
        old, org = getattr(page, "_gate_doc", None), time.time() - age      # org: 지금 화면이 열린 때
        if (abs(doc - old) < 0.02) if old else (org <= last - 0.02):
            return False        # 같은 화면에서 주소만 바뀐 것 (화면 열린 때끼리 견줌: 그 사이 윈도우가 시계를 고쳐도 맞게)
        self.gate_forget(name)
        page._gate_back_at = org
        early = bool(self.gate_open_ts) and last + self.offset < self.gate_open_ts
        self.log(f"{name}: ↩ [예약하기]를 눌렀는데 {org - last:.2f}초 뒤 입구 화면으로 되돌아왔어요"
                 + (f" (오픈 {self.gate_open_ts - last - self.offset:.2f}초 전에 누름: 아직 안 받아 줌) → 정시에 맞춰 다시 눌러요." if early
                    else " → 초록이 보이는 대로 다시 눌러요."))
        if self.trace:
            self.trace.note(name, "입구로 되돌아옴")
        return True

    async def gate_blank(self, name, page):
        """입구 화면이 하얗게 비어 있으면(글자 없음, 기다리는 요청도 없음) 다시 연다. 다시 열었으면 True."""
        try:
            n, age, done = await asyncio.wait_for(page.evaluate(
                "() => [(document.body ? document.body.innerText : '').trim().length, performance.now() / 1000, document.readyState === 'complete']"), 0.5)
        except Exception:
            return False
        now = time.time()
        pend = not done or any(now - age - 0.05 <= t0 for t0 in list(getattr(page, "_net_reqs", {}).values()))   # (이 화면이 보낸 것만)
        if n or pend or getattr(page, "_blank_doc", 0.0) < now - age - 0.05:
            page._blank_doc = now       # 이때부터 '조용한데 비어 있음'을 잰다 (글자가 있거나, 요청이 오가거나, 새로 연 화면이면 다시)
        # 자료가 막 도착해 그려지기 직전(0.02초)에 비었다고 보고 다시 열면 순번을 통째로 늦춘다 (경쟁 판 4602) → 0.6초 이어질 때만
        quiet = now - page._blank_doc >= GATE_BLANK_QUIET
        if n or age < (GATE_BLANK_SEC if quiet else GATE_RENDER_MAX) or now - getattr(page, "_blank_at", 0.0) < GATE_BLANK_SEC:
            return False
        page._blank_at = now
        self.log(f"{name}: 입구 화면이 {age:.1f}초째 비어 있어요(흰 화면) → 다시 열어요.")
        if self.trace:
            self.trace.note(name, "빈 입구 화면 → 다시 열기")
        for d in (self.gate_at, self.gate_tries, self.queued):
            d.pop(name, None)
        page._gate_back_at = now        # 방금 새로 연 화면 (바로 또 새로고침하지 않게)
        try:
            await page.reload(wait_until="commit", timeout=10000)
        except Exception as e:
            self.log(f"{name}: 다시 열기 실패 ({e.__class__.__name__}) → 다음 차례에 다시 해요.")
        return True

    @staticmethod
    async def bounced_now(page):
        """지금 화면이 대기순번 입구·로그인 화면으로 넘어갔으면 '입구'/'로그인', 아니면 None.
        page.url은 주소 바뀜 알림이 와야 바뀌어서, 새 화면 안에서 본 답(오류 글자 등)이 그보다 먼저 올 수 있다
        (14차 훈련) → page.url로 모르면 화면 안 주소(location.href)도 본다."""
        bk = bounce_kind(page.url)
        if bk:
            return bk
        try:
            return bounce_kind(await asyncio.wait_for(page.evaluate("() => location.href"), 0.5))
        except Exception:
            return None

    @staticmethod
    def track_net(page):
        """이 창의 진행 중인 요청(fetch·xhr)을 센다 (page._net_reqs: 요청 → 보낸 시각).
        12/11: 응답이 오면 끝난 것으로 본다. 예전엔 '다 받음(requestfinished)'만 봐서, 오류 응답(500)은 사이트가
        본문을 안 읽어 그 알림이 안 와 15초 동안 '아직 요청 중'으로 알고 다시 누르지 않았다 (가짜 서버 훈련)."""
        if getattr(page, "_net_on", False):
            return
        page._net_on, page._net_reqs = True, {}

        def nav(f, pg=page):
            if f.parent_frame is None:
                pg._nav_at = time.time()        # 화면(주소)이 마지막으로 바뀐 때 (입구로 되돌아왔는지, gate_bounced)
        page.on("framenavigated", nav)

        def up(r, pg=page):
            nav = r.resource_type == "document"
            if (nav or r.resource_type in ("fetch", "xhr")) and site_request(r.url):
                # 47차: 사이트 자체 요청만 따로 (누른 것이 먹었는지·답을 기다리는 중인지 press_sent가 봄)
                rec = {"t": time.time(), "end": 0.0, "nav": nav, "r": r}
                pg._site_reqs = [x for x in getattr(pg, "_site_reqs", []) if time.time() - x["t"] < 20][-60:] + [rec]
            if r.resource_type in ("fetch", "xhr"):
                pg._net_reqs[r] = time.time()
                # 12/14 팝콘 방식: 사이트가 보낸 일정(schedule) 요청을 기억해 두고, 취소표 확인 때 화면 안에서 그대로 다시 부른다
                try:
                    if "opName=schedule" in r.url and r.method == "POST" and r.post_data:
                        h = {k: v for k, v in r.headers.items()
                             if k.lower() in ("content-type", "accept") or k.lower().startswith("x-")}
                        pg._sched_req = (r.url, r.post_data, h)
                except Exception:
                    pass
                # (12/14 20시, 연구용) '요청 바로 보내기'를 만들려고 시간 목록(hourlySchedule)·마지막 버튼(submitBooking) 요청과
                # 그 응답을 이 창의 메모리에만 둔다 (파일·기록에는 시간·번호 같은 안전한 값만 _log_direct_research가 남김)
                try:
                    if r.method == "POST" and r.post_data:
                        u = r.url
                        kind = ("hourly" if "opName=hourlySchedule" in u else "submit" if "opName=submitBooking" in u else
                                None if "opName=" in u else
                                "submit" if "submitBooking" in r.post_data[:4000] else
                                "hourly" if "hourlySchedule" in r.post_data[:4000] else None)
                        if kind:
                            rec = {"url": u, "post": r.post_data, "t": time.time(),
                                   "headers": {k: v for k, v in r.headers.items()
                                               if k.lower() in ("content-type", "accept") or k.lower().startswith("x-")}}
                            pg.__dict__.setdefault("_direct", {})[kind] = rec
                            pg.__dict__.setdefault("_direct_wait", {})[r] = rec
                            if kind == "submit":        # 39차: 마지막 버튼 결과를 네이버 응답으로 판단하려고 최근 것들을 둔다
                                subs = pg.__dict__.setdefault("_submits", [])
                                subs.append(rec)
                                del subs[:-40]
                except Exception:
                    pass
                # (12/14 저녁, 연구용) 마지막 버튼 직후 3초 동안 보낸 요청의 '모양'만 남긴다: 질의 이름과 값의 이름.
                # 팝콘처럼 '미리 열어 둔 예약 화면에서 바로 보내기'가 네이버에서 되는지 보려고. 개인 정보 값은 남기지 않는다.
                try:
                    if (r.method == "POST" and time.time() - getattr(pg, "_cap_final", 0) < 3
                            and len(getattr(pg, "_final_shape", [])) < 4):
                        pg._final_shape.append(req_shape(r.url, r.post_data))
                except Exception:
                    pass

        def down(r, pg=page):
            pg._net_reqs.pop(r, None)
            for x in getattr(pg, "_site_reqs", ()):
                if x["r"] is r and not x["end"]:
                    x["end"] = time.time()
            if r.resource_type in ("fetch", "xhr"):
                pg._net_done = time.time()      # 사이트 요청의 응답이 온 때 (결과 기다리기를 바로 깨우려고, wake_wait)
        def got(resp, pg=page):
            rec = getattr(pg, "_direct_wait", {}).pop(resp.request, None)
            if rec is None:
                return

            async def read():
                try:
                    rec["ms"] = round((time.time() - rec["t"]) * 1000)
                    rec["res"] = await resp.json()
                except Exception as e:
                    rec["res"] = {"why": type(e).__name__}
            asyncio.ensure_future(read())

        page.on("request", up)
        page.on("response", got)
        page.on("response", lambda resp, f=down: f(resp.request))
        page.on("requestfinished", down)
        page.on("requestfailed", down)

    @staticmethod
    def slot_rank(cfg, picked):
        """'12/18 오후 3:30'이 원하는 순서로 몇 번째인지 (날짜 순서, 시간 순서). 작을수록 더 원함. 모르면 맨 뒤. 18차."""
        m = re.match(r"^(?:(\d+)/)?(\d+)(?:일)?\s+(.+)$", picked or "")
        if m:
            mon, day, tm = (int(m.group(1)) if m.group(1) else None), int(m.group(2)), m.group(3).strip()
        else:
            mon, day, tm = None, None, (picked or "").strip()
        days = cfg.get("days") or []
        di = next((i for i, (mm, dd) in enumerate(days)
                   if day is not None and int(dd) == day and (mm is None or mon is None or int(mm) == mon)), len(days))
        times = times_for(cfg, days[di][0] if di < len(days) else mon, days[di][1] if di < len(days) else day) or []
        ti = times.index(tm) if tm in times else times.index("*") if "*" in times else len(times)
        return (di, ti)

    def stuck(self, who, sec):
        """who 창이 sec초 넘게 아무 진척이 없으면 True (화면이 굳음·브라우저 연결 멈춤). 닫힌 창도 True. 16차."""
        p = dict(self.pages).get(who)
        if p is None or p.is_closed():
            return True
        return time.time() - getattr(p, "_beat", time.time()) > sec

    @staticmethod
    async def wake_wait(page, sec):
        """sec초 쉬되, 그 사이 주소가 바뀌거나 알림창이 뜨거나 사이트 요청의 응답이 오면 바로 깬다 (응답 뒤엔 화면이 그려질 틈 15ms).
        12/13 훈련: 마지막 예약 버튼 뒤 결과를 0.1초마다만 봐서 '일시적인 오류'·'마감'을 평균 0.05초 늦게 알아챘다."""
        page._beat = time.time()        # 진척 표시 (16차: 다른 창이 이 창이 굳었는지 볼 때)
        u0 = page.url
        d0 = getattr(page, "_dlg_msg", (0.0, ""))[0]
        n0 = getattr(page, "_net_done", 0.0)
        end = time.time() + sec
        while time.time() < end and not page.is_closed():
            await asyncio.sleep(0.005)
            if page.url != u0 or getattr(page, "_dlg_msg", (0.0, ""))[0] != d0:
                return
            if getattr(page, "_net_done", 0.0) != n0:
                await asyncio.sleep(0.015)
                return

    @staticmethod
    def net_pending(page, since):
        """since 뒤에 보낸 요청 중 아직 응답이 없는 것이 있으면 True."""
        return any(t0 >= since - 0.05 for t0 in list(getattr(page, "_net_reqs", {}).values()))

    @staticmethod
    def click_pending(page, t_click, within=0.3):
        """누른 직후(within초 안)에 보낸 사이트 요청(fetch·xhr)이 아직 응답 중이면 True: 누름은 먹었고 서버가 느린 것.
        12/13 13차 훈련: [다음] 응답이 1.5초 넘게 걸리면 '안 먹은 것'으로 보고 한 번 더 눌러 같은 요청이 두 개가 됐다.
        늦게 온 두 번째 응답('마감')을 그사이 고른 다른 시간의 결과로 알아 남은 시간을 30초 건너뛰고 놓쳤다."""
        return any(t_click - 0.05 <= t0 <= t_click + within for t0 in list(getattr(page, "_net_reqs", {}).values()))

    async def captcha_seen(self, name, page):
        """보안문자(자동입력 방지)가 보이면 True. 처음 보면 기록·화면 저장·알림(한 번). 사람이 풀어야 하므로 그 창은
        새로고침·누르기를 멈추고 기다린다 (12/12 2차 훈련: 예전엔 알림 없이 계속 눌렀다)."""
        try:
            c = await page.evaluate(CAPTCHA_JS)
        except Exception:
            return False
        if not c:
            if getattr(page, "_captcha", False):
                page._captcha = False
                self.log(f"{name}: 보안문자가 사라졌어요 → 이어서 해요.")
            return False
        if not getattr(page, "_captcha", False):
            page._captcha = True
            self.log(f"{name}: ⚠ 보안문자(자동입력 방지)가 떴어요 → 이 창에서 직접 입력해 주세요. 그동안 이 창은 기다려요.")
            if self.trace:
                self.trace.note(name, f"보안문자: {c[:30]}")
            asyncio.ensure_future(self.snapshot(name, page, "보안문자", quick=True))
            if not getattr(self, "_captcha_told", False):
                self._captcha_told = True
                telegram_bg(f"⚠ 네이버 {name} 창에 보안문자가 떴어요. 직접 입력해 주세요 (그 창은 기다려요).", self.log)
        return True

    async def update_queue(self, name, page, wait=0.0):
        if await self.press_gate(name, page, wait):
            if name not in self.queued:
                self.queued[name] = None
                self.ui.q.put(("queue", dict(self.queued)))
            return True, None
        if (waiting_kind(page.url) == "gate" and getattr(page, "_gate_res", None) in ("none", "no") and not getattr(page, "_crashed", 0)
                and not getattr(page, "_captcha", False) and await self.gate_blank(name, page)):
            return False, None
        if waiting_kind(page.url) == "gate" and name not in self.queued:
            return False, None      # 입구 화면(아직 안 누름)은 대기열이 아니다 → 글자를 다시 읽지 않는다 (한 번에 2~5ms 아낌)
        hit, no = await self.queue_state(page)
        if hit and name not in self.queued and waiting_kind(page.url) != "queue":
            # 12/14 취소표: 입구 화면(아직 순번 안 받음)의 '차례대로 입장' 글자를 대기열로 알고 [예약하기]를 안 누른 채 기다렸다
            # (가원 님이 직접 누름). 입구 단추가 있거나 그려지는 중이면 대기열로 치지 않고, 그려질 때까지 기다렸다 바로 누른다.
            try:
                gate = await page.evaluate(GATE_SEEN_JS, GATE_RE.pattern)
            except Exception:
                gate = False
            if gate:
                if await self.press_gate(name, page, 2.0):
                    self.queued[name] = None
                    self.ui.q.put(("queue", dict(self.queued)))
                    return True, None
                return False, None
        if hit:
            if name not in self.queued:
                self.log(f"{name}: ⏳ 대기열에 들어갔어요" + (f" ({no:,}번째)" if no else "")
                         + ". 이 창은 새로고침하지 않고 기다려요.")
            if self.trace and self.trace.on and no and not getattr(page, "_q_snap", False):
                page._q_snap = True         # 순번이 처음 보이면 대기열 화면을 한 번 남긴다 (실제 모양 확인용)
                asyncio.ensure_future(self.snapshot(name, page, "오픈_대기열"))
            if self.queued.get(name, -1) != no:
                if self.trace and self.trace.on:
                    if no:
                        self.trace.note(name, f"대기 순서 {no:,}번째")
                        self.trace.mark(name, "순번 보임")
                self.queued[name] = no
                self.ui.q.put(("queue", dict(self.queued)))
        elif hit is False and name in self.queued:
            del self.queued[name]
            self.entered_at[name] = time.time()
            gp = getattr(page, "_gate_press_t", None)
            self.log(f"{name}: 대기열이 끝났어요." + (f" 🎫 입구 기록 · [예약하기] 누른 뒤 {time.time() - gp:.2f}초 만에 입장" if gp else ""))
            self.ui.q.put(("queue", dict(self.queued)))
        return hit, no

    def preconnect(self, name, page):
        """오픈 전 예약 화면에서 대기순번 입구 주소와 미리 연결해 둔다 (PRECONNECT_JS: 연결만, 요청 없음).
        응답을 기다리지 않는다 (오픈 새로고침 시각을 조금도 늦추지 않게). 창마다 0.5초에 한 번까지, 입구·대기열 화면에선 안 함."""
        now = time.time()
        if page.is_closed() or waiting_kind(page.url) or now - getattr(page, "_pc_at", 0.0) < 0.5:
            return
        page._pc_at = now

        async def go():
            try:
                if await asyncio.wait_for(page.evaluate(PRECONNECT_JS), 2) == "added" and self.trace:
                    self.trace.note(name, "입구 주소에 미리 연결 (preconnect)")
            except Exception:
                pass        # 화면이 바뀌는 중 등: 다음 차례에 다시
        asyncio.ensure_future(go())

    async def watch_queue(self, start_ts, open_ts=None):
        """새로고침 사이에 대기열이 떴는지 계속 살핀다 (새로고침 시각을 늦추지 않으려고 따로 돈다).
        첫 새로고침 10초 전부터만 (하루 전부터 켜 두어도 PC를 쓰지 않게).
        오픈 PRECONNECT_LEAD초 전부터는 입구 주소에 미리 연결해 둔다 (오픈 새로고침이 입구로 넘어갈 때 새 연결을 안 맺게)."""
        if not await self.wait_until(start_ts - 10):
            return
        async def one(name, page):
            while not page.is_closed():
                try:
                    await self.update_queue(name, page)
                except Exception:
                    pass
                if open_ts and open_ts - PRECONNECT_LEAD <= time.time() + self.offset < open_ts - 0.3:
                    self.preconnect(name, page)
                await asyncio.sleep(0.15)
        await asyncio.gather(*(one(n, p) for n, p in self.pages))

    async def wait_open(self, name, page, reload):
        """예약창이 열리면 True. 대기열이면 새로고침 없이 차례가 올 때까지 기다린다."""
        was_queued = False
        first = None          # (시각, 순서) — 남은 시간 어림용
        next_log = 0.0
        reloads = 0
        last_reload = time.time()
        deadline = time.time() + OPEN_WAIT_SEC
        told_block = False
        while self.running.is_set() and not page.is_closed():
            hit, no = await self.update_queue(name, page)
            now = time.time()
            gated = name in self.gate_at and now - self.gate_at[name] < 30 * 60
            if gated:                   # 순번을 받은 창: 대기 화면 글자를 못 알아봐도 30분까지 기다림
                was_queued = True
                deadline = max(deadline, now + OPEN_WAIT_SEC)
            if hit:
                was_queued = True
                deadline = now + OPEN_WAIT_SEC
                if no and first is None:
                    first = (now, no)
                    next_log = now + QUEUE_LOG_SEC
                elif no and now >= next_log:
                    next_log = now + QUEUE_LOG_SEC
                    eta = ""
                    if first[1] > no:
                        eta = f" (약 {max(1, round(no * (now - first[0]) / (first[1] - no) / 60))}분 남음)"
                    self.log(f"{name}: 대기 순서 {no:,}번째{eta}")
            elif hit is False:
                try:
                    opened = (await self.has_times(page) or await page.get_by_text("회차를 선택").count()
                              or await page.get_by_text("날짜와 시간을 선택").count())
                    waiting = not opened and (await page.get_by_text("예약오픈").count()
                                              or bool(re.search(r"waiting\.booking\.naver\.com/.*/waiting", page.url)))
                except Exception:       # 화면이 바뀌는 중
                    opened = waiting = False
                if opened:
                    if was_queued:
                        self.log(f"{name}: 🚪 입장했어요! 안내된 시간(보통 20분) 안에 예약을 끝내야 해요.")
                        self.ui.q.put(("enter", name))
                    return True
                # 2026-11-30 15:00 오픈 기록: 새로고침 뒤 '예약오픈'도 예약 화면도 아닌 화면(막힌 화면 등)이라
                # 60초 동안 아무것도 안 하다 '예약창이 안 열렸어요'로 끝났다.
                # → 막힌 화면이면 원래 주소로 다시 열고, 알 수 없는 화면이 3초 넘게 그대로면 새로고침한다.
                blocked = blocked_page(page.url)
                stuck = not opened and not waiting and now - last_reload >= 3
                if stuck and not opened:
                    await self.snapshot(name, page, "오픈런_알수없는화면", quick=True)
                if blocked and not told_block:
                    told_block = True
                    await self.snapshot(name, page, "오픈런_막힘", quick=True)
                    self.log(f"{name}: '운영하지 않는 예매 페이지'가 떴어요 → 원래 예약 주소로 다시 열어요.")
                if (waiting or blocked or stuck) and reload and not gated and now - last_reload >= 1:
                    if reloads >= OPEN_RELOADS:
                        break
                    reloads += 1
                    try:
                        if blocked and self.home.get(name):
                            await page.goto(fresh_url(self.home[name]), wait_until="domcontentloaded", timeout=15000)
                        else:
                            await page.reload(wait_until="domcontentloaded", timeout=15000)
                    except Exception as e:
                        self.log(f"{name}: 새로고침 실패 ({e.__class__.__name__})")
                    last_reload = time.time()
                    deadline = last_reload + OPEN_WAIT_SEC
            if time.time() > deadline:
                break
            await asyncio.sleep(QUEUE_POLL_SEC)
        if self.running.is_set():
            self.queued.pop(name, None)
            if page.is_closed():
                self.log(f"{name}: 창이 닫혔어요.")
            else:
                try:
                    where = page.url[:80]
                except Exception:
                    where = "?"
                self.log(f"{name}: 예약창이 안 열렸어요 (지금 화면: {where}). 직접 확인하세요.")
                await self.snapshot(name, page, "예약창안열림")
                asyncio.get_running_loop().run_in_executor(
                    None, telegram, f"⚠ {name} 예약창이 안 열렸어요. 컴퓨터에서 직접 확인하세요.")
        return False

    # ---------- 새로고침 뒤 자동 진행 ([동의하고 예약하기] 직전까지) ----------
    async def auto_all(self, cfg):
        own = not self.running.is_set()     # [지금 자동 진행]으로 시작한 경우
        self.running.set()
        self.submitted = None
        if own:
            self.gate_at.clear()
            self.gate_tries.clear()
        keep_awake(True)
        try:
            await asyncio.gather(*(self.auto_one(n, p, cfg) if cfg["auto"] else self.wait_open(n, p, False)
                                   for n, p in self.pages if not p.is_closed()))
        finally:
            keep_awake(False)
            if own:
                self.running.clear()
                self.ui.q.put(("idle", None))

    async def press(self, page, loc, timeout):
        """누르기. 창이 최소화돼 있으면 화면 갱신이 느려 일반 클릭이 2초씩 걸리므로 기다리지 않는 클릭을 쓴다."""
        state = ""
        try:
            s = await page.context.new_cdp_session(page)
            try:
                state = (await s.send("Browser.getWindowForTarget"))["bounds"].get("windowState", "")
            finally:
                await s.detach()
        except Exception:
            pass
        if state == "minimized" and await loc.is_enabled(timeout=timeout):
            await loc.evaluate("e => e.click()", timeout=timeout)
        else:
            await loc.click(timeout=timeout)

    def watch_crash(self, name, page):
        """탭이 오류로 꺼지면(크래시) page._crashed에 시각을 남긴다. 12/12 2차 훈련: 예전엔 꺼진 탭에 계속 묻다
        실패하기를 7ms마다 되풀이해(기록 수천 줄) 같은 작업 고리를 쓰는 다른 창들까지 느려질 수 있었다."""
        if getattr(page, "_crash_on", False):
            return
        page._crash_on, page._crashed = True, 0.0

        def on(_p, pg=page):
            pg._crashed = time.time()
            self.log(f"{name}: ⚠ 이 창의 탭이 오류로 꺼졌어요 → 다시 불러와 볼게요 (다른 창은 그대로 진행).")
            if self.trace:
                self.trace.note(name, "탭 꺼짐(크래시)")
        page.on("crash", on)

    async def recover_crash(self, name, page, url):
        """꺼진 탭 대신 같은 브라우저에 새 탭을 열어 이어간다 (로그인은 브라우저에 남아 있어 그대로).
        꺼진 탭은 다시 불러오기(goto)가 안 된다(12/12 훈련: 2초마다 TargetClosedError). 되면 새 탭, 안 되면 None."""
        tries = getattr(page, "_crash_tries", 0) + 1
        page._crash_tries = tries
        # 대기열(…/entrance?…)에서 꺼졌으면 그 주소를 다시 연다: 처음 주소로 가면 입구에서 순번을 새로 받아 맨 뒤로 갈 수 있다
        go = page.url if tries == 1 and waiting_kind(page.url) == "queue" else url
        new = None
        try:
            new = await page.context.new_page()
            await new.goto(go, wait_until="domcontentloaded", timeout=15000)
        except Exception as e:
            if new is not None:
                try:
                    await new.close()
                except Exception:
                    pass
            if tries >= 3:
                self.log(f"{name}: 꺼진 탭 대신 새 탭을 {tries}번 못 열었어요 ({e.__class__.__name__}) → 이 창은 멈추고 다른 창이 이어가요.")
                page._crashed = -1.0
                try:
                    await page.close()      # 닫힌 창으로 쳐야 취소표 잡기를 다른 창이 이어받는다 (take_over)
                except Exception:
                    pass
            else:
                self.log(f"{name}: 꺼진 탭 대신 새 탭을 못 열었어요 ({e.__class__.__name__}) → 2초 뒤 다시 해 볼게요.")
                await asyncio.sleep(2)
            return None
        try:
            await page.close()
        except Exception:
            pass
        self.pages = [(n, new if p is page else p) for n, p in self.pages]
        for k in ("gate_at", "gate_tries", "queued"):
            getattr(self, k).pop(name, None)
        self.watch_dialogs(name, new)
        self.watch_crash(name, new)
        if getattr(page, "_net_on", False):
            self.track_net(new)
        if self.trace and self.trace.on:
            self.trace.attach(name, new)
        self.log(f"{name}: 꺼진 탭 대신 새 탭을 열었어요 ({time.time() - page._crashed:.1f}초 걸림"
                 + (", 대기열 주소 그대로" if go != url else "") + "). 이어서 해요.")
        if self.trace:
            self.trace.note(name, "새 탭으로 이어감")
        return new

    def watch_dialogs(self, name, page):
        """사이트 알림창(브라우저 기본 창)은 내용을 기록하고 [확인]으로 닫는다. 마지막 내용은 page._dlg_msg 에 남긴다."""
        if getattr(page, "_dlg", False):
            return
        page._dlg_msg = (0.0, "")

        def on(d):
            page._dlg_msg = (time.time(), d.message or "")
            self.log(f"{name} 알림창: {(d.message or '')[:60]}")
            asyncio.ensure_future(d.accept())
        page.on("dialog", on)
        page._dlg = True

    async def _mark_err(self, page):
        """지금 화면에 있는 오류 비슷한 글자를 표시해 둔다 (그 뒤 새로 뜬 안내만 오류로 보려고)."""
        try:
            await page.evaluate(ERR_JS, [ERR_RE.pattern + "|" + DUP_RE.pattern, True, False])
        except Exception:
            pass

    async def site_error(self, page, since, dup=False):
        """since 뒤에 새로 뜬 '일시적인 오류'(dup=True면 '이미 예약'도) 안내 글자. 화면 안 안내면 [확인]으로 닫는다. 없으면 ''."""
        pat = ERR_RE.pattern + ("|" + DUP_RE.pattern if dup else "")
        at, msg = getattr(page, "_dlg_msg", (0.0, ""))
        if at >= since and re.search(pat, msg or ""):
            page._dlg_msg = (0.0, "")       # 같은 알림창을 두 번 세지 않게
            return msg.strip().replace("\n", " ")
        try:
            return await page.evaluate(ERR_JS, [pat, False, True]) or ""
        except Exception:
            return ""

    def tell_closed(self, since):
        """예약 페이지가 닫혔다는 알림+기록. 잠깐 깜빡인 것(12/4~5)은 빼려고 CLOSED_TELL_SEC 넘게 막혀 있을 때만, 창 여러 개라도 한 번만."""
        if self.page_closed_at is not None or since < self.page_open_at or time.time() - since < CLOSED_TELL_SEC:
            return
        self.page_closed_at = since
        _PAGE["live"] = since
        # 바로 전까지 30초 넘게 열린 걸 봤으면 닫힌 시각이 정확 (켠 직후 남아 있던 예전 화면은 아님)
        exact = (self.page_ok_at is not None and since - self.page_ok_at < 120
                 and self.page_ok_at - self.page_ok_from >= 30)
        known, seen = page_last_close(since)     # 이번 것을 적기 전에: 정확히 본 마지막 닫힘, 닫힌 걸 처음 본 때
        page_note("closed", since, exact)
        st = page_stats()
        c0 = st["closed"] or since          # 켜기 전·다른 PC 기록까지 합친 닫힌 시각
        t0 = datetime.datetime.fromtimestamp(c0)
        lo, hi = (datetime.datetime.fromtimestamp(x) for x in page_next_open(c0, st))
        if not exact and known is not None:
            # 12/15 10:16 회사 PC: 04:54에 닫힌 뒤 계속 닫혀 있는데 '10:12부터'(방금 켠 때)라고 알림 → 기록에 남은 진짜 닫힌 시각을 말한다
            tk = datetime.datetime.fromtimestamp(known)
            day = "" if tk.date() == datetime.date.fromtimestamp(since) else f"{tk.month}/{tk.day} "
            head = f"🔒 예약 페이지가 닫혀 있어요 (지금 켜서 봤어요. 기록으론 {day}{tk:%H:%M}에 닫힌 뒤 열린 적이 없어요)"
            lo, hi = (datetime.datetime.fromtimestamp(x) for x in page_next_open(known, st))
        elif not exact:
            since = min(since, seen or since)
            # 12/15 05:54 가원 님: 방금 켜서 본 것이지 그때 닫힌 게 아니다 → 닫힌 시각은 기록(4시간마다 +N분)으로 어림하고 그렇게 말한다
            d = datetime.datetime.fromtimestamp(since)
            base = d.replace(hour=d.hour - d.hour % 4, minute=0, second=0, microsecond=0).timestamp()
            est = base + (st["lo"] + st["hi"]) / 2 * 60
            if est < since:
                c0 = est
                lo, hi = (datetime.datetime.fromtimestamp(x) for x in page_next_open(c0, st))
            te = datetime.datetime.fromtimestamp(c0)
            head = (f"🔒 예약 페이지가 닫혀 있어요 (지금 켜서 봤어요. 기록으로 보면 {te:%H:%M}쯤 닫힌 듯)" if est < since
                    else "🔒 예약 페이지가 닫혀 있어요 (지금 켜서 봤어요. 언제 닫혔는지는 몰라요)")
        else:
            head = (f"🔒 예약 페이지가 닫혔어요 ({t0:%H:%M})" if exact and c0 >= since - 60
                    else f"🔒 예약 페이지가 닫혀 있어요 ({t0:%H:%M}부터)")
        nxt = (f"기록으로 보면 {lo:%H:%M}~{hi:%H:%M}쯤 다시 열려요." if hi.timestamp() > time.time()
               else "평소보다 오래 닫혀 있어서 언제 열릴지는 몰라요.")
        self.log(f"{head} → 알림을 보내요. {nxt}")
        telegram_bg(f"{head}. {nxt} 풍뎅이는 켜 둔 채 기다려요.", self.log)

    def tell_opened(self):
        """닫힘 알림을 보낸 뒤 다시 열리면 한 번 알리고 기록한다 (열릴 때 쌓인 취소표가 풀릴 수 있어서)."""
        if self.page_closed_at is None:
            return
        now = time.time()
        c0 = page_last_close(now)[0] or page_stats()["closed"] or self.page_closed_at
        _PAGE["live"] = None
        page_note("opened", now, True)
        mins = (now - c0) / 60
        self.page_closed_at, self.page_open_at = None, now
        self.log(f"🔓 예약 페이지가 다시 열렸어요 (닫힌 지 {mins:.0f}분 만) → 알림을 보내고 기록에 더해요.")
        telegram_bg(f"🔓 예약 페이지가 다시 열렸어요 ({datetime.datetime.now():%H:%M}, 닫힌 지 {mins:.0f}분 만). "
                    "취소표 살피는 중이에요.", self.log)

    def saw_open(self, page):
        """예약 화면이 열려 있는 걸 봤다 (닫힌 시각이 정확한지 판단용). 켜기 전 기록엔 닫혀 있는데 지금 열려 있으면,
        언제 열렸는지는 몰라도 '열림(시각 모름)'으로 남겨 통계·표시가 계속 '닫힘'이 아니게 한다 (실행마다 한 번)."""
        if "booking.naver.com" not in page.url:
            return
        now = time.time()
        if self.page_ok_at is None or now - self.page_ok_at > 10:
            self.page_ok_from = now         # 열린 화면을 계속 본 구간의 시작 (켠 직후 예전 화면이 남아 있던 것만으론 믿지 않음)
        self.page_ok_at = now
        if not self.page_seen and self.page_closed_at is None and now - self.page_ok_from >= 30:
            self.page_seen = True
            if page_stats()["closed"]:
                page_note("opened", time.time(), False)
                self.log("📅 기록엔 예약 페이지가 닫혀 있었는데 지금은 열려 있어요 (꺼져 있는 동안 열림 → 열린 시각은 몰라서 통계엔 안 넣어요).")

    async def goto_gate(self, name, page, why):
        """기억해 둔 입구(대기순번 발급) 주소로 바로 간다. 모르면 False."""
        url, made = getattr(self, "gate_url", None), False
        if not url:
            # 33차: 풍뎅이를 껐다 켜면 입구 주소를 잊어서, 다시 열릴 때 사이트가 보내 주길 5초 기다렸다(12/14 18:38).
            # 실제 입구 주소 모양(12/14 15:00 기록): waiting.booking.naver.com/bizes/<업체>/items/<상품>/waiting?bookingReturnUrl=https://booking.naver.com
            url, made = gate_from(self.home.get(name) or page.url), True
        if not url or page.is_closed():
            return False
        try:
            t = time.time()
            await page.goto(url, wait_until="commit", timeout=10000)
            self.log(f"{name}: 🎫 입구 기록 · {why} → 사이트가 보내 주길 기다리지 않고 바로 입구로 ({time.time() - t:.2f}초"
                     + (", 주소는 예약 주소로 만듦" if made else "") + f") → 지금 주소 종류: {waiting_kind(page.url) or '입구 아님'}")
            return True
        except Exception as e:
            self.log(f"{name}: 입구로 바로 가기 실패 ({type(e).__name__}) → 새로고침으로 해요.")
            return False

    async def ticket_clues(self, name, page):
        """(확인용) 입장권이 어디에 실리는지 찾을 단서: 입장권처럼 생긴 쿠키·저장소 값의 '이름과 길이'만 남긴다 (값은 안 남김)."""
        try:
            pat = re.compile(r"ticket|wait|pbp|queue|entrance|jwt", re.I)
            jwt = re.compile(r"^[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}$")
            ck = [f"{c['name']}({len(c.get('value') or '')}자{', httpOnly' if c.get('httpOnly') else ''}, {c.get('domain')}{c.get('path')})"
                  for c in await page.context.cookies()
                  if "naver" in (c.get("domain") or "") and (pat.search(c["name"]) or jwt.match(c.get("value") or ""))]
            st = await page.evaluate("""() => { const o = []; const re = /ticket|wait|pbp|queue|entrance|jwt/i, jw = /^[\\w-]{10,}\\.[\\w-]{10,}\\.[\\w-]{10,}$/;
              for (const [nm, s] of [['local', localStorage], ['session', sessionStorage]]) { try { for (let i = 0; i < s.length; i++) {
                const k = s.key(i), v = s.getItem(k) || ''; if (re.test(k) || jw.test(v) || /eyJ[\\w-]{20,}\\./.test(v)) o.push(nm + ':' + k + '(' + v.length + '자)'); } } catch (e) {} }
              return o; }""")
            self.log(f"{name}: (확인용) 입장권 단서 · 쿠키 {ck or '없음'} · 저장소 {st or '없음'}")
        except Exception as e:
            self.log(f"{name}: (확인용) 입장권 단서를 못 읽었어요 ({e.__class__.__name__})")

    def ticket_now(self):
        """대기열이 켜진 동안(입장권 시계를 본 뒤 TICKET_FIRE_BLOCK 안)에만 읽어 둔 입장권 값을 준다. 꺼진 때는 None(입장권 없이 보냄, 12/16 15:01 실제 성공)."""
        if time.time() - getattr(self, "ticket_seen_at", 0) >= TICKET_FIRE_BLOCK:
            return None
        return (getattr(self, "ticket_val", None) or {}).get("v")

    async def ticket_fetch(self, name, page):
        """입장권 쿠키(pwr-entrance-ticket_<대기열 번호>)를 읽어 둔다. 12/16 16:24 실제: 화면이 보낸 마지막 버튼 요청의
        input.entranceTicket(486자)이 대기열이 꺼진 때의 요청과 다른 단 하나였고, 길이가 이 쿠키와 같다. 값은 기록에 남기지 않는다."""
        try:
            cs = [c for c in await page.context.cookies() if "booking.naver.com" in (c.get("domain") or "") and c.get("value")]
            ent = [c for c in cs if c["name"].startswith("pwr-entrance-ticket_")]
            wait_ids = {c["name"].split("_", 1)[1] for c in cs if c["name"].startswith("pwr-waiting-ticket_")}
            both = [c for c in ent if c["name"].split("_", 1)[1] in wait_ids]     # 대기표와 짝이 맞는 것이 지금 대기열 (12/16 12:07엔 옛 것이 하나 더 있었다)
            pick = max(both or ent, key=lambda c: c.get("expires") or 0, default=None)
            old = (getattr(self, "ticket_val", None) or {}).get("v")
            self.ticket_val = {"v": pick["value"], "name": pick["name"], "at": time.time()} if pick else None
            if pick and pick["value"] != old:
                self.log(f"{name}: (바로 보내기) 대기열 입장권을 읽어 뒀어요 ({pick['name']}, {len(pick['value'])}자) → 대기열 중에도 요청에 실어 바로 보내요.")
            return bool(pick) and pick["value"] != old
        except Exception as e:
            self.log(f"{name}: (바로 보내기) 입장권을 못 읽었어요 ({e.__class__.__name__}) → 화면 누르기로 해요.")
            return False

    async def limit_rest(self, name, page, start_url):
        """네이버가 '과다한 요청'으로 막았다 → 이 실행의 모든 요청(새로고침·직접 잡기·바로 보내기·닫힌 동안 조회)을 멈추고 쉰 뒤
        한 번만 다시 연다. 또 막혀 있으면 쉬는 시간을 두 배로 (LIMIT_WAIT → LIMIT_WAIT_MAX). 풀리면 원래대로."""
        now = time.time()
        last = getattr(self, "limit_last", 0)
        self.limit_n = getattr(self, "limit_n", 0) + 1 if now - last < LIMIT_WAIT_MAX * 2 else 1
        self.limit_last = now
        wait = min(LIMIT_WAIT_MAX, LIMIT_WAIT * 2 ** (self.limit_n - 1))
        self.limited_until = now + wait
        if self.limit_n == 1:
            await self.snapshot(name, page, "과다요청막힘")
        msg = (f"⛔ 네이버가 '과다한 요청'으로 접속을 막았어요 ({self.limit_n}번째) → {dur(wait)} 동안 아무 요청도 안 보내고 쉰 뒤 "
               f"다시 열어 봐요. 그동안은 취소표를 못 봐요.")
        self.log(f"{name}: {msg}")
        telegram_bg(msg, self.log)
        while time.time() < self.limited_until and self.running.is_set() and not page.is_closed():
            await asyncio.sleep(0.5)
        if not self.running.is_set() or page.is_closed():
            return
        try:
            await page.goto(start_url, wait_until="domcontentloaded", timeout=15000)
        except Exception:
            pass
        await asyncio.sleep(0.5)
        if not limited_page(page.url):
            self.log(f"{name}: ✅ '과다한 요청' 막힘이 풀렸어요 ({dur(time.time() - now)} 쉼). 다시 살펴요.")
            telegram_bg("✅ 네이버 '과다한 요청' 막힘이 풀려서 다시 살펴요.", self.log)

    async def ticket_due(self, name, page):
        """입장권 남은 시간을 가끔 읽어 두고, 끝났으면 True (→ 찾지 말고 바로 새로 열어 순번을 다시 받는다)."""
        now = time.time()
        if now >= self.ticket_read.get(name, 0):
            self.ticket_read[name] = now + (TICKET_READ_EVERY if name in self.ticket_end else 3)
            try:
                left = await page.evaluate(TICKET_LEFT_JS)
            except Exception:
                left = None
            if left is not None:
                first = name not in self.ticket_end
                self.ticket_end[name] = time.time() + left
                self.ticket_seen_at = time.time()       # 대기열(입장권)이 켜진 때 → 입장권을 실어야 바로 보낼 수 있다 (fire_ready)
                asyncio.ensure_future(self.ticket_fetch(name, page))     # 뒤에서 읽어 둠 (기다리지 않음)
                if first and not getattr(self, "ticket_clue_told", False):
                    self.ticket_clue_told = True
                    asyncio.ensure_future(self.ticket_clues(name, page))
                if first:
                    self.log(f"{name}: (확인용) 입장권 남은 시간 {int(left) // 60}분 {int(left) % 60}초 → 끝나면 바로 새로 열어 순번을 다시 받아요.")
        te = self.ticket_end.get(name)
        if te is None or now < te + TICKET_RENEW_AFTER or now - self.ticket_renew.get(name, 0) < 3:
            return False
        self.ticket_renew[name] = now
        self.ticket_end.pop(name, None)
        self.ticket_read[name] = now + 2
        self.log(f"{name}: ⏰ 입장권 20분이 끝났어요 → 끝난 입장권으로 누르지 않게 바로 새로 열어 순번을 다시 받아요.")
        return True

    async def ticket_bad(self, name, page):
        """'대기열 입장 정보가 유효하지 않습니다. 순번을 다시 받아 주세요' 안내면 [예약 대기열 순번 다시받기]를 누르고 True.
        (입장권 20분이 지났거나 무효 → 예약은 안 된 것. 멈추지 않고 순번을 다시 받아 이어서 잡는다)"""
        try:
            if not await page.get_by_text(TICKET_RE).locator("visible=true").count():
                return False
        except Exception:
            return False
        ent = self.entered_at.get(name)
        self.log(f"{name}: ⚠ '대기열 입장 정보가 유효하지 않습니다' → 예약은 안 됐어요. [순번 다시받기]를 눌러 다시 줄 서요"
                 + (f" (마지막으로 대기열을 지난 뒤 {dur(time.time() - ent)})" if ent else "") + ".")
        try:
            await page.get_by_text(REQUEUE_RE).first.click(timeout=1000, no_wait_after=True, force=True)
        except Exception:
            try:
                await page.evaluate("(p) => { const r = new RegExp(p); for (const a of document.querySelectorAll('a,button')) "
                                    "if (r.test(a.textContent || '')) { a.click(); return true; } return false; }", REQUEUE_RE.pattern)
            except Exception:
                pass
        # 34차: 누른 뒤 입구로 넘어가기 전에 돌아가면 예약 화면에서 헛되이 찾느라 1.2초를 썼다(가짜 서버 +30.9 → 입구 누름 +32.2)
        # → 입구로 넘어갈 때까지 잠깐(최대 0.5초) 보고, 안 넘어가면 입구 주소로 바로 간다
        t0 = time.time()
        while time.time() - t0 < 0.5 and not waiting_kind(page.url):
            await asyncio.sleep(0.02)
        if not waiting_kind(page.url):
            await self.goto_gate(name, page, "입장권 무효")
        self.entered_at.pop(name, None)
        self.ticket_end.pop(name, None)
        telegram_bg("❌ 대기열 입장권(20분)이 만료돼 예약이 안 됐어요. 순번을 다시 받고 계속 살펴요.", self.log)
        return True

    async def closed_notice(self, page, since, name=""):
        """since 이후에 '예약이 마감되었습니다' 안내가 떴으면 [확인]으로 닫고 True.
        브라우저 알림창(자동으로 닫힘)과 화면 안 팝업 둘 다 본다. 처음 보면 화면을 저장해 둔다."""
        at, msg = getattr(page, "_dlg_msg", (0.0, ""))
        if at >= since and CLOSED_RE.search(msg):
            await self.snapshot(name, page, "마감안내_알림창", quick=True)
            return True
        try:
            box = page.get_by_text(CLOSED_RE).locator("visible=true").first
            if not await box.count():
                return False
        except Exception:
            return False
        await self.snapshot(name, page, "마감안내_팝업", quick=True)     # [확인]을 누르기 전 모습 (기다리지 않음)
        clicked = False
        try:   # 팝업 안의 [확인] (없으면 화면 아무 [확인])
            # 네이버 마감 안내의 [확인]은 단추가 아니라 <a href="#" class="btn_bottom"><span>확인</span></a> 라서
            # 예전 방식(역할이 '단추'인 것만 찾기)으로는 한 번도 못 눌렀다 (12/4 기록 18번 '못 찾았어요').
            clicked = await page.evaluate(CLOSE_OK_JS, CLOSED_RE.pattern)
        except Exception:
            pass
        if not clicked:
            self.log(f"{name}: 마감 안내의 [확인] 단추를 못 찾았어요 (화면기록 참고).")
        return True

    async def wait_js(self, page, js, arg=None, sec=1.0, every=15):
        """화면 안 함수 js(arg)가 참을 돌려줄 때까지 화면 안에서 every ms마다 본다 (최대 sec초). 그 값(또는 False)을 돌려준다.
        Playwright wait_for_function 대신: 그건 새로 연 화면에서 처음 쓸 때 보조 스크립트를 심느라 25~70ms,
        기다리는 사이 화면이 바뀌면 130ms쯤 늦게 알아챘다 (가짜 서버 실측). 이건 화면이 바뀌면 새 화면에서 바로 다시 본다."""
        # 2026-12-11: 화면이 바뀌는 순간 바로 다시 본다 (MutationObserver, 2ms 넘게 띄워서). 바뀜이 없어도 every ms마다.
        # 예전엔 every(15)ms마다만 봐서 달력·날짜·시간 목록이 그려진 뒤 평균 7ms씩(한 번 찾는 데 3번 → 약 20ms) 늦게 알아챘다.
        src = ("async (a) => { const f = (" + js + "); const end = Date.now() + a[1]; let wake = null, last = 0; "
               "const mo = new MutationObserver(() => { if (wake) { const w = wake; wake = null; w(); } }); "
               "try { mo.observe(document, {subtree: true, childList: true, attributes: true, characterData: true}); } catch (e) {} "
               "try { for (;;) { const gap = Date.now() - last; if (gap < 2) await new Promise(r => setTimeout(r, 2 - gap)); "
               "last = Date.now(); let v = false; try { v = await f(a[0]); } catch (e) {} if (v || Date.now() >= end) return v; "
               "await new Promise(r => { wake = r; setTimeout(() => { if (wake === r) { wake = null; r(); } }, "
               "Math.max(0, Math.min(" + str(int(every)) + ", end - Date.now()))); }); } } finally { mo.disconnect(); } }")
        page._beat = time.time()        # 진척 표시 (16차)
        end = time.time() + sec
        while True:
            left = end - time.time()
            try:
                v = await asyncio.wait_for(page.evaluate(src, [arg, max(0, int(left * 1000))]), max(0.3, left + 0.5))
                if v or time.time() >= end:
                    return v
            except Exception:       # 화면이 바뀌는 중 → 새 화면이 준비되면 바로 다시 본다
                if time.time() >= end or page.is_closed() or getattr(page, "_crashed", 0):
                    return False
                await asyncio.sleep(0.005)

    async def click_sel(self, page, sel, ms=1500):
        """css로 찾은 요소를 누른다. 12/14부터 진짜 마우스 클릭 먼저(TRUSTED_CLICK), 안 되면 화면 안 누름."""
        if TRUSTED_CLICK:
            await self.fast_click(page, page.locator(sel).first, max(3000, ms), trusted=True)
            return
        try:
            if await page.evaluate(CLICK_SEL_JS, [sel, ms]):
                return
        except Exception:
            pass
        await self.fast_click(page, page.locator(sel).first, max(3000, ms))

    async def fast_click(self, page, loc, timeout=3000, trusted=None):
        """빠른 클릭: 화면 안에서 바로 누른다. 단추가 아직 꺼져 있으면(시간을 막 고른 직후의 [다음] 등) 켜질 때까지 15ms마다 본다.
        2026-12-04 05:05 기록: 예전엔 일반 클릭을 먼저 해 보고 0.7초 안에 안 되면 화면 안에서 눌렀는데,
        창이 최소화·가려져 있으면 일반 클릭은 매번 0.7초를 다 쓰고 실패했다 ([다음] 클릭 722ms, 시간 클릭까지 1946ms)."""
        if trusted is None:
            trusted = TRUSTED_CLICK
        if trusted:     # 마지막 예약 버튼: 예전처럼 진짜 클릭을 먼저 (사이트가 화면 안 클릭을 안 받아 줄 수도 있어서)
            try:
                await loc.click(timeout=min(timeout, 700), no_wait_after=True)
                return
            except Exception:
                await loc.evaluate("e => e.click()", timeout=timeout)
                return
        try:
            await loc.evaluate("""async (e, ms) => {
                const end = Date.now() + ms;
                const off = () => e.disabled || e.getAttribute('aria-disabled') === 'true'
                    || /disabled/i.test(e.getAttribute('class') || '');
                while (off() && Date.now() < end) await new Promise(r => setTimeout(r, 15));
                e.click(); }""", min(timeout, 1500), timeout=timeout)
        except Exception:
            await loc.click(timeout=timeout, no_wait_after=True)

    async def auto_one(self, name, page, cfg):
        try:
            self.watch_dialogs(name, page)      # 사이트 알림창은 내용만 기록하고 닫는다
            # 1) 예약창이 열릴 때까지 (아직 '예약오픈'이면 1초마다 새로고침, 대기열이면 차례까지 대기)
            if not await self.wait_open(name, page, True):
                return
            # 2) 날짜
            if cfg["day"]:
                got = await self.click_day(page, cfg["day"], cfg.get("month"))
                if not got:
                    self.log(f"{name}: {cfg.get('month') or ''}월 {cfg['day']}일을 달력에서 못 눌렀어요. "
                             "다른 날짜로 잘못 예약하지 않게 여기서 멈춰요 → 직접 이어서 하세요.")
                    return
                # 예전엔 날짜를 누른 뒤 늘 0.4초 쉬었다. 이미 골라져 있던 날짜면 쉬지 않고, 네이버 달력이면
                # 그 날짜가 '골라짐'으로 바뀌는 순간 + 0.1초만 기다린다. 그 밖의 달력은 예전처럼 0.4초.
                if got is True:
                    try:
                        h = await page.wait_for_function(
                            """(d) => { const cal = [...document.querySelectorAll('button[data-click-code="calendar.date"]')];
                            if (!cal.length) return 'other';
                            const s = cal.find(b => b.getAttribute('aria-pressed') === 'true' || /selected/i.test(b.className || ''));
                            if (!s) return false;
                            const leaf = [...s.querySelectorAll('*')].find(x => !x.firstElementChild && /^\\d{1,2}$/.test(x.textContent.trim()));
                            return !!leaf && leaf.textContent.trim() === String(d); }""",
                            arg=int(cfg["day"]), polling=15, timeout=1000)
                        kind = await h.json_value()
                    except Exception:
                        kind = "other"
                    await asyncio.sleep(0.1 if kind is True else 0.4)
                await self._wait_times(page, 1.5)       # 시간 목록이 그려질 때까지 (최대 1.5초)
            # 3) 시간 (안 보이면 카페 팁대로 상세정보↔예약하기 탭 전환으로 다시 불러오기)
            picked = None
            for k in range(4):
                picked = await self.click_time(page, times_for(cfg, cfg.get("month"), cfg["day"]), (),
                                               day_limit(cfg, cfg.get("month"), cfg["day"]))
                if picked:
                    break
                self.log(f"{name}: 고를 수 있는 시간이 없어요 → 탭 전환으로 다시 불러와요 ({k + 1}/3)")
                if k == 3:
                    break
                try:
                    await page.get_by_role("button", name="상세정보", exact=True).first.click(timeout=2000)
                    await asyncio.sleep(0.3)
                    await page.get_by_role("button", name="예약하기", exact=True).first.click(timeout=2000)
                    await asyncio.sleep(0.6)
                    if cfg["day"]:
                        await self.click_day(page, cfg["day"], cfg.get("month"))
                        await asyncio.sleep(0.3)
                except Exception:
                    pass
            if not picked:
                self.log(f"{name}: 원하는 시간을 못 골랐어요. 직접 확인하세요.")
                return
            self.log(f"{name}: '{picked}' 선택")
            await self.finish(name, page, cfg, picked)
        except Exception as e:
            self.log(f"{name}: 자동 진행 중단 ({e.__class__.__name__}: {str(e)[:90]}) → 직접 이어서 하세요.")
            await self.snapshot(name, page, "자동진행중단")

    async def finish(self, name, page, cfg, picked, retries=FINAL_RETRIES):
        """시간을 고른 뒤: 다음 → '네' 채우기 → (켜 두었으면) 마지막 버튼.
        돌려주는 값: 'ready'(직접 누르기), 'booked', 'pressed'(눌렀는데 완료 확인 못 함), 'other'(다른 창이 이미 누름).
        마지막 버튼을 누르기 전에 실패하면 예외를 그대로 올린다."""
        # 35차: 바로 보낸 요청은 이 화면 안에서 보내는 중이라, [다음]으로 화면이 넘어가면 응답을 못 받는다(가짜 서버: 예약은 됐는데
        # 결과를 잃고 화면에선 '마감'). → [다음]을 누르기 전에 그 결과를 본다 (보통 신호 뒤 0.6초 안, 요청 시간초과 1.5초).
        # 됐으면 끝, 같은 시간이 '마감(RT47)'이면 누르지 않고 다음으로, 그 밖이면 예전처럼 화면에서 이어 누른다.
        if getattr(page, "_fire", None) is not None:
            t_f = time.time()
            r0 = await self.fire_result(page, FIRE_WAIT)
            if r0 and r0.get("bookingId"):
                return self.fire_booked(name, page, r0)
            page._fire = None
            if r0 and picked in (r0.get("closed") or []):
                raise SlotClosed("바로 보낸 요청이 '마감'")
            if time.time() - t_f > 0.05:
                self.log(f"{name}: (바로 보내기) 결과를 {time.time() - t_f:.2f}초 기다린 뒤 화면에서 이어 눌러요.")
        # 단계별 시간 (ms): 새로고침 → 화면 확인·시간 클릭 → [다음] → 예약 화면 → '네' 채우기 → 예약 버튼 → 결과
        steps = []
        found = self.t_found_by.pop(name, None)
        if found and time.time() - found[1] < 10:
            if len(found) > 4 and found[4] is not None:
                steps.append(("가벼운 새로고침 시작→전체 새로고침 시작", found[4]))
            steps += [(f"{found[2] or '?'} 새로고침", found[3]), ("화면 확인·시간 클릭", found[1] - found[0])]
        mark = [time.time()]

        def step(label):
            now_ = time.time()
            steps.append((label, now_ - mark[0]))
            mark[0] = now_
            page._beat = now_       # 진척 표시 (16차)
        self._steps = steps
        try:
            return await self._finish(name, page, cfg, picked, step, retries)
        finally:
            if steps:
                self.log(f"{name}: ⏱ 단계별 시간 — " + " → ".join(f"{k} {v * 1000:.0f}ms" for k, v in steps))

    async def _finish(self, name, page, cfg, picked, step, retries=FINAL_RETRIES):
        # 4) 다음
        t_next = time.time()
        # 인원 칸 확인(QTY_JS)과 [다음] 표시를 한 번에 (따로 물으면 화면 왕복이 한 번 더: 12/12)
        self.track_net(page)
        try:
            qty, marked = await page.evaluate(QTY_MARK_JS, [r"^\s*다음\s*(단계)?\s*$", "data-nbk-next"])
        except Exception:
            qty, marked = "ok", False

        async def click_next(again=False):
            nonlocal marked
            if again:       # 다시 누를 때: 그 사이 화면이 다시 그려져 표시가 없어졌을 수 있다 → 다시 표시
                try:
                    marked = await page.evaluate(MARK_BTN_JS, [r"^\s*다음\s*(단계)?\s*$", "data-nbk-next"])
                except Exception:
                    marked = False
            if marked:
                await self.click_sel(page, "[data-nbk-next]", 1500)
            else:
                # 다시 누를 때 [다음]이 화면에 없으면 화면이 바뀐 것 → 오래(5초+5초) 찾지 않고 1초만 (14차 훈련: 10초 멈춤)
                await self.fast_click(page, page.get_by_role("button", name=re.compile(r"^\s*다음\s*(단계)?\s*$"))
                                      .locator("visible=true").first, 1000 if again else 5000)
        # 화면에 원래 있던 오류 비슷한 글자는 빼고 누른 뒤 새로 뜬 안내만 보려고 표시 (따로 돌려 누르기를 늦추지 않음)
        asyncio.ensure_future(self._mark_err(page))
        if qty == "plus":
            self.log(f"{name}: 인원이 0명이라 [다음]이 꺼져 있었어요 → 1명으로 올렸어요.")
            await self.wait_js(page, """() => { const b = [...document.querySelectorAll('button')].find(b =>
                /^\\s*다음\\s*(단계)?\\s*$/.test(b.innerText || '')); return !!b && !b.disabled; }""", None, 0.5)
            try:        # 화면이 다시 그려져 표시해 둔 [다음]이 바뀌었을 수 있다 → 다시 표시
                marked = await page.evaluate(MARK_BTN_JS, [r"^\s*다음\s*(단계)?\s*$", "data-nbk-next"])
            except Exception:
                marked = False
            step("인원 1명")
        await click_next()
        step("[다음] 클릭")
        errs = 0
        # 5) 예약 화면([동의하고 예약하기])이 뜰 때까지. 그 사이 '마감' 안내가 뜨면 15초를 다 기다리지 않고 바로 포기
        #    (2026-11-30 22:24~22:28 기록: 빈자리 발견 → 15초 기다리다 실패를 16번, 한 번에 18초씩 잃음)
        #    화면 안에서 30ms마다 글자를 보고 나타나는 즉시 알려 준다 (예전: 파이썬에서 0.1초마다 두 번씩 물어봄)
        seen_js = """([f, c, e]) => { const h = location.hostname || '';
            if (h.startsWith('waiting.') || h.startsWith('nid.')) return 'bounce';
            const t = document.body ? document.body.innerText : '';
            if (new RegExp(c).test(t)) return 'closed'; if (new RegExp(f).test(t)) return 'final';
            if ((""" + ERR_JS + """)([e, false, false])) return 'err'; return false; }"""
        # 고른 시간이 회색(선택 불가)이 되거나 [다음]이 꺼진 채 날짜 선택 화면에 남아 있으면 그 사이 다른 사람이
        # 가져간 것 → 15초를 다 기다리지 않고 바로 포기 (2026-12-04 05:05 '오후 1:30': 05:06:00 화면에선 이미 회색인데
        # 15초를 기다리는 동안 다른 시간을 못 봤다). 화면이 넘어가는 순간의 착각을 막으려고 두 번 연달아 보일 때만.
        gone_js = """(t) => {
            const btns = [...document.querySelectorAll('button')];
            const next = btns.find(b => /^\\s*다음\\s*(단계)?\\s*$/.test(b.innerText || ''));
            if (!next) return false;                         // 날짜 선택 화면을 벗어남
            const off = next.disabled || /disabled/i.test(next.className);
            const slot = btns.find(b => (b.innerText || '').trim().startsWith(t));
            const grey = !!slot && (slot.disabled || /unselectable|disabled/i.test(slot.className));
            return off || grey ? (grey ? 'grey' : 'next_off') : false; }"""
        pick_time = picked.split(" ", 1)[1] if " " in picked else picked     # '12/4 오후 1:30' → '오후 1:30'
        gone_n, graced = 0, False
        reclicked = False
        end = time.time() + 15
        while True:
            crash_check(page)
            seen = await self.wait_js(page, seen_js, [FINAL_RE.pattern, CLOSED_RE.pattern, ERR_RE.pattern], 0.25) or None
            if seen == "final":
                break
            # 화면 안에서 입구·로그인 주소를 봤으면 page.url이 아직 예약 화면이어도 튕긴 것 (14차 훈련: page.url이 늦게 바뀜)
            bk = (await self.bounced_now(page) if seen == "bounce" else
                  bounce_kind(page.url) if seen is None else None)
            if bk:
                raise GateBounce(f"[다음]을 눌렀더니 {bk} 화면으로 넘어갔어요")
            if seen == "closed" or await self.closed_notice(page, t_next, name):
                if seen == "closed":
                    await self.closed_notice(page, t_next, name)    # 화면 저장 + [확인]
                raise SlotClosed("다음 단계에서 '예약이 마감되었습니다'")
            err = await self.site_error(page, t_next)
            if err:
                # 그 오류 글자가 [다음] 오류가 아니라 튕겨 간 입구의 오류 화면('서비스 접속이 원활하지 않습니다')일 수 있다.
                # 12/14 14차 훈련: 화면은 이미 입구(오류 화면)인데 page.url이 아직 예약 화면이라 튕김을 못 알아채고, 없는 [다음]을
                # 다시 누르려다 10초(찾기 5초+누르기 5초) 멈춰 그동안 [예약하기]를 못 눌렀다 → 다시 누르기 전에 화면 안 주소로 확인.
                bk = await self.bounced_now(page)
                if bk:
                    raise GateBounce(f"[다음]을 눌렀더니 {bk} 화면으로 넘어갔어요")
                # '일시적인 오류' 안내 → [확인]으로 닫고 [다음]을 다시 (예전: 예약 화면을 15초 기다리다 실패, 그 시간은 60초 건너뜀)
                errs += 1
                if errs == 1:
                    await self.snapshot(name, page, "다음오류", quick=True)
                if errs > ERR_TRIES:
                    raise SiteError(f"[다음]을 {errs}번 눌렀는데 계속 '{err[:30]}'")
                self.log(f"{name}: [다음] 뒤 '{err[:40]}' 안내 → 닫고 [다음]을 다시 눌러요 ({errs}/{ERR_TRIES}).")
                await asyncio.sleep(0.05)       # 닫힌 안내가 사라질 틈
                t_next = time.time()
                try:
                    await click_next(True)
                except Exception:
                    pass
                end = time.time() + 15
                continue
            if time.time() - t_next >= 0.5:
                try:
                    gone = await page.evaluate(gone_js, pick_time)
                except Exception:
                    gone = False        # 화면이 넘어가는 중
                # [다음] 요청이 아직 응답 중이면 회색·꺼짐이어도 그 응답을 기다린다 (그 요청이 자리를 잡았을 수 있고,
                # 여기서 그만두고 다른 시간을 누르면 이 요청의 늦은 응답이 다른 시간의 결과로 보인다)
                waiting_resp = self.click_pending(page, t_next)
                gone_n = gone_n + 1 if gone and not waiting_resp else 0
                if (not gone and not reclicked and time.time() - t_next >= 1.5 and not waiting_resp
                        and time.time() - getattr(page, "_net_done", 0.0) >= 0.3):
                    # 1.5초가 지나도 [다음]이 켜진 채 그대로면 화면 안 클릭이 안 먹은 것일 수 있다 → 일반 클릭으로 한 번 더
                    # (누른 직후 보낸 요청이 아직 응답 중이면 누름은 먹은 것 → 다시 누르지 않는다. 같은 요청이 두 개가 되면
                    #  늦게 온 응답이 그 뒤 고른 다른 시간의 결과로 보인다: 12/13 13차 훈련)
                    reclicked = True
                    try:
                        nxt = page.get_by_role("button", name=re.compile(r"^\s*다음\s*(단계)?\s*$")).locator("visible=true").first
                        if await nxt.count() and await nxt.is_enabled():
                            await nxt.click(timeout=1500, no_wait_after=True)
                            self.log(f"{name}: [다음] 뒤 화면이 그대로라 한 번 더 눌렀어요.")
                    except Exception:
                        pass
                if gone_n >= 2:
                    await self.snapshot(name, page, "다음뒤회색", quick=True)
                    raise SlotClosed("[다음]을 눌렀는데 그 시간이 회색이 됐어요" if gone == "grey"
                                     else "[다음]을 눌렀는데 [다음]이 꺼졌어요")
            if time.time() > end and self.net_pending(page, t_next) and time.time() - t_next < NET_WAIT_MAX:
                end = time.time() + 1       # [다음] 뒤 사이트 요청이 아직 응답 중(붐벼서 느림) → 더 기다린다
                if not getattr(page, "_slow_told", 0) > t_next:
                    page._slow_told = time.time()
                    self.log(f"{name}: [다음] 뒤 응답이 아주 느려요 ({time.time() - t_next:.0f}초째) → 응답을 더 기다려요.")
            elif time.time() > end and not graced and time.time() - getattr(page, "_net_done", 0.0) < 1.5:
                # 늦은 응답이 방금 왔다 → 다음 화면이 그려질 틈을 한 번 더 준다 (16차: 16초 걸린 응답이 온 지 0.15초 만에
                # '예약 화면이 15초 안에 안 떴어요'로 그 시간을 60초 건너뜀 — 1초씩 늘리던 기다림이 마침 끝나는 순간이었다)
                graced, end = True, time.time() + 1.5
            if time.time() > end:
                await self.snapshot(name, page, "예약화면안뜸", quick=True)
                raise TimeoutError(f"예약 화면이 15초 안에 안 떴어요 (지금 화면: {page.url[:60]})")
        step("예약 화면 뜸")
        page._yes_diag = None
        n = await self.answer_yes(page)     # 질문 칸이 그려질 틈·'네' 뒤 새 질문은 화면 안에서 기다린다
        step(f"'네' 채우기({n}칸" + (f": {page._yes_diag}" if page._yes_diag else "") + ")")
        final = page.get_by_text(FINAL_RE).first
        if not cfg.get("submit"):
            try:
                await final.scroll_into_view_if_needed(timeout=2000)     # 사람이 바로 누를 수 있게 보여 준다
            except Exception:
                pass
            self.log(f"{name}: ✅ 준비 끝! 추가 질문 '네' {n}칸 입력. [동의하고 예약하기]만 직접 누르세요.")
            self.ui.q.put(("ready", f"{name} 창: {picked}"))
            return "ready"
        # 마지막 버튼까지 자동: 여러 창 중 먼저 온 한 창만 누른다 (중복 예약 방지).
        # 다른 창이 누르고 결과를 보는 중이면 기다렸다가, 그 창이 '마감'으로 놓치면 이 창이 바로 누른다.
        # (예전엔 바로 '그대로 둬요'로 끝나서, 가짜 서버 시험에서 앞 창이 놓친 뒤 준비된 이 창이 아무것도 안 했다)
        # 15차: 예전엔 SUBMIT_WAIT_SEC(15초)가 지나면 이 창은 아예 그만뒀다. 앞 창은 예약 응답을 NET_WAIT_MAX(60초)까지 기다리므로,
        # 응답이 아주 느리다 결국 '마감'이면 앞 창 혼자 남았다(가짜 서버 t15_slowbook_fail: 두 창이 15.6초에 그만둠).
        # → 앞 창이 결과를 보는 동안은 SUBMIT_WAIT_MAX까지 계속 기다리다 놓치는 순간 누르고, 그래도 길면 이 시간을 놓고 다시 찾는다.
        # 16차: 앞 창이 굳어(먹통) SUBMIT_STALE_SEC 넘게 아무 진척이 없으면 그 창을 더 기다리지 않고 이 창이 대신 누른다.
        # (예전: 굳은 창은 결과를 영영 못 봐서 차례를 안 놓았고, 다른 창들은 기다리다 끝났다)
        # 18차: 앞 창이 놓쳐 차례가 비는 순간 여러 창이 기다리고 있었다면 더 원하는 시간(원하는 시간 칸의 앞쪽)을 노리는 창부터 누른다.
        # (예전: 먼저 깬 창이 눌러서, 가짜 서버 t15_slowbook_fail 화면 리허설에서 15:30을 노리던 창 대신 16:00 창이 눌러 16:00 예약)
        # 양보는 그 창이 진척이 있을 때(굳지 않음)만, 비는 순간마다 최대 FINAL_YIELD_SEC.
        told, slow_told, t_wait0, took = False, False, time.time(), None
        rank, waiters, yield_at = self.slot_rank(cfg, picked), self.__dict__.setdefault("final_wait", {}), None
        try:
            while True:
                page._beat = time.time()        # 이 창은 기다리는 중일 뿐 굳은 게 아님 (다른 창이 이 시간을 가로채지 않게)
                waiters[name] = (rank, picked)
                async with self.submit_lock:
                    if self.booked_by:
                        self.log(f"{name}: 다른 창({self.booked_by})이 예약을 마쳐서 이 창은 그대로 둬요.")
                        return "other"
                    holder = self.submitted
                    if holder and holder != name and self.stuck(holder, SUBMIT_STALE_SEC):
                        took, holder = (holder, getattr(self, "submitted_slot", "")), None
                    if not holder:
                        bad = getattr(self, "bad_slots", {})
                        better = sorted((r, n, sl) for n, (r, sl) in list(waiters.items())
                                        if n != name and r < rank and not self.stuck(n, 2.0) and bad.get(sl, 0) <= time.time())
                        if better and (yield_at is None or time.time() - yield_at < FINAL_YIELD_SEC):
                            if yield_at is None:
                                yield_at = time.time()
                                self.log(f"{name}: 차례가 비었는데 더 원하는 시간({better[0][2]})을 노리며 기다리던 "
                                         f"{better[0][1]} 창이 있어서 그 창이 먼저 눌러요.")
                            holder = better[0][1]
                        else:
                            if bad.get(picked, 0) > time.time():
                                # 이 시간을 고른 뒤 다른 창이 같은 시간에서 '마감'을 받았다 → 헛누르지 않고 다음 시간으로.
                                # 19차: 나눠 노리기에서도 두 창이 같은 시간에 있을 수 있다(굳은 창 이어받기 등). 예전엔 같은 방식(OPEN_SAME_SLOT)일
                                # 때만 봐서, 마감된 시간을 또 눌러 응답이 느린 판에서 19초를 잃었다 (t15_slowbook_fail)
                                raise SlotClosed(f"다른 창이 같은 시간({picked})에서 '마감'을 받았어요")
                            self.submitted, self.submitted_slot = name, picked
                            if took:
                                self.crash_submitted = (took[0], took[1], "예약 버튼을 누르는 중에 굳었어요")
                            break
                    else:
                        yield_at = None
                    other = holder
                if not told:
                    told = True
                    self.log(f"{name}: 다른 창({other})이 예약을 누르는 중이라 결과를 기다려요 (그 창이 놓치면 바로 눌러요).")
                if not self.running.is_set():
                    self.log(f"{name}: 다른 창({other})이 예약을 눌러서 이 창은 그대로 둬요.")
                    return "other"
                waited = time.time() - t_wait0
                if waited > SUBMIT_WAIT_SEC and not slow_told:
                    slow_told = True
                    self.log(f"{name}: 다른 창({other})의 예약 결과가 아직 안 왔어요 ({waited:.0f}초째, 응답이 아주 느림) → 그만두지 않고 "
                             f"계속 기다려요 (그 창이 놓치면 바로 눌러요).")
                if waited > SUBMIT_WAIT_MAX:
                    raise SiteError(f"다른 창({other})이 예약 결과를 {waited:.0f}초째 기다리는 중 → 이 시간은 잠깐 놓고 다시 찾아요")
                await asyncio.sleep(0.02)
        finally:
            if waiters.get(name, (None, None))[1] == picked:
                waiters.pop(name, None)
        if took:
            self.log(f"{name}: ⚠ {took[0]} 창이 예약 버튼 차례를 받은 뒤 {SUBMIT_STALE_SEC:g}초 넘게 아무 반응이 없어요(화면이 굳음) → "
                     f"더 기다리지 않고 이 창이 대신 눌러요. (그 창 예약이 실제로 됐다면 '이미 예약' 안내가 떠요)")
            if self.trace:
                self.trace.note(name, f"{took[0]} 창 굳음 → 대신 누름")
        if told:
            step("다른 창 결과 기다림")
        # 35차: 바로 보낸 요청의 결과를 보고 누른다 (보내는 중이면 끝날 때까지, 요청 시간초과 3초 안). 두 번 예약 요청이 가지 않게.
        if getattr(page, "_fire", None) is not None:
            rf = await self.fire_result(page, FIRE_WAIT)
            if rf and rf.get("bookingId"):
                if self.submitted == name:
                    self.submitted = None
                step("바로 보내기 결과 기다림")
                return self.fire_booked(name, page, rf)
            page._fire = None
            if rf and picked in (rf.get("closed") or []):
                if self.submitted == name:
                    self.submitted = None
                raise SlotClosed("바로 보낸 요청이 '마감'")
            step("바로 보내기 결과 기다림")
        try:        # 화면 안에서 바로 찾아 표시 (Playwright로 찾으면 새 화면에서 처음이라 40~70ms 더 걸렸다)
            marked = await page.evaluate(MARK_BTN_JS, [FINAL_RE.pattern, "data-nbk-final"])
        except Exception:
            marked = False
        if marked:
            btn = page.locator("[data-nbk-final]").first
        else:
            btn = page.get_by_role("button", name=FINAL_RE).locator("visible=true").first
            if not await btn.count():
                btn = final
        # 단추 글자는 기록용이라 기다리지 않는다. 예전엔 화면 맞춤(scroll)·글자 읽기·일반 클릭 시도로
        # 누르기 전에 2초를 썼다 (2026-12-04 10:27·10:41: [동의하고 예약하기] 클릭 2092·2246ms → 둘 다 '마감').
        label = "동의하고 예약하기"
        done = False
        try:        # 누르기 전부터 화면에 있던 '필수 …' 글자 상자는 표시해 둔다 (누른 뒤 새로 뜬 안내만 보려고)
            await page.evaluate(REQUIRED_JS, [REQUIRED_RE.pattern, True])
        except Exception:
            pass
        asyncio.ensure_future(self._mark_err(page))     # 기다리지 않음 (화면 안에서 누르기보다 먼저 처리됨)
        errs, dup = 0, ""
        self.track_net(page)
        for attempt in range(1 + retries):
            if not attempt:
                page._final_shape, page._cap_final = [], time.time()      # (연구용) 마지막 버튼 요청의 모양을 남긴다
                asyncio.ensure_future(self._log_final_shape(name, page))
                asyncio.ensure_future(self._log_direct_research(name, page, picked, time.time()))
            t_press = page._beat = time.time()     # (진척 표시: 누르는 동안 다른 창이 굳은 것으로 보지 않게)
            # 화면 안 클릭으로 바로 누른다. 같은 날 기록에서 일반 클릭은 매번 0.7초 시간초과였고,
            # 화면 안 클릭 뒤 0.1초 만에 사이트 응답('마감' 안내)이 와서 예약 요청이 실제로 가는 것을 확인했다.
            if marked:
                await self.click_sel(page, "[data-nbk-final]", 5000)
            else:
                await self.fast_click(page, btn, 5000)
            step(f"[{label}] 클릭" + (f"(다시 {attempt})" if attempt else ""))
            self.log(f"{name}: 🟢 [{label}] 눌렀어요 ({picked})" + (f" — 다시 {attempt}번째" if attempt else "")
                     + ". 결과 확인 중…")
            closed, bounced, graced = False, None, False
            until = time.time() + 10
            fixes = 0
            rejected, dup_again = None, 0
            self.track_net(page)
            while True:
                crash_check(page)
                if time.time() >= until:
                    # 예약 요청이 아직 응답 중(붐벼서 느림)이거나 보안문자를 사람이 푸는 중이면 더 기다린다 (예전: 10초에 그만둠)
                    if self.net_pending(page, t_press) and time.time() - t_press < NET_WAIT_MAX:
                        if not getattr(page, "_slow_told", 0) > t_press:
                            page._slow_told = time.time()
                            self.log(f"{name}: 예약 응답이 아주 느려요 ({time.time() - t_press:.0f}초째) → 결과를 더 기다려요.")
                        until = time.time() + 1
                    elif not graced and time.time() - getattr(page, "_net_done", 0.0) < 1.5:
                        # 늦은 응답이 방금 왔다 → 결과 화면(완료·마감 안내)이 그려질 틈을 한 번 더 준다 (16차, [다음]과 같은 경우)
                        graced, until = True, time.time() + 1.5
                    elif await self.captcha_seen(name, page) and time.time() - t_press < 600:
                        until = time.time() + 2
                    else:
                        break
                await self.wake_wait(page, 0.1)     # 0.1초마다 보되, 응답·알림창·주소 바뀜이 오면 바로 본다
                try:
                    if await self.closed_notice(page, t_press, name):
                        closed = True
                        break
                    if await self.ticket_bad(name, page):
                        bounced = "대기열(입장권 만료)"
                        break
                    bounced = bounce_kind(page.url)
                    if bounced:
                        # 예약 요청이 입구·로그인으로 튕김 → 예약은 안 된 것 (예전엔 '/request가 아니면 완료'로 봐서 가짜 '예약 완료'가 날 수 있었다)
                        break
                    u = page.url
                    # 39차 (12/15 02:38 실제): 화면이 예약 화면을 벗어났다고 '완료'로 알렸는데 예약은 안 돼 있었다.
                    # → 네이버가 이 누름의 예약 요청에 예약 번호를 돌려줬을 때만 완료. 거절(Duplicated 등)이면 완료가 아니다.
                    #   (예약 요청을 볼 수 없는 화면에서만 예전처럼 화면으로 판단)
                    v, code = self.submit_verdict(page, t_press)
                    if v == "ok":
                        done = True
                        break
                    if v == "err" and code == "Duplicated" and dup_again < 2:
                        # 12/16 11:48 실제: '이전에 요청하신 예약을 처리 중입니다 … 다시 시도해 주세요' (바로 앞 요청과 겹침)
                        # → 예약은 안 된 것. 안내를 닫고 잠깐 뒤 다시 누른다 (2번까지)
                        dup_again += 1
                        self.log(f"{name}: [{label}] 요청이 '이전 요청 처리 중'으로 거절됐어요 → 안내를 닫고 다시 눌러요 ({dup_again}/2).")
                        await asyncio.sleep(0.7)
                        try:
                            await page.evaluate(ERR_JS, [r"이전에\s*요청하신|처리\s*중입니다", False, True])
                        except Exception:
                            pass
                        t_press = time.time()
                        if marked:
                            await self.click_sel(page, "[data-nbk-final]", 5000)
                        else:
                            await self.fast_click(page, btn, 5000)
                        step(f"'처리 중' 뒤 다시 누름({dup_again})")
                        until = time.time() + 10
                        continue
                    if v == "err" and code != "RT47":
                        # (예전: 여기서 낸 SiteError가 아래 except에 먹혀 10초 동안 같은 줄만 100번 넘게 찍고 '완료 화면 안 보임'으로 알렸다)
                        rejected = code
                        break
                    left_page = "/request" not in u and not ITEM_PAGE_RE.search(u)
                    if left_page or await page.get_by_text(DONE_RE).count():
                        if v == "unknown" or (v is None and not getattr(page, "_submits", None)):
                            done = True         # 예약 요청을 볼 수 없거나 모르는 모양 → 예전처럼 화면으로
                            break
                        if v is None and not left_page:
                            done = True         # '예약 완료' 글자가 실제로 보임
                            break
                        if not left_page:
                            done = True         # (응답 내용은 못 읽었지만) '예약 완료' 글자가 실제로 보임
                            break
                        # 요청이 아직 응답 중이거나, 응답을 못 읽었거나, 이 누름의 요청이 없는데 화면만 넘어감 → 완료로 보지 않는다.
                        # 넘어간 화면에 '예약 완료' 글자가 뜨면 완료, 2초 안에 안 뜨면 '확인 필요'로 알린다.
                        if await page.get_by_text(DONE_RE).count():
                            done = True
                            break
                        if v != "wait" and time.time() - t_press > 2:
                            break
                    err = await self.site_error(page, t_press, dup=True)
                    if err and DUP_RE.search(err):
                        dup = err           # '이미 예약하신 내역이 있습니다' → 앞서 누른 것이 된 것. 더 누르지 않는다
                        await self.snapshot(name, page, "이미예약안내", quick=True)
                        break
                    if err:
                        # 오류 글자가 튕겨 간 입구·로그인 화면의 것일 수 있다 (page.url이 아직 못 따라옴) → 다시 누르기 전에 확인.
                        # 예전엔 없는 예약 버튼을 찾느라 최대 10초 멈췄다 (14차 훈련, [다음] 쪽과 같은 경우)
                        bounced = await self.bounced_now(page)
                        if bounced:
                            break
                        # '일시적인 오류' → [확인]으로 닫고 다시 누른다 (예전: 10초 기다린 뒤 '완료 화면 안 보임'으로 모두 멈춤)
                        errs += 1
                        if errs == 1:
                            await self.snapshot(name, page, "예약오류안내", quick=True)
                        if errs > ERR_TRIES_FINAL:
                            break
                        self.log(f"{name}: [{label}] 뒤 '{err[:40]}' 안내 → 닫고 다시 눌러요 ({errs}/{ERR_TRIES_FINAL}).")
                        # 닫힌 안내가 사라질 틈만 두고 바로 다시 누른다. 12/13 훈련: 예전엔 0.1·0.2·0.3초씩 늦춰 오류 3번이면
                        # 0.6초를 더 써서, 남아 있던 자리를 다른 사람이 먼저 가져갔다 (다시 누르기는 응답이 온 뒤라 1초에 3~4번 넘지 않음).
                        await asyncio.sleep(0.05)
                        await self._mark_err(page)
                        t_press = time.time()
                        if marked:
                            await self.click_sel(page, "[data-nbk-final]", 5000)
                        else:
                            await self.fast_click(page, btn, 5000)
                        step(f"오류 뒤 다시 누름({errs})")
                        until = time.time() + 10
                        continue
                    # '필수 항목을 선택해 주세요' → 예약이 안 됐다. [확인] 누르고 '네'를 다시 채워 한 번 더 누른다
                    at, msg = getattr(page, "_dlg_msg", (0.0, ""))
                    need = (at >= t_press and REQUIRED_RE.search(msg)) or (
                        "/request" in page.url and await page.evaluate(REQUIRED_JS, [REQUIRED_RE.pattern, False]))
                    if need and fixes < 2:
                        fixes += 1
                        await self.snapshot(name, page, "필수항목안내", quick=True)
                        m = await self.answer_yes(page)
                        self.log(f"{name}: '필수 항목' 안내가 떴어요 → '네' {m}칸 더 채우고 [{label}]를 다시 눌러요.")
                        t_press = time.time()
                        if marked:
                            await self.click_sel(page, "[data-nbk-final]", 5000)
                        else:
                            await self.fast_click(page, btn, 5000)
                        step(f"필수 항목 채우고 다시 누름({m}칸)")
                        until = time.time() + 10
                except Exception:
                    pass
            if rejected:
                step(f"결과: 거절 ({rejected})")
                self.log(f"{name}: [{label}] 요청을 네이버가 거절했어요 ({rejected}) → 예약 안 됨. 다시 찾아요.")
                if self.submitted == name:
                    self.submitted = None
                raise SiteError(f"[{label}] 요청이 거절됨 ({rejected})")
            if bounced:
                step(f"결과: {bounced} 화면으로 넘어감")
                if self.submitted == name:      # (굳었다 풀린 창이 다른 창의 차례를 지우지 않게: 16차)
                    self.submitted = None
                raise GateBounce(f"[{label}]를 눌렀더니 {bounced} 화면으로 넘어갔어요")
            step("결과: " + ("완료" if done else "마감 안내" if closed else "이미 예약 안내" if dup else
                             f"오류 {errs}번" if errs > ERR_TRIES_FINAL else "확인 못 함"))
            if errs > ERR_TRIES_FINAL and not done and not dup:
                # 계속 '일시적인 오류': 예약은 안 된 것(됐다면 다시 눌렀을 때 '이미 예약' 안내가 뜸) → 날짜 화면부터 다시
                if self.submitted == name:
                    self.submitted = None
                raise SiteError(f"[{label}]를 {errs}번 눌렀는데 계속 오류 안내")
            if not closed:
                break
            # '선택한 일정의 예약이 마감되었습니다' → [확인] 눌렀음. 아직 예약 화면이면 한 번 더 눌러 본다
            if attempt >= retries:
                break
            self.log(f"{name}: '예약이 마감되었습니다' 안내 → [확인] 누르고 다시 시도해요 ({attempt + 1}/{retries}).")
            await asyncio.sleep(0.2)
            try:
                marked = await page.evaluate(MARK_BTN_JS, [FINAL_RE.pattern, "data-nbk-final"])
                if not marked:
                    btn = page.get_by_role("button", name=FINAL_RE).locator("visible=true").first
                    if not await btn.count():
                        btn = page.get_by_text(FINAL_RE).first
                        if not await btn.count():
                            break       # 예약 화면이 사라짐 → 아래에서 마감으로 처리
            except Exception:
                break
        if not done and closed:
            # 예약은 안 됐으니 중복 예약 걱정 없음 → 다시 감시할 수 있게 풀어 준다
            if self.submitted == name:
                self.submitted = None
            raise SlotClosed(f"[{label}]를 {1 + attempt}번 눌렀지만 계속 '마감'" if attempt else
                             f"[{label}]를 눌렀더니 '마감'")
        if dup and not done:
            self.booked_by = name       # 다른 창도 더 누르지 않게
            if self.trace:
                self.trace.mark(name, "이미 예약 안내")
            self.log(f"{name}: ⚠ '{dup[:50]}' 안내가 떴어요. 앞서 누른 예약이 실제로는 된 것 같아요 → 네이버 예약 내역을 꼭 확인하세요.")
            self.ui.q.put(("ready", f"{name} 창: {picked} (이미 예약 안내 — 내역 확인)"))
            return "dup"
        if done:
            self.booked_by = name
            if self.trace:
                self.trace.mark(name, "예약 완료")
            self.log(f"{name}: 🎉 예약 신청 완료 ({picked}). 네이버 예약 내역에서 확인하세요.")
            self.ui.q.put(("booked", f"{name} 창: {picked}"))
            return "booked"
        await self.snapshot(name, page, "완료화면안보임")
        self.log(f"{name}: 버튼은 눌렀는데 완료 화면이 안 보여요. 창을 직접 확인하세요.")
        self.ui.q.put(("ready", f"{name} 창: {picked} (확인 필요)"))
        return "pressed"

    # ---------- 취소표 잡기 ----------
    CATCH_ORDER = ("크롬", "엣지", "웨일")      # 취소표 잡기에 쓸 창 고르는 순서

    async def catch(self, cfg, interval):
        """예약창 하나만 N초마다 새로고침하며 원하는 날짜·시간에 빈자리가 생기면 바로 진행한다.
        열린 창이 없으면 하나(크롬 → 엣지 → 웨일 순)만 열고, 여러 개 열려 있으면 그중 하나만 쓴다."""
        self.running.set()
        try:
            page = await self.catch_page(cfg.get("url") or DEFAULT_URL)
        except Exception:
            page = None
        if page is None:
            self.log("취소표 잡기에 쓸 예약창을 못 열었어요. [1. 브라우저 3개 열기]로 열어 보세요.")
            self.running.clear()
            self.ui.q.put(("idle", None))
            return
        # 로그인부터: 안 돼 있으면 로그인할 때까지 기다렸다가 시작
        if not await self.ensure_login(page[0], page[1], cfg.get("url") or DEFAULT_URL):
            if self.running.is_set():
                self.log(f"{page[0]} 창이 닫혀서 취소표 잡기를 시작하지 않았어요.")
            else:
                self.log("취소표 잡기를 멈췄어요. (로그인 전)")
            self.running.clear()
            self.ui.q.put(("idle", None))
            return
        self.ui.q.put(("catching", page[0]))
        self.queued.clear()
        self.gate_at.clear()
        self.gate_tries.clear()
        self.submitted = None
        self.caught = None
        self.booked_by = None
        self.crash_submitted = None
        self.open_end = None
        self.chasing = {}
        self.heir_on, self.heir_out = None, set()     # (21차: 앞 오픈런에서 넘겨준 창도 다시 쓸 수 있게)
        self.bad_slots = {}          # 진행에 실패한 '날짜 시간' → 다시 볼 시각
        self.soft_slow_only, self.soft_fast_fail = False, 0     # 가벼운 새로고침 빠른 길을 다시 써 본다
        self.catch_lock = asyncio.Lock()
        interval = max(CATCH_MIN_SEC, interval)
        days = ", ".join(f"{m or ''}{'/' if m else ''}{d}" for m, d in cfg["days"]) or "화면에 보이는 날짜"
        self.log(f"🔎 취소표 잡기 시작: {days} · {', '.join('아무거나' if t == '*' else t for t in cfg['times'][:4])}"
                 f"{' …' if len(cfg['times']) > 4 else ''}{until_text(cfg)} · {page[0]} 창 하나를 {interval:g}초마다 새로고침"
                 + (" · 빈자리가 나면 마지막 버튼까지 자동" if cfg["submit"] else " · 빈자리가 나면 마지막 버튼 직전까지"))
        keep_awake(True)
        try:
            await self.catch_one(page[0], page[1], cfg, interval, 0)
        finally:
            keep_awake(False)
            if self.caught is None:
                self.log("취소표 잡기를 멈췄어요. (브라우저 창은 그대로 있어요)" if not self.running.is_set()
                         else f"{page[0]} 예약창이 닫혀서 취소표 잡기를 멈췄어요.")
            self.running.clear()
            self.ui.q.put(("idle", None))

    # ---------- 오픈런 (오픈 시각부터 모든 창이 함께 찾기) ----------
    async def open_run(self, open_ts, cfg):
        """오픈 시각(서버 시각 open_ts)부터 열린 창 모두로 원하는 날짜·시간을 찾아 예약까지 진행한다.
        창마다 첫 새로고침은 open_offsets (창 3개: 정시 -early·+0.01·+0.10초), 처음 5초는 창마다 0.5초, 그 뒤 1초마다.
        오픈 전 새로고침 응답이 아직 안 온 창은 그 요청을 버리지 않고 기다린다 (open_reload).
        다른 창이 진행 중인 시간은 건너뛰어 창마다 다른 시간을 노리고, 마지막 버튼은 먼저 온 창부터 한 창씩 누른다.
        OPEN_RUN_SEC 안에 못 잡으면 창 하나(크롬→엣지→웨일)가 평소 취소표 잡기로 이어간다."""
        pages = [(n, p) for n, p in self.pages if not p.is_closed()]
        if not pages:
            self.log("열린 예약창이 없어서 오픈런을 못 해요. [1. 브라우저 3개 열기]로 열어 주세요.")
            return
        order = sorted(pages, key=lambda x: self.CATCH_ORDER.index(x[0]) if x[0] in self.CATCH_ORDER else 9)
        if self.trace and self.trace.on:
            for nm, pg in order:
                self.trace.attach(nm, pg)
        self.open_heir, self.open_ts, self.open_told, self.open_end = order[0][0], open_ts, False, None
        self.heir_on, self.hang_told, self._lost_seen = None, None, (None, 0.0)
        self.heir_out = set()
        self.caught, self.submitted, self.booked_by = None, None, None
        self.crash_submitted = None
        self.chasing, self.bad_slots, self.t_found_by = {}, {}, {}
        self.catch_lock = asyncio.Lock()
        self.soft_slow_only, self.soft_fast_fail = False, 0
        n = len(order)
        gate_mode = any(waiting_kind(p.url) for _, p in order) or bool(self.gate_at)
        # 붐빈 정도: 오픈 전 새로고침(정해 둔 시각들) 응답에 걸린 시간. 아직 안 온 것은 지금까지 기다린 시간(0.3초 넘은 것만)
        now = time.time()
        seen = self.pre_took[-2 * n:] + [now - t0 for t0, task, _ in self.pre_load.values() if not task.done() and now - t0 >= 0.3]
        slow = statistics.median(seen) if seen else 0.0
        early = min(EARLY_MAX, max(EARLY_MIN, 0.8 * slow))
        # 오픈 전 새로고침 응답이 아직 오는 창은 그 요청이 이미 '일찍 보낸 한 발'이라 먼저 보내는 자리(-early)를 준다
        busy = lambda nm: nm in self.pre_load and not self.pre_load[nm][1].done()     # noqa: E731
        slots = sorted(range(n), key=lambda i: 0 if busy(order[i][0]) else 1)
        offs = [0.0] * n
        for k, o in zip(slots, open_offsets(n, early)):
            offs[k] = o
        if ENTRANCE_DIRECT and gate_mode and n >= 3:
            # 47차: 셋째 창은 (정시에도 단추가 회색이면) 새로고침 전에 순번 화면으로 바로 넘어가 본다. 안 되면 원래 차례(+0.10초)쯤에 새로 여는 셈이라
            # 잃을 것이 거의 없다. 둘째 창(+0.01초)으로 하면 안 먹을 때 0.1초 늦어졌다 (gate·chaos_gate_drop·gate_rush).
            self.entrance_win, offs[slots[2]] = order[slots[2]][0], self.gate_slot(0)
        plan = ", ".join(f"{nm} " + f"{datetime.datetime.fromtimestamp(open_ts + o):%H:%M:%S.%f}"[:-4]
                         for (nm, _), o in zip(order, offs))
        if n > 1:
            plan += (f" (첫 창은 오픈 전 새로고침 응답 {slow * 1000:.0f}ms" if seen else " (첫 창은 오픈 전 응답 기록이 없어")
            plan += f" → 정시보다 {early:.2f}초 먼저: 붐벼서 늦게 처리돼도 정시 직후에 닿게)"
        every = (f"처음 {OPEN_FAST_SEC:g}초는 창마다 {OPEN_FAST_RELOAD:g}초마다, 그 뒤 창마다 {OPEN_RELOAD_SEC:g}초마다" if n > 1
                 else f"처음 {OPEN_FAST_SEC:g}초는 {OPEN_FAST_RELOAD:g}초마다, 그 뒤 {OPEN_RELOAD_SEC:g}초마다")
        interval = max(CATCH_MIN_SEC, float(cfg.get("catch_sec") or 1.0))
        days = ", ".join(f"{m or ''}{'/' if m else ''}{d}" for m, d in cfg["days"]) or "화면에 보이는 날짜"
        times = ", ".join("아무거나" if t == "*" else t for t in cfg["times"][:4]) + (" …" if len(cfg["times"]) > 4 else "")
        self.log(f"🚀 오픈런{' (대기순번 입구)' if gate_mode else ''}: {plan}에 새로고침하고, 그 뒤 {every} 다시 보며 {days} · {times}을 찾아요{until_text(cfg)}"
                 + (" · 마지막 버튼까지 자동" if cfg["submit"] else " · 마지막 버튼 직전까지")
                 + f". {dur(OPEN_RUN_SEC)} 안에 못 잡으면 {self.open_heir} 창 하나로 취소표 잡기를 이어가요({interval:g}초마다).")
        keep_awake(True)
        for _, pg in order:     # 진척 표시 시작점 (16차: 오픈 첫 새로고침에서 바로 굳은 창은 표시가 없어 '굳음'으로 못 알아봤다)
            pg._beat = time.time()
        self.catch_gap = interval

        def spawn(nm, pg):      # 21차: 굳은 창 대신 취소표 잡기를 이어갈 창의 일 (오픈런은 끝났으니 평소 취소표 잡기)
            pg._beat = time.time()
            return asyncio.ensure_future(self.catch_one(nm, pg, cfg, interval, 0))
        try:
            await self.join_windows([(nm, asyncio.ensure_future(self.catch_one(nm, pg, cfg, interval, 0, open_at=open_ts + o)))
                                     for (nm, pg), o in zip(order, offs)], spawn)
        finally:
            keep_awake(False)
        if self.open_end is None and self.running.is_set():
            self.log("오픈런을 마쳤어요. (예약창이 모두 닫혔어요)")

    async def join_windows(self, jobs, spawn=None):
        """창마다의 일(jobs: [(창 이름, task)])이 모두 끝날 때까지 기다린다 (16차: 예전 gather는 굳은 창 하나 때문에 끝나지 않아
        예약 완료·멈추기 뒤 '오픈런을 마쳤어요'·멈춤 처리가 안 됐다). 멈춘 뒤 5초가 지나도 남은 창이 모두 굳어(5초 넘게 진척 없음)
        있으면 놓는다. 예약 결과를 기다리는 중인 창(진척이 있음)은 끝까지 기다린다 (멈추기를 눌러도 예약 완료 알림을 놓치지 않게)."""
        pending = {t: n for n, t in jobs}
        t_stop = None
        try:
            while pending:
                done, _ = await asyncio.wait(list(pending), timeout=0.5)
                for t in done:
                    pending.pop(t, None)
                    if not t.cancelled() and t.exception() is not None:
                        raise t.exception()
                if pending and self.running.is_set():
                    self.hang_watch()
                    if spawn:
                        self.heir_watch(pending, spawn)
                if not pending or self.running.is_set():
                    continue
                t_stop = t_stop or time.time()
                if time.time() - t_stop >= 5 and (all(self.stuck(n, 5) for n in pending.values())
                                                  or time.time() - t_stop > SUBMIT_WAIT_MAX):
                    self.log(f"{', '.join(pending.values())} 창이 답이 없어(화면이 굳음) 기다리지 않고 마쳐요. 그 창은 직접 닫아 주세요.")
                    for t in pending:
                        t.cancel()
                    return
        except asyncio.CancelledError:
            for t in pending:
                t.cancel()
            raise

    def heir_watch(self, pending, spawn):
        """21차: 오픈런이 끝난 뒤 취소표 잡기를 이어 보던 창(한 창)이 굳으면(먹통) 멈춰 있던 다른 창이 이어받는다.
        예전: 다른 창들은 오픈런이 끝날 때 멈춰서, 이어 보던 창이 굳으면 아무도 안 봤다 (21차 무작위 판 4005: 취소표가 나왔는데
        그 창이 마지막 버튼 직전에 굳어 못 잡음). 진척 표시는 취소표 잡기 고리가 한 바퀴 돌 때마다 남기므로(catch_one)
        대기열·로그인 화면·보안문자·막힌 화면에서 기다리는 중이면 굳은 것으로 안 본다.
        넘겨준 창은 풀려도 다시 하지 않는다 (catch_one 맨 위에서 멈춤) → 새로고침하는 창 수는 그대로."""
        heir = self.heir_on
        if heir is None or self.booked_by is not None:
            return
        stale = HEIR_STALE_SEC + getattr(self, "catch_gap", 0.0)
        if not self.stuck(heir, stale):
            return
        busy = set(pending.values())
        for nm, p in sorted(self.pages, key=lambda x: self.CATCH_ORDER.index(x[0]) if x[0] in self.CATCH_ORDER else 9):
            if nm == heir or nm in busy or nm in self.heir_out or p.is_closed():
                continue
            self.heir_out.add(heir)
            if self.caught == heir:     # 빈자리를 잡은 채 굳음 → 이 창이 다시 찾을 수 있게 (마지막 버튼 차례는 16차 대로 10초 뒤 대신 누름)
                self.caught = None
            self.open_heir = self.heir_on = nm
            self.log(f"{nm}: 취소표 잡기를 이어 보던 {heir} 창이 {stale:g}초 넘게 아무 진척이 없어요(화면이 굳음) → "
                     f"이 창이 이어서 살펴요. ({heir} 창은 풀려도 다시 하지 않아요)")
            self.ui.q.put(("catching", nm))
            pending[spawn(nm, p)] = nm
            return

    def hang_watch(self):
        """19차: 마지막 버튼을 누른(누를 차례인) 창이 굳은 채 아무도 대신 결과를 못 보면 알린다 (한 번).
        예전: 그 창 예약이 실제로 됐어도 다른 창이 대신 눌러 '이미 예약' 안내를 받을 때만 알았다. 다른 창이 없거나(오픈런 뒤 취소표는 한 창)
        다른 창이 그 시간 말고 찾을 게 없으면 알림 없이 끝나지 않았다 (가짜 서버 seed 3907·3922: 예약은 됐는데 알림 0)."""
        if self.booked_by is not None:
            return
        holder, lost = self.submitted, getattr(self, "crash_submitted", None)
        if lost and getattr(self, "_lost_seen", (None, 0.0))[0] != lost:
            self._lost_seen = (lost, time.time())     # 대신 누른 창의 결과(예약·이미 예약)를 5초 기다려 본 뒤 알린다
        if holder and self.stuck(holder, SUBMIT_STALE_SEC + 5):
            who, slot, how = holder, getattr(self, "submitted_slot", "") or "", "예약 버튼을 누르는 중에 굳었어요(답 없음)"
        elif lost and not holder and time.time() - self._lost_seen[1] >= 5:
            who, slot, how = lost[0], lost[1], (lost[2] if len(lost) > 2 else "예약 버튼을 누른 뒤 꺼졌어요")
        else:
            return
        key = (who, slot)
        if getattr(self, "hang_told", None) == key:
            return
        self.hang_told = key
        self.log(f"⚠ {who} 창이 {slot} {how}. 예약이 됐을 수도 있어요 → 네이버 예약 내역을 확인하세요.")
        telegram_bg(f"⚠ 네이버예약 {slot} {who} 창이 {how}. 예약이 됐을 수도 있어요 → 예약 내역을 꼭 확인하세요.", self.log)

    async def open_reload(self, name, page, start_url, open_at):
        """오픈런 첫 새로고침. 대기열(순번을 받은) 화면이면 그대로 둔다. 돌려주는 값: (방식, 걸린 초, 이번 새로고침을 보낸 때).
        오픈 전 새로고침의 응답이 아직 안 왔으면 새로 보내지 않고 그 응답을 기다린다: 붐벼서 서버가 정시 뒤에 처리하면
        열린 화면(초록 입구·대기열)을 받는데, 새로 보내면 그 요청을 버리고 줄 맨 뒤로 간다 (모의 실험: 서버 처리 2~3초일 때
        입구 누르기 중간값 1.98 → 1.35초, 2.24 → 1.82초)."""
        await self.gate_bounced(name, page)     # 미리 눌렀다가 입구로 되돌아온 창이면 대기열이 아니다 (46차)
        h = self.gate_holds.get(name)
        if h and not h[1].done():
            self.log(f"{name}: 초록 단추를 준비해 뒀어요 → 오픈 새로고침 대신 정시에 눌러요.")
            try:
                await h[1]
            except Exception:
                pass
        if name in self.queued or name in self.gate_at:
            self.log(f"{name}: 대기열이라 오픈 새로고침은 건너뛰어요.")
            return "", 0.0, time.time()
        if "nid.naver.com" in page.url:
            # 로그인 화면: 새로 열면 사람이 입력하던 로그인이 사라진다 → 그대로 두고, 아래 고리에서 다른 창의 로그인을 복사하거나
            # 사람이 로그인하길 기다린다 (14차)
            self.log(f"{name}: 아직 로그인 화면이라 오픈 새로고침은 건너뛰어요 (다른 창 로그인을 복사하거나 로그인을 기다려요).")
            return "", 0.0, time.time()
        if await self.green_coming(page):
            self.log(f"{name}: 방금 연 입구 화면이 그려지는 중이고 다른 창은 벌써 초록이에요 → 버리지 않고 그려지는 대로 눌러요.")
            return "", 0.0, time.time()
        if name == self.entrance_win and self.entrance_ok(name, page, 1):
            t = time.time()
            if not await self.entrance_start(name, page, "단추가 아직 회색"):
                t = max(t, getattr(page, "_nav_at", 0.0) - 0.05)     # 되돌아오며 새로 열린 때부터 다시 센다 (막 열린 입구를 또 새로고침하지 않게)
            return "전체", time.time() - t, t
        pre = self.pre_load.get(name)
        if pre and not pre[1].done():
            t0, task, sent = pre
            self.log(f"{name}: 오픈 전 새로고침(서버 {sent}에 보냄)의 응답이 아직 안 왔어요 → 버리지 않고 기다려요 "
                     f"(붐벼서 정시 뒤에 처리되면 열린 화면을 바로 받아요).")
            if self.trace:
                self.trace.note(name, f"오픈 새로고침 대신 오픈 전 새로고침({sent}) 응답을 기다림")
            try:
                await asyncio.wait_for(asyncio.shield(task), 15)
            except Exception:
                pass
            took = time.time() - t0
            self.log(f"{name}: 오픈 전 새로고침({sent}) 응답이 왔어요 ({took * 1000:.0f}ms 걸림).")
            return "오픈 전 것", took, t0
        t = time.time()
        fired = datetime.datetime.fromtimestamp(t + self.offset)
        how = "전체"
        if self.trace:
            self.trace.note(name, "오픈 새로고침 보냄")
        try:
            u = page.url
            if not blocked_page(u) and (("/items/" in u and "/request" not in u) or "waiting.booking" in u):
                await page.reload(wait_until="domcontentloaded", timeout=15000)
            else:
                how = "다시 열기"
                await page.goto(start_url, wait_until="domcontentloaded", timeout=15000)
        except Exception as e:
            how = "실패"
            self.log(f"{name}: 오픈 새로고침 실패 ({e.__class__.__name__}) → 다음 차례에 다시 해요.")
        took = time.time() - t
        self.log(f"{name}: 오픈 새로고침 (서버 {fired:%H:%M:%S.%f}"[:-3] + f") {took * 1000:.0f}ms")
        return how, took, t

    def take_over(self, name):
        """오픈런이 끝날 때 이 창이 취소표 잡기를 이어갈지. 정해 둔 창이 닫혔으면 먼저 온 창이 이어받는다.
        19차: 정해 둔 창이 아직 이어받기 전인데 CHASE_STALE_SEC 넘게 진척이 없으면(화면이 굳음 · 대기열에서 기다리는 중)
        이 창이 이어받는다. 예전엔 정해 둔 창(크롬)이 오픈 직후 굳으면 나머지 창은 오픈런 시간이 끝나 멈추고 아무도 취소표를
        살피지 않았다 (가짜 서버 seed 3816: 32초 뒤 나온 취소표를 못 잡음). 한 번 이어받은 창은 바꾸지 않는다 (두 창이 함께 이어가지 않게)."""
        heir = self.open_heir
        if heir == name:
            return True
        if heir not in self.open_names():
            self.open_heir = name
            return True
        if heir != getattr(self, "heir_on", None) and self.stuck(heir, CHASE_STALE_SEC):
            self.log(f"{name}: 취소표 잡기를 이어갈 {heir} 창이 {CHASE_STALE_SEC:g}초 넘게 진척이 없어요 "
                     f"(화면이 굳었거나 대기열에서 기다리는 중) → 이 창이 대신 이어가요.")
            self.open_heir = name
            return True
        return False

    # ---------- 로그인 나눠 쓰기 (12/14 14차, 가원 님 요청: 창 3개를 일일이 로그인하지 않게) ----------
    # 한 창(아무 브라우저)에서만 로그인하면 그 창의 네이버 로그인 쿠키(NID_AUT·NID_SES 등 NID_로 시작하는 것)를 나머지 창에
    # 복사한다. 아이디·비밀번호는 다루지 않는다 (사람이 로그인한 결과인 쿠키만 옮김). 브라우저 파일이 아니라 열린 창끼리 옮긴다.
    LOGIN_COOKIE_RE = re.compile(r"^(NID_|nid_)")

    async def login_cookies(self, page):
        """이 창의 네이버 로그인 쿠키 목록 (NID_AUT가 없으면 [])."""
        try:
            cs = [c for c in await asyncio.wait_for(page.context.cookies(), 3)
                  if (c.get("domain") or "").lstrip(".").endswith("naver.com") and self.LOGIN_COOKIE_RE.match(c.get("name", ""))]
        except Exception:
            return []
        return cs if any(c["name"] == "NID_AUT" and c.get("value") for c in cs) else []

    async def copy_login(self, name, page, why=""):
        """다른 창의 로그인 쿠키를 이 창에 복사한다. 복사했으면 그 창 이름, 못 했으면 None.
        로그인 화면이 아닌 창, 그중 크롬→엣지→웨일 순으로 쿠키를 가져온다. 이 창이 이미 같은 쿠키를 갖고 있으면 복사해도
        소용없으니 None (그 로그인 자체가 풀린 것 → 사람이 다시 로그인해야 함)."""
        mine = {c["name"]: c.get("value") for c in await self.login_cookies(page)}
        donors = sorted([(n, p) for n, p in self.pages if n != name and not p.is_closed()],
                        key=lambda x: (("nid.naver.com" in x[1].url),
                                       self.CATCH_ORDER.index(x[0]) if x[0] in self.CATCH_ORDER else 9))
        for dn, dp in donors:
            cs = await self.login_cookies(dp)
            if not cs or all(mine.get(c["name"]) == c.get("value") for c in cs):
                continue
            try:
                await asyncio.wait_for(page.context.add_cookies(cs), 3)
            except Exception as e:
                self.log(f"{name}: {dn} 창의 로그인을 복사하지 못했어요 ({e.__class__.__name__}) → 이 창에서 직접 로그인해 주세요.")
                return None
            self.log(f"{name}: 🔑 {dn} 창의 네이버 로그인을 복사했어요{why}.")
            return dn
        return None

    async def share_login(self):
        """로그인 안 된 창마다 로그인된 다른 창의 쿠키를 복사하고 예약 화면을 다시 연다. 그래도 로그인 안 된 창 이름들.
        예약 대기 중(오픈 1분 전 확인 등)에는 로그인 화면에 있는 창만 다시 연다: 다른 화면(입구·대기열 등)은 다음 새로고침 때
        로그인이 반영되고, 다시 열면 받아 둔 순번을 잃을 수 있다. 로그인 화면은 다시 열어야 벗어난다 (쿠키만 넣으면 그대로 남음).
        한 번에 하나씩 (창이 열린 뒤 로그인 나눠 쓰기와 [대기 시작] 때 확인이 겹치면 같은 창에 두 번 복사·다시 열기를 했다)."""
        if getattr(self, "_share_lock", None) is None:
            self._share_lock = asyncio.Lock()
        async with self._share_lock:
            return await self._share_login()

    async def _share_login(self):
        left = []
        for name, page in list(self.pages):
            if page.is_closed() or await self.logged_in(page) is not False:
                continue
            if await self.copy_login(name, page):
                on_nid = "nid.naver.com" in page.url
                target = self.login_back(page.url, self.home.get(name)) if on_nid else (self.home.get(name) or page.url)
                if target and (on_nid or not self.running.is_set()):
                    try:
                        await page.goto(target, wait_until="commit", timeout=15000)
                    except Exception:
                        pass
            else:
                left.append(name)
        return left

    @staticmethod
    def login_back(url, fallback):
        """네이버 로그인 화면 주소의 url= (로그인 뒤 돌아갈 곳). 네이버 주소가 아니면 fallback."""
        from urllib.parse import parse_qs, urlsplit
        try:
            back = (parse_qs(urlsplit(url).query).get("url") or [""])[0]
            host = urlsplit(back).hostname or ""
        except Exception:
            back, host = "", ""
        ok = back.startswith(("https://", "http://")) and (host == "naver.com" or host.endswith(".naver.com"))
        return back if ok else fallback

    async def login_setup(self, url):
        """[1. 브라우저 3개 열기]로 창이 다 열린 뒤: 로그인된 창이 하나라도 있으면 나머지 창에 복사한다.
        하나도 없으면 첫 창(크롬→엣지→웨일)에 네이버 로그인 화면을 띄우고, 사람이 거기서 한 번 로그인하면 나머지 창에도 복사한다.
        (예전: [로그인용 창 열기]로 창 3개를 열어 하나씩 로그인하고 모두 닫은 뒤 다시 열어야 했다)"""
        from urllib.parse import quote
        if getattr(self, "_login_setup_on", False):
            return      # 이미 로그인을 기다리는 중 (그쪽이 끝날 때 새로 연 창까지 복사한다)
        self._login_setup_on = True
        try:
            await self._login_setup(url, quote)
        finally:
            self._login_setup_on = False

    async def _login_setup(self, url, quote):
        pages = [(n, p) for n, p in self.pages if not p.is_closed()]
        if not pages:
            return
        state = {n: await self.logged_in(p) for n, p in pages}
        if any(state.values()):
            left = await self.share_login()
            if left:
                self.log(f"⚠ {', '.join(left)}: 로그인을 복사하지 못했어요. 그 창에서 직접 로그인해 주세요.")
                for n in left:
                    self.ui.q.put(("need_login", n))
            else:
                self.log("✅ 모든 예약창이 네이버에 로그인돼 있어요.")
                self.ui.q.put(("login_ok", None))
            return
        if any(v is None for v in state.values()):
            return      # 로그인 상태를 못 읽은 창이 있으면 손대지 않는다 (예전처럼 기록만)
        first = sorted(pages, key=lambda x: self.CATCH_ORDER.index(x[0]) if x[0] in self.CATCH_ORDER else 9)[0]
        name, page = first
        back = self.home.get(name) or url
        self.log(f"🔑 로그인된 창이 없어요 → {name} 창에 네이버 로그인 화면을 띄웠어요. 거기서 한 번만 로그인하면 "
                 f"나머지 창에도 자동으로 로그인돼요 ([로그인 상태 유지]를 켜 주세요).")
        self.ui.q.put(("login_one", name))
        try:
            scheme = "http" if back.startswith("http://") else "https"      # 실제는 https (가짜 서버 시험만 http)
            await page.goto(f"{scheme}://nid.naver.com/nidlogin.login?url=" + quote(back, safe=""),
                            wait_until="domcontentloaded", timeout=15000)
            await page.bring_to_front()
        except Exception:
            pass
        end = time.time() + 30 * 60
        while time.time() < end:
            live = [(n, p) for n, p in self.pages if not p.is_closed()]
            if not live:
                return
            if any([await self.logged_in(p) for _, p in live]):
                break
            await asyncio.sleep(1)
        else:
            return
        await asyncio.sleep(0.5)        # 로그인 뒤 예약 화면으로 넘어가는 중일 수 있다
        left = await self.share_login()
        if not page.is_closed() and "nid.naver.com" in page.url and await self.logged_in(page):
            try:
                await page.goto(back, wait_until="commit", timeout=15000)
            except Exception:
                pass
        if left:
            self.log(f"⚠ {', '.join(left)}: 로그인을 복사하지 못했어요. 그 창에서 직접 로그인해 주세요.")
        else:
            self.log("✅ 로그인 확인 → 나머지 창에도 복사했어요. 모든 예약창이 로그인돼 있어요.")
            self.ui.q.put(("login_ok", None))

    async def warn_login(self):
        """예약창마다 로그인이 돼 있는지 보고, 안 돼 있으면 로그인된 다른 창에서 복사해 본 뒤, 그래도 안 되면
        기록·화면에 알린다 (오픈 전에 고칠 수 있게)."""
        if any([await self.logged_in(p) is False for _, p in self.pages if not p.is_closed()]):
            await self.share_login()
        for name, page in list(self.pages):
            if page.is_closed():
                continue
            if await self.logged_in(page) is False:
                self.log(f"⚠ {name}: 네이버 로그인이 안 돼 있어요! 오픈 전에 이 창에서 로그인하세요 (안 하면 예약을 못 해요).")
                self.ui.q.put(("need_login", name))

    async def catch_page(self, url):
        """취소표 잡기에 쓸 (이름, 창) 하나. 없으면 하나만 연다."""
        def pick():
            opened = dict((n, p) for n, p in self.pages if not p.is_closed())
            return next(((n, opened[n]) for n in self.CATCH_ORDER if n in opened), None)
        got = pick()
        if got is None:
            inst = self.installed()
            name = next((n for n in self.CATCH_ORDER if n in inst), None)
            if name is None:
                return None
            await self.open_named(name, url)
            got = pick()
        return got

    async def catch_one(self, name, page, cfg, interval, delay, open_at=None):
        """취소표 잡기 한 창. open_at(서버 시각)을 주면 오픈런: 그 시각에 전체 새로고침하고, OPEN_RUN_SEC 동안
        가벼운 새로고침 없이 OPEN_RELOAD_SEC마다 전체 새로고침하며 찾는다 (여러 창이 함께, 서로 다른 시간을 노림).
        그 뒤 이어받을 창 하나(self.open_heir)는 cfg['catch_sec'] 간격의 평소 취소표 잡기로 이어가고, 나머지 창은 멈춘다."""
        open_mode = open_at is not None
        self.watch_dialogs(name, page)
        self.watch_crash(name, page)
        # (확인용) 새로고침 방식마다 네이버에 보낸 데이터 요청(graphql opName) 종류를 한 번씩 기록한다.
        # 가벼운 새로고침이 시간 목록 데이터까지 새로 받는지 다음 기록으로 확인하려는 것. 흐름엔 영향 없음.
        if not getattr(page, "_gql_on", False):
            page._gql = []

            def on_req(r, pg=page):
                u = r.url
                if "graphql" in u and "opName=" in u and len(pg._gql) < 300:
                    pg._gql.append(u.split("opName=", 1)[1].split("&", 1)[0])
            page.on("request", on_req)
            page._gql_on = True
        diag_done = set()
        base_url = cfg.get("url") or page.url       # 예약 화면 주소 (진행하다 실패하면 여기로 돌아온다)
        start_url = fresh_url(base_url)
        await asyncio.sleep(delay)
        tries, next_log = 0, time.time() + CATCH_LOG_SEC
        blocked_since = None
        check_sum, check_n = 0.0, 0     # 빈자리 확인(새로고침 제외)에 걸린 시간: 5분마다 평균을 기록
        ref = {"soft": 0, "full": 0, "soft_s": 0.0, "full_s": 0.0}     # 새로고침 방식별 횟수·걸린 시간 (5분 기록용)
        last_full = time.time()         # 마지막 전체 새로고침 시각
        soft_fail, soft_off_until = 0, 0.0
        sched = None                    # 마지막 가벼운 새로고침의 일정 응답
        force_full, forced_left = False, {}    # forced_left: 마지막으로 본 날짜별 남은 수 (늘면 전체 새로고침)
        seen_left = {}                         # 방금 일정 데이터에서 본 날짜별 남은 수

        def still_listed(label):
            """35차: '마감'된 시간의 날짜가 일정 데이터엔 아직 '남은 N'으로 나올 때, 그 N을 '이미 본 수'로 적어 둔다.
            12/14 22:54 실제: 12/23 오후 7:30이 '남은 1'로 계속 보이는데 누르면 매번 '마감'(1분에 5번). 예전엔 마감 뒤에도
            '새 빈자리'로 다시 세어 건너뛰기를 지우고 같은 시간을 또 눌렀고, 그 사이 같이 열린 24일을 2.7초 늦게 봤다.
            → 남은 수가 그보다 더 늘 때만 새 빈자리로 본다."""
            for k, v in seen_left.items():
                if label and (label.startswith(f"{int(k[5:7])}/{int(k[8:10])} ") or label.startswith(f"{int(k[8:10])}일 ")):
                    forced_left[k] = max(forced_left.get(k, 0), v)
        t_signal = 0.0                  # 일정 데이터에 새 빈자리를 보여 준 가벼운 새로고침의 시작 시각
        rush = False                    # 이번엔 간격을 기다리지 않고 바로 전체 새로고침할지
        verify_full = False             # '데이터엔 빈자리' 뒤 전체 새로고침 결과를 기록할 차례인지
        refresh_s, refresh_how = 0.0, ""    # 이번 차례 새로고침에 걸린 시간·방식 (단계별 시간 기록용)
        cycle_at = time.time()          # 이번 새로고침(또는 다시 열기)을 시작한 시각
        open_until, open_snap, in_queue = 0.0, False, False
        q_host = False                  # 지금 기다리는 대기열이 대기 주소(waiting.booking…)의 것인지
        fast_until = 0.0                # 오픈 직후 이때까지는 OPEN_FAST_RELOAD 간격으로 새로고침
        same_screen = 0                 # [다음]에서 마감된 뒤 새로고침 없이 같은 화면에서 다시 찾은 횟수
        last_day = None                 # 방금 마감된 날짜 ('12/18') — 같은 화면에서 다시 찾을 때 다른 날짜부터
        catch_interval = interval       # 오픈런이 끝나고 평소 취소표 잡기로 이어갈 때의 간격
        want_months = {m for m, _ in cfg["days"] if m}      # 원하는 날짜의 달들 (가벼운 새로고침이 두 달을 다 보게)
        if open_mode:
            # 오픈 시각(창마다 엇갈림)까지 기다렸다가 바로 전체 새로고침. 대기열 화면이면 새로고침하지 않는다.
            # 기다리는 동안 입구 화면이면 [예약하기]가 초록이 되는 순간 화면 안에서 바로 누른다 (오픈 전 새로고침이
            # 이미 초록을 받아 왔거나 서버가 조금 일찍 열었을 때. 예전엔 오픈런이 시작되면 내 차례까지 아무도 안 봤다)
            while self.running.is_set() and not page.is_closed() and name not in self.gate_at:
                left = open_at - (time.time() + self.offset)
                if left <= 0.06 or getattr(page, "_crashed", 0):
                    break
                if left > 0.3:
                    self.preconnect(name, page)     # 입구 주소에 미리 연결 (기다리지 않음, 입구 화면이면 안 함)
                if waiting_kind(page.url) == "gate" and name not in self.queued:
                    try:
                        if (await self.update_queue(name, page, wait=min(1.0, left - 0.05)))[0]:
                            break
                    except Exception:
                        pass
                await asyncio.sleep(min(0.02, max(0.0, left - 0.05)))
            if name not in self.gate_at and not await self.wait_until(open_at):
                return
            refresh_how, refresh_s, cycle_at = await self.open_reload(name, page, start_url, open_at)
            open_until = time.time() + OPEN_RUN_SEC
            fast_until = max(cycle_at, open_at - self.offset) + OPEN_FAST_SEC
            interval = OPEN_RELOAD_SEC
        while self.running.is_set() and (open_mode or self.caught is None) and not page.is_closed():
            if not open_mode:
                if name in self.heir_out:
                    self.log(f"{name}: 굳어 있던 사이 {self.heir_on} 창이 취소표 잡기를 이어받아서 이 창은 멈춰요.")
                    return
                page._beat = time.time()    # 21차: 취소표 잡기 고리가 도는 동안은 굳은 게 아님 (대기열·로그인·막힌 화면에서 기다릴 때도)
            if getattr(page, "_crashed", 0):
                if page._crashed < 0:
                    return
                new = await self.recover_crash(name, page, start_url)
                if new is not None:
                    page, in_queue, q_host = new, False, False
                    cycle_at = time.time()
                continue
            if open_mode and time.time() >= open_until and not in_queue and self.running.is_set():
                # 오픈런 시간이 끝남 → 이어받을 창 하나만 평소 취소표 잡기로, 나머지는 멈춘다
                if not self.take_over(name):
                    self.log(f"{name}: 오픈런 시간({dur(OPEN_RUN_SEC)})이 끝나 이 창은 멈춰요 (취소표 잡기는 {self.open_heir} 창이 이어가요).")
                    return
                self.heir_on = name     # 이 창이 이어받음 (19차: 이 뒤로는 다른 창이 이어받지 않는다)
                open_mode, interval = False, catch_interval
                last_full, force_full = time.time(), False
                self.hot = False
                if self.trace:
                    self.trace.stop("오픈런 시간이 끝나 취소표 잡기로 넘어감")
                self.log(f"{name}: 오픈런 {dur(OPEN_RUN_SEC)} 동안 못 잡았어요 → 이 창으로 취소표 잡기를 이어가요 "
                         f"({interval:g}초마다, 가벼운 새로고침).")
                if self.booked_by is None:
                    telegram_bg("❌ 오픈런에서 못 잡았어요. 취소표 잡기로 계속 살펴요.", self.log)
                self.ui.q.put(("catching", name))
            start_url = fresh_url(base_url)     # 자정을 넘기면 지난 날짜(startDateTime)를 뺀다
            if limited_page(page.url) and not open_mode:
                await self.limit_rest(name, page, start_url)
                continue
            if blocked_page(page.url):
                if blocked_since is None:
                    blocked_since = time.time()
                    st = page_stats()
                    c0 = st["closed"] or blocked_since
                    lo, hi = (datetime.datetime.fromtimestamp(x) for x in page_next_open(c0, st))
                    self.log(f"{name}: '운영하지 않는 예매 페이지'로 막혔어요 → 원래 예약 주소로 다시 열면서 풀리길 기다려요. "
                             f"(기록으로 보면 {lo:%H:%M}~{hi:%H:%M}쯤 다시 열릴 것 같아요)")
                    await self.snapshot(name, page, "막힘")
                self.tell_closed(blocked_since)
            else:
                self.saw_open(page)
            # 12/15 06:13 실제: 새로고침이 실패(이동이 끊김)한 직후 주소가 잠깐 예약 주소라서 '풀렸어요'·🔓 알림이 잘못 나갔다(실제론 닫힘)
            # → 방금(1.5초 안) 새로고침이 실패했으면 이번엔 판단하지 않는다. 다음 새로고침이 되면 그때 본다.
            if (blocked_since is not None and not blocked_page(page.url)
                    and time.time() - getattr(page, "_nav_fail", 0) > 1.5 and "booking.naver.com" in page.url):
                self.log(f"{name}: 막힌 게 풀렸어요 ({(time.time() - blocked_since) / 60:.0f}분 만). 다시 빈자리를 살펴요.")
                self.tell_opened()
                # 12/14 18:38 실제: 다시 열린 예약 화면이 5초 뒤에야 입구로 넘어갔다(입장권이 없어서). 열릴 때는 쌓인 취소표가 한꺼번에
                # 풀릴 수 있어 작은 오픈런 → 입장권이 끝났을(모를) 만큼 오래 막혔으면 기다리지 않고 바로 입구 주소로 간다
                te = self.ticket_end.get(name)
                # 12/16 가원 님: 닫힌 동안 본 빈 시간을 알고 있으면 열리는 순간 그 시간에 바로 보낸다 (입구·달력·시간 목록을 안 기다림).
                # 입구로 옮기면 창 안 요청이 끊기므로 결과(보통 0.7초)를 보고 나서, 안 됐을 때만 예전처럼 입구로 간다.
                # 실제 미확인: 입구를 안 지난 요청을 네이버가 받는지 → 마감 말고 다른 코드로 거절되면 이번 실행에선 다시 안 한다.
                won = False
                seen = sorted(d for d, v in (getattr(self, "closed_seen", None) or {}).items() if d != "_" and v)
                if (REOPEN_FIRE and not open_mode and seen and not self.booked_by and self.caught is None
                        and not getattr(self, "reopen_fire_off", False) and self.fire_ready(page)):
                    # 12/16 가원 님: 설정한 시간 중 가장 빠른 타임이 먼저 → 빈자리를 본 날짜만이 아니라 원하는 날짜 전부의 시간 목록을
                    # 지금 다시 받아(그 사이 더 이른 날에 풀렸을 수 있음) 날짜·시간 순서대로 보낸다
                    today, dates = datetime.date.today(), []
                    for m, d in (cfg.get("days") or [])[:8]:
                        m = m or today.month
                        dates.append(f"{today.year + (1 if m < today.month else 0):04d}-{int(m):02d}-{int(d):02d}")
                    self.log(f"{name}: ⚡ 열리자마자 바로 보내요 (닫힌 동안 빈 시간을 봐 둠: {', '.join(x[5:] for x in seen)}). 원하는 날짜 전부를 다시 보고 가장 빠른 시간부터.")
                    page._fire = asyncio.ensure_future(self.fire_direct(name, page, cfg, dates or seen, time.time(), 0))
                    rf = await self.fire_result(page, REOPEN_FIRE_WAIT)
                    won = bool(rf and rf.get("bookingId"))
                    if not won:
                        page._fire = None
                        if rf and rf.get("tried") and not rf.get("closed"):
                            self.reopen_fire_off = True
                # 12/16 00:37 가원 님: 닫힌 동안 본 빈자리가 열렸을 때 진짜인지 확인 (속도에 지장 없게 요청은 더 안 보냄).
                # 마지막으로 본 목록을 한 줄 적어 두고, 이어지는 평소 기록(🔔 빈자리 발견·🎉·마감)과 견줘 본다.
                fr = _PAGE.get("free")
                if fr and getattr(self, "closed_seen", None):
                    self.log(f"{name}: (확인용) 닫힌 동안 마지막으로 본 빈 시간 ({datetime.datetime.fromtimestamp(fr[0]):%H:%M:%S} 조회): "
                             + (", ".join(fr[1][:12]) if fr[1] else "없음") + " → 열린 뒤 실제로 잡히는지는 아래 기록으로 확인")
                self.closed_seen = None
                if not won and not open_mode and ((te is not None and time.time() > te) or (te is None and time.time() - blocked_since >= 60)):
                    await self.goto_gate(name, page, "다시 열림")
                blocked_since = None
            wk = None
            try:
                if blocked_since is not None:
                    raise LookupError       # 막힌 화면에서는 찾지 않고 아래에서 원래 주소로 다시 연다
                wk = waiting_kind(page.url)
                if wk == "gate":
                    self.gate_url = page.url        # 입구 주소를 기억 → 다시 열릴 때·입장권이 끝날 때 사이트가 보내 주길 기다리지 않고 바로 간다
                if wk is None:
                    self.gate_at.pop(name, None)    # 대기 화면을 벗어남(입장 등) → 다음에 입구가 뜨면 다시 누를 수 있게
                    self.gate_tries.pop(name, None)
                    if not open_mode and "/items/" in page.url and "/request" not in page.url and await self.ticket_due(name, page):
                        if not await self.goto_gate(name, page, "입장권 끝남"):
                            force_full = True   # 입구 주소를 모르면 전체 새로고침 → 사이트가 입구로 보내면 바로 [예약하기]
                        raise LookupError
                # 12/14 15:26 취소표 기록: 입구 화면이 막 열려 단추가 아직 안 그려졌는데(0초 기다림) 못 누르고 달력 새로고침을
                # 3번씩 실패한 뒤 10초 만에 눌렀다. 입구 화면이면 단추가 그려져 초록이 될 때까지(최대 GATE_RENDER_MAX초) 화면 안에서 보다가 바로 누른다.
                gwait = GATE_RENDER_MAX if (wk == "gate" and not open_mode and name not in self.gate_at) else 0.0
                if gwait and getattr(page, "_gate_res", None) == "grey":
                    gwait = min(1.0, interval)      # 회색인 걸 봤으면 오래 기다려도 그대로 → 새로고침 간격대로 다시 연다 (46차)
                hit, _ = await self.update_queue(name, page, gwait)
                if wk is None and in_queue and q_host and not hit and name in self.queued:
                    # 대기 주소(waiting.booking…)에서 예약 화면으로 넘어왔으면 글자가 그려지기 전이라도 입장한 것
                    # (예전엔 예약 화면 글자가 보일 때까지 0.2초씩 더 기다려 입장 뒤 0.2~0.4초를 잃었다)
                    del self.queued[name]
                    self.entered_at[name] = time.time()
                    gp = getattr(page, "_gate_press_t", None)
                    self.log(f"{name}: 대기열이 끝났어요." + (f" 🎫 입구 기록 · [예약하기] 누른 뒤 {time.time() - gp:.2f}초 만에 입장" if gp else ""))
                    self.ui.q.put(("queue", dict(self.queued)))
                # 대기순번 [예약하기]를 누른 뒤 아직 대기 쪽 화면(알 수 없는 모양 포함)이면 새로고침하면 순번을 잃는다 → 기다림
                held = wk in ("queue", "other") and name in self.gate_at
                if hit or name in self.queued or held:          # 대기열이면 새로고침하지 않고 차례를 기다린다
                    in_queue = True
                    q_host = q_host or wk is not None
                    # 오픈런: 입장하자마자 찾게 자주 본다. 주소가 바뀌면(입장·입구로 돌아감) 바로 다시 본다 (주소는 묻지 않고 바로 앎)
                    # 12/14 16:01: 취소표 잡기에서도 입구에서 누름이 안 먹었으면 0.5초 뒤 바로 다시 (예전: 1초 차례라 1.3초 뒤)
                    u0, until = page.url, time.time() + (0.2 if (open_mode or wk == "gate") else 1)
                    g = self.gate_at.get(name)
                    if g and wk == "gate" and time.time() - g < GATE_BUSY_MAX + 1:
                        # 입구에서 눌렀는데 아직 입구 화면 → 순번 발급 '오류' 안내면 다시 누를 수 있는 때(누른 뒤 GATE_ERR_GAP)에
                        # 바로 보고, 그 뒤로는 0.05초마다 본다 (화면 안 확인만, 요청 없음). 12/13 훈련: 예전엔 0.2초 차례라
                        # 오류 안내를 평균 0.1초 늦게 알아채 다시 누르기가 늦었다 (수만 명이면 그 사이 수백 명이 앞선다).
                        nxt = g + GATE_ERR_GAP + 0.002
                        until = min(until, nxt if time.time() < nxt else time.time() + 0.05)
                    while time.time() < until and page.url == u0 and self.running.is_set() and not page.is_closed():
                        await asyncio.sleep(0.005)
                    continue
                if in_queue:
                    in_queue, q_host = False, False
                    if open_mode and wk is None and "nid.naver.com" not in page.url:
                        # 대기열을 지나 입장한 때가 이 창의 '오픈' → 그때부터 오픈런 시간을 다시 센다
                        # (로그인 화면으로 튕긴 건 입장이 아님: 예전엔 '입장했어요'로 기록해 오픈 기록의 입장 시각이 틀렸다, 14차)
                        open_until = time.time() + OPEN_RUN_SEC
                        self.log(f"{name}: 🚪 입장했어요! 바로 원하는 날짜·시간을 찾아요.")
                        if self.trace:
                            self.trace.mark(name, "입장")
                        self.ui.q.put(("enter", name))
                    elif wk == "gate":
                        self.log(f"{name}: 대기 중에 입구 화면(대기순번 발급)으로 돌아왔어요 → [예약하기]를 다시 눌러요.")
                if "nid.naver.com" in page.url:
                    # 로그인이 풀림 (11/30 실패 원인). 다른 창이 로그인돼 있으면 그 쿠키를 복사해 바로 이어간다 (12/14 14차).
                    # 같은 창에서 20초 안에 또 풀리면(복사한 로그인도 안 먹음) 되풀이하지 않고 사람을 기다린다.
                    if time.time() - getattr(page, "_relogin_at", 0) > 20 and await self.copy_login(
                            name, page, " (로그인이 풀려서) → 바로 이어서 해요"):
                        page._relogin_at = time.time()
                        if self.trace:
                            self.trace.note(name, "로그인 풀림 → 다른 창 로그인 복사")
                        try:
                            await page.goto(self.login_back(page.url, start_url), wait_until="domcontentloaded", timeout=15000)
                        except Exception:
                            pass
                        cycle_at = time.time()
                        continue
                    if time.time() - getattr(page, "_login_told", 0) >= 10:
                        page._login_told = time.time()
                        self.log(f"{name}: 로그인이 풀렸어요. 이 창에서 직접 로그인하면 이어서 살펴요.")
                    # 사람이 로그인하면(→ 예약·입구 화면으로 돌아감) 바로 이어가게 0.25초마다 본다 (예전: 10초씩 쉬어서 로그인한 뒤
                    # 최대 10초 늦게 이어감). 그 사이 다른 창이 로그인되면 위에서 복사한다 (2초마다 한 번).
                    t_end = time.time() + 2
                    while (time.time() < t_end and self.running.is_set() and not page.is_closed()
                           and "nid.naver.com" in page.url):
                        await asyncio.sleep(0.25)
                    continue
                t_check = time.time()
                # 가벼운 새로고침으로 받은 일정 데이터가 '원하는 날짜 모두 매진'이면 화면 확인을 건너뛴다
                # (화면에서 날짜·시간을 눌러 보는 데 날짜당 0.3~0.4초 → 0초). 전체 새로고침한 차례엔 늘 화면으로 확인.
                only = self.open_days(sched, cfg) if sched is not None else None
                if wk == "gate":
                    # 대기순번 발급 화면인데 [예약하기]가 아직 회색 → 달력이 없으니 찾지 않고, 기다리는 동안 초록으로
                    # 바뀌는지 보다가(아래) 다음 차례에 새로고침한다 (11/30 녹화: 회색이면 새로고침해야 초록이 됨)
                    picked = None
                    self.screen_seen_by[name] = {"화면": "대기순번 발급 화면 ([예약하기]가 아직 회색)"}
                elif open_mode:
                    # 오픈 직후엔 서버가 붐벼 달력이 늦게 그려질 수 있어 더 기다린다. 다만 '예약오픈' 안내만 있고 달력이
                    # 없는 화면(아직 안 열림)이면 기다리지 않고 바로 다음 차례에 새로고침한다 (가짜 서버 시험: 예전 길로는
                    # 달력을 8초 기다리느라 그 창이 16초 동안 새로고침을 못 했다). 다른 창이 노리는 시간은 뺀다.
                    ready = await self.wait_calendar(page, OPEN_DAY_WAIT)
                    picked = None
                    if ready == "gate":     # 기다리는 사이 대기순번 입구로 넘어감 → 아래 기다리는 동안 바로 [예약하기]
                        self.screen_seen_by[name] = {"화면": "대기순번 발급 화면 (달력을 기다리는 사이 넘어옴)"}
                    elif ready == "closed":
                        self.screen_seen_by[name] = {"화면": "달력 없음 (예약오픈 안내나 오류 화면)"}
                    else:
                        # 36차: 오픈런에서도 틀이 있으면 요청을 바로 보낸다 (창이 여러 개라도 한 번에 한 창만, 마지막 버튼 차례를 쥐고)
                        of = getattr(self, "open_fire", None)
                        if (ready and (of is None or of.done()) and not self.booked_by and not self.submitted
                                and time.time() - getattr(self, "open_fire_at", 0) > OPEN_FIRE_GAP and self.fire_ready(page)):
                            self.open_fire_at = time.time()
                            self.open_fire = page._fire = asyncio.ensure_future(self.fire_open(name, page, cfg))
                        picked = await self.find_slot(page, cfg, None, name, DAY_WAIT_SEC if ready else 1.0,
                                                      OPEN_TIMES_WAIT, 2 if ready else 1, last_day)
                else:
                    if refresh_how in ("", "전체", "다시 열기") and name not in self.queued:
                        # 새로 연 화면이 입구로 넘어가는 중이면(주소가 늦게 바뀜) 달력을 기다리지 않고 바로 [예약하기] (12/14 15:56: 10초 늦음)
                        ready = await self.wait_calendar(page, DAY_WAIT_SEC)
                        if ready == "gate" or waiting_kind(page.url) == "gate":
                            if await self.press_gate(name, page, GATE_RENDER_MAX):
                                in_queue = True
                            continue
                    # 가벼운 새로고침 데이터에서 원하는 날짜의 남은 수가 늘었으면(새 빈자리) 화면의 시간 목록은 묵은 것이라
                    # 거기서 찾지 않고 바로 아래에서 전체 새로고침한다 (예전: 묵은 화면을 0.2~2초 보고 나서 전체 새로고침)
                    seen_left = self.open_left(sched, cfg)
                    for lbl in page.__dict__.pop("_watch_closed", None) or []:
                        still_listed(lbl)       # 지켜보기가 보내 '마감'이던 자리(헛자리)는 남은 수가 더 늘 때만 새 빈자리로 본다
                    if (FIRE_SALVO and not open_mode and time.time() - getattr(self, "slot_cache_at", 0) > SLOT_WARM_SEC
                            and time.time() - getattr(self, "slot_warm_try", 0) > 5 and self.fire_ready(page)):
                        self.slot_warm_try = time.time()
                        asyncio.ensure_future(self.fire_warm(name, page, cfg))
                    fresh = [k for k, v in seen_left.items() if v > forced_left.get(k, 0)] if only else []
                    # 단, 화면 안 일정 다시 부르기(Apollo)였으면 화면이 이미 새 데이터라 그 자리에서 바로 찾는다 ('2번', 12/14)
                    # 35차: 새 빈자리 신호 → 화면에서 찾는 것과 함께, 그 날짜의 시간 번호를 받아 예약 요청을 바로 보낸다 (틀이 있을 때)
                    # 12/16 06:57 실제: 지켜보기가 이미 예약했는데(✅) 같은 차례에 늦게 온 일정 신호가 새 바로 보내기로 그 결과를
                    # 덮어써서(Duplicated) 완료 알림 없이 계속 돌았다 → 된 결과가 있으면 새로 보내지 않고 아래에서 마무리한다
                    if (fresh and not open_mode and (getattr(page, "_fire", None) is None or page._fire.done())
                            and not fire_won(page) and self.fire_ready(page)):
                        w = getattr(page, "_watch", None)
                        if w is not None and not w.done():      # 지켜보기가 조회·전송 중이면 그 결과를 먼저 보고 이어서 (겹쳐 보내지 않게)
                            page._fire = asyncio.ensure_future(self.fire_after_watch(w, name, page, cfg, list(fresh), cycle_at))
                        else:
                            page._fire = asyncio.ensure_future(self.fire_direct(name, page, cfg, list(fresh), cycle_at))
                    in_place = bool(fresh) and getattr(page, "_last_apollo", False) and getattr(self, "apollo_times", None) is not False
                    if in_place:
                        t_ip = time.time()
                        # 12/14 18:58 실제 기록: 다시 부르기는 '고른 날짜'의 시간 목록만 새로 받는다 → 빈자리 날짜를 먼저 고르고
                        # 그 날짜의 시간 목록만 한 번 더 다시 부른 뒤 찾는다 (요청 1~2개, 전체 새로고침+화면 확인 약 1.1초 대신)
                        # 12/14 19:36 실제 기록(12/25): 화면 안에서 못 찾는 데 4.1초를 쓰고 전체 새로고침 → 마지막 버튼에서 '마감'.
                        # 달력은 이미 그려져 있으니 날짜는 0.3초만 기다리고, 전체를 IN_PLACE_MAX초 안에 끝낸다 (넘으면 바로 전체 새로고침)
                        ip_day, picked = None, None
                        try:
                            ip_day = await asyncio.wait_for(self.reselect_and_refetch(name, page, cfg, fresh), IN_PLACE_MAX)
                            left_s = max(0.2, IN_PLACE_MAX - (time.time() - t_ip))
                            picked = await asyncio.wait_for(self.find_slot(
                                page, cfg, fresh, name, day_wait=0.3, times_wait=min(SOFT_TIMES_WAIT, left_s),
                                last_day=last_day), left_s + 0.3)
                        except asyncio.TimeoutError:
                            picked = None
                        except Exception:
                            picked = None
                        if not picked:
                            # 못 찾은 까닭을 남긴다 (날짜 상태·화면에 보인 시간): 다음에 이 길을 더 고치려고. 하루 10번까지
                            cnt = self.__dict__.setdefault("_ip_fail_n", {})
                            today = datetime.date.today().isoformat()
                            if cnt.get(today, 0) < 10:
                                cnt[today] = cnt.get(today, 0) + 1
                                self.log(f"{name}: (확인용) 화면 안에서 못 찾음 ({time.time() - t_ip:.2f}초, "
                                         f"{', '.join(sorted(fresh))} 날짜 상태: {ip_day}) → {self.screen_summary(name)}")
                        if picked:
                            refresh_how = "화면 안"
                            if self.apollo_times is None:
                                self.log(f"{name}: (확인용) 새로고침 없이 그 화면에서 바로 찾았어요 ({time.time() - t_ip:.2f}초).")
                            self.apollo_times = True
                            self._ip_fail_cnt = 0
                        elif self.apollo_times is None and ip_day in (True, "sel"):
                            # 12/14 19:42 실제 기록: 하루가 다 마감이던 날(12/25)은 달력 날짜가 꺼진 채라('off') 화면 안에서 못 찾는 게 당연한데,
                            # 이걸 '화면 안 다시 부르기가 안 되는 사이트'로 보고 껐다 → 19:43~19:45 취소표 4번 모두 전체 새로고침(신호→버튼 1.7~2.3초)
                            # 으로 가서 3번 놓침. 날짜를 고를 수 있었는데도 못 찾은 경우만 센다
                            # 못 찾음: 그새 다른 사람이 잡았을 수도 있다 → 바로 이어서 하는 전체 새로고침에서 보이면 그때 '안 되는 사이트'로 본다
                            self._ip_fail = time.time()
                            self.log(f"{name}: (확인용) 화면 안에서는 못 찾았어요 ({time.time() - t_ip:.2f}초) → 전체 새로고침으로 확인해요.")
                    picked = picked if in_place else None if (only == [] or fresh) else await self.find_slot(
                        page, cfg, only, name, times_wait=TIMES_WAIT_SEC if only is None else SOFT_TIMES_WAIT,
                        last_day=last_day)
                last_day = None
                check_sum, check_n = check_sum + time.time() - t_check, check_n + 1
                if open_mode and not picked and not open_snap and name == self.open_heir and refresh_how == "전체" \
                        and time.time() + self.offset >= self.open_ts + 0.5 and wk != "gate":
                    open_snap = True        # 오픈 직후 화면을 한 번 남긴다 (실제 네이버 오픈 화면 모양을 다음에 맞추려고)
                    await self.snapshot(name, page, "오픈직후_못찾음", quick=True)
                    self.log(f"{name}: 오픈 직후 화면: {self.screen_summary(name)}")
                if not picked and not open_mode and refresh_how in ("가벼운", "전체") and refresh_how not in diag_done:
                    diag_done.add(refresh_how)
                    ops = {}
                    for o in getattr(page, "_gql", []):
                        ops[o] = ops.get(o, 0) + 1
                    self.log(f"{name}: (확인용) {refresh_how} 새로고침·화면 확인 때 받은 데이터: "
                             + (", ".join(f"{k}×{v}" for k, v in ops.items()) or "없음"))
                if picked and refresh_how == "전체" and self.apollo_times is None and time.time() - getattr(self, "_ip_fail", 0) < 5:
                    # 화면 안에선 못 찾았는데 전체 새로고침에선 보임 → 화면 안 다시 부르기로 시간 목록이 안 바뀌는 걸 수도 있다.
                    # 한 번은 그새 바뀐 것일 수 있으니 연달아 2번일 때만 끈다 (한 번이라도 화면 안에서 찾았으면 끄지 않음)
                    self._ip_fail = 0
                    self._ip_fail_cnt = getattr(self, "_ip_fail_cnt", 0) + 1
                    if self._ip_fail_cnt >= 2:
                        self.apollo_times = False
                        self.log(f"{name}: (확인용) 전체 새로고침에선 보여서, 화면 안 다시 부르기로는 시간 목록이 안 바뀌는 걸로 봐요 → 다음부턴 바로 전체 새로고침.")
                    else:
                        self.log(f"{name}: (확인용) 화면 안에선 못 찾았는데 전체 새로고침에선 보였어요 (1/2) → 화면 안 찾기는 계속해요.")
                if picked:
                    # 일정 데이터 신호 뒤 바로 한 전체 새로고침에서 찾았으면, 그 가벼운 새로고침 시작부터의 시간도 남긴다
                    lead = cycle_at - t_signal if (refresh_how == "전체" and t_signal
                                                   and 0 <= cycle_at - t_signal < 5) else None
                    self.t_found_by[name] = (t_check, time.time(), refresh_how, refresh_s, lead)
                elif verify_full and refresh_how == "전체":
                    verify_full = False     # 위 안내 뒤 전체 새로고침으로 다시 본 결과를 한 번 남긴다
                    self.log(f"{name}: 전체 새로고침으로 다시 봤어요 ({time.time() - t_check:.2f}초) → {self.screen_summary()}")
                elif sched is not None:
                    # 일정 데이터는 빈자리가 있다는데 화면엔 없음 → 가벼운 새로고침은 시간 목록을 새로 받지 않으므로
                    # (화면의 시간 목록은 마지막 전체 새로고침 때 것) 기다리지 않고 바로 전체 새로고침으로 확인한다.
                    # 같은 상태로 계속 전체 새로고침만 하지 않게, 날짜별 '남은 수'가 늘었을 때만 한다.
                    # 예전엔 '열린 날짜 목록'이 바뀔 때만 해서, 원하지 않는 시간 하나가 이미 열려 있으면
                    # 그 날짜에 새 빈자리가 더 생겨도 5분마다 하는 전체 새로고침 때까지 못 봤다.
                    for lbl in page.__dict__.pop("_watch_closed", None) or []:
                        still_listed(lbl)       # (화면에서 찾는 사이 지켜보기가 '마감'을 받은 자리도 여기서 한 번 더)
                    left = self.open_left(sched, cfg)
                    grew = [k for k, v in left.items() if v > forced_left.get(k, 0)]
                    covered = sched_rows_months(sched)      # 이번 응답에 없는 달의 값은 그대로 둔다 (응답이 빠질 때 '늘었다'로 착각하지 않게)
                    forced_left = {k: v for k, v in forced_left.items() if k[:7] not in covered}
                    forced_left.update(left)
                    if grew:
                        t_signal = cycle_at     # 빈자리를 처음 보여 준 가벼운 새로고침을 시작한 시각
                        for k in grew:          # 남은 수가 늘었음 = 새 빈자리 → '방금 마감'으로 건너뛰던 그 날짜 시간도 다시 본다
                            self.forget_bad(f"{int(k[5:7])}/{int(k[8:10])} ")
                            self.forget_bad(f"{int(k[8:10])}일 ")
                        force_full, verify_full, rush = True, True, True
                        # 전체 새로고침 대신 그 날짜가 골라진 주소로 연다 (원하는 순서로 첫 날짜). 날짜 누르기·켜지길 기다림이 없어진다
                        order = [f"{today_y(m)}-{int(m):02d}-{int(d):02d}" for m, d in (cfg["days"] or []) if m and d]
                        page._sig_day = next((k for k in order if k in grew), sorted(grew)[0])
                        self.log(f"{name}: 일정 데이터에 {', '.join(f'{k}(남은 {left[k]})' for k in grew)} 빈자리가 새로 "
                                 f"보여요 → 화면의 시간 목록은 묵은 것이라 바로 전체 새로고침으로 확인해요.")
                        asyncio.get_running_loop().run_in_executor(None, self.save_sched, name, sched)
            except Exception:
                picked = None
            if getattr(page, "_fire", None) is not None and not picked:
                # 35차: 화면에선 못 찾았어도 바로 보낸 요청이 됐을 수 있다 → 결과를 보고(최대 3.5초), 됐으면 아래에서 마무리
                rf = await self.fire_result(page, FIRE_WAIT)
                if rf and rf.get("bookingId"):
                    picked = rf.get("label")
                else:
                    page._fire = None
                    for lbl in (rf or {}).get("closed") or []:
                        still_listed(lbl)
                    # 12/16 10:26 실제(12/18 15:00): 바로 보낸 요청이 '마감'인데 화면에선 못 찾아 아무 알림이 없었다 → 한 줄 알림
                    # (같은 시간은 1분에 한 번, 오픈런에선 안 보냄)
                    told = self.__dict__.setdefault("miss_told", {})
                    for lbl in ((rf or {}).get("closed") or [] if not open_mode else []):
                        if time.time() - told.get(lbl, 0) > 60:
                            told[lbl] = time.time()
                            telegram_bg(f"❌ {lbl} 놓쳤어요 (마감, 다른 사람이 먼저). 계속 살펴요.", self.log)
            if picked and self.running.is_set() and not blocked_page(page.url):
                if open_mode:
                    # 오픈런: 창마다 따로 진행한다 (다른 창은 이 시간을 빼고 다음 시간을 노림). 마지막 버튼은 한 창씩.
                    prev = self.chasing.get(picked)
                    if prev and prev != name:
                        self.log(f"{name}: {prev} 창이 '{picked}'를 노리다 {CHASE_STALE_SEC:g}초 넘게 굳어 있어서(먹통) 이 창이 이어서 해요.")
                    self.chasing[picked] = name
                    page._beat = time.time()
                    self.log(f"{name}: 🔔 '{picked}' 열림 → 선택했어요. 이어서 진행해요.")
                    if not self.open_told:      # 알림은 오픈런 처음 한 번만 (창 3개가 시간마다 보내면 너무 많음)
                        self.open_told = True
                        telegram_bg(f"🔓 예약이 열렸어요! {picked} → 예매 시도 중", self.log)
                else:
                    async with self.catch_lock:
                        if self.caught is not None:
                            return
                        self.caught = name
                    self.log(f"{name}: 🔔 빈자리 발견 → '{picked}' 선택했어요. 이어서 진행해요.")
                    # 2026-12-04 사용자 요청: CGV처럼 빈자리 발견·예매 시도 때 텔레그램 (결과는 끝나고 따로 보냄)
                    telegram_bg(f"🔔 빈자리 발견! {picked} → 예매 시도 중", self.log)
                self.ui.q.put(("picked" if open_mode else "caught", f"{name} 창: {picked}"))   # (17차: 오픈런은 '취소표'가 아님)
                try:
                    res = await self.finish_fire(name, page, cfg, picked, 0 if open_mode else FINAL_RETRIES)
                    if getattr(page, "_fire_label", None):      # 바로 보내기로 된 시간이 화면에서 고른 시간과 다를 수 있다
                        picked, page._fire_label = page._fire_label, None
                except GateBounce as e:
                    # 입구로 넘어감 → 그 시간은 남아 있을 수 있다. 건너뛰지 않고(60초), 화면 저장도 안 하고(입구를 누르는 게 급함)
                    # 다른 창도 그 시간을 노릴 수 있게 풀어 준 뒤 위로 → 입구면 바로 [예약하기]
                    if self.submitted == name:
                        self.submitted = None
                    self.caught = None
                    self.chasing.pop(picked, None)
                    self.gate_at.pop(name, None)
                    self.queued.pop(name, None)
                    in_queue = False
                    if self.trace:
                        self.trace.note(name, f"튕김: {e}")
                    self.log(f"{name}: '{picked}' {e} → 이 시간은 건너뛰지 않고, " +
                             ("다른 창의 로그인을 복사해 이어가요 (안 되면 이 창에서 직접 로그인해 주세요)." if "로그인" in str(e)
                              else "바로 [예약하기]를 눌러 순번을 받아요."))
                    continue
                except SlotClosed as e:
                    # 마감 안내 → 날짜 선택 화면(원래 주소)으로 돌아가 새로고침 감시를 계속한다
                    self.bad_slots[picked] = time.time() + CLOSED_SKIP_SEC
                    still_listed(picked)
                    told = self.__dict__.setdefault("miss_told", {})
                    if not open_mode and time.time() - told.get(picked, 0) > 10:   # 오픈런에선 놓칠 때마다 보내지 않고, 끝날 때 한 번만 알린다
                        told[picked] = time.time()
                        telegram_bg(f"❌ {picked} 놓쳤어요 (마감). 계속 살펴요.", self.log)
                    self.caught = None
                    self.chasing.pop(picked, None)
                    # [다음]에서 마감이면 아직 날짜 선택 화면이다 → 새로고침(붐빌 땐 0.3~1초 넘게) 없이 그 화면에 보이는
                    # 다른 원하는 시간부터 바로 눌러 본다 (연달아 2번까지. 화면이 조금 묵었어도 [다음]에서 바로 걸러진다)
                    on_cal = "/request" not in page.url and not blocked_page(page.url) and same_screen < 2
                    if on_cal:
                        # 마감 안내가 아직 떠 있으면(못 닫음) 같은 화면에서 다른 시간을 누르지 않는다: 그 안내를 다음 시간의 결과로
                        # 착각해 남은 시간을 30초 건너뛴다 (12/13 13차 훈련) → 새로고침으로 (안내도 같이 사라짐). 닫히는 틈 최대 0.2초.
                        try:
                            on_cal = await page.evaluate("""async (pat) => {
                                if (document.querySelectorAll('button[data-click-code="calendar.date"]').length < 28) return false;
                                const rx = new RegExp(pat), vis = e => !!e && e.getClientRects().length > 0;
                                const shown = () => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                                    for (let n = w.nextNode(); n; n = w.nextNode())
                                        if (n.nodeValue && n.nodeValue.length < 400 && rx.test(n.nodeValue) && vis(n.parentElement)) return true;
                                    return false; };
                                for (const end = Date.now() + 200; shown(); ) {
                                    if (Date.now() >= end) return false;
                                    await new Promise(r => setTimeout(r, 10));
                                }
                                return true; }""", CLOSED_RE.pattern)
                        except Exception:
                            on_cal = False
                    if on_cal:
                        same_screen += 1
                        last_day = picked.split(" ", 1)[0] if " " in picked else None
                        self.log(f"{name}: '{picked}' 마감됐어요 ({e}) → 새로고침 없이 이 화면의 다른 원하는 시간을 바로 찾아요 "
                                 f"(이 시간은 {CLOSED_SKIP_SEC}초 동안 건너뜀).")
                        refresh_how, refresh_s = "같은 화면", 0.0
                        continue
                    self.log(f"{name}: '{picked}' 마감됐어요 ({e}) → 날짜 선택 화면으로 돌아가 계속 살펴요 "
                             f"(이 시간은 {CLOSED_SKIP_SEC}초 동안 건너뜀).")
                    same_screen = 0
                    t = time.time()
                    try:
                        await page.goto(start_url, wait_until="domcontentloaded", timeout=15000)
                    except Exception:
                        pass
                    cycle_at = time.time()
                    refresh_how, refresh_s = "다시 열기", cycle_at - t
                    continue
                except Exception as e:
                    if self.submitted != name and getattr(page, "_crashed", 0):
                        # 마지막 버튼 전에 탭이 꺼짐 → 그 시간은 건너뛰지 않는다 (예전: 60초 건너뜀). 위에서 새 탭을 열고 바로 다시 찾는다
                        self.log(f"{name}: '{picked}' 진행 중 탭이 꺼졌어요 → 새 탭에서 바로 다시 찾아요.")
                        self.caught = None
                        self.chasing.pop(picked, None)
                        continue
                    if self.submitted == name and (getattr(page, "_crashed", 0) or page.is_closed()):
                        # 마지막 버튼 뒤 탭이 꺼짐 → 결과를 알 수 없다. 1인 1매라 이미 됐다면 다른 창은 '이미 예약' 안내를
                        # 받고 멈춘다 → 다른 창이 바로 이어가게 풀어 준다 (예전: 다른 창들이 15초 기다리다 모두 그만둠)
                        self.submitted = None
                        self.crash_submitted = (name, picked, "예약 버튼을 누른 뒤 꺼졌어요")
                        self.log(f"{name}: 예약 버튼을 누른 뒤 탭이 꺼졌어요 → 다른 창이 이어서 해요. (이 창은 다시 불러와요)")
                        self.caught = None
                        self.chasing.pop(picked, None)
                        continue
                    if self.submitted == name:      # 이 창이 마지막 버튼을 이미 눌렀음 → 중복 예약이 안 되게 여기서 멈춘다
                        self.log(f"{name}: 예약 버튼을 누른 뒤 확인 중 오류 ({e.__class__.__name__}). "
                                 "창을 직접 확인하세요. 취소표 잡기는 멈춰요.")
                        self.ui.q.put(("ready", f"{name} 창: {picked} (확인 필요)"))
                        self.running.clear()
                        return
                    # 마지막 버튼을 누르기 전에 실패 (그 사이 다른 사람이 가져감·실제로는 마감 등) → 다시 살핀다.
                    # 같은 시간을 계속 붙잡지 않게 그 시간은 60초 동안 건너뛴다.
                    # 사이트 오류 안내(SiteError)는 자리가 남아 있을 수 있어 3초만 건너뛴다.
                    skip = 3 if isinstance(e, SiteError) else 60
                    self.bad_slots[picked] = time.time() + skip
                    if not open_mode:
                        telegram_bg(f"❌ {picked} 예매 진행 실패 ({e.__class__.__name__}). 계속 살펴요.", self.log)
                    await self.snapshot(name, page, "진행실패", quick=True)
                    # (12/13: 예전엔 사이트 오류로 3초만 건너뛸 때도 기록에 '60초'라고 적었다)
                    self.log(f"{name}: '{picked}' 진행 실패 ({e.__class__.__name__}: {str(e)[:80]}) "
                             f"→ 이 시간은 {skip}초 동안 건너뛰고 다시 살펴요.")
                    self.caught = None
                    self.chasing.pop(picked, None)
                    try:
                        await page.goto(start_url, wait_until="domcontentloaded", timeout=15000)
                    except Exception:
                        pass
                    cycle_at = time.time()
                    continue
                self.chasing.pop(picked, None)
                if res == "other":      # 다른 창이 예약을 마쳤거나 누르는 중 → 이 창은 여기서 끝
                    return
                kind = "오픈런" if open_mode else "취소표"
                first_end = self.open_end is None
                self.open_end = self.open_end or res
                if res == "ready" and not first_end:
                    # 마지막 버튼을 직접 누르는 설정: 다른 창도 이미 준비됨 → 알림은 한 번만, 한 창만 누르도록 안내
                    self.log(f"{name}: 이 창도 준비됐어요 ({picked}). 중복 예약이 안 되게 [동의하고 예약하기]는 한 창에서만 누르세요.")
                    self.running.clear()
                    return
                msg = {"booked": f"🎉 네이버예약 {kind} 예약 완료! {picked}. 예약 내역에서 확인하세요.",
                       "pressed": f"⚠ 네이버예약 {picked} 예약 버튼을 눌렀는데 완료 화면이 안 보여요. 컴퓨터에서 확인하세요.",
                       "dup": f"⚠ 네이버예약 {picked} 누른 뒤 '이미 예약된 내역' 안내가 떴어요. 예약이 된 것 같아요 → 예약 내역을 꼭 확인하세요.",
                       "ready": f"🔔 네이버예약 {picked} 준비 끝! 컴퓨터에서 [동의하고 예약하기]만 누르세요."}.get(res)
                lost = getattr(self, "crash_submitted", None)
                if msg and lost and res in ("booked", "pressed", "dup"):
                    # 앞서 다른 창이 예약 버튼을 누른 뒤 꺼지거나 굳었으면 그 예약도 됐을 수 있다 (1인 1매라 보통은 '이미 예약'으로 걸러짐)
                    msg += (f" (앞서 {lost[0]} 창이 {lost[1]} {lost[2] if len(lost) > 2 else '예약 버튼을 누른 뒤 꺼졌어요'}. "
                            + ("그 예약이 된 것 같아요. 예약 내역을 확인하세요)" if res == "dup" else "두 개가 됐는지 예약 내역 확인하세요)"))
                self.running.clear()            # 다른 창들도 멈춘다 (알림을 보내는 동안 다른 창이 더 누르지 않게 먼저)
                if msg:
                    ok = await asyncio.get_running_loop().run_in_executor(None, telegram, msg)
                    self.log("알림을 보냈어요." if ok else "알림 실패 (몇 번 다시 보내도 안 됐어요).")
                return
            tries += 1
            if time.time() >= next_log:
                next_log = time.time() + CATCH_LOG_SEC
                if blocked_since is not None:
                    self.log(f"{name}: 아직 '운영하지 않는 예매 페이지'예요 ({(time.time() - blocked_since) / 60:.0f}분째, "
                             f"링크로 {tries}번 다시 열었어요). 계속 다시 열어요.")
                else:
                    avg = f", 화면 확인 평균 {check_sum / check_n:.2f}초" if check_n else ""
                    how = ", ".join(f"{label} {ref[k]}번(평균 {ref[k + '_s'] / ref[k]:.2f}초)"
                                    for k, label in (("soft", "가벼운 새로고침"), ("full", "전체 새로고침")) if ref[k])
                    st = getattr(self, "watch_stat", None) if HOURLY_WATCH else None
                    if st and (st["ok"] or st["bad"]):
                        how += ((" · " if how else "") + f"직접 잡기 조회 {st['ok']}번"
                                + (f"(평균 {st['ms'] / st['ok']:.0f}ms, 가장 김 {st['max']:.0f}ms)" if st["ok"] else "")
                                + (f", 실패 {st['bad']}번" if st["bad"] else ""))
                        self.watch_stat = {"ok": 0, "bad": 0, "ms": 0.0, "max": 0.0}
                    elif HOURLY_WATCH:
                        how += (" · " if how else "") + ("직접 잡기 꺼짐(조회 실패)" if getattr(self, "watch_off", False)
                                                         else "직접 잡기 조회 0번(틀이 없거나 쉬는 중)")
                    self.log(f"{name}: 아직 빈자리 없어요 (지금까지 {tries}번 확인{avg}"
                             + (f" · {how}" if how else "") + "). 계속 살펴요.")
                check_sum, check_n = 0.0, 0
                ref = {"soft": 0, "full": 0, "soft_s": 0.0, "full_s": 0.0}
            # N초는 '새로고침 시작 ~ 다음 새로고침 시작' 간격 (확인에 걸린 시간도 포함). ±10% 흔들림
            # 막혀 있어도 간격은 그대로: 네이버가 무작위로 막았다 푸는 것이라 계속 빨리 다시 연다 (사용자 판단, 2026-12-01)
            # 오픈런은 흔들림을 ±3%로 줄여 창끼리 엇갈린 차례(0.33초 간격)가 오래 유지되게 한다
            # 12/16 00:43 가원 님: 닫힌 동안 조회 때문에 다시 열림을 아예 안 늦게 → 기다리지 않고 뒤에서 돌린다. 방금 다시 연 직후(다음
            # 다시 열기까지 쉬는 틈)에 시작하고, 다음 다시 열기는 조회가 끝났든 말든 제때 한다(끊기면 다음 차례에 다시, 3번까지).
            if (blocked_since is not None and self.page_closed_at is not None and blocked_page(page.url)
                    and time.time() - getattr(self, "closed_probe_at", 0) >= CLOSED_PROBE_SEC
                    and (getattr(self, "closed_probe_task", None) is None or self.closed_probe_task.done())):
                self.closed_probe_at = time.time()
                self.closed_probe_task = asyncio.ensure_future(self.closed_probe(name, page, cfg))
            gap = OPEN_FAST_RELOAD if (open_mode and cycle_at < fast_until) else interval
            if blocked_since is not None and not open_mode:
                # 회사 PC가 2시간 닫힌 동안 47,000번 다시 열다가 '과다한 요청'으로 막혔다(12/16). 깅이는 설정 간격 유지를 골랐다
                # (닫힌 동안은 직접 쉼) → CLOSED_REOPEN_SEC=0이라 지금은 아무것도 안 바뀜
                gap = max(gap, CLOSED_REOPEN_SEC)
            if not open_mode and getattr(page, "_last_direct", False):
                # 12/14 팝콘 방식: 바로 부르기는 확인 1번에 요청 1개(달 넘기기는 2개) → 같은 부담으로 2배 자주 확인
                gap = max(min(0.25, interval), interval / 2)     # (0.5초면 0.25초마다, 0.25초보다 짧게 정했으면 그 값 그대로)
            end = cycle_at + gap * (random.uniform(0.97, 1.03) if open_mode else random.uniform(0.9, 1.1))
            if rush:
                # 일정 데이터에 빈자리가 먼저 보였을 때는 다음 차례(약 1초)를 기다리지 않는다.
                # 2026-12-04 11:45 '오후 2:30': 데이터에 보이고 화면 클릭까지 1.6초 → [다음] 뒤 이미 회색.
                # 열린 날짜 목록이 바뀔 때 한 번만이라 평소 새로고침 간격은 그대로다.
                end, rush = time.time(), False
            if open_mode and waiting_kind(page.url) == "gate" and name not in self.queued:
                # 46차: 새로고침 응답이 간격보다 오래 걸렸으면 end가 벌써 지나 아래 고리를 건너뛴다 → 막 열린 입구를 보지도 않고
                # 또 새로고침했다 (경쟁 판 4608: 순번 310 → 11208). 한 번은 단추를 보고 정한다.
                end = max(end, time.time() + 0.06)
            gate_hit = False
            while self.running.is_set() and (open_mode or self.caught is None) and time.time() < end:
                if getattr(page, "_crashed", 0):
                    break
                if name in self.queued:     # 정시 누르기 작업이 눌렀음 → 새로고침하지 않고 차례를 기다린다
                    break
                if name in self.gate_holds and not self.gate_holds[name][1].done():
                    end = max(end, time.time() + 0.05)
                    await asyncio.sleep(0.02)
                    continue
                if waiting_kind(page.url) == "gate" and name not in self.queued:
                    # 대기순번 발급 화면: 새로고침을 기다리는 동안에도 [예약하기]가 초록이 되는 순간 바로 누른다
                    # (화면 안에서 10ms마다 봄, 요청 없음. 예전엔 파이썬에서 0.1초마다 여러 번 물어봤다)
                    try:
                        gate_hit, _ = await self.update_queue(name, page, wait=max(0.0, min(1.0, end - time.time() - 0.02)))
                    except Exception:
                        gate_hit = False
                    if gate_hit:
                        break
                    if (getattr(page, "_gate_res", None) in ("none", "err") and open_mode
                            and time.time() - cycle_at < GATE_RENDER_MAX and time.time() >= end - 0.05):
                        # 입구 화면인데 단추가 아직 안 그려짐(붐벼서 데이터가 늦게 옴) → 지금 새로고침하면 그 응답을 버린다
                        if not getattr(page, "_gate_wait_told", False):
                            page._gate_wait_told = True
                            self.log(f"{name}: 입구 화면의 [예약하기] 단추가 아직 안 그려졌어요 (붐벼서 느림) → "
                                     f"새로고침하지 않고 그려질 때까지 기다려요 (최대 {GATE_RENDER_MAX:g}초).")
                        end = time.time() + 0.1
                    if getattr(page, "_gate_res", None) in ("err", "no") and time.time() < end - 0.01:
                        await asyncio.sleep(0.005)  # 화면이 바뀌는 중이면 아주 잠깐 쉬고 다시 (회색·안 그려짐은 화면 안에서 이미 기다렸음)
                    continue
                await asyncio.sleep(min(0.05, max(0.0, end - time.time())))
            if not self.running.is_set() or (self.caught is not None and not open_mode) or page.is_closed():
                break
            if gate_hit or name in self.queued:
                in_queue = True
                continue        # 순번을 받았으니 새로고침하지 않고 위에서 차례를 기다린다
            if getattr(page, "_gate_back_at", 0.0) > cycle_at:
                # 눌렀다가 되돌아왔거나 흰 화면이라 다시 연 입구 화면: 그때 새로고침한 것과 같다 (방금 열린 화면을 또 새로고침하지 않게, 46차)
                cycle_at = page._gate_back_at
                continue
            if await self.captcha_seen(name, page):
                await asyncio.sleep(0.5)        # 보안문자를 사람이 푸는 중 → 새로고침하지 않고 기다린다
                continue
            cycle_at = time.time()
            # 42차: 지켜보기는 새로고침 차례와 따로 제 박자(설정 간격)로 돈다. 12/16 06:57 실제처럼 일정 응답이 0.7초씩 걸리는
            # 차례에도 쉬지 않게. 여기선 조건이 맞는데 안 돌고 있으면 켜기만 한다 (요청 수는 그대로: 간격마다 날짜당 1개)
            watch_ok = lambda: (HOURLY_WATCH and not open_mode and blocked_since is None and not getattr(self, "watch_off", False)
                                and self.running.is_set() and self.caught is None and not self.booked_by and name not in self.queued
                                and not page.is_closed() and "/items/" in page.url and "/request" not in page.url
                                and waiting_kind(page.url) is None)
            if watch_ok() and (getattr(page, "_watch_loop", None) is None or page._watch_loop.done()):
                page._watch_loop = asyncio.ensure_future(self.watch_loop(name, page, cfg, watch_ok, interval))
            sched = None
            same_screen = 0
            if getattr(page, "_gql", None) is not None:
                page._gql.clear()
            try:
                u = page.url
                if not blocked_page(u) and (("/items/" in u and "/request" not in u) or "waiting.booking" in u):
                    # 1) 가벼운 새로고침 (예약 화면이고, 전체 새로고침할 차례가 아니고, 최근에 계속 실패하지 않았으면)
                    if ("/items/" in u and waiting_kind(u) is None and not open_mode and not force_full and time.time() >= soft_off_until
                            and time.time() - last_full < SOFT_FULL_EVERY and name not in self.queued):
                        t = time.time()
                        sched = await self.soft_refresh(page, want_months)
                        page._t_ref = time.time()
                        if sched is not None:
                            refresh_how, refresh_s = "가벼운", time.time() - t
                            ref["soft"], ref["soft_s"] = ref["soft"] + 1, ref["soft_s"] + refresh_s
                            soft_fail = 0
                        elif waiting_kind(page.url) is None:     # 입구로 넘어가서 안 된 건 실패로 세지 않는다
                            soft_fail += 1
                            if soft_fail >= SOFT_FAIL_MAX:
                                soft_off_until, soft_fail = time.time() + SOFT_FAIL_BACKOFF, 0
                                self.log(f"{name}: 가벼운 새로고침이 {SOFT_FAIL_MAX}번 연속 안 돼서 "
                                         f"{SOFT_FAIL_BACKOFF // 60}분 동안 전체 새로고침으로 해요.")
                    # 2) 안 됐거나 전체 새로고침할 차례면 기존 방식
                    #    (12/14 16:01: 확인하는 사이 입구로 넘어갔으면 새로고침하지 않는다 → 위에서 바로 [예약하기])
                    #    46차: '확인하는 사이 넘어온 입구'만이다. 처음부터 입구였는데 단추가 회색이거나 오류 화면이면 새로고침해야 초록이 된다.
                    #    12/14 16:15(#81)부터는 입구면 무조건 안 해서, 정시에 회색이던 창이 끝까지 회색 화면만 봤다 (가짜 서버: 60초 동안 0번)
                    gres = getattr(page, "_gate_res", None)
                    if sched is None and waiting_kind(page.url) == "gate" and (
                            wk != "gate" or (not open_mode and gres in ("none", "err")
                                             and time.time() - getattr(page, "_nav_at", 0.0) < GATE_RENDER_MAX)):
                        refresh_how, refresh_s = "입구로 넘어감", time.time() - cycle_at
                    elif sched is None:
                        t = time.time()
                        sig = getattr(page, "_sig_day", None)
                        page._sig_day = None
                        if sig and force_full:
                            await page.goto(with_start(start_url, sig), wait_until="domcontentloaded", timeout=15000)
                        elif "startDateTime=" in page.url and fresh_url(page.url) != page.url:
                            await page.goto(start_url, wait_until="domcontentloaded", timeout=15000)   # 지난 날짜가 박힌 주소는 다시 쓰지 않는다
                        else:
                            await page.reload(wait_until="domcontentloaded", timeout=15000)
                        refresh_how, refresh_s = "전체", time.time() - t
                        ref["full"], ref["full_s"] = ref["full"] + 1, ref["full_s"] + refresh_s
                        last_full, force_full = time.time(), False
                else:                   # 막힌 화면·다른 화면이면 새로고침 대신 원래 예약 주소로 다시 연다
                    await page.goto(start_url, wait_until="domcontentloaded", timeout=15000)
                    refresh_how, refresh_s = "다시 열기", time.time() - cycle_at
                    last_full = time.time()
            except Exception as e:
                why = str(e).strip().splitlines()[0][:80] if str(e).strip() else ""
                self.log(f"{name}: 새로고침 실패 ({e.__class__.__name__}{': ' + why if why else ''}) → 다음 차례에 다시 해요.")
                page._nav_fail = time.time()        # 실패한 직후의 주소는 믿지 않는다 (아래 '막힌 게 풀렸어요' 판단)

    def save_sched(self, name, sched):
        """'데이터엔 빈자리, 화면엔 없음'일 때의 일정 데이터를 화면기록에 남긴다 (시간별 정보가 들었는지 보려고). 하루 5개까지."""
        try:
            today = datetime.date.today().isoformat()
            cnt = self.__dict__.setdefault("_sched_cnt", {})
            if cnt.get(today, 0) >= 5:
                return
            cnt[today] = cnt.get(today, 0) + 1
            d = BASE / "화면기록"
            d.mkdir(parents=True, exist_ok=True)
            f = d / f"네이버_{datetime.datetime.now():%Y%m%d_%H%M%S}_{name}_일정데이터.json"
            f.write_text(json.dumps(sched, ensure_ascii=False)[:300000], encoding="utf-8")
        except Exception:
            pass

    @classmethod
    def sale_days(cls, sched):
        """일정 응답에서 예약을 받는 날(매진 포함) 목록 [date, …]. 모르면 []."""
        out = []
        for r in cls.day_rows(sched) or []:
            key = str(r.get("dateKey") or r.get("date") or "")[:10]
            try:
                day = datetime.date.fromisoformat(key)
            except ValueError:
                continue
            if r.get("isSaleDay") or r.get("hasBookableSlots") or (r.get("stock") or 0) > 0:
                out.append(day)
        return sorted(set(out))

    async def read_avail(self):
        """[예약창에서 읽기]: 열린 예약창 하나에서 가벼운 새로고침으로 지금 보이는 달의 일정 데이터를 받아
        예약 받는 날을 UI로 보낸다. 오픈 전·대기 화면이면 빈 목록."""
        days = []
        try:
            for name, page in list(self.pages):
                if page.is_closed():
                    continue
                sched = await self.soft_refresh(page)
                if sched:
                    days = self.sale_days(sched)
                    self.log(f"{name}: 일정 데이터에서 예약 받는 날 {len(days)}일을 읽었어요.")
                    break
        except Exception as e:
            self.log(f"예약 가능한 날 읽기 실패: {type(e).__name__}")
        self.ui.q.put(("avail", days))

    async def soft_refresh(self, page, months=()):
        """달력 [다음 달]→[이전 달](또는 반대)을 눌러 일정 데이터만 새로 받는다. 성공하면 그 응답(JSON), 아니면 None.
        페이지를 다시 불러오지 않으므로 전체 새로고침(0.6~1초 + 요청 15개 안팎)보다 훨씬 가볍다.
        먼저 빠른 길(돌아오는 달 응답만 기다림)로 하고, 안 되면 그 자리에서 예전 길로 한다.
        빠른 길이 연속 2번 안 되고 예전 길은 되면 이번 감시 동안은 예전 길만 쓴다."""
        page._last_apollo = False
        if waiting_kind(page.url) is not None:
            return None     # 입구·대기 화면으로 넘어감 → 달력 새로고침을 시도하지 않고 바로 [예약하기] 쪽으로 (12/14 16:01)
        if APOLLO_SOFT and getattr(self, "apollo_fail", 0) < 3:
            res = await self.soft_refresh_apollo(page, months)
            if waiting_kind(page.url) is not None:
                return None
            if res is not None:
                page._last_apollo = True
                page._last_direct = getattr(self, "_apollo_n", 1) <= 1     # 요청 1개일 때만 확인 간격을 줄인다 (부담 그대로)
                self.apollo_fail = 0
                return res
        if DIRECT_SOFT and getattr(self, "direct_fail", 0) < 3:
            self.track_net(page)
            res = await self.soft_refresh_direct(page, months)
            page._last_direct = res is not None
            if res is not None:
                self.direct_fail = 0
                return res
            if getattr(page, "_sched_req", None):
                self.direct_fail = getattr(self, "direct_fail", 0) + 1
                if self.direct_fail >= 3:
                    self.log("일정 데이터 바로 부르기가 이 화면에선 안 돼서 달 넘기기 방식으로 해요.")
        if waiting_kind(page.url) is not None:
            return None
        if not self.soft_slow_only:
            res = await self.soft_refresh_fast(page, months)
            if res is not None:
                self.soft_fast_fail = 0
                return res
            got = await self.soft_refresh_slow(page, months)
            if got is not None:
                self.soft_fast_fail += 1
                if self.soft_fast_fail >= 2:
                    self.soft_slow_only = True
                    self.log("가벼운 새로고침 빠른 길이 이 화면에선 안 돼서 예전 길(달 응답 2개를 차례로 기다림)로 해요.")
            return got
        return await self.soft_refresh_slow(page, months)

    SOFT_DIR_JS = """() => {
        const ok = w => { const e = document.querySelector(`[data-click-code="calendar.${w}month"]`);
            return !!e && !e.disabled && e.getAttribute('aria-disabled') !== 'true' && !!e.offsetParent; };
        return [ok('next'), ok('prev')]; }"""

    async def soft_dir(self, page, months):
        """가벼운 새로고침에서 먼저 넘길 쪽. 원하는 날짜가 앞 달에도 있으면 앞 달로 넘겼다 돌아온다 (두 달 응답을 다 쓰려고).
        돌려주는 값: (first, second, 넘겨 본 달도 원하는 달인지)."""
        nxt, prv = await page.evaluate(self.SOFT_DIR_JS)
        cur = None
        if months:
            try:
                cur = await page.evaluate(CAL_MONTH_JS)
            except Exception:
                cur = None
        if cur:
            m = int(cur[5:7])
            pm, nm = (12 if m == 1 else m - 1), (1 if m == 12 else m + 1)
            if prv and pm in months:
                return "prev", "next", True
            if nxt and nm in months:
                return "next", "prev", True
        return ("next", "prev", False) if nxt else ("prev", "next", False)

    async def reselect_and_refetch(self, name, page, cfg, fresh):
        """빈자리가 새로 보인 날짜(원하는 순서로 첫 날짜)를 화면에서 고르고, 화면의 일정 질의를 다시 불러 그 날짜의 시간 목록을 새로 받는다.
        돌려주는 값: 그 날짜의 화면 상태 (True 누름 / 'sel' 이미 골라짐 / 'off' 꺼져 있음 / False 못 찾음) — 기록용."""
        try:
            order = [(m, d) for m, d in (cfg["days"] or []) if d and any(
                int(k[8:10]) == int(d) and (m is None or int(k[5:7]) == m) for k in fresh)]
            if not order:
                k = sorted(fresh)[0]
                order = [(int(k[5:7]), int(k[8:10]))]
            m, d = order[0]
            got = await self._wait_day(page, d, 0.3)       # (달은 지금 보이는 달. 다른 달이면 표시가 안 돼 그냥 넘어감)
            if got is True:
                await self.click_sel(page, "[data-nbk-day]")    # find_slot과 같은 길
                await asyncio.sleep(0.03)    # 날짜를 누른 뒤 화면이 그 날짜의 질의로 바뀌는 틈
            elif got != "sel":
                return got
            # 평소엔 날짜별 질의만 다시 부르므로, 빈자리가 보인 이때만 시간 목록 질의(hourlySchedule)를 다시 부른다
            await asyncio.wait_for(page.evaluate(APOLLO_REFETCH_JS, "hourly"), 1.0)
            return got
        except Exception as e:
            return f"오류 {type(e).__name__}"

    async def soft_refresh_apollo(self, page, months=()):
        """12/14 '2번': 화면이 쓰는 일정 질의(Apollo)를 그 자리에서 다시 부른다. 사이트가 받은 답으로 화면(달력·시간 목록)을
        직접 바꾸므로, 빈자리가 보이면 전체 새로고침(0.6~0.8초) 없이 바로 누를 수 있다. 안 되면 None (그러면 바로 부르기)."""
        try:
            r = await asyncio.wait_for(page.evaluate(APOLLO_REFETCH_JS, "^schedule$"), 2.0)
        except Exception as e:
            r = {"why": type(e).__name__}
        data = (r or {}).get("data")
        if data and self.day_rows(data) is not None:
            sm = sched_month(data)
            if months and sm and int(str(sm)[-2:]) not in months:
                return None
            self._apollo_n = r.get("n") or 1
            if not getattr(self, "_apollo_told", False):
                self._apollo_told = True
                self.log(f"(확인용) 화면 안 일정 다시 부르기(새로고침 없음) 돼요 → 빈자리가 보이면 그 화면에서 바로 눌러요 (질의 {r.get('n')}개).")
            return data
        if waiting_kind(page.url) is not None:
            return None         # 입구로 넘어가는 중이라 안 된 것 → 실패로 세지 않는다
        self.apollo_fail = getattr(self, "apollo_fail", 0) + 1
        if self.apollo_fail >= 3:
            why = (r or {}).get("why")
            names = (r or {}).get("names")
            self.log(f"(확인용) 화면 안 일정 다시 부르기가 안 돼요 ({why}{': ' + ', '.join(names) if names else ''}) → "
                     "일정 데이터 바로 부르기로 해요.")
        return None

    async def soft_refresh_direct(self, page, months=()):
        """12/14 팝콘 방식: 사이트가 보냈던 일정 요청을 화면 안에서 그대로 한 번 다시 부른다 (달 넘기기 2번 → 요청 1개, 약 0.3초 빠름).
        아직 기억한 요청이 없거나 실패·다른 달이면 None (그러면 달 넘기기 방식)."""
        req = getattr(page, "_sched_req", None)
        if not req:
            return None
        try:
            data = await asyncio.wait_for(page.evaluate(SCHED_FETCH_JS, list(req)), 2.0)
        except Exception:
            return None
        if not data or self.day_rows(data) is None:
            return None
        sm = sched_month(data)
        if months and sm and int(str(sm)[-2:]) not in months:
            return None
        return data

    async def soft_refresh_fast(self, page, months=()):
        """[다음 달]을 누르고 화면이 바뀌면 바로 [이전 달]을 눌러, 돌아온 달의 일정 응답만 기다린다 (요청 수는 예전과 같음)."""
        got = asyncio.Queue()

        def on(r):
            if "opName=schedule" in r.url and r.request.method == "POST":
                got.put_nowait(r)
        page.on("response", on)
        try:
            first, second, both = await self.soft_dir(page, months)
            ym = await page.evaluate(SOFT_BOTH_JS, [first, second])
            if not ym:
                return None
            if ym.startswith("moved:"):         # 원래 달로 못 돌아옴 → 달력을 원래 달로 되돌려 놓는다
                try:
                    await self.goto_month(page, int(ym[-2:]))
                except Exception:
                    pass
                return None
            # 보통 0.1~0.2초면 온다. 1.5초 안에 안 오면 이 길이 안 먹는 것으로 보고 예전 길로 (예전 길은 2.5초까지 기다림)
            end = time.time() + min(SOFT_TIMEOUT_MS, 1500) / 1000
            base, other = None, None
            while True:
                left = end - time.time()
                if left <= 0:
                    return base
                try:
                    r = await asyncio.wait_for(got.get(), left)
                except asyncio.TimeoutError:
                    return base
                if r.status != 200:
                    continue
                try:
                    data = await r.json()
                except Exception:
                    continue
                if sched_month(data) == ym:     # 돌아온 달의 응답
                    base = data
                elif both:                      # 넘겨 본 달도 원하는 달이면 그 응답도 쓴다
                    other = data
                if base is not None and other is not None:
                    return merge_sched(base, other)
                if base is not None:
                    if not both:
                        return base
                    end = min(end, time.time() + 0.3)   # 넘겨 본 달 응답은 조금만 더 기다린다 (없으면 돌아온 달만)
        except Exception:
            return None
        finally:
            try:
                page.remove_listener("response", on)
            except Exception:
                pass

    async def soft_refresh_slow(self, page, months=()):
        """예전 길: [다음 달] 응답을 기다린 뒤 [이전 달]을 누르고 그 응답을 돌려준다."""
        js = """(which) => { const e = document.querySelector(`[data-click-code="calendar.${which}month"]`);
            if (!e || e.disabled || e.getAttribute('aria-disabled') === 'true' || !e.offsetParent) return false;
            e.click(); return true; }"""
        t0 = None
        try:
            t0 = await page.evaluate(CAL_MONTH_JS)
            first, second, both = await self.soft_dir(page, months)
            is_sched = lambda r: "opName=schedule" in r.url and r.request.method == "POST"   # noqa: E731
            async with page.expect_response(is_sched, timeout=SOFT_TIMEOUT_MS) as info0:
                if not await page.evaluate(js, first):
                    return None
            other = None
            if both:
                try:
                    r0 = await info0.value
                    other = await r0.json() if r0.status == 200 else None
                except Exception:
                    other = None
            async with page.expect_response(is_sched, timeout=SOFT_TIMEOUT_MS) as info:
                if not await page.evaluate(js, second):
                    return None
            resp = await info.value
            if resp.status != 200:
                return None
            data = await resp.json()
            if t0 and sched_month(data) not in (t0, None):     # 늦게 온 다른 달 응답이면 쓰지 않는다
                return None
            return merge_sched(data, other) if other else data
        except Exception:
            return None
        finally:
            # 중간에 실패해 달력이 다른 달에 머물면, 달을 안 적은 날짜('4')를 다른 달에서 찾게 되므로 원래 달로 되돌린다
            try:
                if t0 and await page.evaluate(CAL_MONTH_JS) not in (t0, None):
                    await self.goto_month(page, int(t0[-2:]))
            except Exception:
                pass

    @staticmethod
    def day_rows(sched):
        """일정 응답의 날짜별 줄 목록. daily.date(그 달 전체)와 daily.summary(일부)를 합친다. 모르면 None.
        (12/4 응답: date엔 30일치, summary엔 3일치만 있었다. 예전엔 summary만 봐서 그 밖의 날짜는 늘 '모름'이었다)"""
        try:
            daily = sched["data"]["schedule"]["bizItemSchedule"]["daily"]
        except Exception:
            return None
        rows = {}
        for r in list((daily.get("date") or {}).values()) + list(daily.get("summary") or []):
            if isinstance(r, dict):
                key = str(r.get("dateKey") or r.get("date") or "")[:10]
                if key:
                    rows[key] = {**rows.get(key, {}), **r}
        return list(rows.values()) or None

    @classmethod
    def open_left(cls, sched, cfg):
        """원하는 날짜 중 빈자리가 있다고 나온 날짜와 남은 수 {'2026-12-04': 1}. 남은 수를 모르면 1로 본다."""
        want = cfg["days"] or []
        out = {}
        for r in cls.day_rows(sched) or []:
            key = str(r.get("dateKey") or r.get("date") or "")[:10]
            try:
                y, m, d = (int(x) for x in key.split("-"))
            except (ValueError, TypeError):
                continue
            if want and not any((mm is None or mm == m) and int(dd) == d for mm, dd in want):
                continue
            stock, booked = r.get("stock") or 0, r.get("bookingCount") or 0
            if r.get("hasBookableSlots") or (r.get("isSaleDay") and stock > booked):
                out[key] = max(stock - booked, 1)
        return out

    @classmethod
    def open_days(cls, sched, cfg):
        """일정 응답에서 원하는 날짜 중 빈자리가 있다고 나온 날짜들 (예: ['2026-12-04']). 모르면 None."""
        rows = cls.day_rows(sched)
        if rows is None:
            return None
        want = cfg["days"] or []
        out, seen = [], set()
        for r in rows or []:
            key = r.get("dateKey") or r.get("date") or ""
            try:
                y, m, d = (int(x) for x in str(key)[:10].split("-"))
            except (ValueError, TypeError):
                continue
            hit = [(mm, dd) for mm, dd in want if (mm is None or mm == m) and int(dd) == d]
            if want and not hit:
                continue
            seen.update(hit)
            stock, booked = r.get("stock") or 0, r.get("bookingCount") or 0
            if r.get("hasBookableSlots") or (r.get("isSaleDay") and stock > booked):
                out.append(f"{y:04d}-{m:02d}-{d:02d}")
        if not want:
            return out if rows else None
        # 응답에 안 나온 원하는 날짜(응답 모양이 바뀜·다른 달 등)는 '매진'이 아니라 '모름' → 화면에서 확인하도록
        # 끝에 '?'를 붙여 넣는다. (빼 버리면 5분마다 한 번 하는 전체 새로고침 때까지 그 날짜를 화면에서 안 본다)
        if not seen:
            return None
        today = time.localtime()
        for mm, dd in want:
            if (mm, dd) not in seen:
                mon = mm or today.tm_mon
                out.append(f"{today.tm_year:04d}-{mon:02d}-{int(dd):02d}?")
        return out

    async def find_slot(self, page, cfg, only=None, name=None, day_wait=DAY_WAIT_SEC, times_wait=TIMES_WAIT_SEC,
                        nav_wait=8, last_day=None):
        """원하는 날짜들을 차례로 눌러 보고, 원하는 시간이 열려 있으면 그 시간을 눌러 돌려준다.
        only: 일정 데이터상 빈자리가 있는 날짜 키 목록(['2026-12-04']). 주면 그 날짜만 화면에서 확인한다.
        name: 이 창 이름. 오픈런에서 다른 창이 진행 중인 시간(self.chasing)은 건너뛴다."""
        days = cfg["days"] or [(None, "")]
        if last_day:    # 방금 그 날짜에서 마감 → 그 날짜의 다른 시간도 묵은 정보일 수 있어 다른 날짜부터 본다
            days = [x for x in days if f"{x[0]}/{x[1]}" != last_day] + [x for x in days if f"{x[0]}/{x[1]}" == last_day]
        seen = self.screen_seen = {}    # 이번 확인에서 화면에 보인 날짜별 열린 시간 (기록용)
        if name:
            self.screen_seen_by[name] = seen    # 창 여러 개가 함께 확인해도 섞이지 않게 이 창 것은 따로
        today = datetime.date.today()
        for month, day in days:
            # 지난 날짜는 달력에서 못 누르니 건너뛴다. (2026-12-05 0:54~5:06 '12/4, 12/5'로 시작했더니
            # 지난 12/4를 날마다 3초씩 기다리느라 한 번 확인에 평균 16초 걸렸다)
            if day and ((month in (None, today.month) and int(day) < today.day)
                        or (month is not None and 0 < today.month - month <= 2)):
                continue
            if day and only is not None and not any(
                    int(k[8:10]) == int(day) and (month is None or int(k[5:7]) == month) for k in only):
                continue        # 일정 데이터상 이 날짜는 매진 → 화면에서 눌러 볼 필요 없음
            if day:
                if month and not await self.goto_month(page, month, nav_wait):
                    continue
                # 새로고침 직후 달력이 그려질 틈 (최대 2초, 화면 안에서 15ms마다 확인)
                found = await self._wait_day(page, day, day_wait)
                if found not in (True, "sel"):      # 그 날짜가 꺼져 있음(매진)·아직 안 그려짐 → 바로 다음 날짜
                    seen[f"{month}/{day}" if month else f"{day}일"] = None
                    if found == "off":      # 그 날짜가 통째로 매진으로 보임 → 다음에 다시 열리면 진짜 취소표다
                        self.forget_bad(f"{month}/{day} " if month else f"{day}일 ")
                    continue
                if found is True:       # 이미 골라져 있으면('sel') 다시 누르지 않는다 (예전: 누르고 0.08초 쉬기)
                    stale = await self.has_times(page)      # 앞 날짜의 시간 목록이 남아 있으면 바뀔 틈을 준다
                    await self.click_sel(page, "[data-nbk-day]")
                    if stale:
                        await asyncio.sleep(0.08)
            await self._wait_times(page, times_wait)    # 시간 목록이 그려질 틈 (평소 최대 2초, 15ms마다)
            label = f"{month}/{day} " if month else (f"{day}일 " if day else "")
            now = time.time()
            skip = {k[len(label):] for k, until in getattr(self, "bad_slots", {}).items()
                    if until > now and k.startswith(label)}
            # (그 창이 굳어 CHASE_STALE_SEC 넘게 진척이 없으면 건너뛰지 않는다: 16차, 예전엔 굳은 창이 맡은 시간을 영영 못 노림)
            chase = set() if OPEN_SAME_SLOT else {k[len(label):] for k, who in list(self.chasing.items())
                                                  if who != name and k.startswith(label)
                                                  and not self.stuck(who, CHASE_STALE_SEC)}
            skip |= chase
            until = day_limit(cfg, month, day)
            wants = times_for(cfg, month, day)
            picked = await self.click_time(page, wants, skip, until)
            # 19차: 시간을 누르는 사이(수십 ms) 다른 창이 같은 시간을 먼저 골랐으면 이 화면에서 다른 시간을 다시 누른다 (창마다 다른 시간).
            # 예전: 오픈 직후 두 창이 거의 같이 찾으면 같은 시간을 골라('굳어 있어서(먹통)'이라는 틀린 기록과 함께) 둘이 한 시간에 묶이고
            # 다른 원하는 시간은 아무도 안 노렸다 (가짜 서버 t15_slowbook_fail: 3:00에 두 창 → 앞 창 결과가 19초 느려 3:30·4:00까지 놓침).
            # 여기서 확인한 뒤 catch_one이 노리는 시간으로 적을 때까지 기다림(await)이 없어 다른 창이 끼어들 틈이 없다.
            while picked and name and not OPEN_SAME_SLOT:
                who = self.chasing.get(label + picked)
                if not who or who == name or self.stuck(who, CHASE_STALE_SEC):
                    break
                self.log(f"{name}: '{label + picked}'는 {who} 창이 방금 먼저 골라서 이 창은 다른 시간을 골라요.")
                skip.add(picked)
                picked = await self.click_time(page, wants, skip, until)
            if picked:
                return label + picked
            try:
                btns = await self.time_buttons(page)
                # 건너뛰던 시간이 화면에서 매진으로 보이면 건너뛰기를 지운다 → 그 뒤 다시 열리면(취소표) 바로 누른다.
                # (예전: 오픈 1초에 마감된 시간에 20초 뒤 취소표가 나와도 30초가 지날 때까지 '원하는 시간 아님'으로 넘김)
                self.forget_bad(label, [t for t, en in btns if not en])
                seen[label.strip() or "-"] = [t + ("(다른 창이 진행 중이라 건너뜀)" if t in chase else
                                                   "(방금 마감돼 잠깐 건너뜀)" if t in skip else
                                                   "(그날 마지막 시간 뒤라 안 잡음)" if until is not None
                                                   and (slot_hm(t) or (0, 0)) > until else "") for t, en in btns if en]
            except Exception:
                pass
        return None

    def forget_bad(self, label, times=None):
        """'방금 마감'으로 건너뛰던 시간(bad_slots) 중 label 날짜의 것(times를 주면 그 시간만)을 지운다.
        화면이나 일정 데이터가 '정말 매진'을 보여 주면, 그 뒤 다시 열리는 건 묵은 정보가 아니라 새 빈자리(취소표)라서."""
        bad = getattr(self, "bad_slots", None)
        if not bad or not label:
            return
        for k in [k for k in bad if k.startswith(label) and (times is None or k[len(label):] in times)]:
            bad.pop(k, None)

    def screen_summary(self, name=None):
        """마지막 확인에서 화면에 보인 열린 시간 (예: '12/4: 오후 7:30, 오후 8:00 (원하는 시간 아님)').
        name을 주면 그 창의 마지막 확인 (오픈런은 창 여러 개가 함께 확인해서)."""
        seen = (self.screen_seen_by.get(name) if name else getattr(self, "screen_seen", None)) or {}
        if not seen:
            return "화면에서 그 날짜를 못 봤어요"
        parts = []
        for k, v in seen.items():
            if isinstance(v, str):
                parts.append(f"{k}: {v}")
            elif v is None:
                parts.append(f"{k}: 날짜가 꺼져 있음")
            elif not v:
                parts.append(f"{k}: 열린 시간 없음")
            elif all("건너뜀" in x for x in v):
                parts.append(f"{k}: {', '.join(v)}")
            else:
                parts.append(f"{k}: {', '.join(v)} (원하는 시간 아님)")
        return " / ".join(parts)

    TIME_RE = r"^\s*(오전|오후)\s*\d{1,2}:\d{2}\s*$"

    async def time_buttons(self, page):
        """보이는 회차(시간) 버튼과 선택 가능 여부."""
        return await page.evaluate(TIME_BUTTONS_JS, self.TIME_RE)

    async def has_times(self, page):
        try:
            return bool(await self.time_buttons(page))
        except Exception:
            return False

    async def wait_calendar(self, page, sec):
        """네이버 예약 달력이 그려질 때까지 화면 안에서 15ms마다 본다 (최대 sec초).
        돌려주는 값: 'cal'(달력 있음) / 'closed'(달력 없이 '예약오픈'·'오픈 예정' 같은 안내나 '잠시 후 다시' 같은 오류만)
        / False(시간 안에 둘 다 아님)."""
        return await self.wait_js(page, WAIT_CAL_JS, None, sec) or False

    async def _wait_times(self, page, sec):
        """시간 목록이 보일 때까지 화면 안에서 15ms마다 본다 (최대 sec초). 보이면 True.
        예전: 파이썬에서 20ms마다 물어봐 한 번에 약 30ms씩 걸렸다."""
        return bool(await self.wait_js(page, f"(re) => ({TIME_BUTTONS_JS})(re).length > 0", self.TIME_RE, sec))

    async def _wait_day(self, page, day, sec):
        """달력에 day가 그려질 때까지 화면 안에서 15ms마다 본다 (최대 sec초).
        돌려주는 값: True(표시함) / 'sel'(이미 골라져 있음) / 'off'(고를 수 없음) / False(시간 안에 안 그려짐)."""
        return await self.wait_js(page, f"(a) => ({DAY_JS})(a)", [int(day), True], sec) or False

    async def click_time(self, page, wants, skip=(), until=None):
        """until=(h, m): 그 날짜의 마지막 시간. 그보다 늦은 회차는 열려 있어도 안 누른다 (날짜별 마지막 시간)."""
        btns = await self.time_buttons(page)
        ok = [t for t, en in btns if en and t not in skip]
        if until is not None:
            ok = [t for t in ok if (slot_hm(t) or (0, 0)) <= until]
        if not ok:
            return None
        choice = None
        for w in wants:
            if w == "*":
                choice = ok[0]
                if len(ok) > 1:
                    # '아무거나'는 남은 수가 가장 많은 시간부터 (같으면 앞 시간). 붐빌 때 화면은 조금 지난 모습이라 남은 수가
                    # 적은 시간은 [다음]을 누를 때 이미 매진일 때가 많다 (12/13 훈련: 맨 앞 시간부터 골라 두 번 '마감'을 받는 사이
                    # 뒤쪽 저녁 시간은 1초 넘게 남아 있었다). 남은 수가 안 보이는 화면이면 예전처럼 맨 앞 시간.
                    try:
                        left = await page.evaluate(TIME_LEFT_JS, ok)
                    except Exception:
                        left = None
                    if left:
                        choice = max(ok, key=lambda t: (left.get(t, -1), -ok.index(t)))
                break
            if w in ok:
                choice = w
                break
        if not choice:
            return None
        await self.click_sel(page, f'[data-nbk-time="{choice}"]')
        return choice

    async def goto_month(self, page, month, wait=8):
        """달력 제목(예: 2026.11)이 원하는 달이 될 때까지 다음/이전 화살표를 누른다."""
        clicks, give_up = 0, time.time() + wait   # 달력이 아직 안 그려졌으면 최대 wait초(기본 8초) 기다림
        while clicks < 6:
            cur = await page.evaluate(MONTH_NAV_JS)
            if cur == month:
                return True
            if cur is None:
                if time.time() > give_up:
                    return False
                await asyncio.sleep(0.03)       # 새로고침 직후 달력이 그려지는 순간을 놓치지 않게 (예전 0.2초)
                continue
            diff = (month - cur) % 12
            which = "next" if diff <= 6 else "prev"
            # 화면 안에서 바로 누르고 제목이 바뀔 때까지만 기다린다 (예전: 진짜 클릭 + 0.35초 쉬기 → 1월 날짜는 매번 0.4초 넘게 손해)
            # 달을 넘기면 제목은 바로 바뀌지만 그 달 일정 데이터는 조금 뒤에 온다 (그 전엔 날짜가 모두 꺼져 보임).
            # 예전엔 0.35초를 그냥 쉬었다 (붐벼서 데이터가 늦으면 원하는 날짜를 '꺼짐'으로 보고 넘어감).
            # 이제는 그 달 일정 응답이 올 때까지(최대 3초) 기다리고, 화면이 다시 그려질 틈(잠잠해질 때까지)만 준다.
            got = asyncio.get_running_loop().create_future()

            def on_resp(r):
                if "opName=schedule" in r.url and not got.done():
                    got.set_result(r)
            page.on("response", on_resp)
            try:
                t_click = time.time()
                await self.click_sel(page, f'[data-nbk-nav="{which}"]', 2000)
                clicks += 1
                if not await self.wait_js(page, f"(c) => ({MONTH_NAV_JS})() !== c", int(cur), 1.5):
                    await asyncio.sleep(0.05)
                t_end = time.time() + 3.0
                while not got.done() and time.time() < t_end:
                    await asyncio.wait([got], timeout=0.05)
                    # 응답이 안 보여도(앱이 저장해 둔 것을 쓰는 등) 0.35초 지나 켜진 날짜가 보이면 데이터가 있는 것
                    if not got.done() and time.time() - t_click >= 0.35:
                        try:
                            if await page.evaluate(ANY_DAY_ON_JS):
                                break
                        except Exception:
                            pass
                if got.done():      # 응답이 왔으면 화면이 그 데이터로 다시 그려질 때까지 (바뀐 뒤 20ms 잠잠, 최대 0.3초)
                    await self.wait_js(page, QUIET_JS, [20, 300, True], 0.6)
            finally:
                try:
                    page.remove_listener("response", on_resp)
                except Exception:
                    pass
        return False

    async def click_day(self, page, day, month=None):
        """(필요하면 달을 넘긴 뒤) 달력(1~28 숫자가 모여 있는 영역)에서 day를 누른다.
        이미 골라져 있으면 누르지 않고 'sel'을 돌려준다 (주소의 startDateTime 날짜는 열 때부터 골라져 있다)."""
        if month and not await self.goto_month(page, month):
            self.log(f"달력을 {month}월로 못 넘겼어요.")
            return False             # 다른 달의 같은 날짜를 누르지 않게
        found = False
        for _ in range(15):          # 달을 넘긴 직전엔 날짜가 아직 비활성일 수 있어 3초까지 다시 봄
            found = await self._mark_day(page, day)
            if found:
                break
            await asyncio.sleep(0.2)
        if found is True:
            await self.press(page, page.locator("[data-nbk-day]").first, 3000)
        return found

    async def _mark_day(self, page, day, report_off=False):
        """달력의 day를 표시하면 True(이미 골라져 있으면 'sel'). report_off=True면 그 날짜를 고를 수 없을 때 'off'."""
        return await page.evaluate(DAY_JS, [int(day), report_off])

    # ---------- 요청 바로 보내기 (35차) ----------
    def fire_save(self, sub, hr):
        """방금 화면이 보낸 마지막 버튼 요청(+시간 목록 요청)을 다음에 쓸 틀로 둔다. 서버가 알아들은 것(예약됨·마감)만."""
        try:
            res = sub.get("res") or {}
            codes = [str((e.get("extensions") or {}).get("code") or e.get("message")) for e in (res.get("errors") or []) if isinstance(e, dict)]
            ok = bool(((res.get("data") or {}).get("submitBooking") or {}).get("bookingId"))
            if not ok and "RT47" not in codes:
                return
            body = json.loads(sub["post"])
            inp = ((body.get("variables") or {}).get("input")) if isinstance(body, dict) else None
            if not isinstance(inp, dict) or not inp.get("slotId") or not hr:
                return
            hb = json.loads(hr["post"])
            if not isinstance(hb, dict) or "scheduleParams" not in (hb.get("variables") or {}):
                return
            old = getattr(self, "fire_tpl", None) or self.fire_load()
            same = None if not old else old["submit"]["body"]["variables"]["input"].get("csrfToken") == inp.get("csrfToken")
            self.fire_tpl = {"saved": time.time(), "biz": str(inp.get("businessId")), "item": str(inp.get("bizItemId")),
                             "submit": {"url": sub["url"], "headers": sub["headers"], "body": body},
                             "hourly": {"url": hr["url"], "headers": hr["headers"], "body": hb}}
            first = old is None
            try:
                (BASE / FIRE_FILE).write_text(json.dumps(self.fire_tpl, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
            self.log("(바로 보내기) 방금 요청을 틀로 저장했어요" + (" → 다음 빈자리부터 요청을 바로 보내요." if first else
                     f" (보안 값은 지난번과 {'같아요' if same else '달라요'}).") )
        except Exception as e:
            self.log(f"(바로 보내기) 틀 저장 실패 ({e.__class__.__name__})")

    def fire_load(self):
        try:
            t = json.loads((BASE / FIRE_FILE).read_text(encoding="utf-8"))
            return t if t.get("submit") and t.get("hourly") else None
        except Exception:
            return None

    def fire_ready(self, page):
        """지금 이 예약 페이지에 쓸 틀이 있으면 돌려준다."""
        if not DIRECT_FIRE or getattr(self, "fire_off", False) or time.time() < getattr(self, "limited_until", 0):
            return None
        # 12/16 11:48 실제: 대기열(20분 입장권)이 켜진 때 바로 보낸 요청은 'PbpWaitingRoomTicketJwtRequired'로 거절되고,
        # 바로 뒤 화면 누르기까지 '이전 요청 처리 중'(Duplicated)으로 거절돼 빈자리를 놓쳤다 → 입장권이 도는 동안은 화면 누르기로만
        if time.time() - getattr(self, "ticket_seen_at", 0) < TICKET_FIRE_BLOCK and (
                not TICKET_FIRE or getattr(self, "ticket_fire_bad", False) or not self.ticket_now()):
            if not getattr(self, "ticket_block_told", False):
                self.ticket_block_told = True
                self.log("(바로 보내기) 대기열 입장권이 도는 동안은 바로 보내지 않아요 → 화면 누르기로 해요 (" +
                         ("입장권을 실어 보냈는데도 거절됐어요" if getattr(self, "ticket_fire_bad", False) else "실을 입장권을 아직 못 읽었어요") + ").")
            return None
        if getattr(self, "fire_tpl", None) is None:
            self.fire_tpl = self.fire_load() or False
            if self.fire_tpl:
                self.log(f"(바로 보내기) 저장해 둔 틀을 읽었어요 ({dur(max(60, time.time() - self.fire_tpl.get('saved', 0)))} 전 것) → 빈자리가 보이면 요청을 바로 보내요.")
        t = self.fire_tpl
        if not t or f"/bizes/{t.get('biz')}/items/{t.get('item')}" not in page.url:
            return None
        return t

    async def fire_direct(self, name, page, cfg, dates, t_sig, retry_ms=FIRE_RETRY_MS, given=None, done=None):
        """빈자리가 보인 날짜들의 시간 목록을 창 안에서 받아, 원하는 시간 하나에 예약 요청을 바로 보낸다. 결과 dict (못 보냈으면 slot 없음)."""
        tpl = self.fire_ready(page)
        if not tpl:
            return None
        days = []
        order = [(m, int(d)) for m, d in (cfg.get("days") or [])]
        bad = getattr(self, "bad_slots", {})
        for key in dates:
            try:
                y, m, d = (int(x) for x in key[:10].split("-"))
            except ValueError:
                continue
            times = [hhmm_of(t) for t in (times_for(cfg, m, str(d)) or ["*"])]
            skip = [hhmm_of(lbl.split(" ", 1)[1]) for lbl, until in bad.items()
                    if until > time.time() and lbl.startswith(f"{m}/{d} ") and " " in lbl]
            rank = next((i for i, (mm, dd) in enumerate(order) if dd == d and (mm is None or mm == m)), len(order))
            days.append((rank, {"date": key[:10], "times": [t for t in times if t], "skip": [t for t in skip if t]}))
        days = [x for _, x in sorted(days, key=lambda z: z[0])]
        if not days:
            return None
        # 38차 한꺼번에 보내기 (취소표 잡기에서만): 미리 받아 둔 시간 번호가 그 날짜들에 다 있으면, 지난번 받았을 때 '빈자리 없던'
        # 원하는 시간 전부에 동시에 보낸다. (그때 이미 비어 있던 시간은 뺀다: 여러 개가 한꺼번에 예약되지 않게 + 눌러도 마감인 자리)
        salvo, cache = [], getattr(self, "slot_cache", {})
        if FIRE_SALVO and retry_ms > 0 and time.time() - getattr(self, "slot_cache_at", 0) < SLOT_WARM_SEC * 3:
            for day in days:
                c = cache.get(day["date"])
                if not c:
                    salvo = []
                    break
                ts = sorted(c) if "*" in day["times"] else [t for t in day["times"] if t in c]
                salvo += [{"date": day["date"], "time": t, "slotId": c[t]["slotId"], "iso": c[t]["iso"], "price": c[t]["price"]}
                          for t in ts if t not in day["skip"] and not c[t].get("free")]
            salvo = salvo[:FIRE_SALVO_MAX]
        if given:                       # 41차 지켜보기: 방금 본 빈 시간 하나(시간 번호를 이미 앎)에 시간 목록 없이 바로
            salvo = [given]
        t0 = time.time()
        t_ref = getattr(page, "_t_ref", 0)          # 가벼운 새로고침(일정 데이터)이 끝난 때 (12/16 방법 A: 0.4초가 어디에 쓰이는지)
        if done is not None:            # 42차: 지켜보기가 창 안에서 이미 보낸 결과 → 여기선 기록·뒤처리만 한다
            r, given = done, True
        else:
            try:
                r = await asyncio.wait_for(page.evaluate(FIRE_JS, {"days": days, "submit": tpl["submit"], "hourly": tpl["hourly"],
                                                                   "tries": FIRE_TRIES, "retry_ms": retry_ms, "salvo": salvo, "ticket": self.ticket_now()}), 8)
            except Exception as e:
                r = {"err": f"{e.__class__.__name__}: {str(e)[:80]}", "steps": []}
        r = r or {}
        if given:
            r.pop("salvo", None)        # 하나만 보낸 것 → 아래에서 평소 바로 보내기와 똑같이 다룬다
        sl = r.get("slot")
        if sl:
            mo, dd = int(sl["date"][5:7]), int(sl["date"][8:10])
            r["label"] = f"{mo}/{dd} {site_of(sl['time'])}"
        codes = r.get("errors") or []
        lab = lambda x: f"{int(x['date'][5:7])}/{int(x['date'][8:10])} {site_of(x['time'])}"
        r["closed"] = [lab(x) for x in (r.get("tried") or []) if x.get("code") == "RT47"]
        for lbl in r["closed"]:                      # '마감'이 확인된 시간은 화면 쪽도 잠깐 건너뛴다
            # (한꺼번에 보낸 것은 적지 않는다: 그 날짜에 곧 다시 나오는 취소표에 또 보낼 수 있게. 화면이 고른 시간만 건너뜀)
            if hasattr(self, "bad_slots") and not r.get("salvo"):
                self.bad_slots[lbl] = max(self.bad_slots.get(lbl, 0), time.time() + CLOSED_SKIP_SEC)
        if r.get("salvo"):
            from collections import Counter
            cnt = Counter(x.get("code") for x in r.get("tried") or [])
            self.log(f"{name}: ⚡ (바로 보내기) 한꺼번에 {r['salvo']}개 보냄 → " + ", ".join(f"{k} {v}개" for k, v in cnt.items())
                     + f" (가장 늦은 응답 {r.get('ms')}ms)")
            if len(r.get("booked") or []) > 1:
                more = ", ".join(lab(x) for x in r["booked"])
                self.log(f"{name}: ⚠ 한꺼번에 보내기로 {len(r['booked'])}개가 예약됐어요: {more}. 필요 없는 것은 네이버 예약 내역에서 취소하세요.")
                telegram_bg(f"⚠ 한꺼번에 {len(r['booked'])}개가 예약됐어요: {more}. 필요 없는 것은 취소하세요.", self.log)
            # 다음 확인 때 시간 번호·빈 시간을 다시 받는다 (그 사이 신호가 또 오면 지금 것으로 한꺼번에 보냄)
            self.slot_cache_at, self.slot_warm_try = time.time() - SLOT_WARM_SEC - 1, 0
        elif len(r.get("tried") or []) > 1:
            self.log(f"{name}: ⚡ (바로 보내기) 차례로 보냄: " + " → ".join(f"{lab(x)} {x.get('code')} {x.get('ms')}ms" for x in r["tried"]))
        what = ("✅ 예약됨 (번호 " + str(r.get("bookingId")) + ")" if r.get("bookingId") else
                "마감(RT47) — 다른 사람이 먼저" if codes and all(c == "RT47" for c in codes) else
                f"안 됨 ({', '.join(codes) or r.get('err') or '응답 모양이 다름'}, 상태 {r.get('status')})" if sl else
                "보낼 시간을 못 찾음 (" + "; ".join(r.get("steps") or []) [:200] + (r.get("err") or "") + ")")
        if given and r.get("closed"):
            # 지켜보기가 본 '빈 시간'이 마감(유령 자리 등) → 남은 수가 그때보다 늘기 전에는 지켜보기가 다시 보내지 않는다
            dead = self.__dict__.setdefault("watch_dead", {})
            for x in r.get("tried") or []:
                if x.get("code") == "RT47":
                    dead[lab(x)] = x.get("free") or (given.get("free", 1) if isinstance(given, dict) else 1)
            page._watch_closed = list(getattr(page, "_watch_closed", [])) + list(r["closed"])
        self.log(f"{name}: ⚡ (바로 보내기{' · 직접 잡기' if given else ''}) {r.get('label') or ', '.join(x['date'] for x in days)} → {what} · "
                 + (f"시간 목록 조회 {r.get('hourly_ms')}ms → 본 뒤 +{(r.get('sent_ms') or 0) - (r.get('hourly_ms') or 0)}ms에 창 안에서 바로 보냄" if done is not None else
                    f"{'시간 목록에서 본 뒤' if given else '신호 뒤'} {t0 - t_sig:.2f}초에 시작")
                 + (f"(일정 받기 {t_ref - t_sig:.2f} + 준비 {t0 - t_ref:.2f}"
                    + (f" + 창 안 시작 {r['wall0'] / 1000 - t0:.2f}" if r.get("wall0") else "") + ")" if t_sig <= t_ref <= t0 and not given else "")
                 + (f", 시간 목록 {r.get('hourly_ms')}ms" if done is None else "")
                 + (f" (다시 받기 {r.get('rounds')}번, {r.get('found_ms')}ms)" if (r.get('rounds') or 1) > 1 else "")
                 + (f" · 시간 목록 응답들: {', '.join(r.get('trace') or [])}" if not sl else "")
                 + ((f", 요청 보냄 +{r.get('sent_ms')}ms" if done is None else "") + f", 응답 {r.get('ms')}ms" if sl else ""))
        if r.get("salvo") and not r.get("bookingId") and codes and all(c == "RT47" for c in codes):
            told = self.__dict__.setdefault("fire_gone_told", {})
            key = ",".join(x["date"][5:] for x in days)
            if time.time() - told.get(key, 0) > 60:
                told[key] = time.time()
                telegram_bg(f"❌ {key.replace('-', '/')} 빈자리에 요청 {r['salvo']}개를 한꺼번에 보냈지만 모두 마감이었어요 (다른 사람이 먼저). 계속 살펴요.", self.log)
        if not sl and not r.get("err") and retry_ms > 0:
            # 12/15 00:26: 빈자리가 보였다 사라졌는데 아무 소식이 없었다 → 한 줄 알림 (날짜마다 1분에 한 번)
            told = self.__dict__.setdefault("fire_gone_told", {})
            key = ",".join(x["date"][5:] for x in days)
            if time.time() - told.get(key, 0) > 60:
                told[key] = time.time()
                telegram_bg(f"👀 {key.replace('-', '/')} 빈자리가 잠깐 보였는데 시간 목록에 뜨기 전에 사라졌어요 (다른 사람이 먼저). 계속 살펴요.", self.log)
        if any("WaitingRoom" in c for c in codes):
            had = self.ticket_now()
            self.ticket_seen_at = time.time()
            if had:         # 입장권을 실었는데도 거절: 그새 새 입장권으로 바뀐 게 아니면 이번 실행에선 화면 누르기로만
                if not await self.ticket_fetch(name, page):
                    self.ticket_fire_bad = True
                    self.ticket_block_told = False
            else:
                asyncio.ensure_future(self.ticket_fetch(name, page))
            if not getattr(self, "ticket_clue_told2", False):
                self.ticket_clue_told2 = True
                asyncio.ensure_future(self.ticket_clues(name, page))
        if sl and not r.get("bookingId") and any(c not in ("RT47", "Duplicated") and "WaitingRoom" not in c for c in codes):
            self.fire_fails = getattr(self, "fire_fails", 0) + 1
            if self.fire_fails >= FIRE_FAIL_MAX:
                self.fire_off = True
                self.log("(바로 보내기) 연달아 안 돼서 이번 실행에선 꺼요 → 화면 누르기로만 해요 (다음 마지막 버튼 뒤 틀을 새로 받아요).")
        elif sl:
            self.fire_fails = 0
        return r

    @staticmethod
    def submit_verdict(page, t_press):
        """이 누름(t_press) 뒤에 나간 예약 요청의 네이버 응답: ('ok', 번호) / ('err', 코드) / ('wait', None: 아직 응답 중) / ('unknown', None) / (None, None: 요청 없음)."""
        waiting = False
        for rec in reversed(getattr(page, "_submits", None) or []):
            if rec.get("t", 0) < t_press - 0.05:
                break
            res = rec.get("res")
            if res is None:
                waiting = True
                continue
            if not isinstance(res, dict):
                continue
            if "why" in res and "data" not in res and "errors" not in res:
                return "lost", None         # 응답은 왔는데 내용을 못 읽음 (화면이 바로 넘어감)
            bid = ((res.get("data") or {}).get("submitBooking") or {}).get("bookingId") if isinstance(res.get("data"), dict) else None
            if bid:
                return "ok", bid
            errs = res.get("errors") or []
            if errs:
                e0 = errs[0] if isinstance(errs[0], dict) else {}
                return "err", str((e0.get("extensions") or {}).get("code") or e0.get("message") or "?")[:40]
            return "unknown", None      # 모르는 모양의 응답 → 화면으로 판단
        return ("wait", None) if waiting else (None, None)

    async def fire_after_watch(self, watch, name, page, cfg, dates, t_sig):
        """새 빈자리 신호가 왔는데 지켜보기가 조회·전송 중 → 그 결과를 먼저 본다(대개 이미 끝남). 됐으면 그 결과,
        안 됐거나 보낸 게 없으면 이어서 평소 바로 보내기. (한 계정의 동시 요청은 네이버가 'Duplicated'로 거절하므로 겹쳐 보내지 않는다)"""
        try:
            r = await asyncio.wait_for(asyncio.shield(watch), 4)
        except Exception:
            r = None
        if r and r.get("bookingId"):
            return r
        r2 = await self.fire_direct(name, page, cfg, dates, t_sig)
        if r and r2 is not None and r.get("closed"):
            r2["closed"] = list(r2.get("closed") or []) + [x for x in r["closed"] if x not in (r2.get("closed") or [])]
        return r2 if r2 is not None else r

    async def watch_loop(self, name, page, cfg, ok, interval):
        """지켜보기를 설정 간격마다 한 번씩 돌린다 (조건이 안 맞으면 끝남 → 본 흐름이 다시 켬). 보내는 중인 요청이 있으면 그 차례는 쉰다."""
        while ok():
            t = time.time()
            if getattr(page, "_fire", None) is None or page._fire.done():
                page._watch = asyncio.ensure_future(self.watch_run(name, page, cfg))
                try:
                    r = await page._watch
                except BaseException:
                    r = None
                if r is not None and (r.get("bookingId") or not r.get("closed")):
                    return                          # 됐거나 마감 아닌 답 → 본 흐름이 마무리한 뒤 조건이 맞으면 다시 켠다 (마감이면 계속 돈다)
            await asyncio.sleep(max(0.05, interval - (time.time() - t)))

    async def watch_run(self, name, page, cfg):
        """41·42차 지켜보기 한 번: 원하는 날짜의 시간 목록을 창 안에서 받고, 원하는 빈 시간이 있으면 그 자리에서 바로 보낸다.
        보낸 결과(dict)를 돌려주고 page._fire에도 둔다 (아래 본 흐름이 마무리). 보낸 게 없으면 None."""
        tpl = self.fire_ready(page)
        if not tpl:
            return None
        today, days = datetime.date.today(), []
        bad, dead = getattr(self, "bad_slots", {}), self.__dict__.setdefault("watch_dead", {})
        now = time.time()
        for m, d in (cfg.get("days") or [])[:8]:
            m = m or today.month
            key = f"{today.year + (1 if m < today.month else 0):04d}-{int(m):02d}-{int(d):02d}"
            pre = f"{int(m)}/{int(d)} "
            skip = {hhmm_of(l[len(pre):]): 9999 for l, until in bad.items() if l.startswith(pre) and until > now}
            skip.update({hhmm_of(l[len(pre):]): n for l, n in dead.items() if l.startswith(pre)})
            days.append({"date": key, "times": [t for t in (hhmm_of(x) for x in (times_for(cfg, m, str(d)) or [])) if t],
                         "skip": {k: v for k, v in skip.items() if k}})
        if not days:
            return None
        t0 = time.time()
        try:
            out = await asyncio.wait_for(page.evaluate(WATCH_JS, {"hourly": tpl["hourly"], "submit": tpl["submit"], "days": days, "tries": FIRE_TRIES, "ticket": self.ticket_now()}), 12)
        except BaseException:
            out = None
        out = out or {}
        res = out.get("res") or {}
        st = self.__dict__.setdefault("watch_stat", {"ok": 0, "bad": 0, "ms": 0.0, "max": 0.0})   # 사후 기록용 (숫자만 셈)
        if not any(res.get(x["date"]) for x in days):
            st["bad"] += 1
            self.watch_err = getattr(self, "watch_err", 0) + 1
            if self.watch_err == WATCH_ERR_MAX:
                self.watch_off = True
                why = " / ".join(str(v) for v in (out.get("why") or {}).values())[:120] or "창이 답하지 않음"
                self.log(f"(직접 잡기) 시간 목록 조회가 {WATCH_ERR_MAX}번 연달아 안 돼서 이번 실행에선 꺼요 → 평소 방식으로만 해요. (마지막 답: {why})")
            return None
        self.watch_err = 0
        self.watch_n = getattr(self, "watch_n", 0) + 1
        ms = out.get("q_ms") or (time.time() - t0) * 1000
        st["ok"] += 1
        st["ms"] += ms
        st["max"] = max(st["max"], ms)
        for lbl in list(dead):                      # 헛자리가 목록에서 빠졌다 → 다음에 다시 뜨면 새 빈자리로 본다
            mm, dd = lbl.split(" ")[0].split("/")
            rows = next((res.get(x["date"]) for x in days if int(x["date"][5:7]) == int(mm) and int(x["date"][8:10]) == int(dd)), None)
            hh = hhmm_of(lbl.split(" ", 1)[1])
            if rows and any(r["t"] == hh and not r.get("free") for r in rows):
                dead.pop(lbl, None)
        if not out.get("fire"):
            return None
        f = out["fire"]
        f["wall0"] = out.get("wall0")
        r = await self.fire_direct(name, page, cfg, [x["date"] for x in days], t0, 0, done=f)
        if r is not None and (getattr(page, "_fire", None) is None or (page._fire.done() and not fire_won(page))):
            fut = asyncio.get_running_loop().create_future()
            fut.set_result(r)
            page._fire = fut                        # 본 흐름이 다음 차례에 이 결과를 보고 마무리한다 (됐으면 🎉, 마감이면 건너뛰기)
        return r

    async def closed_probe(self, name, page, cfg):
        """예약 페이지가 닫혀 있을 때 시간 목록(hourlySchedule)을 물어본다 (조회만, CLOSED_PROBE_SEC마다, 창 여러 개라도 한 번씩).
        12/16 00:12 실제: 닫혀 있어도 답이 온다(12/19 13:00 남은 1). 처음 한 번은 답을 그대로 기록하고, 그 뒤엔 빈 시간이 새로 보일 때만
        기록·알림. 다시 열어 보기를 오래 붙잡지 않게 CLOSED_PROBE_MS 안에 끝낸다."""
        tpl = getattr(self, "fire_tpl", None) or self.fire_load()
        hourly = tpl["hourly"] if tpl else hourly_default(cfg.get("url") or "")
        first = not getattr(self, "closed_seen", None)
        if first:
            self.closed_seen = {"_": True}
        if not hourly:
            if first:
                self.log(f"{name}: (확인용) 닫힌 동안 빈자리 조회: 예약 주소에서 상품 번호를 못 읽어서 못 물어봤어요.")
            return
        today, dates = datetime.date.today(), []
        for m, d in (cfg.get("days") or [])[:4]:
            m = m or today.month
            dates.append(f"{today.year + (1 if m < today.month else 0):04d}-{int(m):02d}-{int(d):02d}")
        try:
            res = await asyncio.wait_for(page.evaluate(PROBE_JS, {"hourly": hourly, "dates": dates, "ms": CLOSED_PROBE_MS}),
                                         CLOSED_PROBE_MS / 1000 + 0.3)
        except Exception as e:
            # 다시 열기와 겹쳐 끊긴 것 → 다음 차례에 바로 다시 (연달아 3번까지만, 그 뒤엔 다음 주기에)
            self.closed_probe_miss = getattr(self, "closed_probe_miss", 0) + 1
            if self.closed_probe_miss <= 3:
                self.closed_probe_at = 0
            else:
                self.closed_probe_miss = 0
                if first:
                    self.log(f"{name}: (확인용) 닫힌 동안 빈자리 조회: 못 물어봤어요 ({type(e).__name__}). 다음 주기에 다시 물어요.")
            if first:
                self.closed_seen = None         # 처음 답을 아직 못 받음 → 다음에 받으면 '처음'으로 기록
            return
        self.closed_probe_miss = 0
        fresh, allfree, got = [], [], False
        lab = lambda t: f"{'오전' if int(t[:2]) < 12 else '오후'} {int(t[:2]) if int(t[:2]) <= 12 else int(t[:2]) - 12}:{t[3:5]}"
        for o in res or []:
            md = f"{int(o['d'][5:7])}/{int(o['d'][8:10])}"
            if first:
                if o.get("err"):
                    self.log(f"{name}: (확인용) 닫힌 동안 빈자리 조회 {md}: 요청이 안 갔어요 ({o['err']})")
                elif o.get("n"):
                    free = ", ".join(o["free"][:8]) + (" …" if len(o["free"]) > 8 else "")
                    self.log(f"{name}: (확인용) 닫힌 동안 빈자리 조회 {md}: 답이 와요 (상태 {o.get('status')}, {o.get('ms')}ms) · "
                             f"{o['n']}타임 중 빈 시간 {len(o['free'])}개" + (f" ({free})" if free else ""))
                else:
                    self.log(f"{name}: (확인용) 닫힌 동안 빈자리 조회 {md}: 시간 목록이 안 와요 (상태 {o.get('status')}, {o.get('ms')}ms, "
                             f"오류 {o.get('codes') or '없음'}) · 답 앞부분: {o.get('head')}")
            if not o.get("n"):
                continue                        # 답을 못 받은 날은 그대로 둔다 (없어졌다고 보지 않음)
            got = True
            now_free = {x.split(" ")[0]: x.split(" ")[1] for x in o["free"]}
            # (12/16 00:59 가원 님: 설정한 날짜의 빈 시간은 설정 안 한 시간도 다 보이게)
            old = self.closed_seen.get(o["d"], {})
            for t, left in now_free.items():
                allfree.append(f"{md} {lab(t)}({left})")
                if t not in old:
                    fresh.append(f"{md} {lab(t)} (남은 {left})")
            self.closed_seen[o["d"]] = now_free
        if got:
            _PAGE["free"] = (time.time(), allfree)      # 서버시간 옆 '빈자리' 줄 (12/16 가원 님: 내가 볼 수 있게 적어 줘)
        if fresh:
            txt = ", ".join(fresh[:6]) + (" …" if len(fresh) > 6 else "")
            # 12/16 00:29 가원 님: 텔레그램·디스코드로는 보내지 말고 풍뎅이에만 적기 (기록 창 + 서버시간 옆 '빈자리' 줄)
            self.log(f"👀 닫힌 동안 빈자리가 보여요: {txt}. 페이지가 열리면 바로 잡아요.")

    async def fire_warm(self, name, page, cfg):
        """원하는 날짜들의 시간 번호(slotId)와 지금 빈 시간을 창 안에서 받아 둔다 (한꺼번에 보내기용)."""
        tpl = self.fire_ready(page)
        if not tpl:
            return
        today, dates = datetime.date.today(), []
        for m, d in (cfg.get("days") or [])[:10]:
            m = m or today.month
            dates.append(f"{today.year + (1 if m < today.month else 0):04d}-{int(m):02d}-{int(d):02d}")
        try:
            res = await asyncio.wait_for(page.evaluate(WARM_JS, {"hourly": tpl["hourly"], "dates": dates}), 6)
        except Exception:
            self.slot_cache_at = time.time() - SLOT_WARM_SEC + 5      # 화면이 넘어가는 중 등 → 5초 뒤 다시
            return
        cache = {d: {x["t"]: x for x in rows} for d, rows in (res or {}).items() if rows}
        if not cache:
            return
        first = not getattr(self, "slot_cache", None)
        self.slot_cache, self.slot_cache_at = cache, time.time()
        if first:
            self.log(f"{name}: (바로 보내기) 시간 번호를 미리 받아 뒀어요 ({len(cache)}일, {sum(len(v) for v in cache.values())}타임) → "
                     f"빈자리 신호가 오면 원하는 시간 전부에 한꺼번에 보내요.")

    async def fire_open(self, name, page, cfg):
        """오픈런용 바로 보내기: 원하는 날짜 전부를 대상으로, 마지막 버튼 차례(self.submitted)를 쥐고 보낸다 → 다른 창이 그 사이
        마지막 버튼을 누르지 않는다(한 사람 한 번). 됐으면 booked_by를 바로 적는다."""
        async with self.submit_lock:
            if self.booked_by or self.submitted:
                return None
            self.submitted, self.submitted_slot = name, "(바로 보내기)"
        r = None
        try:
            today = datetime.date.today()
            dates = []
            for m, d in (cfg.get("days") or [])[:8]:
                m = m or today.month
                y = today.year + (1 if m < today.month else 0)
                dates.append(f"{y:04d}-{int(m):02d}-{int(d):02d}")
            # 오픈런에선 다시 받기를 하지 않는다 (차례를 오래 쥐면 화면 누르기를 막음). 오픈런 시간 동안 1초에 한 번만.
            r = await self.fire_direct(name, page, cfg, dates, time.time(), 0)
            if r and r.get("bookingId"):
                self.booked_by = name
            return r
        finally:
            if self.submitted == name and not (r and r.get("bookingId")):
                self.submitted = None

    async def finish_fire(self, name, page, cfg, picked, retries):
        """finish와 같되, 화면 쪽이 중간에 실패해도(예: 바로 보낸 요청이 먼저 잡아서 화면엔 '마감') 바로 보낸 요청이 됐으면 완료로 본다."""
        try:
            return await self.finish(name, page, cfg, picked, retries)
        except Exception:
            if getattr(page, "_fire", None) is not None:
                rf = await self.fire_result(page, FIRE_WAIT)
                if rf and rf.get("bookingId"):
                    if self.submitted == name:
                        self.submitted = None
                    return self.fire_booked(name, page, rf)
            raise

    async def fire_result(self, page, wait):
        """바로 보낸 요청의 결과. 아직이면 wait초까지 기다린다. 없거나 못 받으면 None."""
        t = getattr(page, "_fire", None)
        if t is None:
            return None
        if not t.done() and wait > 0:
            try:
                await asyncio.wait_for(asyncio.shield(t), wait)
            except Exception:
                pass
        if not t.done():
            return None
        try:
            return t.result()
        except Exception:
            return None

    def fire_booked(self, name, page, r):
        self.booked_by = name
        page._fire_label, page._fire = r.get("label"), None
        if self.trace:
            self.trace.mark(name, "예약 완료(바로 보내기)")
        self.log(f"{name}: 🎉 예약 신청 완료 ({r.get('label')}) — 요청 바로 보내기로 됐어요. 네이버 예약 내역에서 확인하세요.")
        self.ui.q.put(("booked", f"{name} 창: {r.get('label')}"))
        return "booked"

    async def _log_direct_research(self, name, page, picked, t_press):
        """(연구용, 12/14 20시) 다른 매크로처럼 '빈자리를 보면 예약 요청을 바로 보내기'를 만들려고, 마지막 버튼 요청에서
        시간·날짜·번호 값(DIRECT_SAFE_RE)과, 바로 앞 시간 목록 요청의 변수·그 시간 한 칸의 모양을 남긴다. 하루 3번까지.
        이름·연락처·토큰 같은 개인 값은 남기지 않는다 (입장권은 '어디에 들어 있는지' 이름만)."""
        end = time.time() + 4
        while time.time() < end and not (getattr(page, "_direct", {}).get("submit") or {}).get("res"):
            await asyncio.sleep(0.1)
        try:
            d = getattr(page, "_direct", {})
            sub, hr = d.get("submit"), d.get("hourly")
            if not sub or sub["t"] < t_press - 1:
                return
            self.fire_save(sub, hr)         # 35차: 다음 빈자리에 바로 보낼 틀로 둔다 (하루 횟수와 상관없이 늘 새것으로)
            if getattr(self, "fire_off", False):
                self.fire_off, self.fire_fails = False, 0       # 새 틀을 받았으니 다시 켠다
            today = datetime.date.today().isoformat()
            cnt = self.__dict__.setdefault("_direct_cnt", {})
            if cnt.get(today, 0) >= 3:
                return
            cnt[today] = cnt.get(today, 0) + 1
            out = []

            def body_of(rec):
                b = json.loads(rec["post"])
                return b[0] if isinstance(b, list) and b else b

            def keep(o):
                return {k: o[k] for k in o if DIRECT_SAFE_RE.match(k) or k == "__typename"} if isinstance(o, dict) else o
            b = body_of(sub)
            v = b.get("variables") or {}
            inp = v.get("input") or {}
            safe = keep(inp)
            pts = inp.get("priceTypeJson")
            if isinstance(pts, list):
                safe["priceTypeJson"] = [keep(x) for x in pts]
            us = urlsplit(sub["url"])
            tk = inp.get("entranceTicket")
            where = None
            if isinstance(tk, str) and tk:
                try:
                    where = ",".join("쿠키:" + c["name"] for c in await page.context.cookies() if c.get("value") == tk) or None
                    where = where or await page.evaluate(TICKET_WHERE_JS, tk)
                except Exception:
                    where = "?"
            out.append(f"마지막 버튼 요청 {us.path}?{','.join(k for k, _ in parse_qsl(us.query))} · 머리글 {sorted(sub['headers'])} · "
                       f"변수 {sorted(v)} · 누름→보냄 {sub['t'] - t_press:.3f}초 · 응답 {sub.get('ms')}ms · 입장권 위치 {where} · "
                       f"값 {json.dumps(safe, ensure_ascii=False)}")
            res = sub.get("res") or {}
            errs = [{k: e.get(k) for k in ("message", "extensions") if k in e} for e in (res.get("errors") or []) if isinstance(e, dict)]
            dat = res.get("data")
            out.append(f"마지막 버튼 응답: 오류 {json.dumps(errs, ensure_ascii=False)[:600]} · "
                       f"data {json.dumps({k: (sorted(x) if isinstance(x, dict) else x) for k, x in dat.items()}, ensure_ascii=False)[:400] if isinstance(dat, dict) else dat}"
                       + (f" · {res.get('why')}" if res.get("why") else ""))
            if hr:
                hb = body_of(hr)
                hv = {k: x for k, x in (hb.get("variables") or {}).items() if not SHAPE_DROP.search(k) or k.endswith("Id")}
                out.append(f"시간 목록 요청 {urlsplit(hr['url']).path} · 머리글 {sorted(hr['headers'])} · 응답 {hr.get('ms')}ms · "
                           f"변수 {json.dumps(hv, ensure_ascii=False)[:900]}")
                lists = []

                def walk(x, path):
                    if isinstance(x, list) and x and all(isinstance(y, dict) for y in x):
                        lists.append((path, x))
                    if isinstance(x, dict):
                        for k, y in x.items():
                            walk(y, f"{path}.{k}")
                    elif isinstance(x, list):
                        for i, y in enumerate(x[:3]):
                            walk(y, f"{path}[{i}]")
                walk(hr.get("res") or {}, "")
                hm = re.search(r"(오전|오후)\s*(\d+):(\d+)", picked or "")
                hh = None
                if hm:
                    hh = int(hm.group(2)) % 12 + (12 if hm.group(1) == "오후" else 0)
                    hh = f"{hh:02d}:{int(hm.group(3)):02d}"
                for path, lst in sorted(lists, key=lambda t: -len(t[1]))[:2]:
                    one = next((y for y in lst if hh and hh in json.dumps(y)), lst[0])
                    one = {k: x for k, x in one.items() if not re.search(r"phone|mail|token|auth|birth", k, re.I)}
                    out.append(f"시간 목록 응답 {path} ({len(lst)}칸) 한 칸: {json.dumps(one, ensure_ascii=False)}")
            text = " / ".join(out)
            parts = [text[i:i + 1500] for i in range(0, min(len(text), 9000), 1500)]
            for k, part in enumerate(parts):
                self.log(f"{name}: (확인용) 바로 보내기 연구 ({k + 1}/{len(parts)}): {part}")
            # 12/14 20:44 가원 님: 값을 골라 남기다 또 모자라지 않게 '전부' 파일 하나로 남긴다 (요청·응답 원문 그대로, 질의 원문 포함).
            # 이름·연락처도 그대로(가원 님 허락). 로그인을 대신할 수 있는 보안 값(csrf·입장권·토큰)만 가린다
            def mask(x):
                if isinstance(x, dict):
                    return {k: (f"***({len(str(v))}자)" if re.search(r"csrf|ticket|token|auth|cookie|session", k, re.I)
                                and isinstance(v, (str, int)) else mask(v)) for k, v in x.items()}
                if isinstance(x, list):
                    return [mask(y) for y in x]
                return x

            def rec_of(r):
                if not r:
                    return None
                try:
                    post = json.loads(r["post"])
                except Exception:
                    post = r.get("post")
                return {"url": r["url"], "headers": mask(dict(r.get("headers") or {})), "body": mask(post),
                        "응답ms": r.get("ms"), "응답": mask(r.get("res")), "보낸때_누름기준초": round(r["t"] - t_press, 3)}
            sq = getattr(page, "_sched_req", None)
            dump = {"고른시간": picked, "화면주소": page.url, "입장권위치": where,
                    "마지막버튼": rec_of(sub), "시간목록": rec_of(hr),
                    "일정요청": rec_of({"url": sq[0], "post": sq[1], "headers": sq[2], "t": t_press}) if sq else None}
            d0 = BASE / "화면기록"
            d0.mkdir(parents=True, exist_ok=True)
            f = d0 / f"네이버_{datetime.datetime.now():%Y%m%d_%H%M%S}_{name}_바로보내기자료.json"
            f.write_text(json.dumps(dump, ensure_ascii=False, indent=1), encoding="utf-8")
            self.log(f"{name}: (확인용) 바로 보내기 자료를 전부 남겼어요 → 화면기록/{f.name}")
        except Exception as e:
            self.log(f"{name}: (확인용) 바로 보내기 연구 실패 ({type(e).__name__})")

    async def _log_final_shape(self, name, page):
        """(연구용) 마지막 버튼을 누르고 3초 뒤, 그 사이 보낸 요청의 모양(이름만)을 기록에 한 줄 남긴다. 하루 3번까지."""
        await asyncio.sleep(3.1)
        try:
            today = datetime.date.today().isoformat()
            cnt = self.__dict__.setdefault("_shape_cnt", {})
            if cnt.get(today, 0) >= 3:
                return
            cnt[today] = cnt.get(today, 0) + 1
            shapes = getattr(page, "_final_shape", []) or ["(보낸 요청 없음)"]
            text = " / ".join(shapes)
            # (12/14 19:34: 900자에서 잘려 시간·인원·답변 부분이 안 남았다 → 1500자씩 나눠 모두 남긴다)
            parts = [text[i:i + 1500] for i in range(0, min(len(text), 15000), 1500)] or [""]
            for k, part in enumerate(parts):
                self.log(f"{name}: (확인용) 마지막 버튼 뒤 보낸 요청" + (f" ({k + 1}/{len(parts)})" if len(parts) > 1 else "")
                         + ": " + part)
        except Exception:
            pass

    async def answer_yes(self, page, again=2):
        """추가 질문에 모두 '네': 선택 상자, 네이버식 드롭다운, 라디오, 글자 입력칸.
        느린 길(선택 상자·라디오·글자칸)로 채운 게 있으면 새로 나온 질문이 있을 수 있어 again번까지 다시 본다."""
        n = 0
        try:
            n += await page.evaluate(FAST_YES_JS)       # 빠른 길: 단추형 목록을 화면 안에서 한 번에
        except Exception:
            pass
        fast_n = n
        try:
            # 체크박스형 질문·[필수] 동의 칸 + 남은 칸 확인을 화면 왕복 한 번에 (12/12: 따로 물으면 왕복 1번 더).
            # 켠 게 있으면 새 질문이 나올 수 있어 화면 안에서 40ms 기다린 뒤 남은 칸을 본다.
            c, left, yt = await page.evaluate("async () => { const c = (" + CHECK_JS + ")(); if (c) await new Promise(r => "
                                              "setTimeout(r, 40)); return [c, (" + ANSWER_LEFT_JS + ")(), window.__nbkYesT || null]; }")
            if yt:      # (확인용) 단계별 시간 줄에 붙인다: 다음에 어느 구간을 줄일지 실제 기록으로 정하려고
                page._yes_diag = (f"목록 {fast_n}칸 {yt.get('pick', 0)}ms, 첫 기다림 {yt.get('pre', 0)}ms, "
                                  f"새 질문 기다림 {yt.get('wait', 0)}ms" + (f", 동의칸 {c}개 40ms" if c else ""))
            n += c
            if not left:        # 더 채울 칸이 없으면 아래 느린 확인(왕복 6~8번)을 건너뛴다
                return n
        except Exception:
            pass
        for s in await page.locator("select:visible").all():  # 일반 선택 상자
            try:
                labels = await s.locator("option").all_inner_texts()
                cur = await s.evaluate("e => (e.selectedOptions[0] || {}).innerText || ''")
                if cur.strip() != "네" and any(l.strip() == "네" for l in labels):
                    await s.select_option(label="네")
                    n += 1
            except Exception:
                pass
        dd = page.locator("button[aria-haspopup='listbox']:visible, [role=combobox]:visible")
        for i in range(await dd.count()):  # 네이버식 드롭다운
            try:
                b = dd.nth(i)
                if "네" == (await b.inner_text()).strip():
                    continue
                await self.press(page, b, 2000)
                await self.press(page, page.get_by_role("option", name="네", exact=True).locator("visible=true").first, 2000)
                n += 1
            except Exception:
                pass
        # 네이버 예약 '해당하는 항목을 선택해주세요' 단추형 목록 → '네…'로 시작하는 항목 (예: '네, 처음 진료받습니다.')
        yes = re.compile(r"^\s*네(\s|,|\.|$)")
        for _ in range(6):
            try:
                b = page.locator("xpath=//button[not(ancestor::ul)][contains(normalize-space(.), '선택해')]") \
                    .locator("visible=true").first
                if not await b.count():
                    break
                await self.press(page, b, 2000)
                opt = page.locator("xpath=//ul//button | //*[@role='option']").locator("visible=true") \
                    .filter(has_text=yes).first
                if not await opt.count():
                    await self.press(page, b, 2000)     # 목록 닫기
                    break
                await self.press(page, opt, 2000)
                n += 1
                await asyncio.sleep(0.15)
            except Exception:
                break
        try:
            texts, radios = await page.evaluate(YES_FIELDS_JS)
        except Exception:
            texts = radios = 0
        for i in range(radios):
            try:
                await page.locator(f'[data-nbk-radio="{i}"]').evaluate("e => e.click()", timeout=2000)
                n += 1
            except Exception:
                pass
        for i in range(texts):
            try:
                await page.locator(f'[data-nbk-yes="{i}"]').fill("네", timeout=2000)
                n += 1
            except Exception:
                pass
        if n > fast_n and again > 0:
            await asyncio.sleep(0.06)   # 새로 나올 질문이 그려질 틈
            n += await self.answer_yes(page, again - 1)
        return n

    async def wait_until(self, target_ts):
        """서버시각 target_ts까지 기다린다(마지막 30ms는 바쁜 대기로 정밀하게)."""
        while self.running.is_set():
            left = target_ts - (time.time() + self.offset)
            if left <= 0:
                return True
            await asyncio.sleep(min(left - 0.03, 0.5) if left > 0.05 else 0)
        return False

    async def schedule(self, targets, cfg):
        self.running.set()
        self.queued.clear()
        self.pre_load.clear()
        self.pre_took.clear()
        self.gate_at.clear()
        self.gate_tries.clear()
        self.gate_holds.clear()
        self.gate_busy_n.clear()
        self.entrance_n, self.entrance_off, self.entrance_win = {}, False, None
        self.clock_task = None
        self.gate_open_ts, self.gate_probe, self.gate_green = targets[-1].timestamp(), None, None
        keep_awake(True)
        watcher = asyncio.ensure_future(self.watch_queue(targets[0].timestamp(), targets[-1].timestamp()))
        try:
            await self._schedule(targets, cfg, watcher)
        finally:
            watcher.cancel()
            self.gate_open_ts = None
            self.hot = False
            if self.trace:
                self.trace.stop("오픈런·대기를 마침")
            self.running.clear()
            keep_awake(False)

    def keep_offset(self, off, err, log=None):
        """잰 서버시간 차이를 더하고, 지금까지 잰 값 중 가장 정확한 것을 쓴다 (46차: 예전엔 늘 마지막 값)."""
        self.off_hist = (getattr(self, "off_hist", None) or [])[-60:] + [(off, err, time.time(), time.perf_counter())]
        self.offset, self.offset_err = best_offset(self.off_hist)
        if log and abs(self.offset - off) >= 0.005:
            log(f"방금 잰 값(±{err:.3f}초)보다 앞서 잰 값이 더 정확해서 그걸 써요: 내 PC보다 {self.offset:+.3f}초 (오차 약 ±{self.offset_err:.3f}초)")

    async def sync_safe(self, tries=3):
        """서버시간 맞추기. 인터넷이 잠깐 느리거나 끊겨 실패해도 시작이 통째로 멈추지 않게 몇 번 더 해 보고,
        끝내 안 되면 지금 값(켤 때 맞춘 값, 없으면 0)을 쓴다. 맞췄으면 True. (12/12 훈련: 예전엔 [시작]할 때 한 번
        실패하면 예외로 예약 대기 전체가 멈췄다)"""
        loop = asyncio.get_running_loop()
        for i in range(tries):
            try:
                off, err = await loop.run_in_executor(None, measure_offset, self.log)
                self.keep_offset(off, err, self.log)
                self.ui.q.put(("offset", self.offset))
                return True
            except Exception as e:
                self.log(f"서버시간 맞추기 실패 ({e.__class__.__name__}) → " + ("다시 해 볼게요." if i + 1 < tries else
                         f"지금 값({self.offset:+.3f}초)을 써요. 1분 전에 한 번 더 맞춰요."))
                if i + 1 < tries and not await self.sleep_running(1.5):
                    return False
        return False

    async def sleep_running(self, sec):
        """멈추기 전까지 sec초 쉰다. 멈췄으면 False."""
        end = time.time() + sec
        while time.time() < end:
            if not self.running.is_set():
                return False
            await asyncio.sleep(min(0.2, end - time.time()))
        return self.running.is_set()

    async def _schedule(self, targets, cfg, watcher):
        loop = asyncio.get_running_loop()
        synced = await self.sync_safe()
        if self.offset > 0.3:
            # 입구 단추는 PC 시계로 초록이 되는 것 같다(짐작, 12/14: 시계가 8초 빠른 PC에서 오픈 2초 전에 이미 초록) → 느린 시계면 늦게 켜질 수 있다
            self.log(f"⚠ 이 PC 시계가 네이버보다 {self.offset:.1f}초 느려요 → [예약하기]가 늦게 켜질 수 있어요. 윈도우 설정 > 시간 및 언어 > "
                     f"날짜 및 시간에서 [지금 동기화]를 눌러 주세요 (풍뎅이는 그대로 둬도 돼요).")
        auto = cfg["auto"]
        if auto:
            await self.warn_login()
        resynced = False
        for i, t in enumerate(targets):
            if not self.running.is_set():
                break
            # 첫 새로고침 1분 전에 한 번 더 서버시간을 맞춘다 (새로고침 사이에 하면 다음 시각을 놓친다)
            left = t.timestamp() - (time.time() + self.offset)
            if not resynced and (left > RESYNC_BEFORE or (not synced and left > 25)):
                self.log(f"{t:%m/%d %H:%M:%S} 새로고침 대기 중… (1분 전에 서버시간을 다시 맞춰요)")
                if left > RESYNC_BEFORE and not await self.wait_until(t.timestamp() - RESYNC_BEFORE):
                    break
                # (처음에 못 맞췄고 1분이 안 남았으면 바로 한 번 더. 새로고침 25초 전까지만: 맞추는 데 10초쯤, 안 되면 더 걸림)
                if not await self.sync_safe(2 if left > RESYNC_BEFORE else 1):
                    self.log("서버시간을 다시 못 맞춰서 처음 값을 써요.")
                for _ in range(2):      # 46차: 붐벼서 부정확하면 시간이 남는 동안 한두 번 더 잰다 (한 번에 10초쯤)
                    if self.offset_err <= OFFSET_OK or t.timestamp() - (time.time() + self.offset) < 30 or not self.running.is_set():
                        break
                    await self.sync_safe(1)
                if auto:
                    await self.warn_login()
            if not resynced and auto:
                try:
                    await self.clock_ahead(targets[-1].timestamp())
                except Exception as e:
                    self.log(f"입구 화면 시계 맞추기 실패 ({e.__class__.__name__}) → 평소대로 해요.")
            resynced = True
            self.hot = True
            if TRACE_ON and (self.trace is None or not self.trace.on or self.trace.open_ts != targets[-1].timestamp()):
                # 오픈 실전 기록: 첫 새로고침 1분 전쯤(서버시간 다시 맞춘 뒤)부터 (오픈 뒤 최대 TRACE_MAX)
                try:
                    if self.trace:
                        self.trace.stop()
                    self.trace = OpenTrace(self, targets[-1].timestamp())
                    for n, p in self.pages:
                        if not p.is_closed():
                            self.trace.attach(n, p)
                except Exception as e:
                    self.log(f"오픈 실전 기록을 못 켰어요 ({e.__class__.__name__}: {e}) → 기록 없이 계속해요.")
                    self.trace = None
            if auto and i == len(targets) - 1:
                break       # 마지막 시각 = 오픈 시각: 아래 오픈런이 창마다 엇갈려 새로고침한다 (지났으면 바로 시작)
            if t.timestamp() - (time.time() + self.offset) < -1:
                self.log(f"{t:%H:%M:%S}는 이미 지나서 건너뛰어요.")
                continue
            only = None
            if cfg.get("per_win"):
                # 12/14 가원 님: 새로고침 시각은 정하지 않고 창 1·2·3이 오픈 1·2·3초 전에 한 번씩 (창 2개면 1·2초 전)
                k = len(targets) - 1 - i            # 오픈 k초 전 = k번째 창
                order = [b[0] for b in BROWSERS]        # 창 1·2·3 = 엣지·크롬·웨일 (연 순서와 상관없이 늘 같게)
                live = sorted(self.open_names(), key=lambda n: order.index(n) if n in order else len(order))
                if not 1 <= k <= len(live):
                    continue
                only = live[k - 1]
            self.log(f"{t:%m/%d %H:%M:%S} 새로고침 대기 중…" + (f" ({only} 창)" if only else ""))
            if await self.wait_until(t.timestamp()):
                await self.reload_all(f"{t:%H:%M:%S}", only)
        if auto:
            # 대기열 입구는 오픈 10초 전부터 watch_queue가 눌러 두고, 오픈런부터는 창마다 catch_one이 살핀다
            watcher.cancel()
            if self.running.is_set():
                await self.open_run(targets[-1].timestamp(), cfg)
            if not self.running.is_set() and self.open_end is None:
                self.log("오픈런을 멈췄어요. (브라우저 창은 그대로 있어요)")
            self.queued.clear()
            self.running.clear()
            self.ui.q.put(("idle", None))
            return
        watcher.cancel()      # 이제부터는 창마다 wait_open 이 살핀다
        if self.running.is_set():
            self.log("예정된 새로고침을 모두 마쳤어요. 대기열이 있으면 차례가 올 때까지 살펴볼게요.")
            await self.auto_all(cfg)
        if self.running.is_set():
            self.ui.q.put(("done", None))
            # 창을 앞으로 끌어오지 않는다: 최소화해 둔 창은 그대로 둔다
        else:
            self.queued.clear()
            self.log("대기를 멈췄어요. (브라우저 창은 그대로 있어요)")
        self.running.clear()
        self.ui.q.put(("idle", None))

    async def sync_only(self):
        """서버시간을 조용히 맞춘다 (예약 대기 중에는 schedule이 맞추므로 건드리지 않음)."""
        if self.running.is_set():
            return
        loop = asyncio.get_running_loop()
        try:
            off, err = await loop.run_in_executor(None, measure_offset)
        except Exception:
            self.ui.q.put(("sync_fail", None))
            return
        if not self.running.is_set():
            self.keep_offset(off, err)
            self.ui.q.put(("offset", self.offset))
