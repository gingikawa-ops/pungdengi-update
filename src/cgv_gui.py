"""
CGV 설정 도우미 (화면은 tab_cgv.py)
- catalog / seat_map : 열려 있는 CGV 페이지(Playwright page) 안에서 극장·날짜·영화·좌석 배치를 불러옵니다.
  (CGV는 브라우저 밖에서 직접 요청하면 막혀서, 프로그램이 띄운 크롬 안에서 불러와요)
- build_settings     : 화면에 적은 값을 확인해서 감시 설정(dict)으로 만듭니다. 잘못되면 ValueError.
"""

import datetime
import json

WEEK = "월화수목금토일"

FETCH_JS = """
async (url) => {
  const r = await fetch(url, {credentials: 'include'});
  return await r.text();
}
"""


def _dpapi(data, protect):
    """윈도우 DPAPI: 이 PC의 이 윈도우 계정에서만 풀 수 있게 암호화/복호화"""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in, blob_out = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("DPAPI 실패")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def encrypt_pw(pw):
    import base64
    return base64.b64encode(_dpapi(pw.encode("utf-8"), True)).decode("ascii") if pw else ""


def decrypt_pw(enc):
    import base64
    try:
        return _dpapi(base64.b64decode(enc), False).decode("utf-8") if enc else ""
    except Exception:
        return ""


def api(page, path, tries=4):
    """CGV 데이터 요청 (페이지가 아직 준비 중이면 잠깐 기다렸다 다시)"""
    last = None
    for i in range(tries):
        try:
            t = page.evaluate(FETCH_JS, path)
            return json.loads(t).get("data")
        except Exception as e:
            last = e
            page.wait_for_timeout(1500)
    raise RuntimeError(f"CGV 응답이 이상해요 ({str(last)[:80]})")


def fmt_date(d):
    dt = datetime.datetime.strptime(d, "%Y%m%d")
    return f"{dt.month}/{dt.day}({WEEK[dt.weekday()]})"


def parse_hhmm(s):
    s = s.strip().replace(":", "")
    if not s:
        return ""
    if not s.isdigit() or len(s) not in (3, 4):
        raise ValueError(f"시간 형식이 이상해요: {s} (예: 13:00)")
    return s.zfill(4)


def prime_seats(site_no, hall):
    """프라임존이 있는 관이면 그 (열 순서, 번호 범위, 정중앙), 없으면 None. 용산 4DX관에만 있다 (2027-01-01 깅이 확인, 좌석표 좌석 종류 12)."""
    return ("EFGHI", "5-12", "8,9") if site_no == "0013" and "4DX" in (hall or "").upper() else None


def one_time(tiers):
    """시간대 칸이 셋이던 때 적어 둔 값을 한 칸으로: 가장 이른 시작 ~ 가장 늦은 끝. 비운 끝은 '마지막까지'라 비운 채로."""
    used = [(str(a).strip(), str(b).strip()) for a, b in tiers if str(a).strip() or str(b).strip()]
    if not used:
        return "", ""
    key = lambda t: parse_hhmm(t) or ""
    try:
        lo = "" if any(not a for a, _ in used) else min((a for a, _ in used), key=key)
        hi = "" if any(not b for _, b in used) else max((b for _, b in used), key=key)
    except ValueError:
        return used[0]
    return lo, hi


def only_after(tiers, f):
    """'이 시각 이후만'을 켰으면 그 전에 시작하는 시간을 시간대에서 뺀다. (그 시각 정각은 포함)"""
    if not f.get("after_on"):
        return tiers
    t = parse_hhmm(f.get("after_time", ""))
    if not t:
        raise ValueError("'이후만 예매'의 시각을 적어주세요. 예) 13:00")
    if t > "2959" or t[2:] > "59":
        raise ValueError(f"'이후만 예매'의 시각이 이상해요: {f['after_time']} (예: 13:00)")
    if not tiers:
        return [(t, "2959")]
    out = [(max(lo, t), hi) for lo, hi in tiers if hi >= t]
    if not out:
        raise ValueError(f"시간대가 모두 {t[:2]}:{t[2:]}보다 앞이라 예매할 회차가 없어요.")
    return out


def norm_hhmm(t):
    """CGV의 24:00 넘는 표기('2530')를 보통 시각('0130')으로."""
    h = int(t[:2])
    return f"{h - 24:02d}{t[2:4]}" if h >= 24 else t[:4]


def night_skip(f):
    """'새벽 회차 빼기' 구간 [시작, 끝) "HHMM" 쌍. 꺼져 있으면 None. (예전 설정엔 값이 없어서 켜짐·00:00~06:00)"""
    if not f.get("night_on", True):
        return None
    out = []
    for key, dflt in (("night_from", "00:00"), ("night_to", "06:00")):
        t = parse_hhmm(f.get(key) or dflt)
        if not t or t > "2959" or t[2:] > "59":
            raise ValueError(f"'새벽 회차 빼기'의 시각이 이상해요: {f.get(key)} (예: 06:00)")
        out.append(norm_hhmm(t))
    if out[0] == out[1]:
        raise ValueError("'새벽 회차 빼기'의 시작과 끝이 같아요. 예) 00:00 ~ 06:00")
    return out


def night_text(f):
    """감시 목록에 붙일 표시."""
    try:
        n = night_skip(f)
    except ValueError:
        return ""
    return f" · {n[0][:2]}:{n[0][2:]}~{n[1][:2]}:{n[1][2:]} 빼기" if n else ""


def after_text(f):
    """감시 목록에 붙일 표시."""
    return f" · {f['after_time']} 이후만" if f.get("after_on") else ""


def seat_blocks_text(seats, rows=None):
    """좌석 데이터 -> 행별 통로 블럭 표시 ('H: 3~14 | 16~29 | 31~42')"""
    by_row = {}
    for s in seats:
        by_row.setdefault(s["seatRowNm"], []).append(s)
    lines = []
    for row in sorted(by_row):
        if rows and row not in rows:
            continue
        ss = sorted(by_row[row], key=lambda x: int(x["seatNo"]))
        blocks, cur = [], []
        for s in ss:
            if cur and (cur[-1]["rghtPwayYn"] == "Y" or s["leftPwayYn"] == "Y"
                        or int(s["seatNo"]) != int(cur[-1]["seatNo"]) + 1):
                blocks.append(cur)
                cur = []
            cur.append(s)
        if cur:
            blocks.append(cur)
        lines.append(f"{row}열: " + " | ".join(f"{b[0]['seatNo']}~{b[-1]['seatNo']}" for b in blocks))
    return "\n".join(lines)


def hall_match(kw, name):
    """상영관 이름에 kw가 들어 있는지. '5관'을 골랐을 때 '15관'이 걸리지 않게, 숫자로 시작하면 앞 글자가 숫자면 안 된다."""
    kw, name = kw.strip().upper(), (name or "").upper()
    if not kw:
        return True
    i = name.find(kw)
    while i >= 0:
        if not (kw[0].isdigit() and i and name[i - 1].isdigit()):
            return True
        i = name.find(kw, i + 1)
    return False


def learn_hall(seats):
    """좌석 배치(좌표·통로·좌석 종류)에서 추천 열·허용 좌석·정중앙을 계산. 못 정하면 None."""
    def x(s):
        return (int(s["xcoordStartVal"]) + int(s["xcoordEndVal"])) / 2

    def special(s):
        return any(w in (s.get("stkndNm") or "").upper() for w in ("SWEET", "PRIVATE"))

    mid = (min(map(x, seats)) + max(map(x, seats))) / 2
    rows = {}
    for s in seats:
        rows.setdefault(s["seatRowNm"], []).append(s)
    order = sorted(rows, key=lambda r: sorted(int(s["ycoordStartVal"]) for s in rows[r])[len(rows[r]) // 2])
    good = []            # (행, 정중앙 번호들, 중앙 블럭 처음, 끝)
    for r in order:
        ss = sorted(rows[r], key=lambda s: int(s["seatNo"]))
        near = [s for s in ss if abs(x(s) - mid) <= 2.0]
        if len({s["seatNo"] for s in ss}) != len(ss) or not near:
            continue     # 번호가 겹치거나(박스석 섞임) 가운데가 빈 행
        best = min(abs(x(s) - mid) for s in near)
        center = [int(s["seatNo"]) for s in near if abs(x(s) - mid) <= best + 0.1]
        if any(special(s) for s in near) or any((s.get("szoneKindNm") or "") == "Light존" for s in near):
            continue     # 커플석·박스석·맨 앞쪽 할인 구역
        blocks, cur = [], []
        for s in ss:
            if cur and (cur[-1]["rghtPwayYn"] == "Y" or s["leftPwayYn"] == "Y"
                        or int(s["seatNo"]) != int(cur[-1]["seatNo"]) + 1):
                blocks.append(cur)
                cur = []
            cur.append(s)
        blocks.append(cur)
        mine = [b for b in blocks if any(int(s["seatNo"]) in center for s in b)]   # 가운데가 통로면 양쪽 블럭
        good.append((r, center, int(mine[0][0]["seatNo"]), int(mine[-1][-1]["seatNo"])))
    if not good:
        return None
    keys = [(tuple(c), lo, hi) for _, c, lo, hi in good]
    main = max(set(keys), key=keys.count)                  # 가장 흔한 모양과 같은 행만
    lo, hi = main[1], main[2]
    good = [g for g in good if tuple(g[1]) == main[0] and abs(g[2] - lo) <= 1 and abs(g[3] - hi) <= 1]
    names = [g[0] for g in good]
    t = round((len(names) - 1) * 0.6)                      # 뒤에서 40% 지점부터 앞뒤로
    pref = [names[i] for i in (t, t - 1, t - 2, t + 1, t + 2, t - 3) if 0 <= i < len(names)]
    return {"rows": "".join(pref), "block": [lo, hi], "center": list(main[0])}


def catalog(page, site_no=None):
    """극장 목록 + (극장을 골랐으면) 날짜별 영화·상영관."""
    info = api(page, "/api/v1/content/site/searchAllRegionAndSite?coCd=A420")
    out = {"regions": [[r["comCdval"], r["comCdvalNm"]] for r in info["regionInfo"]],
           "sites": [[s["regnGrpCd"], s["siteNo"], s["siteNm"]] for s in info["siteInfo"]],
           "site_no": site_no, "dates": [], "shows": {}}
    if site_no:
        out["dates"] = site_dates(page, site_no)
        for d in out["dates"]:
            try:
                data = day_shows(page, site_no, d)
            except Exception:
                data = []
            out["shows"][d] = sorted({(x.get("movNm") or x.get("prodNm") or "", x.get("scnsNm") or "") for x in data})
    return out


def site_dates(page, site_no):
    return [x["scnYmd"] for x in api(page, f"/api/v1/booking/searchSiteScnscYmdListBySite?coCd=A420&siteNo={site_no}")]


def day_shows(page, site_no, d):
    return api(page, f"/api/v1/booking/searchMovScnInfo?coCd=A420&siteNo={site_no}&scnYmd={d}&rtctlScopCd=08") or []


def seat_map(page, site_no, screen_kw):
    """상영관의 행별 통로 블럭 글자와 추천값."""
    for d in site_dates(page, site_no):
        show = next((x for x in day_shows(page, site_no, d)
                     if hall_match(screen_kw, x.get("scnsNm"))), None)
        if show:
            seats = api(page, f"/api/v1/booking/searchIfSeatData?coCd=A420&siteNo={show.get('siteNo') or site_no}&scnYmd={show['scnYmd']}"
                              f"&scnsNo={show['scnsNo']}&scnSseq={show['scnSseq']}")["items"][0]["seats"]
            try:
                learned = learn_hall(seats)
            except Exception:           # 배치 글자만이라도 보여 준다
                learned = None
            return {"site_no": site_no, "hall": show.get("scnsNm") or "", "learned": learned,
                    "text": f"[{show.get('scnsNm')}] 행별 통로 블럭 (좌석 번호)\n" + seat_blocks_text(seats)}
    raise RuntimeError("그 상영관의 회차가 없어서 배치를 못 불러왔어요.")


def build_settings(f, known_dates=(), old_signal=()):
    """f: 화면 값(dict). 확인해서 감시 설정으로."""
    if not f["site_no"]:
        raise ValueError("극장을 골라주세요. (목록이 비어 있으면 [불러오기] 먼저)")
    today = datetime.date.today().strftime("%Y%m%d")
    dates = sorted(d for d in f["dates"] if d >= today)
    if not dates:
        raise ValueError("날짜를 하나 이상 골라주세요. ([불러오기] 먼저)")
    kw = f["movie_keyword"].strip()
    if not kw:
        raise ValueError("영화 제목을 적어주세요.")
    tiers = []
    for lo, hi in f["tiers"]:
        lo, hi = parse_hhmm(lo), parse_hhmm(hi)
        if lo or hi:
            tiers.append((lo or "0000", hi or "2959"))
    tiers = only_after(tiers, f)
    night = night_skip(f)
    if not tiers:
        raise ValueError("시간대를 하나 이상 적어주세요.")
    try:
        poll_sec = float(f["poll_sec"])
    except ValueError:
        raise ValueError("감시 간격은 숫자로 적어주세요. 예) 1 또는 1.5")
    if poll_sec < 0.3:
        raise ValueError("감시 간격은 0.3초 이상으로 해주세요.")
    no_cancel = None                    # 상영 몇 분 전까지 잡을지. 체크를 끄면 None = 기본 30분
    if f.get("late_on"):
        try:
            no_cancel = int(str(f.get("late_min", "")).strip())
        except ValueError:
            raise ValueError("상영 몇 분 전까지 잡을지는 숫자로 적어주세요. 예) 10")
        if not 0 <= no_cancel <= 180:
            raise ValueError("상영 몇 분 전까지 잡을지는 0~180으로 적어주세요.")
    rows = "".join(ch for ch in f["row_priority"].upper() if ch.isalpha())
    if not rows:
        raise ValueError("열 우선순위를 적어주세요. 예) HGFIJE")
    blk = f["center_block"].strip().replace("~", "-")
    center_block = None
    if blk:
        try:
            a, b = [int(x) for x in blk.split("-")]
        except ValueError:
            raise ValueError("허용 좌석 번호 범위는 16-29처럼 적어주세요.")
        center_block = (min(a, b), max(a, b))
    try:
        center = [int(x) for x in f["center_seats"].replace(" ", "").split(",") if x]
    except ValueError:
        raise ValueError("정중앙 좌석 번호는 22,23처럼 적어주세요.")
    if not center:
        if not center_block:
            raise ValueError("정중앙 좌석 번호를 적어주세요. 예) 22,23")
        m = (center_block[0] + center_block[1]) / 2
        center = sorted({int(m), int(m + 0.5)})
    try:
        seats_n, max_bookings = int(f["seats_n"]), int(f["max_bookings"])
    except ValueError:
        raise ValueError("연석 수와 결제 건수는 숫자로 적어주세요.")
    if not 1 <= seats_n <= 4 or max_bookings < 0:
        raise ValueError("연석 수는 1~4, 결제 건수는 0 이상으로 적어주세요.")
    # 신호용 날짜: 고른 날짜보다 앞선 날짜 중 가까운 3개 (그 날짜에 영화가 뜨면 곧 열린다는 신호)
    signal = [d for d in sorted(known_dates or old_signal) if today <= d < dates[0]][-3:]
    return {"theater_name": f["theater_name"], "site_no": f["site_no"], "movie_keyword": kw,
            "screen_keyword": f["screen_keyword"].strip(), "dates": dates, "signal_dates": signal,
            "time_tiers": tiers, "night_skip": night, "seats_n": seats_n, "row_priority": rows, "center_block": center_block,
            "center_seats": center, "center_first": bool(f["center_first"]),
            "date_before_seat": bool(f["date_before_seat"]), "prime_only": bool(f.get("prime_only")), "beep_on": bool(f["beep_on"]),
            "max_bookings": max_bookings, "poll_sec": poll_sec, "no_cancel_min": no_cancel, "login_id": f["login_id"].strip(),
            "login_pw": f["login_pw"], "save_login": bool(f["save_login"]), "voucher": bool(f.get("voucher")),
            "direct_hold": True}   # 자리 바로 잡기: 12/18 실제 확인 뒤 항상 켬
